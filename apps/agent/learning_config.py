"""Load and explain the sn-learning effective configuration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from apps.agent import portable_stages, skill_execution, skill_scope
from apps.workspace import fact_owner, project_scope, skill_access, write_policy
from apps.workspace.config_layers import ConfigLayerError, load_document
from apps.workspace.paths import WB_ROOT, agent_python_cmd, display_path


LEARNING_CONFIG = WB_ROOT / "configs" / "learning.yaml"
TARGETS_CONFIG = WB_ROOT / "apps" / "agent" / "conf" / "learning-targets.json"
SKILL_INDEX = WB_ROOT / "skills" / "index.json"
SCHEMA_ROOT = WB_ROOT / "apps" / "agent" / "conf" / "schemas"
LEARNING_SCHEMAS = (
    "learning-config.schema.json",
    "learning-targets.schema.json",
    "learning-candidate.schema.json",
    "learning-review-result.schema.json",
    "learning-resolution.schema.json",
    "learning-promotion-plan.schema.json",
)
CANONICAL_MODEL_STAGE = "sn-learning.review_synthesis"
CANONICAL_SCHEDULE_JOB = "weekly-learning-job"
SCHEDULE_COMMAND = [
    ".bin/agent_python",
    "wb-weekly-governance",
    "run",
    "--phase",
    "learning",
    "--json",
]
TARGET_TYPES = frozenset(
    {
        "memory",
        "rule",
        "skill",
        "template",
        "script",
        "code",
        "config",
        "insight",
        "knowledge",
    }
)
INVARIANTS = (
    "resolved-fingerprint set 始终从全量 TaskRecord 派生，不受 review window、max_task_records 或 project 统计截断影响",
    "被 relations.supersedes_task_ids 替代的 TaskRecord 不再贡献 signal，但其中已有 resolution 继续参与 resolved set",
    "同 topic_key、scope 和 target.type 的候选只做确定性 upsert",
    "纯 contract 复用合并为 validated_success preview，不重复生成 stable_method 或 candidate",
    "LearningCandidate/v2 不携带写授权、preview、owner receipt 或 promotion 状态",
    "scheduled review 只能 upsert ready_for_training candidate；目标执行归 sn-training",
    "不读取、复制或持久化 Provider transcript、完整对话、原始图片、代码或 diff",
    "repo 事实源除 canonical TaskRecord/resolution 外只生成 metadata 或 usage observation，不能直接生成 candidate",
    "scheduler 日志只读取文件统计，knowledge 只扫描 index、manifest 和 metadata 文件统计",
    "candidate 写入必须通过固定 runs 路径、敏感信息、原子替换和写后回读门禁",
    "scheduled review 第一阶段只使用带 canonical TaskRecord ref 的证据",
    "周治理 scheduled review 使用显式 cycle end，并按 [end-7d, end) 半开窗口筛选 TaskRecord",
    "候选必须由 sn-training 冻结 revision/digest 后评估；目标只由登记 owner 写入和回读",
)


class LearningConfigError(ValueError):
    """Learning configuration or cross-owner provenance is invalid."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LearningSourcePolicy(_StrictModel):
    task_records: bool
    session_digests: bool
    repository_contracts: bool
    rules: bool
    skills: bool
    configs: bool
    registered_outputs: bool
    scheduler: bool
    validation: bool
    lifecycle_reports: bool
    insights: bool
    memory: bool
    knowledge_metadata: bool


class ReviewPolicy(_StrictModel):
    interactive_window_days: int = Field(ge=1)
    scheduled_window_days: int = Field(ge=1)
    max_task_records: int = Field(ge=1)


class SignalPolicy(_StrictModel):
    repeated_friction_min_count: int = Field(ge=2)
    validated_success_min_count: int = Field(ge=2)
    stable_method_min_count: int = Field(ge=2)


class CandidatePolicy(_StrictModel):
    max_per_run: int = Field(ge=1)
    max_evidence_refs: int = Field(ge=1)


class LearningPolicy(_StrictModel):
    sources: LearningSourcePolicy
    review: ReviewPolicy
    signals: SignalPolicy
    candidates: CandidatePolicy


ScopeKind = Literal["repo", "project", "multi_project"]
OwnerKind = Literal["self", "manager", "skill"]


class TargetRule(_StrictModel):
    owner_kind: OwnerKind
    owner_id: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    execution_skill: str | None = None
    manager_id: str | None = None
    supported_scopes: list[ScopeKind] = Field(min_length=1)
    change_contract: str = Field(min_length=1)
    receipt_contract: str = Field(min_length=1)
    risk_class: Literal["low", "medium", "high"]

    @field_validator("supported_scopes")
    @classmethod
    def _unique_scopes(cls, value: list[ScopeKind]) -> list[ScopeKind]:
        if len(value) != len(set(value)):
            raise ValueError("supported_scopes must not contain duplicates")
        return value


class TargetRegistry(_StrictModel):
    schema_version: Literal[2]
    targets: dict[str, TargetRule] = Field(min_length=1)

    @field_validator("targets")
    @classmethod
    def _known_targets(cls, value: dict[str, TargetRule]) -> dict[str, TargetRule]:
        actual = set(value)
        if actual != TARGET_TYPES:
            missing = sorted(TARGET_TYPES - actual)
            unknown = sorted(actual - TARGET_TYPES)
            details = []
            if missing:
                details.append(f"missing={','.join(missing)}")
            if unknown:
                details.append(f"unknown={','.join(unknown)}")
            raise ValueError(f"target registry mismatch: {'; '.join(details)}")
        return value


def _error_message(exc: ValidationError) -> str:
    details = []
    for item in exc.errors(include_url=False):
        path = ".".join(str(part) for part in item.get("loc", ())) or "<root>"
        details.append(f"{path}: {item.get('msg', 'invalid value')}")
    return "; ".join(details)


def _load_json_unique(path: Path) -> dict[str, Any]:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        for key, value in pairs:
            if key in payload:
                raise LearningConfigError(
                    f"{display_path(path)}: duplicate JSON key: {key}"
                )
            payload[key] = value
        return payload

    try:
        payload = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=unique_object,
        )
    except FileNotFoundError as exc:
        raise LearningConfigError(
            f"configuration source not found: {display_path(path)}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise LearningConfigError(
            f"invalid JSON {display_path(path)}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise LearningConfigError(
            f"configuration root must be object: {display_path(path)}"
        )
    return payload


def load_learning_policy(path: Path = LEARNING_CONFIG) -> LearningPolicy:
    try:
        payload = load_document(path)
        return LearningPolicy.model_validate(payload)
    except (ConfigLayerError, ValidationError) as exc:
        detail = _error_message(exc) if isinstance(exc, ValidationError) else str(exc)
        raise LearningConfigError(
            f"invalid learning policy {display_path(path)}: {detail}"
        ) from exc


def load_target_registry(path: Path = TARGETS_CONFIG) -> TargetRegistry:
    try:
        return TargetRegistry.model_validate(_load_json_unique(path))
    except ValidationError as exc:
        raise LearningConfigError(
            f"invalid learning target registry {display_path(path)}: {_error_message(exc)}"
        ) from exc


def _source(layer: str, path: Path, *, active: bool = True) -> dict[str, Any]:
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise LearningConfigError(
            f"unable to fingerprint source {display_path(path)}: {exc}"
        ) from exc
    return {
        "layer": layer,
        "path": display_path(path),
        "sha256": digest,
        "active": active,
    }


def _load_skill_index() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    try:
        identities = skill_scope.load_identities()
    except skill_scope.SkillScopeError as exc:
        raise LearningConfigError(str(exc)) from exc
    payload = _load_json_unique(SKILL_INDEX)
    raw_skills = payload.get("skills")
    if not isinstance(raw_skills, list) or not raw_skills:
        raise LearningConfigError(f"{display_path(SKILL_INDEX)}: skills must be a non-empty array")
    skills: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_skills):
        if not isinstance(raw, dict):
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skills[{index}] must be an object"
            )
        name = raw.get("name")
        source = raw.get("source")
        if not isinstance(name, str) or not name:
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skills[{index}].name is required"
            )
        if name in skills:
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: duplicate skill id: {name}"
            )
        identity = identities.get(name)
        if identity is None:
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skill is not registered: {name}"
            )
        expected_source = identity.source_display()
        if source != expected_source:
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skill {name} source conflicts with "
                f"{display_path(skill_scope.CONFIG_PATH)}: "
                f"expected {expected_source}, got {source!r}"
            )
        if raw.get("scope") != identity.scope:
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skill {name} scope conflicts with "
                f"{display_path(skill_scope.CONFIG_PATH)}"
            )
        contract_ref = f"{expected_source}/SKILL.md"
        contract_path = identity.source / "SKILL.md"
        if not contract_path.is_file():
            raise LearningConfigError(
                f"{display_path(SKILL_INDEX)}: skill contract not found: {contract_ref}"
            )
        row = dict(raw)
        row["contract_path"] = contract_ref
        skills[name] = row
    if set(skills) != set(identities):
        missing = sorted(set(identities) - set(skills))
        unknown = sorted(set(skills) - set(identities))
        details = []
        if missing:
            details.append("missing=" + ",".join(missing))
        if unknown:
            details.append("unknown=" + ",".join(unknown))
        raise LearningConfigError(
            f"{display_path(SKILL_INDEX)}: skill registry divergence: "
            + "; ".join(details)
        )
    return skills, payload


def _learning_paths() -> tuple[dict[str, Any], skill_access.SkillAccessPolicy]:
    try:
        policy = write_policy.skill_policy("sn-learning")
        memory_policy = write_policy.skill_policy("sn-memory")
    except write_policy.WritePolicyError as exc:
        raise LearningConfigError(str(exc)) from exc
    if policy.owner != "sn-learning":
        raise LearningConfigError(
            f"sn-learning skill data owner conflict: expected sn-learning, got {policy.owner}"
        )
    if memory_policy.owner != "sn-memory":
        raise LearningConfigError(
            f"sn-memory skill data owner conflict: expected sn-memory, got {memory_policy.owner}"
        )

    operation = policy.operation()
    required_reads = {"task_records", "session_digests"}
    required_writes = {
        "candidates",
        "reviews",
        "run_journal",
    }
    missing_reads = sorted(required_reads - set(operation.read_path))
    missing_writes = sorted(required_writes - set(operation.write_path))
    if missing_reads or missing_writes:
        details = []
        if missing_reads:
            details.append(f"missing read_path={','.join(missing_reads)}")
        if missing_writes:
            details.append(f"missing write_path={','.join(missing_writes)}")
        raise LearningConfigError(
            f"sn-learning skill data config is incomplete: {'; '.join(details)}"
        )

    known_projects = tuple(project_scope.project_ids())
    if policy.projects:
        raise LearningConfigError(
            "sn-learning owns global evidence/candidate paths and must not declare project paths"
        )
    if set(memory_policy.projects) != set(known_projects):
        raise LearningConfigError(
            "sn-memory project scope conflicts with registered projects: "
            f"configured={','.join(memory_policy.projects)} registered={','.join(known_projects)}"
        )
    try:
        repo_reads = write_policy.resolve_reads("sn-learning")
        repo_writes = write_policy.resolve_writes("sn-learning")
        repo_memory_writes = write_policy.resolve_writes("sn-memory")
        project_paths = {}
        for project_id in known_projects:
            memory_writes = write_policy.resolve_writes(
                "sn-memory", project_id=project_id
            )
            project_paths[project_id] = {
                "evidence_root": display_path(repo_reads["task_records"]),
                "memory_root": display_path(memory_writes["project_memory"]),
            }
    except (write_policy.WritePolicyError, KeyError) as exc:
        raise LearningConfigError(f"unable to resolve sn-learning paths: {exc}") from exc

    candidates = repo_writes["candidates"]
    reviews = repo_writes["reviews"]
    run_root = repo_writes["run_journal"]
    paths = {
        "candidate_root": display_path(candidates),
        "review_root": display_path(reviews),
        "repo_memory_root": display_path(repo_memory_writes["memory"]),
        "run_root": display_path(run_root),
        "state_root": display_path(run_root / "state" / "current"),
        "lock": display_path(run_root / "state" / "current" / "candidates.lock"),
        "evidence_root": display_path(repo_reads["task_records"]),
        "session_digest_root": display_path(repo_reads["session_digests"]),
        "projects": project_paths,
    }
    return paths, policy


def _resolve_targets(
    registry: TargetRegistry,
    *,
    learning_policy: skill_access.SkillAccessPolicy,
) -> list[dict[str, Any]]:
    try:
        managers = fact_owner.manager_rules()
    except fact_owner.FactOwnerError as exc:
        raise LearningConfigError(str(exc)) from exc
    skills, _ = _load_skill_index()
    rows: list[dict[str, Any]] = []

    for target_type, target in sorted(registry.targets.items()):
        scopes = list(target.supported_scopes)
        if target_type == "knowledge" and scopes != ["project"]:
            raise LearningConfigError("knowledge target only supports project scope")
        if target_type == "memory" and "multi_project" in scopes:
            raise LearningConfigError("memory target must not use multi_project scope")

        readback: dict[str, Any]
        owner_source: str
        if target.owner_kind == "self":
            if target.owner_id != "sn-learning" or learning_policy.owner != target.owner_id:
                raise LearningConfigError(
                    f"target {target_type}: self owner must resolve to sn-learning skill data config"
                )
            manager = managers.get(learning_policy.owner)
            if manager is None:
                raise LearningConfigError(
                    f"target {target_type}: manager not registered: {learning_policy.owner}"
                )
            owner_source = display_path(fact_owner.CONFIG)
            readback = {
                "kind": "manager",
                "available": True,
                "command": manager.readback_command,
            }
        elif target.owner_kind == "manager":
            manager = managers.get(target.owner_id)
            if manager is None:
                raise LearningConfigError(
                    f"target {target_type}: manager not registered: {target.owner_id}"
                )
            owner_source = display_path(fact_owner.CONFIG)
            readback = {
                "kind": "manager",
                "available": True,
                "command": manager.readback_command,
            }
        else:
            skill = skills.get(target.owner_id)
            if skill is None:
                raise LearningConfigError(
                    f"target {target_type}: skill not registered: {target.owner_id}"
                )
            owner_source = display_path(skill_scope.CONFIG_PATH)
            manager = managers.get(target.owner_id)
            readback = (
                {
                    "kind": "manager",
                    "available": True,
                    "command": manager.readback_command,
                }
                if manager is not None
                else {
                    "kind": "skill_validation",
                    "available": True,
                    "contract": skill["contract_path"],
                }
            )

        rows.append(
            {
                "target_type": target_type,
                "owner_kind": target.owner_kind,
                "owner_id": target.owner_id,
                "execution_skill": target.execution_skill,
                "manager_id": target.manager_id,
                "supported_scopes": scopes,
                "change_contract": target.change_contract,
                "receipt_contract": target.receipt_contract,
                "risk_class": target.risk_class,
                "owner_source": owner_source,
                "readback": readback,
            }
        )
    return rows


def _model_stage() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        contract = portable_stages.resolve(CANONICAL_MODEL_STAGE)
    except portable_stages.PortableStageError as exc:
        raise LearningConfigError(str(exc)) from exc
    try:
        policy = skill_execution.load_policy()
    except skill_execution.SkillExecutionError as exc:
        raise LearningConfigError(str(exc)) from exc
    hints = contract["execution_hints"]
    settings = policy.resolve(
        CANONICAL_MODEL_STAGE,
        quality=str(hints["quality"]),
        durability=str(hints["durability"]),
    )
    try:
        learning_identity = skill_scope.load_identities()["sn-learning"]
    except (skill_scope.SkillScopeError, KeyError) as exc:
        raise LearningConfigError(
            "sn-learning is not registered in the canonical Skill control plane"
        ) from exc
    sources = [
        _source("portable-stage", learning_identity.source / "stages.yaml"),
        _source("model-extension", settings.config_path),
    ]
    if policy.override_path is not None:
        sources.append(_source("model-extension-override", policy.override_path))
    return (
        {
            "requested_stage": CANONICAL_MODEL_STAGE,
            "resolved_stage": CANONICAL_MODEL_STAGE,
            "compatibility": False,
            "executor": settings.executor,
            "quality": settings.quality,
            "profile": settings.profile,
            "effort": settings.effort,
            "fallback_profile": settings.fallback_profile,
            "live_progress": settings.live_progress,
            "override_applied": settings.override_applied,
            "config_source": display_path(settings.config_path),
        },
        sources,
    )


def _scheduler_registry_payload() -> dict[str, Any]:
    """经 `scheduler` 命令 id 子进程读取注册表（跨 app 通道）。"""
    import subprocess

    proc = subprocess.run(
        agent_python_cmd("scheduler", "list", "--json", "--all-projects"),
        cwd=str(WB_ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError((proc.stderr or "").strip() or "scheduler list failed")
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"scheduler list returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ValueError("scheduler list payload is missing jobs")
    return payload


def _schedule() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        registry = _scheduler_registry_payload()
    except (OSError, ValueError) as exc:
        raise LearningConfigError(f"unable to load scheduler configuration: {exc}") from exc
    jobs = {str(job.get("id")): job for job in registry["jobs"] if isinstance(job, dict)}
    if CANONICAL_SCHEDULE_JOB not in jobs:
        raise LearningConfigError(
            f"learning schedule job is missing: {CANONICAL_SCHEDULE_JOB}"
        )
    job = jobs[CANONICAL_SCHEDULE_JOB]
    if not job.get("binding") or not job.get("command"):
        raise LearningConfigError(f"schedule binding is missing for job: {job.get('id')}")
    if job.get("project") != "workbench" or job.get("scope") != "workbench":
        raise LearningConfigError(
            "weekly-learning-job must be a project: workbench global job"
        )
    if (
        job.get("owner_app") != "workspace"
        or job.get("workflow_id") != "wb-weekly-governance"
    ):
        raise LearningConfigError(
            "weekly-learning-job binding must be owned by workspace/wb-weekly-governance"
        )
    if list(job.get("command") or []) != SCHEDULE_COMMAND:
        raise LearningConfigError(
            "weekly-learning-job binding command conflicts with the learning contract"
        )
    sources = [
        *(
            {
                "layer": source.get("layer"),
                "path": source.get("path"),
                "sha256": source.get("sha256"),
                "active": True,
            }
            for source in registry.get("job_sources") or []
            if isinstance(source, dict)
        ),
    ]
    binding_source = registry.get("binding_source")
    if isinstance(binding_source, dict):
        sources.append(
            {
                "layer": binding_source.get("layer"),
                "path": binding_source.get("path"),
                "sha256": binding_source.get("sha256"),
                "active": True,
            }
        )
    return (
        {
            "requested_job": CANONICAL_SCHEDULE_JOB,
            "resolved_job": job.get("id"),
            "compatibility": False,
            "enabled": job.get("enabled") is True,
            "scope": job.get("scope"),
            "project": job.get("project"),
            "frequency": job.get("frequency"),
            "schedule": job.get("schedule"),
            "action": job.get("action"),
            "data_sources": job.get("data_sources"),
            "binding_source": display_path(Path(str(registry.get("bindings_path")))),
            "command": job.get("command"),
        },
        sources,
    )


def _schema_status() -> list[dict[str, Any]]:
    rows = []
    for name in LEARNING_SCHEMAS:
        path = SCHEMA_ROOT / name
        payload = _load_json_unique(path)
        if payload.get("$schema") != "https://json-schema.org/draft/2020-12/schema":
            raise LearningConfigError(f"{display_path(path)}: unsupported JSON schema draft")
        if not isinstance(payload.get("title"), str) or not payload["title"].strip():
            raise LearningConfigError(f"{display_path(path)}: schema title is required")
        rows.append(
            {
                "path": display_path(path),
                "title": payload["title"],
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    return rows


def effective_config(
    *,
    learning_path: Path = LEARNING_CONFIG,
    targets_path: Path = TARGETS_CONFIG,
) -> dict[str, Any]:
    policy = load_learning_policy(learning_path)
    registry = load_target_registry(targets_path)
    paths, access_policy = _learning_paths()
    targets = _resolve_targets(registry, learning_policy=access_policy)
    model_stage, model_sources = _model_stage()
    schedule, schedule_sources = _schedule()
    sources = [
        _source("learning-policy", learning_path),
        _source("skills", skill_access.CONFIG),
        _source("target-registry", targets_path),
        _source("manager-registry", fact_owner.CONFIG),
        _source("skill-index", SKILL_INDEX),
        *model_sources,
        *schedule_sources,
    ]
    seen_sources: set[tuple[str, str]] = set()
    unique_sources = []
    for source in sources:
        key = (str(source["layer"]), str(source["path"]))
        if key in seen_sources:
            continue
        seen_sources.add(key)
        unique_sources.append(source)
    return {
        "schema_version": 1,
        "status": "ok",
        "policy": policy.model_dump(mode="json"),
        "paths": paths,
        "targets": targets,
        "model_stages": [model_stage],
        "schedule": schedule,
        "sources": unique_sources,
        "invariants": list(INVARIANTS),
        "errors": [],
    }


def doctor_payload() -> dict[str, Any]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    effective: dict[str, Any] | None = None
    try:
        effective = effective_config()
    except (LearningConfigError, OSError, ValueError) as exc:
        errors.append({"code": "effective_config_invalid", "message": str(exc)})

    try:
        access = write_policy.doctor_payload(
            manager_ids=set(fact_owner.manager_rules()),
            project_ids=project_scope.project_ids(),
        )
        for message in access.get("errors", []):
            errors.append({"code": "write_policy_invalid", "message": str(message)})
        owner_scope = fact_owner.check_skill_scope("sn-learning")
        for message in owner_scope.get("errors", []):
            errors.append({"code": "fact_owner_invalid", "message": str(message)})
    except (fact_owner.FactOwnerError, write_policy.WritePolicyError, ValueError) as exc:
        errors.append({"code": "owner_check_failed", "message": str(exc)})
        access = {"ok": False}
        owner_scope = {"ok": False}

    try:
        schedule_registry = _scheduler_registry_payload()
        schedule_errors = [str(message) for message in schedule_registry.get("errors") or []]
        schedule_warnings = [str(message) for message in schedule_registry.get("warnings") or []]
        errors.extend(
            {"code": "schedule_invalid", "message": message}
            for message in schedule_errors
        )
        warnings.extend(
            {"code": "schedule_warning", "message": message}
            for message in schedule_warnings
        )
        schedule_ok = not schedule_errors
    except (OSError, ValueError) as exc:
        errors.append({"code": "schedule_check_failed", "message": str(exc)})
        schedule_ok = False

    try:
        schemas = _schema_status()
    except (LearningConfigError, OSError) as exc:
        errors.append({"code": "schema_invalid", "message": str(exc)})
        schemas = []

    return {
        "schema_version": 1,
        "status": "ok" if not errors else "error",
        "ok": not errors,
        "sources": effective.get("sources", []) if effective else [],
        "checks": {
            "effective_config": effective is not None,
            "write_policy": bool(access.get("ok")),
            "fact_owner": bool(owner_scope.get("ok")),
            "schedule": schedule_ok,
            "schemas": len(schemas) == len(LEARNING_SCHEMAS),
        },
        "schemas": schemas,
        "errors": errors,
        "warnings": warnings,
    }
