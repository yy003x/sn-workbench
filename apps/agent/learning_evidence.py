"""Deterministic TaskRecord evidence collection and learning signal gates."""

from __future__ import annotations

from apps.workspace.skill_identity import canonical_skill_id

import hashlib
import json
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from apps.agent import skill_scope
from apps.agent.learning_candidates import (
    CandidateEvidence,
    CandidateScope,
    SIGNAL_TYPES,
    canonical_topic_key,
)
from apps.agent.learning_config import LearningPolicy, TARGET_TYPES, load_learning_policy, load_target_registry
from apps.agent.task_history import TaskRecordCodec
from apps.workspace.config_layers import load_document
from apps.workspace.paths import WB_ROOT, display_path


Mode = Literal["interactive", "scheduled"]
HISTORICAL_TAG = "historical-backfill"
COMPONENT_STAGE_RE = re.compile(
    r"\b(?:wb|sn)-[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9_]*\b"
)


class LearningEvidenceError(ValueError):
    """TaskRecord evidence or model synthesis does not satisfy local gates."""


@dataclass(frozen=True)
class ReviewBundle:
    result: dict[str, Any]
    evidence_index: dict[str, dict[str, Any]]
    eligible_topics: dict[str, dict[str, Any]]
    resolved_fingerprints: frozenset[str]


@dataclass(frozen=True)
class _ComponentRegistry:
    skills: frozenset[str]
    stages: frozenset[str]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CandidateDraft(_StrictModel):
    topic_key: str = Field(min_length=5, max_length=240)
    target_type: str
    scope: dict[str, Any]
    signal_types: list[str] = Field(min_length=1)
    evidence_refs: list[str] = Field(min_length=1)
    problem: str = Field(min_length=1, max_length=4000)
    transferable: str = Field(min_length=1, max_length=4000)
    non_transferable: str = Field(min_length=1, max_length=4000)
    blast_radius: str = Field(min_length=1, max_length=2000)
    validation: str = Field(min_length=1, max_length=4000)

    @field_validator("target_type")
    @classmethod
    def _target_type(cls, value: str) -> str:
        if value not in TARGET_TYPES:
            raise ValueError(f"unknown target_type: {value}")
        return value

    @field_validator("signal_types")
    @classmethod
    def _signal_types(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - SIGNAL_TYPES)
        if unknown:
            raise ValueError(f"unknown signal types: {', '.join(unknown)}")
        if len(value) != len(set(value)):
            raise ValueError("signal_types must not contain duplicates")
        return sorted(value)

    @field_validator("evidence_refs")
    @classmethod
    def _evidence_refs(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("evidence_refs must not contain duplicates")
        return value


def evidence_fingerprint(source_type: str, canonical_ref: str, signal_type: str) -> str:
    if signal_type not in SIGNAL_TYPES:
        raise LearningEvidenceError(f"unknown signal type: {signal_type}")
    if not source_type.strip() or not canonical_ref.strip():
        raise LearningEvidenceError("source_type and canonical_ref are required")
    raw = f"{source_type}\0{canonical_ref}\0{signal_type}".encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _historical(record: dict[str, Any]) -> bool:
    tags = (record.get("classification") or {}).get("tags") or []
    extensions = record.get("extensions") or {}
    return HISTORICAL_TAG in tags or isinstance(extensions.get("historical_backfill"), dict)


def _record_scope(record: dict[str, Any]) -> CandidateScope:
    scope = record.get("scope") or {}
    kind = str(scope.get("kind") or "")
    project_ids = [str(item) for item in scope.get("project_ids") or [] if str(item)]
    if kind == "global":
        return CandidateScope(kind="repo", project_ids=[])
    if kind == "project":
        if not project_ids:
            project_id = str(record.get("project_id") or "")
            project_ids = [project_id] if project_id and project_id != "global" else []
        return CandidateScope(kind="project", project_ids=project_ids)
    if kind == "multi_project":
        return CandidateScope(kind="multi_project", project_ids=project_ids)
    raise LearningEvidenceError(
        f"TaskRecord {record.get('task_id')}: invalid scope kind: {kind or '<missing>'}"
    )


def _scope_key(scope: CandidateScope) -> str:
    return json.dumps(scope.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)


def _owner_key(record: dict[str, Any]) -> str:
    routing = record.get("routing_trace") or {}
    final_owner = routing.get("final_owner") or {}
    owner = str(final_owner.get("skill") or "").strip()
    if owner:
        return canonical_skill_id(owner)
    for step in reversed((record.get("execution_process") or {}).get("steps") or []):
        if not isinstance(step, dict):
            continue
        status = str(step.get("status") or "")
        # Records have already passed their original validation. Interpret only
        # the lookup key; never mutate raw evidence or its fingerprint.
        skill = canonical_skill_id(str(step.get("skill") or "").strip())
        if skill and status in {"failed", "partial", "blocked"}:
            return skill
    classification = record.get("classification") or {}
    return str(classification.get("task_type") or "task")


def _topic_slug(value: str) -> str:
    text = []
    for character in value.lower():
        text.append(character if character.isalnum() or character in "-_" else "-")
    slug = "-".join(part for part in "".join(text).split("-") if part)
    return slug[:100] or hashlib.sha256(value.encode()).hexdigest()[:16]


def _task_ref(record: dict[str, Any], pointer: str) -> str:
    return f"{record.get('task_id')}#{pointer}"


def _resolution_rows(record: dict[str, Any]) -> list[dict[str, Any]]:
    wb_learning = (record.get("extensions") or {}).get("wb_learning")
    if wb_learning is None:
        return []
    if not isinstance(wb_learning, dict) or wb_learning.get("schema_version") != 1:
        raise LearningEvidenceError(
            f"TaskRecord {record.get('task_id')}: invalid extensions.wb_learning"
        )
    rows = wb_learning.get("resolutions")
    if not isinstance(rows, list):
        raise LearningEvidenceError(
            f"TaskRecord {record.get('task_id')}: wb_learning.resolutions must be a list"
        )
    return [item for item in rows if isinstance(item, dict)]


def derive_resolved_fingerprints(records: Iterable[dict[str, Any]]) -> frozenset[str]:
    resolved: set[str] = set()
    for record in records:
        for row in _resolution_rows(record):
            fingerprint = str(row.get("fingerprint") or "")
            status = str(row.get("status") or "")
            if not fingerprint.startswith("sha256:") or len(fingerprint) != 71:
                raise LearningEvidenceError(
                    f"TaskRecord {record.get('task_id')}: invalid learning resolution fingerprint"
                )
            if status not in {"promoted", "rejected"}:
                raise LearningEvidenceError(
                    f"TaskRecord {record.get('task_id')}: invalid learning resolution status"
                )
            resolved.add(fingerprint)
    return frozenset(resolved)


def _superseded_task_ids(records: Iterable[dict[str, Any]]) -> frozenset[str]:
    superseded: set[str] = set()
    for record in records:
        relations = record.get("relations") or {}
        if not isinstance(relations, dict):
            continue
        superseded.update(
            str(task_id)
            for task_id in relations.get("supersedes_task_ids") or []
            if str(task_id)
        )
    return frozenset(superseded)


def _record_matches_project(record: dict[str, Any], project_id: str | None) -> bool:
    if project_id is None:
        return True
    scope = record.get("scope") or {}
    return (
        record.get("project_id") == project_id
        or project_id in (scope.get("project_ids") or [])
    )


def _timestamp(record: dict[str, Any]) -> datetime:
    raw = record.get("finalized_at") or record.get("created_at")
    try:
        value = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError) as exc:
        raise LearningEvidenceError(
            f"TaskRecord {record.get('task_id')}: finalized_at is invalid"
        ) from exc
    if value.tzinfo is None:
        raise LearningEvidenceError(
            f"TaskRecord {record.get('task_id')}: finalized_at must include timezone"
        )
    return value


def _current_git_commit(record: dict[str, Any], *, root: Path) -> bool:
    git = record.get("git_evidence") or {}
    if git.get("status") != "recorded":
        return False
    for repository in git.get("repositories") or []:
        if not isinstance(repository, dict):
            continue
        repo_ref = str(repository.get("repository") or "")
        if repo_ref not in {".", display_path(root)}:
            continue
        for commit in repository.get("result_commits") or []:
            proc = subprocess.run(
                ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if proc.returncode == 0:
                return True
    return False


def _current_contract(ref: str, *, root: Path) -> bool:
    path = Path(ref)
    if path.is_absolute() or ".." in path.parts or "pending" in path.parts:
        return False
    repository = root.resolve(strict=False)
    try:
        resolved = (root / path).resolve(strict=True)
        resolved.relative_to(repository)
    except (OSError, ValueError):
        return False
    return resolved.is_file()


def _registered_skill_contract(ref: str, *, root: Path) -> bool:
    config_path = root / "configs" / "skills.yaml"
    if not config_path.is_file():
        return False
    try:
        identities = skill_scope.load_identities(
            config_path,
            root=root,
            home=root / ".host-home",
        )
    except skill_scope.SkillScopeError as exc:
        raise LearningEvidenceError(
            f"current Skill control plane is invalid: {config_path}: {exc}"
        ) from exc
    contract_path = (root / ref).resolve(strict=False)
    for identity in identities.values():
        if not identity.enabled:
            continue
        try:
            contract_path.relative_to(identity.source.resolve(strict=False))
        except ValueError:
            continue
        return (identity.source / "SKILL.md").is_file()
    return False


def _component_registry(root: Path) -> _ComponentRegistry:
    skills: set[str] = set()
    skill_paths: list[Path] = []
    config_path = root / "configs" / "skills.yaml"
    try:
        identities = skill_scope.load_identities(
            config_path,
            root=root,
            home=root / ".host-home",
        )
    except skill_scope.SkillScopeError as exc:
        raise LearningEvidenceError(
            f"current Skill control plane is invalid: {config_path}: {exc}"
        ) from exc
    for identity in identities.values():
        path = identity.source / "SKILL.md"
        if not identity.enabled or not identity.name.startswith(("wb-", "sn-")):
            continue
        if not path.is_file() or path.is_symlink():
            raise LearningEvidenceError(
                f"current Skill contract is missing or not canonical: {path}"
            )
        skills.add(identity.name)
        skill_paths.append(path)

    stages: set[str] = set()
    for path in skill_paths:
        try:
            stages.update(COMPONENT_STAGE_RE.findall(path.read_text(encoding="utf-8")))
        except OSError as exc:
            raise LearningEvidenceError(
                f"current skill contract is unreadable: {path}: {exc}"
            ) from exc
        stage_path = path.parent / "stages.yaml"
        if stage_path.is_file():
            try:
                stage_document = load_document(stage_path)
            except (OSError, ValueError) as exc:
                raise LearningEvidenceError(
                    f"current portable Stage contract is invalid: {stage_path}: {exc}"
                ) from exc
            local_stages = stage_document.get("stages")
            if isinstance(local_stages, dict):
                stages.update(f"{path.parent.name}.{stage}" for stage in local_stages)
    return _ComponentRegistry(
        skills=frozenset(skills),
        stages=frozenset(stages),
    )


def _component_registry_for_records(
    records: Iterable[dict[str, Any]],
    *,
    root: Path,
) -> _ComponentRegistry | None:
    has_component_failure = any(
        str(step.get("skill") or "").startswith(("wb-", "sn-"))
        and str(step.get("status") or "") in {"failed", "partial"}
        for record in records
        for step in (record.get("execution_process") or {}).get("steps") or []
        if isinstance(step, dict)
    )
    return _component_registry(root) if has_component_failure else None


def _feedback_confirmed(record: dict[str, Any]) -> bool:
    feedback = record.get("user_feedback") or {}
    return feedback.get("status") == "received" and (
        feedback.get("completion") == "completed"
        or feedback.get("satisfaction") == "satisfied"
    )


def _quality(
    record: dict[str, Any],
    *,
    current_git: bool = False,
    current_contract: bool = False,
) -> str:
    if _historical(record):
        return "historical_backfill"
    if _feedback_confirmed(record):
        return "user_confirmed"
    if current_git:
        return "external_validated"
    if current_contract:
        return "current_state"
    evidence = record.get("evidence_quality") or {}
    if evidence.get("source") == "native" and evidence.get("validation") == "recorded":
        return "native_validated"
    return "insufficient"


def _evidence(
    record: dict[str, Any],
    *,
    canonical_ref: str,
    signal_type: str,
    quality: str,
) -> dict[str, Any]:
    fingerprint = evidence_fingerprint("task_record", canonical_ref, signal_type)
    return {
        "ref": str(record.get("task_id") or ""),
        "canonical_ref": canonical_ref,
        "fingerprint": fingerprint,
        "signal": signal_type,
        "quality": quality,
        "cohort": "historical_backfill" if _historical(record) else "current",
    }


def _group_key(
    *,
    signal_type: str,
    topic: str,
    scope: CandidateScope,
) -> tuple[str, str, str]:
    return signal_type, topic, _scope_key(scope)


def _signal_row(
    *,
    signal_type: str,
    topic: str,
    claim: str,
    target_type: str,
    scope: CandidateScope,
    evidence: list[dict[str, Any]],
    threshold: int,
    external_required: bool,
    current_required: bool,
    resolved: frozenset[str],
    explicit: bool = False,
    automatic_candidate: bool = True,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    unresolved = [item for item in evidence if item["fingerprint"] not in resolved]
    index = {item["fingerprint"]: item for item in unresolved}
    independent_tasks = {item["ref"] for item in unresolved}
    non_historical = [
        item for item in unresolved if item["quality"] != "historical_backfill"
    ]
    qualified = [
        item for item in non_historical if item["quality"] != "insufficient"
    ]
    qualified_tasks = {item["ref"] for item in qualified}
    external = [
        item
        for item in unresolved
        if item["quality"] in {"external_validated", "user_confirmed"}
    ]
    current = [
        item
        for item in unresolved
        if item["quality"]
        in {"external_validated", "user_confirmed", "current_state"}
    ]
    meets_evidence_gate = (
        bool(unresolved)
        and bool(qualified)
        and (explicit or len(qualified_tasks) >= threshold)
        and (not external_required or bool(external))
        and (not current_required or bool(current))
    )
    eligible = meets_evidence_gate and automatic_candidate
    if not unresolved:
        gate_status = "resolved"
    elif eligible:
        gate_status = "eligible"
    elif not qualified or len(qualified_tasks) < threshold:
        gate_status = "insufficient"
    else:
        gate_status = "preview_only"
    topic_key = canonical_topic_key(
        scope=scope,
        target_type=target_type,
        topic=topic,
    )
    row = {
        "signal_type": signal_type,
        "topic_key": topic_key,
        "claim": claim,
        "target_type": target_type,
        "scope": scope.model_dump(mode="json"),
        "evidence_refs": sorted(index),
        "gate_status": gate_status,
        "quality": {
            "independent_task_count": len(independent_tasks),
            "non_historical_count": len(non_historical),
            "external_count": len(external),
            "current_count": len(current),
            "threshold": threshold,
        },
    }
    return row, index


def _automatic_record_observations(
    record: dict[str, Any],
    *,
    root: Path,
    component_registry: _ComponentRegistry | None = None,
) -> list[dict[str, Any]]:
    scope = _record_scope(record)
    owner = _owner_key(record)
    registry = component_registry
    observations: list[dict[str, Any]] = []
    for step_index, step in enumerate(
        (record.get("execution_process") or {}).get("steps") or []
    ):
        if not isinstance(step, dict):
            continue
        skill = canonical_skill_id(str(step.get("skill") or "").strip())
        status = str(step.get("status") or "").strip()
        if not skill.startswith(("wb-", "sn-")) or status not in {"failed", "partial"}:
            continue
        if registry is None:
            registry = _component_registry(root)
        if skill not in registry.skills:
            continue
        stage = str(step.get("stage") or "").strip()
        if "." in stage:
            stage_owner, local_stage = stage.split(".", 1)
            stage = f"{canonical_skill_id(stage_owner)}.{local_stage}"
        failure_code = str(step.get("failure_code") or "").strip()
        current_stage = not stage or stage in registry.stages
        structured = bool(failure_code) and current_stage
        stage_topic = stage or "skill"
        failure_topic = failure_code or f"unstructured-{status}"
        component_scope = CandidateScope(kind="repo", project_ids=[])
        observations.append(
            {
                "topic": (
                    f"skill-step-{_topic_slug(skill)}-"
                    f"{_topic_slug(stage_topic)}-{_topic_slug(failure_topic)}"
                ),
                "claim": (
                    f"{skill} 子步骤重复出现 {status}"
                    + (f"/{failure_code}" if failure_code else "")
                    + (f"（{stage}）" if stage else "")
                    + (
                        "；需要复盘该 skill 的当前契约或执行边界"
                        if structured
                        else "；组件字段不足或 stage 已不在当前登记面，仅作趋势观察"
                    )
                ),
                "target_type": "skill",
                "scope": component_scope,
                "evidence": _evidence(
                    record,
                    canonical_ref=_task_ref(
                        record,
                        f"/execution_process/steps/{step_index}/component:"
                        f"{_topic_slug(status)}:{_topic_slug(stage_topic)}:"
                        f"{_topic_slug(failure_topic)}",
                    ),
                    signal_type="repeated_friction",
                    quality=_quality(record) if structured else "insufficient",
                ),
            }
        )
    learning = record.get("learning_signal") or {}
    for reason in learning.get("reasons") or []:
        reason_text = str(reason).strip()
        if not reason_text:
            continue
        observations.append(
            {
                "topic": (
                    f"friction-{_topic_slug(owner)}-{_topic_slug(reason_text)}"
                ),
                "claim": f"{owner} 出现重复 learning reason：{reason_text}",
                "target_type": "insight",
                "scope": scope,
                "evidence": _evidence(
                    record,
                    canonical_ref=_task_ref(
                        record,
                        f"/learning_signal/reasons/{_topic_slug(reason_text)}",
                    ),
                    signal_type="repeated_friction",
                    quality=_quality(record),
                ),
            }
        )

    feedback = record.get("user_feedback") or {}
    route = record.get("routing_trace") or {}
    actual = str((route.get("final_owner") or {}).get("skill") or "unknown")
    expected = str(feedback.get("expected_skill") or "unknown")
    if feedback.get("routing_quality") == "incorrect":
        observations.append(
            {
                "topic": (
                    f"routing-{_topic_slug(actual)}-to-{_topic_slug(expected)}"
                ),
                "claim": f"用户确认路由 {actual} -> {expected} 不正确",
                "target_type": "rule",
                "scope": scope,
                "evidence": _evidence(
                    record,
                    canonical_ref=_task_ref(
                        record,
                        "/user_feedback/routing_quality:incorrect",
                    ),
                    signal_type="routing_mismatch",
                    quality=(
                        "historical_backfill"
                        if _historical(record)
                        else "user_confirmed"
                    ),
                ),
            }
        )

    if TaskRecordCodec.effective_outcome(record) != "success":
        return observations
    current_git: bool | None = None
    for contract in (record.get("decision_context") or {}).get("contracts") or []:
        if not isinstance(contract, dict):
            continue
        ref = str(contract.get("ref") or "").strip()
        if not ref or not _current_contract(ref, root=root):
            continue
        if current_git is None:
            current_git = _current_git_commit(record, root=root)
        quality = _quality(
            record,
            current_git=current_git,
            current_contract=True,
        )
        canonical_ref = _task_ref(
            record,
            f"/decision_context/contracts/{hashlib.sha256(ref.encode()).hexdigest()[:16]}",
        )
        observations.append(
            {
                "topic": f"validated-{_topic_slug(ref)}",
                "claim": f"当前 contract `{ref}` 在多个成功任务中复用",
                "target_type": (
                    "skill"
                    if _registered_skill_contract(ref, root=root)
                    else "insight"
                ),
                "scope": scope,
                "evidence": _evidence(
                    record,
                    canonical_ref=canonical_ref,
                    signal_type="validated_success",
                    quality=quality,
                ),
            }
        )
    return observations


def canonical_task_evidence_index(
    records: Iterable[dict[str, Any]],
    *,
    root: Path = WB_ROOT,
) -> dict[str, dict[str, Any]]:
    """Derive every canonical TaskRecord evidence tuple without applying gates."""

    index: dict[str, dict[str, Any]] = {}
    record_rows = list(records)
    component_registry = _component_registry_for_records(record_rows, root=root)
    for record in record_rows:
        errors = TaskRecordCodec.validate(record)
        if errors:
            raise LearningEvidenceError(
                f"TaskRecord {record.get('task_id')}: invalid canonical evidence "
                + "; ".join(errors)
            )
        evidence_rows = [
            observation["evidence"]
            for observation in _automatic_record_observations(
                record,
                root=root,
                component_registry=component_registry,
            )
        ]
        for input_index, item in enumerate(record.get("original_inputs") or []):
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if item.get("kind") != "text" or not text:
                continue
            canonical_ref = _task_ref(
                record,
                f"/original_inputs/{input_index}",
            )
            evidence_rows.append(
                _evidence(
                    record,
                    canonical_ref=canonical_ref,
                    signal_type="explicit_request",
                    quality="user_confirmed",
                )
            )
        for evidence in evidence_rows:
            fingerprint = evidence["fingerprint"]
            existing = index.get(fingerprint)
            if existing is not None and existing != evidence:
                raise LearningEvidenceError(
                    f"conflicting canonical TaskRecord evidence: {fingerprint}"
                )
            index[fingerprint] = evidence
    return index


def validate_canonical_task_evidence(
    evidence: Iterable[CandidateEvidence],
    records: Iterable[dict[str, Any]],
    *,
    root: Path = WB_ROOT,
) -> list[dict[str, Any]]:
    """Require every candidate tuple to match current TaskRecord derivation."""

    canonical_index = canonical_task_evidence_index(records, root=root)
    validated: list[dict[str, Any]] = []
    for item in evidence:
        canonical = canonical_index.get(item.fingerprint)
        if (
            canonical is None
            or canonical.get("ref") != item.ref
            or canonical.get("fingerprint") != item.fingerprint
            or canonical.get("signal") != item.signal
            or canonical.get("quality") != item.quality
        ):
            raise LearningEvidenceError(
                "candidate TaskRecord evidence does not match canonical derivation: "
                f"{item.ref} {item.fingerprint}"
            )
        validated.append(canonical)
    return validated


def _collect_groups(
    records: list[dict[str, Any]],
    *,
    policy: LearningPolicy,
    root: Path,
    resolved: frozenset[str],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    groups_by_signal: dict[
        str,
        dict[tuple[str, str, str], list[dict[str, Any]]],
    ] = {
        signal: defaultdict(list)
        for signal in (
            "repeated_friction",
            "routing_mismatch",
            "validated_success",
            "stable_method",
        )
    }
    claims: dict[tuple[str, str, str], str] = {}
    scopes: dict[tuple[str, str, str], CandidateScope] = {}
    targets: dict[tuple[str, str, str], str] = {}
    component_registry = _component_registry_for_records(records, root=root)
    for record in records:
        for observation in _automatic_record_observations(
            record,
            root=root,
            component_registry=component_registry,
        ):
            evidence = observation["evidence"]
            signal_type = str(evidence["signal"])
            scope = observation["scope"]
            topic = str(observation["topic"])
            key = _group_key(
                signal_type=signal_type,
                topic=topic,
                scope=scope,
            )
            groups_by_signal[signal_type][key].append(evidence)
            claims[key] = str(observation["claim"])
            scopes[key] = scope
            targets[key] = str(observation["target_type"])

    signal_rows: list[dict[str, Any]] = []
    evidence_index: dict[str, dict[str, Any]] = {}
    definitions = (
        (
            "repeated_friction",
            policy.signals.repeated_friction_min_count,
            False,
            False,
            True,
        ),
        (
            "routing_mismatch",
            policy.signals.repeated_friction_min_count,
            False,
            False,
            True,
        ),
        (
            "validated_success",
            policy.signals.validated_success_min_count,
            True,
            False,
            False,
        ),
        # stable_method 保留为兼容信号类型；纯 contract 复用已合并到
        # validated_success 健康观察，不再生成重复 signal。
        (
            "stable_method",
            policy.signals.stable_method_min_count,
            False,
            True,
            False,
        ),
    )
    for (
        signal_type,
        threshold,
        external_required,
        current_required,
        automatic_candidate,
    ) in definitions:
        for key, evidence in sorted(groups_by_signal[signal_type].items()):
            _, topic, _ = key
            row, row_index = _signal_row(
                signal_type=signal_type,
                topic=topic,
                claim=claims[key],
                target_type=targets[key],
                scope=scopes[key],
                evidence=evidence,
                threshold=threshold,
                external_required=external_required,
                current_required=current_required,
                resolved=resolved,
                automatic_candidate=automatic_candidate,
            )
            signal_rows.append(row)
            evidence_index.update(row_index)
    return signal_rows, evidence_index


def _explicit_signal(
    *,
    text: str,
    signal_type: Literal["explicit_request", "stable_preference"],
    scope: CandidateScope,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    claim = str(text).strip()
    if not claim:
        raise LearningEvidenceError(f"{signal_type} text must not be empty")
    target_type = "memory" if signal_type == "stable_preference" else "insight"
    topic = f"{signal_type}-{hashlib.sha256(claim.encode()).hexdigest()[:16]}"
    canonical_ref = f"current_request:{hashlib.sha256(claim.encode()).hexdigest()}"
    evidence = {
        "ref": "current_request",
        "canonical_ref": canonical_ref,
        "fingerprint": evidence_fingerprint(
            "current_request",
            canonical_ref,
            signal_type,
        ),
        "signal": signal_type,
        "quality": "user_confirmed",
        "cohort": "current",
    }
    row, index = _signal_row(
        signal_type=signal_type,
        topic=topic,
        claim=claim,
        target_type=target_type,
        scope=scope,
        evidence=[evidence],
        threshold=1,
        external_required=False,
        current_required=False,
        resolved=frozenset(),
        explicit=True,
    )
    # 没有 TaskRecord anchor 前只允许预览，不能 scheduled upsert。
    row["gate_status"] = "preview_only"
    row["anchor_status"] = "pending_task_record"
    return row, index


def _source_digest(records: list[dict[str, Any]]) -> str:
    rows = [
        {
            "task_id": record.get("task_id"),
            "updated_at": record.get("updated_at"),
        }
        for record in sorted(records, key=lambda item: str(item.get("task_id") or ""))
    ]
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def review_records(
    records: list[dict[str, Any]],
    *,
    mode: Mode,
    days: int,
    project_id: str | None = None,
    policy: LearningPolicy | None = None,
    now: datetime | None = None,
    root: Path = WB_ROOT,
    explicit_requests: list[str] | None = None,
    explicit_preferences: list[str] | None = None,
) -> ReviewBundle:
    if mode not in {"interactive", "scheduled"}:
        raise LearningEvidenceError(f"invalid review mode: {mode}")
    if days < 1:
        raise LearningEvidenceError("review days must be at least 1")
    if mode == "scheduled" and (explicit_requests or explicit_preferences):
        raise LearningEvidenceError("scheduled review must not infer explicit requests or preferences")
    actual_policy = policy or load_learning_policy()
    moment = (now or datetime.now(ZoneInfo("Asia/Shanghai"))).astimezone(
        ZoneInfo("Asia/Shanghai")
    )
    resolved = derive_resolved_fingerprints(records)
    superseded = _superseded_task_ids(records)
    cutoff = moment - timedelta(days=days)
    filtered = [
        record
        for record in records
        if str(record.get("task_id") or "") not in superseded
        and _record_matches_project(record, project_id)
        and cutoff <= _timestamp(record) < moment
    ]
    filtered.sort(
        key=lambda record: (_timestamp(record), str(record.get("task_id") or "")),
        reverse=True,
    )
    input_total = len(filtered)
    used_records = filtered[: actual_policy.review.max_task_records]
    signal_rows, evidence_index = _collect_groups(
        used_records,
        policy=actual_policy,
        root=root,
        resolved=resolved,
    )

    request_scope = (
        CandidateScope(kind="project", project_ids=[project_id])
        if project_id
        else CandidateScope(kind="repo", project_ids=[])
    )
    if mode == "interactive":
        for text in explicit_requests or []:
            row, index = _explicit_signal(
                text=text,
                signal_type="explicit_request",
                scope=request_scope,
            )
            signal_rows.append(row)
            evidence_index.update(index)
        for text in explicit_preferences or []:
            row, index = _explicit_signal(
                text=text,
                signal_type="stable_preference",
                scope=request_scope,
            )
            signal_rows.append(row)
            evidence_index.update(index)

    signal_rows.sort(key=lambda row: (row["topic_key"], row["signal_type"]))
    eligible_topics = {
        row["topic_key"]: row
        for row in signal_rows
        if row["gate_status"] == "eligible"
    }
    visible_signals = [
        {
            key: value
            for key, value in row.items()
            if key
            in {
                "signal_type",
                "topic_key",
                "claim",
                "target_type",
                "scope",
                "evidence_refs",
                "gate_status",
            }
        }
        for row in signal_rows
    ]
    if eligible_topics:
        status = "ok"
    elif visible_signals:
        status = "insufficient"
    else:
        status = "ok"
    result = {
        "schema_version": 1,
        "status": status,
        "sources": [
            {
                "path": "history/tasks",
                "sha256": _source_digest(records),
            }
        ],
        "mode": mode,
        "scope": request_scope.model_dump(mode="json"),
        "truncated": input_total > len(used_records),
        "stats": {
            "input_total": input_total,
            "used": len(used_records),
            "discarded": input_total - len(used_records),
        },
        "signals": visible_signals,
        "candidate_drafts": [],
        "candidate_writes": [],
        "errors": [],
    }
    return ReviewBundle(
        result=result,
        evidence_index=evidence_index,
        eligible_topics=eligible_topics,
        resolved_fingerprints=resolved,
    )


def validate_model_synthesis(
    raw: str | dict[str, Any],
    *,
    bundle: ReviewBundle,
    max_candidates: int,
) -> list[dict[str, Any]]:
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError as exc:
        raise LearningEvidenceError(f"learning model output is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict) or set(payload) != {"candidate_drafts"}:
        raise LearningEvidenceError(
            "learning model output must contain only candidate_drafts"
        )
    values = payload.get("candidate_drafts")
    if not isinstance(values, list):
        raise LearningEvidenceError("candidate_drafts must be a list")
    if len(values) > max_candidates:
        raise LearningEvidenceError(
            f"candidate_drafts exceeds max_per_run={max_candidates}"
        )
    registry = load_target_registry()
    drafts: list[dict[str, Any]] = []
    for index, raw_draft in enumerate(values):
        try:
            draft = CandidateDraft.model_validate(raw_draft)
            scope = CandidateScope.model_validate(draft.scope)
        except ValidationError as exc:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}] is invalid: {exc}"
            ) from exc
        eligible = bundle.eligible_topics.get(draft.topic_key)
        if eligible is None:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}].topic_key did not pass a local evidence gate"
            )
        if draft.signal_types != [eligible["signal_type"]]:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}].signal_types conflict with local evidence"
            )
        if draft.target_type != eligible["target_type"]:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}].target_type conflicts with local evidence"
            )
        allowed_refs = set(eligible["evidence_refs"])
        if not set(draft.evidence_refs).issubset(allowed_refs):
            raise LearningEvidenceError(
                f"candidate_drafts[{index}].evidence_refs contain unapproved evidence"
            )
        target = registry.targets[draft.target_type]
        if scope.kind not in target.supported_scopes:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}] target does not support scope"
            )
        # 模型可建议更精确 target，但不得改变已校验 scope/topic identity。
        expected_scope = CandidateScope.model_validate(eligible["scope"])
        if scope != expected_scope:
            raise LearningEvidenceError(
                f"candidate_drafts[{index}].scope conflicts with local evidence"
            )
        drafts.append(draft.model_dump(mode="json"))
    return drafts


def candidate_evidence(
    draft: dict[str, Any],
    *,
    bundle: ReviewBundle,
    max_evidence_refs: int,
) -> list[CandidateEvidence]:
    rows = []
    for fingerprint in draft.get("evidence_refs") or []:
        try:
            item = bundle.evidence_index[fingerprint]
        except KeyError as exc:
            raise LearningEvidenceError(
                f"candidate draft references unknown evidence: {fingerprint}"
            ) from exc
        rows.append(
            CandidateEvidence(
                ref=item["ref"],
                fingerprint=item["fingerprint"],
                signal=item["signal"],
                quality=item["quality"],
            )
        )
    if len(rows) > max_evidence_refs:
        raise LearningEvidenceError(
            f"candidate evidence exceeds max_evidence_refs={max_evidence_refs}"
        )
    return rows
