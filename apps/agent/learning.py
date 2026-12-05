#!/usr/bin/env python3
"""Manage current Workbench learning candidates."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
from datetime import datetime, timedelta
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apps.agent import skill_execution
from apps.agent.agent_task import (
    read_host_result,
    render_agent_task,
    render_model_execution_request,
    render_subagent_request,
    validate_subagent_result_executor,
)
from apps.agent.finalize import TaskHistoryStore
from apps.agent.learning_candidates import (
    CandidateError,
    CandidateEvidence,
    CandidateScope,
    CandidateStore,
    canonical_topic_key,
)
from apps.agent.learning_store import LearningCandidateStore, LearningStoreError
from apps.agent.learning_config import (
    LearningConfigError,
    doctor_payload,
    effective_config,
    load_learning_policy,
    load_target_registry,
)
from apps.agent.learning_evidence import (
    LearningEvidenceError,
    evidence_fingerprint,
    review_records,
    validate_canonical_task_evidence,
    validate_model_synthesis,
)
from apps.agent.governance_review import (
    render_report as render_governance_report,
    run_governance_review,
)
from apps.agent.learning_promotion import PromotionError, PromotionManager
from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT


TZ = ZoneInfo("Asia/Shanghai")
LEARNING_DIR = WB_ROOT / "documents" / "learning"
CANDIDATE_PATTERN = "candidate.*.md"
from apps.agent.host_execution import HostExecutionError, execute_request
REVIEW_SYNTHESIS_STAGE = "sn-learning.review_synthesis"
TARGET_ALIASES = {
    "memory": "memory",
    "rule": "rule",
    "rules": "rule",
    "skill": "skill",
    "skills": "skill",
    "template": "template",
    "templates": "template",
    "script": "script",
    "scripts": "script",
    "code": "code",
    "config": "config",
    "insight": "insight",
    "insights": "insight",
    "documents/insights": "insight",
    "knowledge": "knowledge",
}


def _parse_review_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--at must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--at must include timezone information")
    return parsed.astimezone(TZ)


TASK_ID_RE = re.compile(r"^task-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
MANUAL_SIGNAL_TYPES = frozenset({"explicit_request", "stable_preference"})


def _require_legacy_migration() -> None:
    if os.environ.get("WB_LEARNING_LEGACY_MIGRATION") != "1":
        raise CandidateError(
            "legacy candidate mutation is disabled; use sn-learning review and sn-training"
        )


class LearningExecutionRequired(LearningEvidenceError):
    def __init__(self, request: dict[str, object]) -> None:
        super().__init__("sn-learning.review_synthesis requires semantic execution")
        self.task = request


def _learning_dir() -> Path:
    """Canonical LearningCandidate/v2 current-state root."""
    return LearningCandidateStore().root


def _candidates() -> list[Path]:
    return LearningCandidateStore().list()


def _display(path: Path) -> str:
    return str(path.resolve().relative_to(WB_ROOT.resolve()))


def _check() -> dict[str, object]:
    errors: list[str] = []
    forbidden_patterns = (
        "*.promotion.*",
        "drafted.*",
        "checked.*",
        "promoted.*",
        "archived.*",
    )
    for pattern in forbidden_patterns:
        for path in _learning_dir().glob(pattern):
            if path.is_file():
                errors.append(f"非当前 learning 资产: {_display(path)}")
    candidate_status = LearningCandidateStore().check()
    errors.extend(candidate_status["errors"])
    task_history = TaskHistoryStore().doctor()
    errors.extend(f"task-history: {item}" for item in task_history["errors"])
    return {
        "ok": not errors,
        "errors": errors,
        "candidates": candidate_status["candidates"],
        "task_history": task_history,
    }


@business_entry("sn-learning", "status")
def cmd_status(args: argparse.Namespace) -> int:
    payload = _check()
    payload["schema_version"] = 1
    payload["status"] = "ok" if payload["ok"] else "error"
    payload["sources"] = []
    payload["project_id"] = args.project or project_scope.active_project_id()
    payload["learning_root"] = _display(_learning_dir())
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


@business_entry("sn-learning", "list")
def cmd_list(args: argparse.Namespace) -> int:
    items = [_display(path) for path in _candidates()]
    if args.json:
        print(json.dumps({"candidates": items}, ensure_ascii=False, indent=2))
    else:
        print("\n".join(items))
    return 0


@business_entry("sn-learning", "check")
def cmd_check(_args: argparse.Namespace) -> int:
    payload = _check()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


@business_entry("sn-learning", "new-candidate")
def cmd_new_candidate(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    target = TARGET_ALIASES.get(str(args.target).strip())
    if target is None:
        raise ValueError(f"unsupported compatibility target: {args.target}")
    scope = _scope_from_args(
        "project" if args.project else "repo",
        [args.project] if args.project else [],
    )
    sources = list(dict.fromkeys(args.source or ["current_request"]))
    signal = "explicit_request"
    quality = "user_confirmed"
    evidence = []
    for source in sources:
        source_type = (
            "task_record" if TASK_ID_RE.fullmatch(source) else "current_request"
        )
        canonical_ref = (
            f"{source}#/compat/new-candidate"
            if source_type == "task_record"
            else f"current_request:{source}"
        )
        evidence.append(
            {
                "ref": source,
                "fingerprint": evidence_fingerprint(source_type, canonical_ref, signal),
                "signal": signal,
                "quality": quality,
            }
        )
    payload = _upsert_cli_candidate(
        {
            "topic_key": args.name,
            "scope": scope,
            "target_type": target,
            "signal_types": [signal],
            "evidence": evidence,
            "problem": args.problem,
            "transferable": "将问题转化为可复用的确定性检查或工作流，具体内容待人工评审。",
            "non_transferable": args.non_transferable,
            "blast_radius": args.blast_radius,
            "validation": args.validation,
        },
        trigger="compatibility-cli",
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "resolve")
def cmd_resolve(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    print(
        "deprecated: use `sn-learning candidate resolve --decision rejected` "
        "or `sn-learning promotion complete`",
        file=sys.stderr,
    )
    if args.decision == "implemented":
        raise CandidateError(
            "implemented compatibility resolution requires target readback; "
            "use `sn-learning promotion complete`"
        )
    payload = PromotionManager().reject(args.file)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "task-review")
def cmd_task_review(args: argparse.Namespace) -> int:
    if not load_learning_policy().sources.task_records:
        print(
            json.dumps(
                {
                    "status": "source_disabled",
                    "task_count": 0,
                    "source": "configs/learning.yaml#sources.task_records",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    project_id = args.project or None
    payload = TaskHistoryStore().review(project_id=project_id, days=args.days)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _scope_from_args(kind: str, projects: list[str]) -> CandidateScope:
    return CandidateScope(kind=kind, project_ids=projects)


def _candidate_payload(path: Path) -> dict[str, object]:
    document = LearningCandidateStore().show(path)
    return {
        "schema_version": "LearningCandidateView/v2",
        "status": "ok",
        "sources": [{"path": _display(path)}],
        "path": _display(path),
        "candidate": document,
        "errors": [],
    }


@business_entry("sn-learning", "candidate.list")
def cmd_candidate_list(_args: argparse.Namespace) -> int:
    store = LearningCandidateStore()
    candidates = [
        {
            "path": _display(path),
            "candidate_id": document["candidate_id"],
            "topic_key": document["topic_key"],
            "cycle_id": document["cycle_id"],
            "scope": document["scope"],
            "target_type": document["target"]["type"],
            "revision": document["revision"],
            "candidate_digest": document["candidate_digest"],
            "lifecycle": document["lifecycle"]["status"],
        }
        for path in store.list()
        for document in [store.show(path)]
    ]
    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "ok",
                "sources": [{"path": _display(_learning_dir())}],
                "candidates": candidates,
                "errors": [],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-learning", "candidate.show")
def cmd_candidate_show(args: argparse.Namespace) -> int:
    path = LearningCandidateStore().resolve_path(args.file)
    print(json.dumps(_candidate_payload(path), ensure_ascii=False, indent=2))
    return 0


def _candidate_upsert_input(args: argparse.Namespace) -> dict[str, object]:
    flag_values = {
        "topic_key": args.topic,
        "scope": (
            {"kind": args.scope, "project_ids": args.scope_project}
            if args.scope
            else None
        ),
        "target_type": args.target,
        "signal_types": args.signal or None,
        "evidence": None,
        "problem": args.problem,
        "transferable": args.transferable,
        "non_transferable": args.non_transferable,
        "blast_radius": args.blast_radius,
        "validation": args.validation,
    }
    if args.input:
        if args.scope_project or any(
            value is not None for key, value in flag_values.items() if key != "evidence"
        ):
            raise ValueError("--input cannot be combined with candidate content flags")
        if args.evidence_json:
            raise ValueError("--input cannot be combined with --evidence-json")
        input_path = Path(args.input).expanduser()
        try:
            payload = json.loads(input_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(f"candidate input not found: {input_path}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"candidate input is not valid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("candidate input must be a JSON object")
        allowed = set(flag_values)
        if set(payload) == {"candidate_drafts"} and isinstance(
            payload["candidate_drafts"], list
        ):
            raise ValueError(
                "candidate input must be a single candidate object; got a "
                "candidate_drafts array — split it and provide one candidate "
                f"per --input. Expected fields: {', '.join(sorted(allowed))}"
            )
        unknown = sorted(set(payload) - allowed)
        missing = sorted(allowed - set(payload))
        if unknown:
            raise ValueError(
                f"candidate input contains unknown fields: {', '.join(unknown)}; "
                f"allowed fields: {', '.join(sorted(allowed))}"
            )
        if missing:
            raise ValueError(f"candidate input is missing fields: {', '.join(missing)}")
        return payload

    evidence = []
    for raw in args.evidence_json:
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid --evidence-json: {exc}") from exc
        if not isinstance(item, dict):
            raise ValueError("--evidence-json must be an object")
        evidence.append(item)
    flag_values["evidence"] = evidence or None
    missing = sorted(key for key, value in flag_values.items() if value is None)
    if missing:
        raise ValueError(
            "candidate upsert requires --input or all content flags; "
            f"missing: {', '.join(missing)}"
        )
    return flag_values


def _validated_cli_candidate(
    candidate_input: dict[str, object],
) -> tuple[CandidateScope, list[CandidateEvidence], TaskHistoryStore, list[str]]:
    try:
        raw_scope = candidate_input["scope"]
        scope = (
            raw_scope
            if isinstance(raw_scope, CandidateScope)
            else CandidateScope.model_validate(raw_scope)
        )
        raw_evidence = candidate_input["evidence"]
        if not isinstance(raw_evidence, list):
            raise CandidateError("candidate evidence must be a list")
        evidence = [
            item
            if isinstance(item, CandidateEvidence)
            else CandidateEvidence.model_validate(item)
            for item in raw_evidence
        ]
        raw_signal_types = candidate_input["signal_types"]
        if not isinstance(raw_signal_types, list):
            raise CandidateError("candidate signal_types must be a list")
        signal_types = [str(item) for item in raw_signal_types]
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, CandidateError):
            raise
        raise CandidateError(f"invalid candidate CLI evidence: {exc}") from exc
    if not evidence:
        raise CandidateError("candidate requires at least one evidence item")
    if not signal_types or len(signal_types) != len(set(signal_types)):
        raise CandidateError("candidate signal_types must be non-empty and unique")
    evidence_signals = {item.signal for item in evidence}
    if not evidence_signals.issubset(set(signal_types)):
        raise CandidateError(
            "candidate evidence signal is not declared in signal_types"
        )

    task_ids: list[str] = []
    for item in evidence:
        if TASK_ID_RE.fullmatch(item.ref):
            task_ids.append(item.ref)
        elif item.ref.startswith("task-"):
            raise CandidateError(f"invalid canonical TaskRecord ref: {item.ref}")
    task_ids = sorted(set(task_ids))
    non_task_evidence = [item for item in evidence if item.ref not in task_ids]
    manual = set(signal_types).issubset(MANUAL_SIGNAL_TYPES)
    if non_task_evidence and (
        not manual
        or any(item.quality != "user_confirmed" for item in non_task_evidence)
    ):
        raise CandidateError(
            "non-TaskRecord evidence is allowed only for explicit manual "
            "candidate signals with quality=user_confirmed"
        )

    policy = load_learning_policy()
    history = TaskHistoryStore()
    if task_ids and not policy.sources.task_records:
        raise CandidateError(
            "canonical TaskRecord evidence is disabled by "
            "configs/learning.yaml#sources.task_records"
        )
    for task_id in task_ids:
        history.check_learning_writable(task_id)

    records: list[dict[str, object]] | None = None
    if not manual:
        if not task_ids or non_task_evidence:
            raise CandidateError(
                "automatic learning signals require only canonical TaskRecord evidence"
            )
        records = history.iter_tasks(days=None)
        bundle = review_records(
            records,
            mode="interactive",
            days=policy.review.interactive_window_days,
            policy=policy,
        )
        topic_key = canonical_topic_key(
            scope=scope,
            target_type=str(candidate_input["target_type"]),
            topic=str(candidate_input["topic_key"]),
        )
        eligible = bundle.eligible_topics.get(topic_key)
        if eligible is None:
            raise CandidateError(
                "candidate topic did not pass the current deterministic evidence gate"
            )
        if (
            eligible["scope"] != scope.model_dump(mode="json")
            or eligible["target_type"] != candidate_input["target_type"]
            or [eligible["signal_type"]] != sorted(signal_types)
        ):
            raise CandidateError(
                "candidate scope, target or signal conflicts with the current "
                "deterministic evidence gate"
            )
        allowed_fingerprints = set(eligible["evidence_refs"])
        for item in evidence:
            canonical = bundle.evidence_index.get(item.fingerprint)
            if (
                item.fingerprint not in allowed_fingerprints
                or canonical is None
                or canonical.get("ref") != item.ref
                or canonical.get("signal") != item.signal
                or canonical.get("quality") != item.quality
            ):
                raise CandidateError(
                    "candidate evidence does not match the current deterministic gate"
                )
    if task_ids:
        if records is None:
            records = history.iter_tasks(days=None)
        try:
            validate_canonical_task_evidence(
                [item for item in evidence if item.ref in task_ids],
                records,
                root=WB_ROOT,
            )
        except LearningEvidenceError as exc:
            raise CandidateError(str(exc)) from exc
    return scope, evidence, history, task_ids


def _upsert_cli_candidate(
    candidate_input: dict[str, object],
    *,
    trigger: str = "manual-cli",
) -> dict[str, object]:
    scope, evidence, history, task_ids = _validated_cli_candidate(candidate_input)
    raw_signal_types = candidate_input["signal_types"]
    assert isinstance(raw_signal_types, list)
    upsert_args: dict[str, object] = {
        "topic": str(candidate_input["topic_key"]),
        "scope": scope,
        "target_type": str(candidate_input["target_type"]),
        "signal_types": [str(item) for item in raw_signal_types],
        "evidence": evidence,
        "problem": str(candidate_input["problem"]),
        "transferable": str(candidate_input["transferable"]),
        "non_transferable": str(candidate_input["non_transferable"]),
        "blast_radius": str(candidate_input["blast_radius"]),
        "validation": str(candidate_input["validation"]),
        "trigger": trigger,
    }
    if task_ids:
        upsert_args["link_writer"] = lambda document: history.link_learning_many(
            task_ids=sorted(
                {
                    item.ref
                    for item in document.frontmatter.evidence
                    if TASK_ID_RE.fullmatch(item.ref)
                }
            ),
            candidate_id=document.frontmatter.candidate_id,
        )
    payload = CandidateStore().upsert(
        **upsert_args,
    )
    return {**payload, "linked_task_ids": task_ids}


@business_entry("sn-learning", "candidate.upsert")
def cmd_candidate_upsert(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    candidate_input = _candidate_upsert_input(args)
    payload = _upsert_cli_candidate(candidate_input)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "candidate.approve")
def cmd_candidate_approve(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    scope = _scope_from_args(args.scope, args.scope_project)
    payload = CandidateStore().approve(
        args.file,
        approved_scope=scope,
        auto_apply=bool(args.auto_apply),
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "candidate.resolve")
def cmd_candidate_resolve(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    if args.decision != "rejected":
        raise CandidateError(
            "promoted candidates must use `sn-learning promotion complete`"
        )
    payload = PromotionManager().reject(args.file)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "promotion.plan")
def cmd_promotion_plan(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    payload = PromotionManager().plan(args.file)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "promotion.complete")
def cmd_promotion_complete(args: argparse.Namespace) -> int:
    _require_legacy_migration()
    payload = PromotionManager().complete(
        args.file,
        project_id=args.project or None,
        target_ref=args.target_ref or None,
        validation_ref=args.validation_ref or None,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _semantic_class(*, target_type: str, signal: str) -> str:
    if signal == "stable_preference":
        return "preference"
    if signal == "routing_mismatch":
        return "routing"
    if target_type == "knowledge":
        return "domain_knowledge"
    if signal == "repeated_friction":
        return "failure_prevention"
    if target_type in {"skill", "code", "config"}:
        return "tooling"
    return "method"


def _v2_evidence(
    draft: dict[str, object],
    *,
    bundle: object,
) -> list[dict[str, object]]:
    quality_to_maturity = {
        "native_validated": "validated",
        "external_validated": "validated",
        "user_confirmed": "user_confirmed",
        "current_state": "corroborated",
        "historical_backfill": "observed",
        "insufficient": "observed",
    }
    eligible = bundle.eligible_topics[str(draft["topic_key"])]
    rows: list[dict[str, object]] = []
    for fingerprint in draft.get("evidence_refs") or []:
        item = bundle.evidence_index[str(fingerprint)]
        quality = str(item["quality"])
        maturity = quality_to_maturity[quality]
        source = "user_statement" if quality == "user_confirmed" else "task_record"
        row: dict[str, object] = {
            "ref": str(item["ref"]),
            "fingerprint": str(item["fingerprint"]),
            "independence_key": str(item["ref"]),
            "signal": str(item["signal"]),
            "source": source,
            "maturity": maturity,
            "current": str(item.get("cohort") or "") != "historical_backfill",
            "claim": str(eligible["claim"]),
        }
        if maturity == "validated":
            row["validation_ref"] = str(item.get("canonical_ref") or item["ref"])
        rows.append(row)
    return rows


def _v2_proposal(draft: dict[str, object]) -> dict[str, object]:
    validation = str(draft["validation"])
    boundary = str(draft["non_transferable"])
    return {
        "problem": str(draft["problem"]),
        "desired_behavior": str(draft["transferable"]),
        "change_outline": [str(draft["transferable"])],
        "constraints": [str(draft["blast_radius"])],
        "exclusions": [boundary],
        "acceptance_cases": [
            {
                "case_id": "candidate-positive",
                "kind": "positive",
                "objective": validation,
                "oracle": "目标行为在允许 scope 内通过确定性验证。",
            },
            {
                "case_id": "candidate-boundary",
                "kind": "boundary",
                "objective": boundary,
                "oracle": "排除项和 scope 外对象在 apply 前被拒绝。",
            },
            {
                "case_id": "candidate-regression",
                "kind": "regression",
                "objective": "修改后重新运行目标 owner 的既有验证。",
                "oracle": "既有验证保持通过且没有非预期变更。",
            },
        ],
        "recovery_expectations": [
            "外部状态 unknown 时先 readback，不重复 mutation。",
            "owner 写入成功但 finalize 失败时只补 resolution。",
        ],
    }


def _synthesis_prompt(
    eligible: list[dict[str, object]],
    *,
    max_candidates: int,
) -> str:
    instructions = f"""
你是 sn-learning 的结构化候选归纳器。输入已经经过本地证据 gate。

只输出一个 JSON object，且只能有 candidate_drafts 字段：
{{"candidate_drafts":[{{"topic_key":"原样复制输入 topic_key","target_type":"原样复制输入 target_type","scope":{{"kind":"repo|project|multi_project","project_ids":[]}},"signal_types":["原样复制输入 signal_type"],"evidence_refs":["只使用输入 evidence_refs 中的 fingerprint"],"problem":"问题","transferable":"可迁移能力","non_transferable":"不应迁移","blast_radius":"影响范围","validation":"验证方式"}}]}}

约束：
1. 不得新增或修改 topic_key、scope、target_type、signal_types、evidence_refs。
2. 不得声明用户已确认，不得给出路径、命令、profile、secret 或个人身份。
3. 不复制原始对话；只根据 claim 提炼候选正文。
4. 无合格候选时返回 {{"candidate_drafts":[]}}。
5. candidate_drafts 最多 {max_candidates} 条；按证据质量、重复次数和复用价值排序后截取。

## Eligible signals

{json.dumps(eligible, ensure_ascii=False, indent=2)}
""".strip()
    return render_agent_task(
        task="sn-learning.review_synthesis",
        target_root=WB_ROOT,
        objective="把本地 gate 通过的 eligible signals 归纳为可复核的结构化学习候选。",
        instructions=instructions,
        input_mode="closed_payload",
        side_effects="read_only",
        completion="完整消费闭合 eligible signals，一次返回通过 candidate_drafts schema 校验的 JSON object。",
    )


def _run_synthesis(stage: str, prompt: str, *, receipts: list | None = None) -> str:
    request = render_model_execution_request(stage=stage, prompt=prompt)
    try:
        execution = execute_request(request)
    except HostExecutionError as exc:
        raise LearningEvidenceError(str(exc)) from exc
    if execution["status"] == "execution_required":
        raise LearningExecutionRequired(execution["execution_request"])
    if receipts is not None:
        receipts.append(execution["receipt"])
    text = execution["output"].strip()
    if text.startswith("```"):
        lines = text.splitlines()
        text = "\n".join(lines[1:-1]).strip()
    return text


def _load_session_index(input_path: str) -> dict[str, Any]:
    path = Path(input_path).expanduser().resolve(strict=False)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LearningEvidenceError(f"invalid SessionDigestIndex input: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != "SessionDigestIndex/v1":
        raise LearningEvidenceError("session evidence must use SessionDigestIndex/v1")
    if payload.get("errors"):
        raise LearningEvidenceError("session evidence contains unresolved source/archive errors")
    return payload


def _validate_lifecycle_report(input_path: str) -> dict[str, Any]:
    path = Path(input_path).expanduser().resolve(strict=False)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LearningEvidenceError(f"invalid lifecycle report: {exc}") from exc
    if not isinstance(payload, dict):
        raise LearningEvidenceError("lifecycle report must be a JSON object")
    lifecycle = payload.get("lifecycle")
    if payload.get("schema_version") == "WeeklyEvidenceBundle/v1":
        if payload.get("errors"):
            raise LearningEvidenceError("lifecycle report bundle contains unresolved errors")
        if not isinstance(lifecycle, dict) or lifecycle.get("ok") is not True:
            raise LearningEvidenceError("lifecycle report bundle is missing a successful sn-lifecycle result")
        return {
            "schema_version": payload["schema_version"],
            "cycle_id": payload.get("cycle_id"),
            "ok": True,
        }
    if payload.get("schema_version") == "sn-lifecycle.v1" and payload.get("ok") is True:
        return {"schema_version": payload["schema_version"], "ok": True}
    raise LearningEvidenceError("lifecycle report must be a successful sn-lifecycle or weekly repo-data bundle")


def _session_candidate_writes(
    input_path: str,
    *,
    policy: Any,
    now: datetime,
    receipts: list | None = None,
) -> list[dict[str, object]]:
    """Promote repeated redacted SessionDigest patterns into v2 candidates."""
    payload = _load_session_index(input_path)
    entries = payload.get("entries")
    if not isinstance(entries, list):
        raise LearningEvidenceError("session evidence entries must be an array")
    eligible_rows: list[dict[str, object]] = []
    by_digest: dict[str, dict[str, object]] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        required = {
            "entry_id", "project_ids", "topic", "summary", "skill_ids",
            "source_digest", "finalized_at", "redacted", "contains_raw_transcript",
        }
        if not required.issubset(item):
            raise LearningEvidenceError("SessionDigest entry is missing required evidence fields")
        digest = str(item["source_digest"])
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise LearningEvidenceError("SessionDigest source_digest is invalid")
        if item["redacted"] is not True or item["contains_raw_transcript"] is not False:
            raise LearningEvidenceError("SessionDigest must attest redaction and no raw transcript")
        row = {
            "entry_id": str(item["entry_id"]),
            "project_ids": sorted({str(value) for value in item["project_ids"]}),
            "topic": str(item["topic"])[:500],
            "summary": str(item["summary"])[:4000],
            "skill_ids": sorted({str(value) for value in item["skill_ids"]}),
            "source_digest": digest,
            "finalized_at": str(item["finalized_at"]),
        }
        eligible_rows.append(row)
        by_digest[digest] = row
    if len(by_digest) < 2:
        return []
    prompt = render_agent_task(
        task="sn-learning.session_review_synthesis",
        target_root=WB_ROOT,
        objective="从本周期脱敏 SessionDigest 中识别跨独立 Session 重复出现的可改进模式。",
        instructions=(
            "只输出一个 JSON object，唯一字段 candidate_drafts。每项必须严格包含 topic_key、"
            "target_type、scope、signal_type、evidence_refs、problem、desired_behavior、change_outline、"
            "constraints、exclusions、acceptance_cases、recovery_expectations。evidence_refs 只能复制输入"
            " source_digest，至少两个且来自不同 entry_id；signal_type 只能是 repeated_friction、"
            "stable_method、routing_mismatch；target_type 只能是 memory、rule、skill、code、config、"
            "knowledge。acceptance_cases 必须逐一覆盖 positive、boundary、regression，并包含 case_id、"
            "kind、objective、oracle。不要输出路径、命令、diff、授权或 raw transcript。最多输出 "
            f"{policy.candidates.max_per_run} 项。\nSESSION_DIGESTS:\n"
            + json.dumps(eligible_rows, ensure_ascii=False, indent=2)
        ),
        input_mode="closed_payload",
        side_effects="read_only",
        completion="返回严格候选 JSON；没有两个独立 Session 支持的模式时返回空数组。",
    )
    raw = _run_synthesis("sn-learning.session_review_synthesis", prompt, receipts=receipts)
    try:
        model_value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LearningEvidenceError(f"session candidate synthesis is not JSON: {exc}") from exc
    if not isinstance(model_value, dict) or set(model_value) != {"candidate_drafts"}:
        raise LearningEvidenceError("session candidate synthesis fields are invalid")
    drafts = model_value["candidate_drafts"]
    if not isinstance(drafts, list) or len(drafts) > policy.candidates.max_per_run:
        raise LearningEvidenceError("session candidate draft count is invalid")
    store = LearningCandidateStore()
    target_registry = load_target_registry()
    writes: list[dict[str, object]] = []
    expected_fields = {
        "topic_key", "target_type", "scope", "signal_type", "evidence_refs",
        "problem", "desired_behavior", "change_outline", "constraints", "exclusions",
        "acceptance_cases", "recovery_expectations",
    }
    for draft in drafts:
        if not isinstance(draft, dict) or set(draft) != expected_fields:
            raise LearningEvidenceError("session candidate draft fields are invalid")
        signal = str(draft["signal_type"])
        if signal not in {"repeated_friction", "stable_method", "routing_mismatch"}:
            raise LearningEvidenceError("session candidate signal_type is invalid")
        refs = draft["evidence_refs"]
        if not isinstance(refs, list) or len(refs) < 2 or refs != sorted(set(refs)):
            raise LearningEvidenceError("session candidate requires sorted independent evidence_refs")
        if any(ref not in by_digest for ref in refs):
            raise LearningEvidenceError("session candidate invented an evidence ref")
        independence = {str(by_digest[ref]["entry_id"]) for ref in refs}
        if len(independence) < 2:
            raise LearningEvidenceError("session candidate evidence is not independent")
        target_type = str(draft["target_type"])
        if target_type not in target_registry.targets or target_type == "insight":
            raise LearningEvidenceError("session candidate target_type is invalid")
        scope = draft["scope"]
        if not isinstance(scope, dict):
            raise LearningEvidenceError("session candidate scope is invalid")
        evidence_projects = {
            project for ref in refs for project in by_digest[ref]["project_ids"]
        }
        if any(project not in evidence_projects for project in scope.get("project_ids", [])):
            raise LearningEvidenceError("session candidate scope invented a project")
        proposal = {
            "problem": str(draft["problem"]),
            "desired_behavior": str(draft["desired_behavior"]),
            "change_outline": list(draft["change_outline"]),
            "constraints": list(draft["constraints"]),
            "exclusions": list(draft["exclusions"]),
            "acceptance_cases": list(draft["acceptance_cases"]),
            "recovery_expectations": list(draft["recovery_expectations"]),
        }
        target_rule = target_registry.targets[target_type]
        evidence = [
            {
                "ref": f"session-digest:{by_digest[ref]['entry_id']}",
                "fingerprint": ref,
                "independence_key": str(by_digest[ref]["entry_id"]),
                "signal": signal,
                "source": "session_digest",
                "maturity": "corroborated",
                "current": True,
                "claim": str(by_digest[ref]["summary"])[:2000],
            }
            for ref in refs
        ]
        write = store.upsert(
            topic_key=str(draft["topic_key"]),
            semantic_class=_semantic_class(target_type=target_type, signal=signal),
            scope=dict(scope),
            target_type=target_type,
            signals=[signal],
            evidence=evidence,
            proposal=proposal,
            cycle_id=str(payload.get("cycle_id") or now.date().isoformat()),
            risk_class=target_rule.risk_class,
            required_owner=str(target_rule.execution_skill),
            forbidden_changes=[
                "raw transcript persistence",
                "scope expansion without a new candidate revision",
            ],
            now=now,
        )
        writes.append(write)
    return writes


def _review_result(args: argparse.Namespace) -> dict[str, object]:
    execution_receipts: list[dict] = []
    policy = load_learning_policy()
    days = args.days or (
        policy.review.scheduled_window_days
        if args.mode == "scheduled"
        else policy.review.interactive_window_days
    )
    history_store = TaskHistoryStore()
    records = history_store.iter_tasks(days=None) if policy.sources.task_records else []
    bundle = review_records(
        records,
        mode=args.mode,
        days=days,
        project_id=args.project or None,
        policy=policy,
        now=getattr(args, "at", None),
        explicit_requests=args.explicit_request,
        explicit_preferences=args.explicit_preference,
    )
    result = dict(bundle.result)
    session_index = str(getattr(args, "session_index", None) or "").strip()
    lifecycle_report = str(getattr(args, "lifecycle_report", None) or "").strip()
    if args.write_candidates and args.mode == "scheduled":
        if policy.sources.session_digests:
            if not session_index:
                raise LearningEvidenceError("scheduled candidate writes require --session-index")
            result["session_index"] = {
                "path": session_index,
                "schema_version": _load_session_index(session_index)["schema_version"],
            }
        if policy.sources.lifecycle_reports:
            if not lifecycle_report:
                raise LearningEvidenceError("scheduled candidate writes require --lifecycle-report")
            result["lifecycle_report"] = _validate_lifecycle_report(lifecycle_report)
    if not policy.sources.task_records:
        result["status"] = "insufficient"
        result["sources"] = []
        result["errors"] = [
            {
                "code": "task_records_disabled",
                "message": (
                    "configs/learning.yaml#sources.task_records=false; "
                    "TaskRecord evidence and candidate writes were skipped"
                ),
            }
        ]
    if args.write_candidates and bundle.eligible_topics:
        if skill_execution.resolve_caller_context() == skill_execution.CALLER_HOST_AGENT:
            stage = REVIEW_SYNTHESIS_STAGE
        else:
            effective = effective_config()
            stage = effective["model_stages"][0]["resolved_stage"]
        eligible = [
            item
            for item in bundle.result["signals"]
            if item["gate_status"] == "eligible"
        ]
        prompt = _synthesis_prompt(
            eligible,
            max_candidates=policy.candidates.max_per_run,
        )
        execution = skill_execution.resolve_for_caller(stage)
        if execution.executor == skill_execution.EXECUTOR_HOST_AGENT:
            execution_request = render_subagent_request(
                stage=stage,
                prompt=prompt,
            )
            host_result_file = getattr(args, "host_result_file", None)
            if not host_result_file:
                raise LearningExecutionRequired(execution_request)
            if getattr(args, "content_digest", None) != execution_request["content_digest"]:
                raise LearningEvidenceError(
                    "learning host result does not match current eligible evidence"
                )
            validate_subagent_result_executor(
                executor=str(getattr(args, "host_executor", None) or ""),
                fallback_reason=getattr(args, "host_fallback_reason", None),
            )
            raw = read_host_result(host_result_file)
        else:
            raw = _run_synthesis(
                stage,
                prompt,
                receipts=execution_receipts,
            )
        drafts = validate_model_synthesis(
            raw,
            bundle=bundle,
            max_candidates=policy.candidates.max_per_run,
        )
        writes = []
        store = LearningCandidateStore()
        target_registry = load_target_registry()
        review_end = (getattr(args, "at", None) or datetime.now(TZ)).astimezone(TZ)
        cycle_id = (
            f"{(review_end - timedelta(days=days)).date().isoformat()}--"
            f"{review_end.date().isoformat()}"
        )
        for draft in drafts:
            raw_target_type = str(draft["target_type"])
            if raw_target_type == "insight":
                continue
            target_type = {"template": "skill", "script": "code"}.get(
                raw_target_type, raw_target_type
            )
            evidence_rows = _v2_evidence(draft, bundle=bundle)
            if len(evidence_rows) > policy.candidates.max_evidence_refs:
                raise LearningEvidenceError(
                    f"candidate evidence exceeds max_evidence_refs={policy.candidates.max_evidence_refs}"
                )
            task_refs = sorted({str(item["ref"]) for item in evidence_rows})
            if not task_refs or any(not ref.startswith("task-") for ref in task_refs):
                raise LearningEvidenceError(
                    "candidate write requires canonical TaskRecord evidence"
                )
            for task_id in task_refs:
                history_store.check_learning_writable(task_id)
            target_rule = target_registry.targets[raw_target_type]
            if target_rule.execution_skill is None:
                continue
            write = store.upsert(
                topic_key=str(draft["topic_key"]),
                semantic_class=_semantic_class(
                    target_type=str(draft["target_type"]),
                    signal=str(draft["signal_types"][0]),
                ),
                scope=dict(draft["scope"]),
                target_type=target_type,
                signals=list(draft["signal_types"]),
                evidence=evidence_rows,
                proposal=_v2_proposal(draft),
                cycle_id=cycle_id,
                risk_class=target_rule.risk_class,
                required_owner=target_rule.execution_skill,
                forbidden_changes=[
                    "raw transcript persistence",
                    "scope expansion without a new candidate revision",
                ],
                link_writer=(
                    lambda candidate: (
                        history_store.link_learning_many(
                            task_ids=sorted({
                                str(item["ref"])
                                for item in candidate["evidence"]
                                if TASK_ID_RE.fullmatch(str(item["ref"]))
                            }),
                            candidate_id=str(candidate["candidate_id"]),
                        )
                    )
                ),
            )
            writes.append({**write, "linked_task_ids": task_refs})
        result["candidate_drafts"] = drafts
        result["candidate_writes"] = writes
    if args.write_candidates and session_index:
        session_writes = _session_candidate_writes(
            session_index,
            policy=policy,
            now=(getattr(args, "at", None) or datetime.now(TZ)).astimezone(TZ),
            receipts=execution_receipts,
        )
        result["session_candidate_writes"] = session_writes
        if session_writes and result.get("status") == "insufficient":
            result["status"] = "candidate_created"
    if execution_receipts:
        result["execution_receipts"] = execution_receipts
    return result


@business_entry("sn-learning", "review")
def cmd_review(args: argparse.Namespace) -> int:
    result = _review_result(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] != "error" else 1


@business_entry("sn-learning", "governance-review")
def cmd_governance_review(args: argparse.Namespace) -> int:
    policy = load_learning_policy()
    days = args.days or (
        policy.review.scheduled_window_days
        if args.mode == "scheduled"
        else policy.review.interactive_window_days
    )
    review_args = argparse.Namespace(
        mode=args.mode,
        days=days,
        project=args.project,
        explicit_request=[],
        explicit_preference=[],
        write_candidates=bool(args.write_candidates and not args.dry_run),
        host_result_file=getattr(args, "host_result_file", None),
        content_digest=getattr(args, "content_digest", None),
        host_executor=getattr(args, "host_executor", None),
        host_fallback_reason=getattr(args, "host_fallback_reason", None),
        at=args.at,
        session_index=getattr(args, "session_index", None),
        lifecycle_report=getattr(args, "lifecycle_report", None),
    )
    payload = run_governance_review(
        days=days,
        learning_review=lambda: _review_result(review_args),
        propagate_learning_exceptions=(LearningExecutionRequired,),
        dry_run=bool(args.dry_run),
        at=args.at,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_governance_report(payload))
    return 0 if payload["ok"] else 1


@business_entry("sn-learning", "config.show")
def cmd_config_show(args: argparse.Namespace) -> int:
    if not args.effective:
        raise ValueError("config show currently requires --effective")
    payload = effective_config()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-learning", "doctor")
def cmd_doctor(_args: argparse.Namespace) -> int:
    payload = doctor_payload()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage current Workbench learning candidates."
    )
    parser.add_argument(
        "--project", default="", help="optional source-context project id"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    list_cmd = sub.add_parser("list")
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.set_defaults(func=cmd_list)

    check = sub.add_parser("check")
    check.set_defaults(func=cmd_check)

    new = sub.add_parser("new-candidate")
    new.add_argument("--name", required=True)
    new.add_argument("--problem", required=True)
    new.add_argument("--source", action="append", default=[])
    new.add_argument("--target", required=True)
    new.add_argument("--non-transferable", default="一次性上下文和运行过程")
    new.add_argument("--blast-radius", default="待确认")
    new.add_argument("--validation", required=True)
    new.set_defaults(func=cmd_new_candidate)

    resolve = sub.add_parser("resolve")
    resolve.add_argument("--file", required=True)
    resolve.add_argument(
        "--decision", choices=("implemented", "rejected"), required=True
    )
    resolve.set_defaults(func=cmd_resolve)

    review = sub.add_parser(
        "task-review", help="summarize sn-finalize task outcomes as learning evidence"
    )
    review.add_argument("--days", type=int, default=30)
    review.set_defaults(func=cmd_task_review)

    review_current = sub.add_parser(
        "review",
        help=(
            "collect canonical TaskRecord evidence and apply local learning "
            "signal gates; repo/data inventory belongs to the weekly repo-data phase"
        ),
    )
    review_current.add_argument(
        "--mode",
        choices=("interactive", "scheduled"),
        required=True,
    )
    review_current.add_argument("--days", type=int)
    review_current.add_argument(
        "--at",
        type=_parse_review_at,
        help="Optional timezone-aware review window end",
    )
    review_current.add_argument("--write-candidates", action="store_true")
    review_current.add_argument("--session-index")
    review_current.add_argument("--lifecycle-report")
    review_current.add_argument("--explicit-request", action="append", default=[])
    review_current.add_argument("--explicit-preference", action="append", default=[])
    review_current.add_argument("--json", action="store_true")
    review_current.add_argument("--host-result-file")
    review_current.add_argument("--content-digest")
    review_current.add_argument("--host-executor", choices=("host", "subagent", "headless"))
    review_current.add_argument(
        "--host-fallback-reason",
        choices=("subagent_unavailable_before_start",),
    )
    review_current.set_defaults(func=cmd_review)

    governance_review = sub.add_parser(
        "governance-review",
        help=(
            "legacy compatibility entry for repo/source review; the scheduled "
            "workflow uses wb-weekly-governance"
        ),
    )
    governance_review.add_argument(
        "--mode",
        choices=("interactive", "scheduled"),
        required=True,
    )
    governance_review.add_argument("--days", type=int)
    governance_review.add_argument(
        "--at",
        type=_parse_review_at,
        help="Optional timezone-aware review window end",
    )
    governance_review.add_argument("--write-candidates", action="store_true")
    governance_review.add_argument("--session-index")
    governance_review.add_argument("--lifecycle-report")
    governance_review.add_argument(
        "--dry-run",
        action="store_true",
        help="只读预览；强制关闭 candidate 写入和已批准 candidate 自动晋升",
    )
    governance_review.add_argument("--json", action="store_true")
    governance_review.add_argument("--host-result-file")
    governance_review.add_argument("--content-digest")
    governance_review.add_argument("--host-executor", choices=("host", "subagent", "headless"))
    governance_review.add_argument(
        "--host-fallback-reason",
        choices=("subagent_unavailable_before_start",),
    )
    governance_review.set_defaults(func=cmd_governance_review)

    candidate = sub.add_parser("candidate", help="manage canonical current candidates")
    candidate_sub = candidate.add_subparsers(dest="candidate_command", required=True)

    candidate_list = candidate_sub.add_parser("list")
    candidate_list.add_argument("--json", action="store_true")
    candidate_list.set_defaults(func=cmd_candidate_list)

    candidate_show = candidate_sub.add_parser("show")
    candidate_show_ref = candidate_show.add_mutually_exclusive_group(required=True)
    candidate_show_ref.add_argument("--id", dest="file")
    candidate_show_ref.add_argument("--file")
    candidate_show.add_argument("--json", action="store_true")
    candidate_show.set_defaults(func=cmd_candidate_show)

    candidate_upsert = candidate_sub.add_parser("upsert")
    candidate_upsert.add_argument(
        "--input",
        help=(
            "strict manual candidate draft; non-manual signals must match the "
            "current deterministic TaskRecord gate"
        ),
    )
    candidate_upsert.add_argument("--topic")
    candidate_upsert.add_argument(
        "--scope",
        choices=("repo", "project", "multi_project"),
    )
    candidate_upsert.add_argument("--scope-project", action="append", default=[])
    candidate_upsert.add_argument("--target")
    candidate_upsert.add_argument("--signal", action="append", default=[])
    candidate_upsert.add_argument("--evidence-json", action="append", default=[])
    candidate_upsert.add_argument("--problem")
    candidate_upsert.add_argument("--transferable")
    candidate_upsert.add_argument("--non-transferable")
    candidate_upsert.add_argument("--blast-radius")
    candidate_upsert.add_argument("--validation")
    candidate_upsert.set_defaults(func=cmd_candidate_upsert)

    candidate_approve = candidate_sub.add_parser("approve")
    candidate_approve_ref = candidate_approve.add_mutually_exclusive_group(
        required=True
    )
    candidate_approve_ref.add_argument("--id", dest="file")
    candidate_approve_ref.add_argument("--file")
    candidate_approve.add_argument(
        "--scope",
        choices=("repo", "project", "multi_project"),
        required=True,
    )
    candidate_approve.add_argument("--scope-project", action="append", default=[])
    candidate_approve.add_argument(
        "--auto-apply",
        action="store_true",
        help="允许后续 governance review 通过目标 owner 自动执行该精确 scope",
    )
    candidate_approve.set_defaults(func=cmd_candidate_approve)

    candidate_resolve = candidate_sub.add_parser("resolve")
    candidate_resolve_ref = candidate_resolve.add_mutually_exclusive_group(
        required=True
    )
    candidate_resolve_ref.add_argument("--id", dest="file")
    candidate_resolve_ref.add_argument("--file")
    candidate_resolve.add_argument(
        "--decision",
        choices=("rejected", "promoted"),
        required=True,
    )
    candidate_resolve.set_defaults(func=cmd_candidate_resolve)

    promotion = sub.add_parser("promotion", help="plan and close owner promotions")
    promotion_sub = promotion.add_subparsers(
        dest="promotion_command",
        required=True,
    )
    promotion_plan = promotion_sub.add_parser("plan")
    promotion_plan_ref = promotion_plan.add_mutually_exclusive_group(required=True)
    promotion_plan_ref.add_argument("--id", dest="file")
    promotion_plan_ref.add_argument("--file")
    promotion_plan.add_argument("--json", action="store_true")
    promotion_plan.set_defaults(func=cmd_promotion_plan)

    promotion_complete = promotion_sub.add_parser("complete")
    promotion_complete_ref = promotion_complete.add_mutually_exclusive_group(
        required=True
    )
    promotion_complete_ref.add_argument("--id", dest="file")
    promotion_complete_ref.add_argument("--file")
    promotion_complete.add_argument("--target-ref", default="")
    promotion_complete.add_argument("--validation-ref", default="")
    promotion_complete.add_argument("--json", action="store_true")
    promotion_complete.set_defaults(func=cmd_promotion_complete)

    config = sub.add_parser(
        "config", help="inspect sn-learning effective configuration"
    )
    config_sub = config.add_subparsers(dest="config_command", required=True)
    config_show = config_sub.add_parser("show")
    config_show.add_argument("--effective", action="store_true")
    config_show.add_argument("--json", action="store_true")
    config_show.set_defaults(func=cmd_config_show)

    doctor = sub.add_parser("doctor", help="validate sn-learning cross-owner contracts")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        from apps.agent.stage_entry import enter_cli
        enter_cli("sn-learning", args)
        if args.project:
            project_scope.get_project(args.project)
        return int(args.func(args))
    except LearningExecutionRequired as exc:
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "execution_required",
                    "execution_request": exc.task,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 3
    except (
        LearningConfigError,
        LearningEvidenceError,
        LearningStoreError,
        CandidateError,
        PromotionError,
        OSError,
        ValueError,
        project_scope.ProjectScopeError,
    ) as exc:
        print(f"sn-learning: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
