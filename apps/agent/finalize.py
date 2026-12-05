#!/usr/bin/env python3
"""Persist redacted Workbench task records and user feedback."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
import json
import os
import re
import subprocess
import sys
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apps.workspace import project_scope, run_journal, workspace_paths
from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.jsonio import write_json_atomic
from apps.agent.task_history import (
    AUTHORIZATION_SCOPES,
    CRITERION_STATUSES,
    CURRENT_SCHEMA_VERSION,
    EXPECTATION_SOURCES,
    EXPECTATION_STATUSES,
    LEARNING_CANDIDATE_RE,
    LEARNING_FINGERPRINT_RE,
    ROUTING_QUALITY_VALUES,
    ROUTING_TRACE_STATUSES,
    TASK_ID_RE,
    TaskHistoryError,
    CLIENT_REQUEST_ID_RE,
    TaskRecordCodec,
    TaskRecordStore,
    is_portable_path,
    safe_segment,
)
from apps.workspace.route_envelope import decode_routed_content, normalize_execution_grant


SCHEMA_VERSION = CURRENT_SCHEMA_VERSION
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_FEEDBACK_QUESTION = "请补充未完成、未解决或不满意的地方。"
DEFAULT_OPTIONAL_FEEDBACK_HINT = "如有问题，请直接补充。"
ASSESSMENTS = {"success", "partial", "failed", "blocked", "unknown"}
COMPLETION_VALUES = {"completed", "partial", "not_completed", "unknown"}
SATISFACTION_VALUES = {"satisfied", "partial", "unsatisfied", "unknown"}
FEEDBACK_MODES = {"request", "not-needed", "received"}
PENDING_RESOLUTION_KINDS = {"historical-backfill", "resolved-by-followup"}
STEP_REQUIRED_FIELDS = frozenset({"skill", "why", "what", "how", "status", "result"})
STEP_OPTIONAL_FIELDS = frozenset({"sequence", "stage", "failure_code"})
STEP_FIELDS = STEP_REQUIRED_FIELDS | STEP_OPTIONAL_FIELDS
OWNER_RESULT_REQUIRED_FIELDS = frozenset(
    {"schema_version", "owner", "project_id", "title", "goal", "inputs", "status", "summary"}
)
OWNER_RESULT_OPTIONAL_FIELDS = frozenset(
    {
        "steps",
        "stage",
        "failure_code",
        "artifacts",
        "changed_files",
        "validations",
        "validation_receipt",
        "risks",
        "next_steps",
        "authorization_scope",
        "task_type",
        "tags",
        "cwd",
        "routing_entries",
    }
)
OWNER_RESULT_STATUSES = frozenset({"success", "partial", "failed", "blocked"})

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----.*?"
            r"-----END(?: [A-Z0-9]+)* PRIVATE KEY-----",
            re.DOTALL,
        ),
        "<redacted-private-key>",
    ),
    (
        re.compile(
            r"(?im)\b(authorization|cookie)\b(?!\s*[:=]\s*<redacted>)(\s*[:=]\s*)[^\r\n]+"
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer <redacted>"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"
            r"client[_-]?secret|password|passwd|private[_-]?key|signature|webhook|open[_-]?id|"
            r"chat[_-]?id)\b(?![\"']?\s*[:=]\s*[\"']?<redacted>)([\"']?\s*[:=]\s*)"
            r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
        ),
        r"\1\2<redacted>",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "<redacted-openai-key>"),
    (re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "<redacted-github-token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted-aws-access-key>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"), "<redacted-jwt>"),
    (
        re.compile(r"(?i)https://[^\s]+/(?:webhook|hook)/[^\s]+"),
        "<redacted-webhook-url>",
    ),
    (
        re.compile(r"(?i)([?&](?:api[_-]?key|token|secret|signature|auth)=)[^&#\s]+"),
        r"\1<redacted>",
    ),
)


FinalizeError = TaskHistoryError


@dataclass(frozen=True)
class TaskWrite:
    payload: dict[str, Any]
    path: Path


@dataclass
class TaskLearningBatch:
    """Compensating transaction for one logical learning write batch."""

    writes: tuple[TaskWrite, ...]
    _store: Any
    _changes: tuple[tuple[Path, dict[str, Any], dict[str, Any]], ...]
    _closed: bool = False

    def commit(self) -> None:
        self._closed = True

    def rollback(self) -> None:
        if self._closed:
            return
        self._store._rollback_learning_batch(self._changes)
        self._closed = True


def _timezone() -> ZoneInfo:
    value = os.environ.get("AGENT_TZ") or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_TIMEZONE)


def _now() -> datetime:
    return datetime.now(_timezone())


def _now_iso() -> str:
    return _now().isoformat(timespec="seconds")


def _new_task_id(now: datetime) -> str:
    return f"task-{now.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"


def redact_text(value: object) -> tuple[str, int]:
    """Preserve task text verbatim except deterministic credential redaction."""
    text = "" if value is None else str(value)
    count = 0
    for pattern, replacement in SECRET_PATTERNS:
        text, hits = pattern.subn(replacement, text)
        count += hits
    return text, count


def _redacted_required(value: object, *, label: str) -> tuple[str, int]:
    text, count = redact_text(value)
    if not text.strip():
        raise FinalizeError(f"{label} is required")
    return text, count


def _redacted_items(values: list[str] | None) -> tuple[list[str], int]:
    items: list[str] = []
    total = 0
    for value in values or []:
        text, count = redact_text(value)
        if text.strip():
            items.append(text)
            total += count
    return items, total


def _redact_value(value: Any) -> tuple[Any, int]:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        rows: list[Any] = []
        total = 0
        for item in value:
            clean, count = _redact_value(item)
            rows.append(clean)
            total += count
        return rows, total
    if isinstance(value, dict):
        row: dict[str, Any] = {}
        total = 0
        for key, item in value.items():
            clean_key, key_count = redact_text(key)
            clean_item, item_count = _redact_value(item)
            row[clean_key] = clean_item
            total += key_count + item_count
        return row, total
    if value is None or isinstance(value, (bool, int, float)):
        return value, 0
    return redact_text(value)


def _parse_json_objects(values: list[str] | None, *, label: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index, raw in enumerate(values or [], start=1):
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FinalizeError(f"{label}[{index}] is not valid JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise FinalizeError(f"{label}[{index}] must be a JSON object")
        rows.append(item)
    return rows


def parse_attempts(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="attempt")


def parse_git_repositories(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="git_evidence")


def parse_decisions(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="decision")


def parse_contracts(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="contract")


def parse_acceptance_criteria(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="acceptance")


def parse_routing_entries(values: list[str] | None) -> list[dict[str, Any]]:
    return _parse_json_objects(values, label="routing")


def parse_extensions(values: list[str] | None) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for item in _parse_json_objects(values, label="extension"):
        overlap = sorted(set(merged) & set(item))
        if overlap:
            raise FinalizeError(f"duplicate extension key(s): {', '.join(overlap)}")
        merged.update(item)
    return merged


def _optional_step_segment(value: object, *, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise FinalizeError(f"{label} must be a non-empty stable identifier")
    try:
        return safe_segment(value.strip(), label=label)
    except TaskHistoryError as exc:
        raise FinalizeError(str(exc)) from exc


def parse_skill_steps(values: list[str]) -> list[dict[str, Any]]:
    if not values:
        raise FinalizeError("at least one --step-json is required")
    steps: list[dict[str, Any]] = []
    for index, raw in enumerate(values, start=1):
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FinalizeError(f"step {index} is not valid JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise FinalizeError(f"step {index} must be a JSON object")
        unknown = sorted(set(item) - STEP_FIELDS)
        if unknown:
            raise FinalizeError(
                f"step {index} contains unknown field(s): {', '.join(unknown)}"
            )
        row: dict[str, Any] = {"sequence": index}
        for key in ("skill", "why", "what", "how", "result"):
            value = item.get(key)
            if not isinstance(value, str) or not value.strip():
                raise FinalizeError(f"step {index}.{key} is required")
            row[key] = value
        status = str(item.get("status") or "completed").strip()
        if status not in {"completed", "partial", "failed", "skipped"}:
            raise FinalizeError(f"step {index}.status is invalid: {status}")
        row["status"] = status
        for key in ("stage", "failure_code"):
            normalized = _optional_step_segment(
                item.get(key),
                label=f"step {index}.{key}",
            )
            if normalized is not None:
                row[key] = normalized
        steps.append(row)
    return steps


def _owner_result_strings(receipt: dict[str, Any], key: str) -> list[str]:
    value = receipt.get(key, [])
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise FinalizeError(f"owner result {key} must be a string array")
    return [item.strip() for item in value]


def normalize_owner_result_receipt(receipt: object) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        raise FinalizeError("WB_OWNER_RESULT_V1 receipt must be an object")
    missing = sorted(OWNER_RESULT_REQUIRED_FIELDS - set(receipt))
    unknown = sorted(
        set(receipt) - OWNER_RESULT_REQUIRED_FIELDS - OWNER_RESULT_OPTIONAL_FIELDS
    )
    if missing or unknown:
        details = []
        if missing:
            details.append("missing=" + ",".join(missing))
        if unknown:
            details.append("unknown=" + ",".join(unknown))
        raise FinalizeError("WB_OWNER_RESULT_V1 fields are invalid: " + "; ".join(details))
    if receipt.get("schema_version") != 1:
        raise FinalizeError("WB_OWNER_RESULT_V1 schema_version must be 1")
    owner = safe_segment(str(receipt.get("owner") or ""), label="owner")
    project_id = safe_segment(
        str(receipt.get("project_id") or ""), label="project_id"
    )
    status = str(receipt.get("status") or "")
    if status not in OWNER_RESULT_STATUSES:
        raise FinalizeError(f"WB_OWNER_RESULT_V1 status is invalid: {status}")
    inputs = _owner_result_strings(receipt, "inputs")
    if not inputs:
        raise FinalizeError("WB_OWNER_RESULT_V1 inputs must not be empty")
    for key in ("title", "goal", "summary"):
        if not isinstance(receipt.get(key), str) or not str(receipt[key]).strip():
            raise FinalizeError(f"WB_OWNER_RESULT_V1 {key} must be non-empty")
    authorization_scope = str(receipt.get("authorization_scope") or "unknown")
    if authorization_scope not in AUTHORIZATION_SCOPES:
        raise FinalizeError("WB_OWNER_RESULT_V1 authorization_scope is invalid")
    steps = receipt.get("steps")
    if steps is not None and (not isinstance(steps, list) or not steps):
        raise FinalizeError("WB_OWNER_RESULT_V1 steps must be a non-empty object array")
    if steps is not None and not all(isinstance(item, dict) for item in steps):
        raise FinalizeError("WB_OWNER_RESULT_V1 steps must be a non-empty object array")
    routing_entries = receipt.get("routing_entries", [])
    if not isinstance(routing_entries, list):
        raise FinalizeError("WB_OWNER_RESULT_V1 routing_entries must be an object array")
    routing_entries = _normalize_routing_entries(
        routing_entries, expected_project_id=None if project_id == "global" else project_id
    )
    stage = _optional_step_segment(receipt.get("stage"), label="owner result stage")
    failure_code = _optional_step_segment(
        receipt.get("failure_code"), label="owner result failure_code"
    )
    if steps is None:
        step_status = {
            "success": "completed",
            "partial": "partial",
            "failed": "failed",
            "blocked": "failed",
        }[status]
        default_failure_code = (
            None if status == "success" else f"owner_result_{status}"
        )
        step: dict[str, Any] = {
            "skill": owner,
            "why": "完成路由给当前 owner 的用户目标",
            "what": str(receipt["goal"]).strip(),
            "how": f"按照 {owner} contract 执行并回读结果",
            "status": step_status,
            "result": str(receipt["summary"]).strip(),
        }
        if stage:
            step["stage"] = stage
        if failure_code or default_failure_code:
            step["failure_code"] = failure_code or default_failure_code
        steps = [step]
    validations = _owner_result_strings(receipt, "validations")
    validation_receipt = receipt.get("validation_receipt")
    if validation_receipt is not None:
        if (
            not isinstance(validation_receipt, dict)
            or validation_receipt.get("schema_version") != 1
            or validation_receipt.get("contract") != "WB_VALIDATION_RECEIPT_V1"
            or validation_receipt.get("status") not in {"passed", "failed"}
            or not isinstance(validation_receipt.get("receipt_id"), str)
        ):
            raise FinalizeError("validation_receipt is not WB_VALIDATION_RECEIPT_V1")
        if status == "success" and validation_receipt["status"] != "passed":
            raise FinalizeError("success owner result cannot reference failed validation")
        results = validation_receipt.get("results") or []
        if not isinstance(results, list):
            raise FinalizeError("validation_receipt.results must be an array")
        passed = sum(
            1
            for item in results
            if isinstance(item, dict) and item.get("status") == "passed"
        )
        validations.append(
            "validation-selector "
            f"{validation_receipt['status']} ({passed}/{len(results)} checks; "
            f"receipt={validation_receipt['receipt_id']})"
        )
    return {
        "project_id": project_id,
        "title": str(receipt["title"]).strip(),
        "goal": str(receipt["goal"]).strip(),
        "original_inputs": inputs,
        "routing_entries": routing_entries,
        "authorization_scope": authorization_scope,
        "steps": steps,
        "assessment": status,
        "assessment_summary": str(receipt["summary"]).strip(),
        "result_summary": str(receipt["summary"]).strip(),
        "artifacts": _owner_result_strings(receipt, "artifacts"),
        "changed_files": _owner_result_strings(receipt, "changed_files"),
        "validations": validations,
        "risks": _owner_result_strings(receipt, "risks"),
        "next_steps": _owner_result_strings(receipt, "next_steps"),
        "feedback_mode": "not-needed" if status == "success" else "request",
        "feedback_reason": (
            "owner result receipt records verified success"
            if status == "success"
            else "owner result receipt has an unresolved outcome"
        ),
        "task_type": str(receipt.get("task_type") or "owner-result"),
        "tags": _owner_result_strings(receipt, "tags"),
        "cwd": str(receipt.get("cwd") or ""),
    }


def load_owner_result_receipt(path: str | Path) -> dict[str, Any]:
    source = Path(path).expanduser().resolve(strict=True)
    if source.stat().st_size > 256 * 1024:
        raise FinalizeError("WB_OWNER_RESULT_V1 receipt exceeds 256 KiB")
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise FinalizeError(f"WB_OWNER_RESULT_V1 receipt is invalid JSON: {exc}") from exc
    normalize_owner_result_receipt(payload)
    return payload


def _client_request_ids_from_inputs(inputs: list[str]) -> set[str]:
    request_ids: set[str] = set()
    for raw in inputs:
        _, routing = decode_routed_content(raw)
        if not isinstance(routing, dict):
            continue
        request_id = str(routing.get("client_request_id") or "").strip()
        if request_id:
            if CLIENT_REQUEST_ID_RE.fullmatch(request_id) is None:
                raise FinalizeError("routing client_request_id is invalid")
            request_ids.add(request_id)
    return request_ids


def _require_feedback_followup(
    *,
    assessment: str,
    feedback_mode: str,
    feedback_reason: str,
) -> tuple[str, str]:
    if feedback_mode == "received":
        return feedback_mode, feedback_reason
    if assessment == "success":
        if feedback_mode == "request":
            return (
                "not-needed",
                "Agent 已依据完成证据判定 success；默认闭环，用户后续补充问题时再更新有效结果。",
            )
        return feedback_mode, feedback_reason
    if feedback_mode == "not-needed":
        return (
            "request",
            f"自动调整为待确认：{feedback_reason}",
        )
    return feedback_mode, feedback_reason


def _resolve_project(value: str | None) -> str:
    explicit = (value or "").strip()
    if explicit == "global":
        return "global"
    if explicit:
        project_scope.get_project(explicit)
        return explicit
    return project_scope.resolve_project(require=False) or "global"


def _relative_or_absolute(path: Path) -> str:
    try:
        return display_path(path)
    except ValueError:
        return str(path)


def _portable_cwd(value: str | None) -> tuple[str, str, int]:
    path = Path(value or os.getcwd()).expanduser().resolve(strict=False)
    displayed = display_path(path)
    kind = "workspace_relative"
    if Path(displayed).is_absolute():
        home = Path.home().resolve(strict=False)
        try:
            displayed = f"~/{path.relative_to(home).as_posix()}"
            kind = "home_relative"
        except ValueError:
            kind = "external_absolute"
    text, redactions = redact_text(displayed)
    return text, kind, redactions


def _task_summary(record: dict[str, Any]) -> dict[str, Any]:
    return TaskRecordCodec.normalize(record)


def _review_cohort(record: dict[str, Any]) -> str:
    classification = record.get("classification") or {}
    if "historical-backfill" in (classification.get("tags") or []):
        return "historical_backfill"
    evidence = record.get("evidence_quality") or {}
    if evidence.get("source") == "native":
        return "current_native"
    return "other"


def _review_evidence_window(records: list[dict[str, Any]]) -> dict[str, str | None]:
    timestamps = [
        str(record.get("created_at"))
        for record in records
        if record.get("created_at")
    ]
    timestamps.sort(key=datetime.fromisoformat)
    return {
        "created_at_min": timestamps[0] if timestamps else None,
        "created_at_max": timestamps[-1] if timestamps else None,
    }


def _review_cohort_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    counts: dict[str, Counter[str]] = {
        "agent_assessment": Counter(),
        "effective_outcome": Counter(),
        "lifecycle": Counter(),
        "evidence_source": Counter(),
        "input_completeness": Counter(),
        "expectation_status": Counter(),
        "authorization_scope": Counter(),
        "routing_status": Counter(),
        "feedback_status": Counter(),
    }
    coverage = Counter()
    for record in records:
        feedback = record.get("user_feedback") or {}
        evidence = record.get("evidence_quality") or {}
        expectation = record.get("expectation") or {}
        expectation_assessment = expectation.get("assessment") or {}
        routing = record.get("routing_trace") or {}
        counts["agent_assessment"][
            str((record.get("agent_assessment") or {}).get("status") or "unknown")
        ] += 1
        counts["effective_outcome"][TaskRecordCodec.effective_outcome(record)] += 1
        counts["lifecycle"][str(record.get("lifecycle_status") or "unknown")] += 1
        counts["evidence_source"][str(evidence.get("source") or "unknown")] += 1
        counts["input_completeness"][
            str(evidence.get("input_completeness") or "unknown")
        ] += 1
        counts["expectation_status"][
            str(expectation_assessment.get("status") or "unknown")
        ] += 1
        counts["authorization_scope"][
            str(expectation.get("authorization_scope") or "unknown")
        ] += 1
        counts["routing_status"][str(routing.get("status") or "unknown")] += 1
        counts["feedback_status"][str(feedback.get("status") or "unknown")] += 1
        if expectation.get("acceptance_criteria"):
            coverage["with_acceptance_criteria"] += 1
        if routing.get("status") == "recorded":
            coverage["with_routing_trace"] += 1
        if feedback.get("status") == "received":
            coverage["with_user_feedback"] += 1
    return {
        "task_count": len(records),
        "evidence_window": _review_evidence_window(records),
        "counts": {
            key: dict(sorted(counter.items()))
            for key, counter in counts.items()
        },
        "coverage": dict(sorted(coverage.items())),
    }


def _finalization_coverage(
    records: list[dict[str, Any]],
    terminal_receipts: dict[str, Any] | None,
) -> dict[str, Any]:
    if not isinstance(terminal_receipts, dict) or terminal_receipts.get("status") != "available":
        reason = (
            terminal_receipts.get("reason")
            if isinstance(terminal_receipts, dict)
            else "terminal receipt source was not supplied"
        )
        return {
            "source": (
                terminal_receipts.get("source")
                if isinstance(terminal_receipts, dict)
                else None
            ),
            "persisted_task_record_count": len(records),
            "matched_task_record_count": None,
            "eligible_terminal_count": None,
            "matched_terminal_count": None,
            "missing_terminal_count": None,
            "coverage_rate": None,
            "status": "denominator_unavailable",
            "reason": reason,
        }
    receipts = [
        item
        for item in terminal_receipts.get("receipts") or []
        if isinstance(item, dict) and item.get("client_request_id")
    ]
    terminal_ids = {str(item["client_request_id"]) for item in receipts}
    record_ids: set[str] = set()
    matched_task_records = 0
    for record in records:
        current_ids = {
            str(entry["client_request_id"])
            for entry in (record.get("routing_trace") or {}).get("entries") or []
            if isinstance(entry, dict) and entry.get("client_request_id")
        }
        record_ids.update(current_ids)
        if current_ids & terminal_ids:
            matched_task_records += 1
    matched_ids = terminal_ids & record_ids
    eligible = len(terminal_ids)
    matched = len(matched_ids)
    if eligible == 0:
        status = "no_eligible_terminal_receipts"
        rate = None
        reason = "No terminal Workbench direct-owner request exists in this window."
    else:
        status = "complete" if matched == eligible else "partial"
        rate = round(matched / eligible, 4)
        reason = None
    return {
        "source": terminal_receipts.get("source"),
        "persisted_task_record_count": len(records),
        "matched_task_record_count": matched_task_records,
        "eligible_terminal_count": eligible,
        "matched_terminal_count": matched,
        "missing_terminal_count": eligible - matched,
        "coverage_rate": rate,
        "status": status,
        "reason": reason,
    }


def _expectation_status_for_assessment(assessment: str) -> str:
    return {
        "success": "met",
        "partial": "partial",
        "failed": "not_met",
        "blocked": "unknown",
        "unknown": "unknown",
    }[assessment]


def _optional_route_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _route_target(value: object, *, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
    source = value if isinstance(value, dict) else fallback or {}
    return {
        "skill": _optional_route_text(source.get("skill")),
        "mode": _optional_route_text(source.get("mode")),
        "workflow": _optional_route_text(source.get("workflow")),
    }


def _route_handoff(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    skill = _optional_route_text(value.get("skill"))
    if not skill:
        raise FinalizeError("routing pending_handoff.skill is required")
    return {
        "skill": skill,
        "mode": _optional_route_text(value.get("mode")),
        "workflow": _optional_route_text(value.get("workflow")),
        "gate": _optional_route_text(value.get("gate")),
        "reason": _optional_route_text(value.get("reason")),
    }


def _route_execution_grant(
    value: object,
    *,
    expected_project_id: str | None | object = ...,
) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        return normalize_execution_grant(
            value,
            expected_project_id=expected_project_id,
        )
    except ValueError as exc:
        raise FinalizeError(f"routing {exc}") from exc


def _normalize_routing_entries(
    values: list[dict[str, Any]],
    *,
    expected_project_id: str | None | object = ...,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, dict):
            raise FinalizeError("routing entry must be an object")
        if expected_project_id is not ... and "project_id" in raw:
            actual_project = raw["project_id"]
            if actual_project == "global":
                actual_project = None
            if actual_project != expected_project_id:
                raise FinalizeError("routing project_id does not match TaskRecord scope")
        marker = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        if marker in seen:
            continue
        seen.add(marker)
        decision = str(raw.get("decision") or "").strip()
        if decision not in {"direct", "chat"}:
            raise FinalizeError(f"routing decision is invalid: {decision or '<empty>'}")
        match_type = str(raw.get("match_type") or "").strip()
        if not match_type:
            raise FinalizeError("routing match_type is required")
        router_source = str(raw.get("router_source") or "").strip()
        if not router_source:
            if match_type.startswith("explicit-"):
                router_source = "explicit"
            elif match_type.startswith("exact-"):
                router_source = "exact"
            else:
                router_source = "deterministic"
        scores: dict[str, float | None] = {}
        for key in ("confidence", "margin"):
            value = raw.get(key)
            if value is None:
                scores[key] = None
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise FinalizeError(f"routing {key} must be numeric")
            score = float(value)
            if not 0 <= score <= 1:
                raise FinalizeError(f"routing {key} must be within 0..1")
            scores[key] = round(score, 6)
        target = _route_target(raw.get("target"), fallback=raw)
        if not target["skill"]:
            raise FinalizeError("routing target skill is required")
        active_owner = (
            _route_target(raw.get("active_owner"))
            if isinstance(raw.get("active_owner"), dict)
            else None
        )
        for key in ("missing_context", "reason_codes"):
            value = raw.get(key) or []
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise FinalizeError(f"routing {key} must be a string list")
        row: dict[str, Any] = {
                "sequence": len(normalized) + 1,
                "decision": decision,
                "target": target,
                "route_id": _optional_route_text(raw.get("route_id")),
                "match_type": match_type,
                "router_source": router_source,
                "confidence": scores["confidence"],
                "margin": scores["margin"],
                "complexity": _optional_route_text(raw.get("complexity")),
                "interaction_mode": _optional_route_text(raw.get("interaction_mode")),
                "execution_grant": _route_execution_grant(
                    raw.get("execution_grant"),
                    expected_project_id=expected_project_id,
                ),
                "active_owner": active_owner,
                "pending_handoff": _route_handoff(raw.get("pending_handoff")),
                "clarification_question": _optional_route_text(
                    raw.get("clarification_question")
                ),
                "missing_context": list(raw.get("missing_context") or []),
                "reason_codes": list(raw.get("reason_codes") or []),
            }
        client_request_id = _optional_route_text(raw.get("client_request_id"))
        if client_request_id is not None:
            if CLIENT_REQUEST_ID_RE.fullmatch(client_request_id) is None:
                raise FinalizeError("routing client_request_id is invalid")
            row["client_request_id"] = client_request_id
        intent_family = _optional_route_text(raw.get("intent_family"))
        if intent_family is not None:
            if intent_family not in {"ask", "design", "work", "operate", "deliver", "learn"}:
                raise FinalizeError("routing intent_family is invalid")
            row["intent_family"] = intent_family
        normalized.append(row)
    return normalized


def _final_route_owner(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    for entry in reversed(entries):
        target = entry.get("target")
        if isinstance(target, dict) and target.get("skill"):
            return dict(target)
        active_owner = entry.get("active_owner")
        if isinstance(active_owner, dict) and active_owner.get("skill"):
            return dict(active_owner)
    return None


class TaskHistoryStore:
    """Canonical local store for sn-finalize task records."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        lock_root: Path | str | None = None,
        repository_root: Path | str = WB_ROOT,
        check_git_dirty: bool | None = None,
    ) -> None:
        if root is None:
            root = workspace_paths.resolve_workspace_dir("sn-finalize").path
            if lock_root is None:
                lock_root = workspace_paths.resolve_workspace_dir(
                    "sn-finalize",
                    bucket="repo_runs_owner",
                    leaf="state",
                ).path
        self.storage = TaskRecordStore(root, lock_root=lock_root)
        self.root = self.storage.root
        self.lock_path = self.storage.lock_path
        self.repository_root = Path(repository_root).expanduser().resolve(strict=False)
        if check_git_dirty is None:
            try:
                self.root.relative_to(self.repository_root)
            except ValueError:
                check_git_dirty = False
            else:
                check_git_dirty = True
        self.check_git_dirty = check_git_dirty

    def locked(self):
        return self.storage.locked()

    def _atomic_write(self, path: Path, payload: dict[str, Any]) -> None:
        self.storage.atomic_write(path, payload)

    def _read_json(self, path: Path) -> dict[str, Any]:
        return self.storage.read_json(path)

    @staticmethod
    def _without_learning_owner_fields(payload: dict[str, Any]) -> dict[str, Any]:
        normalized = json.loads(json.dumps(payload, ensure_ascii=False))
        normalized.pop("updated_at", None)
        learning = normalized.get("learning_signal")
        if isinstance(learning, dict):
            learning["candidate_refs"] = []
        extensions = normalized.get("extensions")
        if isinstance(extensions, dict):
            extensions.pop("wb_learning", None)
        return normalized

    def _reject_non_learning_dirty(self, path: Path) -> None:
        if not self.check_git_dirty:
            return
        try:
            relative = path.resolve(strict=False).relative_to(self.repository_root)
        except ValueError as exc:
            raise FinalizeError("TaskRecord path is outside repository root") from exc
        status = subprocess.run(
            ["git", "status", "--porcelain=v1", "--", relative.as_posix()],
            cwd=self.repository_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if status.returncode != 0:
            raise FinalizeError(
                f"unable to inspect TaskRecord Git state: {status.stderr.strip()}"
            )
        rows = [row for row in status.stdout.splitlines() if row.strip()]
        if not rows or all(row.startswith("?? ") for row in rows):
            return
        baseline = subprocess.run(
            ["git", "show", f"HEAD:{relative.as_posix()}"],
            cwd=self.repository_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if baseline.returncode != 0:
            raise FinalizeError(
                f"TaskRecord has pre-existing uncommitted changes: {relative.as_posix()}"
            )
        try:
            baseline_payload = json.loads(baseline.stdout)
            current_payload = self._read_json(path)
        except json.JSONDecodeError as exc:
            raise FinalizeError(
                f"TaskRecord Git baseline is invalid JSON: {relative.as_posix()}"
            ) from exc
        if self._without_learning_owner_fields(
            baseline_payload
        ) != self._without_learning_owner_fields(current_payload):
            raise FinalizeError(
                f"TaskRecord has pre-existing non-learning changes: {relative.as_posix()}"
            )

    def _task_path(self, *, project_id: str, task_id: str, date_text: str) -> Path:
        return self.storage.task_path(project_id=project_id, task_id=task_id, date_text=date_text)

    @business_entry("sn-finalize", "record")
    def record_owner_result(
        self,
        receipt: dict[str, Any],
    ) -> tuple[TaskWrite, bool]:
        values = normalize_owner_result_receipt(receipt)
        request_ids = _client_request_ids_from_inputs(values["original_inputs"])
        request_ids.update(
            entry["client_request_id"] for entry in values["routing_entries"]
            if entry.get("client_request_id")
        )
        if request_ids:
            matches: list[dict[str, Any]] = []
            for record in self.iter_tasks(project_id=values["project_id"]):
                existing_ids = {
                    str(entry["client_request_id"])
                    for entry in (record.get("routing_trace") or {}).get("entries") or []
                    if isinstance(entry, dict) and entry.get("client_request_id")
                }
                if request_ids & existing_ids:
                    matches.append(record)
            if len(matches) > 1:
                raise FinalizeError(
                    "client_request_id is linked to multiple TaskRecords"
                )
            if matches:
                payload = matches[0]
                return (
                    TaskWrite(
                        payload=payload,
                        path=self._find_task_path(str(payload["task_id"])),
                    ),
                    True,
                )
        return self.record(**values), False

    @business_entry("sn-finalize", "record")
    def record(
        self,
        *,
        project_id: str,
        title: str,
        goal: str,
        original_inputs: list[str],
        routed_inputs: list[str] | None = None,
        image_understandings: list[str] | None = None,
        expectation_summary: str | None = None,
        expectation_source: str = "derived_from_goal",
        acceptance_criteria: list[dict[str, Any]] | None = None,
        expected_artifacts: list[str] | None = None,
        authorization_scope: str = "unknown",
        expectation_status: str | None = None,
        expectation_assessment_summary: str | None = None,
        routing_entries: list[dict[str, Any]] | None = None,
        routing_status: str | None = None,
        steps: list[dict[str, Any]],
        assessment: str,
        assessment_summary: str,
        result_summary: str,
        artifacts: list[str] | None = None,
        changed_files: list[str] | None = None,
        validations: list[str] | None = None,
        risks: list[str] | None = None,
        next_steps: list[str] | None = None,
        feedback_mode: str,
        feedback_reason: str,
        feedback_question: str = DEFAULT_FEEDBACK_QUESTION,
        user_completion: str = "unknown",
        user_satisfaction: str = "unknown",
        user_routing_quality: str = "unknown",
        user_expected_skill: str | None = None,
        feedback_comment: str = "",
        cwd: str | None = None,
        task_id: str | None = None,
        project_refs: list[str] | None = None,
        task_type: str = "task",
        tags: list[str] | None = None,
        parent_task_id: str | None = None,
        related_task_ids: list[str] | None = None,
        supersedes_task_ids: list[str] | None = None,
        attempts: list[dict[str, Any]] | None = None,
        learning_refs: list[str] | None = None,
        insight_refs: list[str] | None = None,
        extensions: dict[str, Any] | None = None,
        evidence_source: str = "native",
        input_completeness: str = "complete",
        evidence_notes: list[str] | None = None,
        git_status: str = "not_recorded",
        git_repositories: list[dict[str, Any]] | None = None,
        decisions: list[dict[str, Any]] | None = None,
        constraints: list[str] | None = None,
        contracts: list[dict[str, Any]] | None = None,
        occurred_at: datetime | None = None,
    ) -> TaskWrite:
        if assessment not in ASSESSMENTS:
            raise FinalizeError(f"invalid assessment: {assessment}")
        feedback_mode, feedback_reason = _require_feedback_followup(
            assessment=assessment,
            feedback_mode=feedback_mode,
            feedback_reason=feedback_reason,
        )
        if feedback_mode not in FEEDBACK_MODES:
            raise FinalizeError(f"invalid feedback mode: {feedback_mode}")
        if user_completion not in COMPLETION_VALUES:
            raise FinalizeError(f"invalid user completion: {user_completion}")
        if user_satisfaction not in SATISFACTION_VALUES:
            raise FinalizeError(f"invalid user satisfaction: {user_satisfaction}")
        if user_routing_quality not in ROUTING_QUALITY_VALUES:
            raise FinalizeError(f"invalid user routing quality: {user_routing_quality}")
        if expectation_source not in EXPECTATION_SOURCES:
            raise FinalizeError(f"invalid expectation source: {expectation_source}")
        if authorization_scope not in AUTHORIZATION_SCOPES:
            raise FinalizeError(f"invalid authorization scope: {authorization_scope}")
        expectation_status = expectation_status or _expectation_status_for_assessment(
            assessment
        )
        if expectation_status not in EXPECTATION_STATUSES:
            raise FinalizeError(f"invalid expectation status: {expectation_status}")
        if routing_status is not None and routing_status not in ROUTING_TRACE_STATUSES:
            raise FinalizeError(f"invalid routing status: {routing_status}")
        if not original_inputs and not routed_inputs and not image_understandings:
            raise FinalizeError("at least one text input or image understanding is required")
        if not steps:
            raise FinalizeError("at least one skill step is required")
        if (
            feedback_mode == "received"
            and user_completion == "unknown"
            and user_satisfaction == "unknown"
            and user_routing_quality == "unknown"
        ):
            raise FinalizeError(
                "received feedback requires completion, satisfaction or routing quality"
            )
        if feedback_mode != "received" and (
            user_completion != "unknown"
            or user_satisfaction != "unknown"
            or user_routing_quality != "unknown"
            or user_expected_skill is not None
        ):
            raise FinalizeError(
                "user completion/satisfaction/routing feedback requires feedback_mode=received"
            )
        if user_expected_skill is not None:
            user_expected_skill = safe_segment(
                user_expected_skill,
                label="user_expected_skill",
            )
            if user_routing_quality != "incorrect":
                raise FinalizeError(
                    "user_expected_skill requires user_routing_quality=incorrect"
                )
        if assessment == "unknown" and feedback_mode == "not-needed":
            raise FinalizeError("unknown assessment requires feedback request or received feedback")

        if occurred_at is not None and occurred_at.tzinfo is None:
            raise FinalizeError("occurred_at must include timezone information")
        now = occurred_at.astimezone(_timezone()) if occurred_at is not None else _now()
        now_iso = now.isoformat(timespec="seconds")
        actual_task_id = task_id or _new_task_id(now)
        if not TASK_ID_RE.fullmatch(actual_task_id):
            raise FinalizeError(f"invalid task_id: {actual_task_id}")
        safe_project = safe_segment(project_id, label="project_id")
        if safe_project != "global":
            project_scope.get_project(safe_project)
        scoped_projects: list[str] = [] if safe_project == "global" else [safe_project]
        for raw_project in project_refs or []:
            selected = safe_segment(raw_project, label="project_ref")
            project_scope.get_project(selected)
            if selected not in scoped_projects:
                scoped_projects.append(selected)
        if safe_project == "global" and scoped_projects:
            raise FinalizeError(
                "global task cannot declare project refs; "
                "global scope already covers the repository"
            )
        scope_kind = (
            "global"
            if not scoped_projects
            else "project"
            if len(scoped_projects) == 1
            else "multi_project"
        )
        clean_task_type = safe_segment(task_type, label="task_type")
        clean_tags, tag_redactions = _redacted_items(tags)
        clean_tags = list(dict.fromkeys(safe_segment(item, label="tag") for item in clean_tags))
        relation_lists: dict[str, list[str]] = {}
        for key, values in {
            "related_task_ids": related_task_ids,
            "supersedes_task_ids": supersedes_task_ids,
        }.items():
            relation_lists[key] = []
            for value in values or []:
                if not TASK_ID_RE.fullmatch(value):
                    raise FinalizeError(f"invalid {key}: {value}")
                if value not in relation_lists[key]:
                    relation_lists[key].append(value)
        if parent_task_id and not TASK_ID_RE.fullmatch(parent_task_id):
            raise FinalizeError(f"invalid parent_task_id: {parent_task_id}")
        title_text, title_redactions = _redacted_required(title, label="title")
        goal_text, goal_redactions = _redacted_required(goal, label="goal")
        expectation_text, expectation_redactions = _redacted_required(
            expectation_summary or goal_text,
            label="expectation_summary",
        )
        assessment_text, assessment_redactions = _redacted_required(
            assessment_summary, label="assessment_summary"
        )
        expectation_assessment_text, expectation_assessment_redactions = _redacted_required(
            expectation_assessment_summary or assessment_text,
            label="expectation_assessment_summary",
        )
        result_text, result_redactions = _redacted_required(result_summary, label="result_summary")
        reason_text, reason_redactions = _redacted_required(feedback_reason, label="feedback_reason")
        question_text, question_redactions = _redacted_required(feedback_question, label="feedback_question")
        comment_text, comment_redactions = redact_text(feedback_comment)
        cwd_text, cwd_kind, cwd_redactions = _portable_cwd(cwd)
        input_rows: list[dict[str, Any]] = []
        redaction_count = (
            title_redactions
            + goal_redactions
            + expectation_redactions
            + assessment_redactions
            + expectation_assessment_redactions
            + result_redactions
            + reason_redactions
            + question_redactions
            + comment_redactions
            + cwd_redactions
            + tag_redactions
        )
        extracted_routing: list[dict[str, Any]] = list(routing_entries or [])
        visible_inputs: list[str] = []
        for raw in original_inputs:
            visible, route = decode_routed_content(str(raw))
            visible_inputs.append(visible)
            if route is not None:
                extracted_routing.append(route)
        for raw in routed_inputs or []:
            visible, route = decode_routed_content(str(raw))
            if route is None:
                raise FinalizeError(
                    "routed_input must contain a valid WORKBENCH_ROUTE_V1 envelope"
                )
            visible_inputs.append(visible)
            extracted_routing.append(route)
        raw_inputs = [("text", raw) for raw in visible_inputs]
        raw_inputs.extend(("image_understanding", raw) for raw in image_understandings or [])
        for sequence, (kind, raw) in enumerate(raw_inputs, start=1):
            text, count = _redacted_required(raw, label=f"original_input[{sequence}]")
            input_rows.append(
                {
                    "sequence": sequence,
                    "kind": kind,
                    "text": text,
                    "redaction_applied": count > 0,
                }
            )
            redaction_count += count

        clean_acceptance, count = _redact_value(acceptance_criteria or [])
        redaction_count += count
        if not isinstance(clean_acceptance, list):
            raise FinalizeError("acceptance criteria must be a list")
        normalized_acceptance: list[dict[str, Any]] = []
        for index, raw_criterion in enumerate(clean_acceptance, start=1):
            if not isinstance(raw_criterion, dict):
                raise FinalizeError(f"acceptance[{index}] must be an object")
            summary, count = _redacted_required(
                raw_criterion.get("summary"),
                label=f"acceptance[{index}].summary",
            )
            redaction_count += count
            status = str(raw_criterion.get("status") or "not_evaluated")
            if status not in CRITERION_STATUSES:
                raise FinalizeError(f"acceptance[{index}].status is invalid: {status}")
            evidence_refs = raw_criterion.get("evidence_refs") or []
            if not isinstance(evidence_refs, list) or not all(
                isinstance(item, str) for item in evidence_refs
            ):
                raise FinalizeError(
                    f"acceptance[{index}].evidence_refs must be a string list"
                )
            normalized_acceptance.append(
                {
                    "summary": summary,
                    "status": status,
                    "evidence_refs": evidence_refs,
                }
            )
        clean_expected_artifacts, count = _redacted_items(expected_artifacts)
        redaction_count += count

        clean_routing, count = _redact_value(extracted_routing)
        redaction_count += count
        if not isinstance(clean_routing, list) or not all(
            isinstance(item, dict) for item in clean_routing
        ):
            raise FinalizeError("routing entries must be an object list")
        normalized_routing = _normalize_routing_entries(
            clean_routing,
            expected_project_id=(None if project_id == "global" else project_id),
        )
        if normalized_routing:
            if routing_status not in {None, "recorded"}:
                raise FinalizeError("routing entries require routing_status=recorded")
            actual_routing_status = "recorded"
        else:
            actual_routing_status = routing_status or "unavailable"
            if actual_routing_status == "recorded":
                raise FinalizeError("routing_status=recorded requires routing entries")
        final_route_owner = _final_route_owner(normalized_routing)

        clean_steps: list[dict[str, Any]] = []
        for sequence, raw_step in enumerate(steps, start=1):
            if not isinstance(raw_step, dict):
                raise FinalizeError(f"step[{sequence}] must be an object")
            unknown = sorted(set(raw_step) - STEP_FIELDS)
            if unknown:
                raise FinalizeError(
                    f"step[{sequence}] contains unknown field(s): {', '.join(unknown)}"
                )
            row: dict[str, Any] = {"sequence": sequence}
            for key in ("skill", "why", "what", "how"):
                text, count = _redacted_required(raw_step.get(key, ""), label=f"step[{sequence}].{key}")
                row[key] = text
                redaction_count += count
            status = str(raw_step.get("status") or "completed")
            if status not in {"completed", "partial", "failed", "skipped"}:
                raise FinalizeError(f"invalid step status: {status}")
            row["status"] = status
            row["result"], count = redact_text(raw_step.get("result") or "")
            redaction_count += count
            for key in ("stage", "failure_code"):
                normalized = _optional_step_segment(
                    raw_step.get(key),
                    label=f"step[{sequence}].{key}",
                )
                if normalized is not None:
                    row[key] = normalized
            clean_steps.append(row)

        redacted_results: dict[str, list[str]] = {}
        for key, values in {
            "artifacts": artifacts,
            "changed_files": changed_files,
            "validations": validations,
            "risks": risks,
            "next_steps": next_steps,
        }.items():
            redacted_results[key], count = _redacted_items(values)
            redaction_count += count
        result_lists: dict[str, list[dict[str, Any]]] = {
            "artifacts": [{"kind": "artifact", "ref": value} for value in redacted_results["artifacts"]],
            "changed_files": [{"path": value} for value in redacted_results["changed_files"]],
            "validations": [
                {"summary": value, "status": "reported"} for value in redacted_results["validations"]
            ],
            "risks": [{"summary": value} for value in redacted_results["risks"]],
            "next_steps": [{"summary": value} for value in redacted_results["next_steps"]],
        }

        raw_attempts = attempts or [
            {
                "status": assessment,
                "summary": assessment_text,
                "step_sequences": [item["sequence"] for item in clean_steps],
            }
        ]
        clean_attempts: list[dict[str, Any]] = []
        for sequence, raw_attempt in enumerate(raw_attempts, start=1):
            if not isinstance(raw_attempt, dict):
                raise FinalizeError(f"attempt[{sequence}] must be an object")
            attempt_status = str(raw_attempt.get("status") or "unknown")
            if attempt_status not in ASSESSMENTS:
                raise FinalizeError(f"attempt[{sequence}].status is invalid: {attempt_status}")
            attempt_summary, count = _redacted_required(
                raw_attempt.get("summary") or assessment_text,
                label=f"attempt[{sequence}].summary",
            )
            redaction_count += count
            step_sequences = raw_attempt.get("step_sequences")
            if step_sequences is None:
                step_sequences = [item["sequence"] for item in clean_steps]
            if not isinstance(step_sequences, list) or not all(
                isinstance(item, int) and not isinstance(item, bool) and 1 <= item <= len(clean_steps)
                for item in step_sequences
            ):
                raise FinalizeError(f"attempt[{sequence}].step_sequences is invalid")
            blockers, count = _redacted_items(raw_attempt.get("blockers") or [])
            redaction_count += count
            clean_attempts.append(
                {
                    "sequence": sequence,
                    "status": attempt_status,
                    "summary": attempt_summary,
                    "step_sequences": list(dict.fromkeys(step_sequences)),
                    "blockers": blockers,
                }
            )

        clean_learning_refs, count = _redacted_items(learning_refs)
        redaction_count += count
        clean_insight_refs, count = _redacted_items(insight_refs)
        redaction_count += count
        clean_evidence_notes, count = _redacted_items(evidence_notes)
        redaction_count += count
        clean_git_repositories, count = _redact_value(git_repositories or [])
        redaction_count += count
        if not isinstance(clean_git_repositories, list):
            raise FinalizeError("git repositories must be a list")
        normalized_repositories: list[dict[str, Any]] = []
        for raw_repo in clean_git_repositories:
            if not isinstance(raw_repo, dict):
                raise FinalizeError("each git repository must be an object")
            normalized_repositories.append(
                {
                    "repository": raw_repo.get("repository", "."),
                    "branch": raw_repo.get("branch"),
                    "base_commit": raw_repo.get("base_commit"),
                    "result_commits": list(raw_repo.get("result_commits") or []),
                    "related_commits": list(raw_repo.get("related_commits") or []),
                    "delivery": raw_repo.get("delivery", "unknown"),
                    "changed_paths": list(raw_repo.get("changed_paths") or []),
                }
            )
        if normalized_repositories:
            git_status = "recorded"
        clean_decisions, count = _redact_value(decisions or [])
        redaction_count += count
        if not isinstance(clean_decisions, list):
            raise FinalizeError("decisions must be a list")
        normalized_decisions: list[dict[str, Any]] = []
        for raw_decision in clean_decisions:
            if not isinstance(raw_decision, dict):
                raise FinalizeError("each decision must be an object")
            normalized_decisions.append(
                {
                    "summary": raw_decision.get("summary"),
                    "rationale": raw_decision.get("rationale"),
                    "alternatives": list(raw_decision.get("alternatives") or []),
                    "evidence_refs": list(raw_decision.get("evidence_refs") or []),
                }
            )
        clean_constraints, count = _redacted_items(constraints)
        redaction_count += count
        clean_contracts, count = _redact_value(contracts or [])
        redaction_count += count
        if not isinstance(clean_contracts, list):
            raise FinalizeError("contracts must be a list")
        normalized_contracts: list[dict[str, Any]] = []
        for raw_contract in clean_contracts:
            if not isinstance(raw_contract, dict):
                raise FinalizeError("each contract must be an object")
            normalized_contracts.append(
                {"ref": raw_contract.get("ref"), "summary": raw_contract.get("summary")}
            )
        clean_extensions, count = _redact_value(extensions or {})
        redaction_count += count
        if not isinstance(clean_extensions, dict):
            raise FinalizeError("extensions must be an object")

        feedback_status = {
            "request": "pending",
            "not-needed": "not_requested",
            "received": "received",
        }[feedback_mode]
        responses: list[dict[str, Any]] = []
        if feedback_mode == "received":
            responses.append(
                {
                    "completion": user_completion,
                    "satisfaction": user_satisfaction,
                    "routing_quality": user_routing_quality,
                    "expected_skill": user_expected_skill,
                    "comment": comment_text,
                    "recorded_at": now_iso,
                }
            )
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "task_id": actual_task_id,
            "project_id": safe_project,
            "scope": {
                "kind": scope_kind,
                "primary_project_id": None if safe_project == "global" else safe_project,
                "project_ids": scoped_projects,
            },
            "classification": {"task_type": clean_task_type, "tags": clean_tags},
            "relations": {
                "parent_task_id": parent_task_id,
                **relation_lists,
            },
            "title": title_text,
            "goal": goal_text,
            "expectation": {
                "summary": expectation_text,
                "source": expectation_source,
                "acceptance_criteria": normalized_acceptance,
                "expected_artifacts": [
                    {"summary": item} for item in clean_expected_artifacts
                ],
                "authorization_scope": authorization_scope,
                "assessment": {
                    "status": expectation_status,
                    "summary": expectation_assessment_text,
                },
            },
            "original_inputs": input_rows,
            "routing_trace": {
                "status": actual_routing_status,
                "entries": normalized_routing,
                "final_owner": final_route_owner,
            },
            "execution_process": {"steps": clean_steps, "attempts": clean_attempts},
            "agent_assessment": {"status": assessment, "summary": assessment_text},
            "execution_result": {"summary": result_text, **result_lists},
            "evidence_quality": {
                "source": evidence_source,
                "input_completeness": input_completeness,
                "validation": "recorded" if result_lists["validations"] else "not_recorded",
                "notes": clean_evidence_notes,
            },
            "git_evidence": {"status": git_status, "repositories": normalized_repositories},
            "decision_context": {
                "decisions": normalized_decisions,
                "constraints": [{"summary": item} for item in clean_constraints],
                "contracts": normalized_contracts,
            },
            "user_feedback": {
                "status": feedback_status,
                "reason": reason_text,
                "question": question_text if feedback_mode == "request" else None,
                "completion": user_completion,
                "satisfaction": user_satisfaction,
                "routing_quality": user_routing_quality,
                "expected_skill": user_expected_skill,
                "comment": comment_text,
                "responses": responses,
                "received_at": now_iso if feedback_mode == "received" else None,
            },
            "learning_signal": {
                **self._learning_signal(
                    assessment=assessment,
                    completion=user_completion,
                    satisfaction=user_satisfaction,
                    routing_quality=user_routing_quality,
                    expectation_status=expectation_status,
                    criterion_statuses=[
                        item["status"] for item in normalized_acceptance
                    ],
                ),
                "candidate_refs": clean_learning_refs,
                "insight_refs": clean_insight_refs,
            },
            "extensions": clean_extensions,
            "lifecycle_status": "pending_feedback" if feedback_mode == "request" else "closed",
            "provenance": {
                "recorder": "sn-finalize",
                "cwd": cwd_text,
                "cwd_kind": cwd_kind,
                "runtime_dependency": "none",
                "record_kind": "task_semantic_snapshot",
                "record_format": "workbench-task-record/v2",
            },
            "safety": {
                "redaction_applied": redaction_count > 0,
                "redaction_count": redaction_count,
                "contains_provider_transcript": False,
            },
            "created_at": now_iso,
            "finalized_at": now_iso,
            "updated_at": now_iso,
        }
        record_errors = TaskRecordCodec.validate(payload)
        if record_errors:
            raise FinalizeError(f"invalid TaskRecord V2: {'; '.join(record_errors)}")
        path = self._task_path(
            project_id=safe_project,
            task_id=actual_task_id,
            date_text=now.strftime("%Y-%m-%d"),
        )
        with self.locked():
            if path.exists():
                raise FinalizeError(f"task record already exists: {path}")
            self._atomic_write(path, payload)
        return TaskWrite(payload=payload, path=path)

    @staticmethod
    def _learning_signal(
        *,
        assessment: str,
        completion: str,
        satisfaction: str,
        routing_quality: str = "unknown",
        expectation_status: str = "unknown",
        criterion_statuses: list[str] | None = None,
    ) -> dict[str, Any]:
        reasons: list[str] = []
        if assessment != "success":
            reasons.append(f"agent_assessment:{assessment}")
        if completion in {"partial", "not_completed"}:
            reasons.append(f"user_completion:{completion}")
        if satisfaction in {"partial", "unsatisfied"}:
            reasons.append(f"user_satisfaction:{satisfaction}")
        if routing_quality == "incorrect":
            reasons.append("user_routing_quality:incorrect")
        if expectation_status in {"partial", "not_met"}:
            reasons.append(f"expectation_assessment:{expectation_status}")
        for status in sorted(set(criterion_statuses or [])):
            if status in {"partial", "not_met"}:
                reasons.append(f"acceptance_criterion:{status}")
        return {"needs_review": bool(reasons), "reasons": reasons}

    def _find_task_path(self, task_id: str) -> Path:
        return self.storage.find_task_path(task_id)

    @staticmethod
    def _repair_payload(record: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        if record.get("schema_version") != SCHEMA_VERSION:
            raise FinalizeError(
                f"repair only accepts TaskRecord V{SCHEMA_VERSION}: "
                f"{record.get('task_id') or '<unknown>'}"
            )
        payload = json.loads(json.dumps(record, ensure_ascii=False))
        changes: list[str] = []
        assessment = payload.get("agent_assessment")
        assessment = assessment if isinstance(assessment, dict) else {}
        assessment_status = str(assessment.get("status") or "unknown")
        assessment_summary = str(
            assessment.get("summary") or "现有记录没有可用的 Agent 评估摘要"
        )

        if not isinstance(payload.get("expectation"), dict):
            expectation_status = (
                _expectation_status_for_assessment(assessment_status)
                if assessment_status in ASSESSMENTS
                else "unknown"
            )
            payload["expectation"] = {
                "summary": str(payload.get("goal") or "现有记录没有可用的目标摘要"),
                "source": "derived_from_goal",
                "acceptance_criteria": [],
                "expected_artifacts": [],
                "authorization_scope": "unknown",
                "assessment": {
                    "status": expectation_status,
                    "summary": assessment_summary,
                },
            }
            changes.append("expectation_from_goal")

        if not isinstance(payload.get("routing_trace"), dict):
            payload["routing_trace"] = {
                "status": "unavailable",
                "entries": [],
                "final_owner": None,
            }
            changes.append("routing_unavailable")

        feedback = payload.get("user_feedback")
        if not isinstance(feedback, dict):
            raise FinalizeError(
                f"task record missing user_feedback: {payload.get('task_id')}"
            )
        if "routing_quality" not in feedback:
            feedback["routing_quality"] = "unknown"
            changes.append("feedback_routing_quality")
        if "expected_skill" not in feedback:
            feedback["expected_skill"] = None
            changes.append("feedback_expected_skill")
        responses = feedback.get("responses")
        if not isinstance(responses, list):
            raise FinalizeError(
                f"task record has invalid feedback responses: {payload.get('task_id')}"
            )
        response_changed = False
        for response in responses:
            if not isinstance(response, dict):
                raise FinalizeError(
                    f"task record has invalid feedback response: {payload.get('task_id')}"
                )
            if "routing_quality" not in response:
                response["routing_quality"] = "unknown"
                response_changed = True
            if "expected_skill" not in response:
                response["expected_skill"] = None
                response_changed = True
        if response_changed:
            changes.append("feedback_responses_routing")

        if (
            assessment_status == "success"
            and feedback.get("status") == "pending"
            and payload.get("lifecycle_status") == "pending_feedback"
        ):
            if responses or feedback.get("received_at"):
                raise FinalizeError(
                    f"cannot close success task with existing feedback responses: "
                    f"{payload.get('task_id')}"
                )
            feedback.update(
                {
                    "status": "not_requested",
                    "reason": (
                        "Agent 已依据完成证据判定 success；默认闭环，"
                        "用户后续补充问题时再更新有效结果。"
                    ),
                    "question": None,
                }
            )
            payload["lifecycle_status"] = "closed"
            changes.append("close_success_without_feedback")

        errors = TaskRecordCodec.validate(payload)
        if errors:
            raise FinalizeError(
                f"{payload.get('task_id')}: repair produced invalid TaskRecord V2: "
                + "; ".join(errors)
            )
        return payload, changes

    @business_entry("sn-finalize", "repair")
    def repair(self, *, write: bool = False) -> dict[str, Any]:
        def plan() -> tuple[
            list[tuple[Path, dict[str, Any], list[str]]],
            Counter[str],
            int,
        ]:
            paths = self.storage.task_paths()
            planned: list[tuple[Path, dict[str, Any], list[str]]] = []
            counts: Counter[str] = Counter()
            for path in paths:
                payload = self._read_json(path)
                normalized, changes = self._repair_payload(payload)
                if not changes:
                    continue
                planned.append((path, normalized, changes))
                counts.update(changes)
            return planned, counts, len(paths)

        if write:
            with self.locked():
                planned, counts, task_count = plan()
                for path, payload, _changes in planned:
                    self._atomic_write(path, payload)
        else:
            planned, counts, task_count = plan()
        return {
            "ok": True,
            "write": write,
            "task_count": task_count,
            "changed_count": len(planned),
            "changes": dict(sorted(counts.items())),
            "paths": [
                _relative_or_absolute(path)
                for path, _payload, _changes in planned
            ],
        }

    def _select_pending(
        self,
        *,
        task_id: str | None,
        project_id: str | None,
        cwd: str | None,
        items: list[dict[str, Any]],
    ) -> str:
        if task_id:
            return task_id
        items = list(items)
        if project_id:
            items = [item for item in items if item.get("project_id") == project_id]
        if cwd:
            portable_cwd, _, _ = _portable_cwd(cwd)
            exact = [item for item in items if item.get("cwd") == portable_cwd]
            if exact:
                items = exact
        if not items:
            raise FinalizeError("no pending sn-finalize task matches the current context")
        if len(items) > 1:
            ids = ", ".join(str(item.get("task_id")) for item in items)
            raise FinalizeError(f"multiple pending tasks match; pass --task-id: {ids}")
        return str(items[0]["task_id"])

    @business_entry("sn-finalize", "feedback")
    def record_feedback(
        self,
        *,
        completion: str,
        satisfaction: str,
        routing_quality: str = "unknown",
        expected_skill: str | None = None,
        comment: str,
        task_id: str | None = None,
        project_id: str | None = None,
        cwd: str | None = None,
    ) -> TaskWrite:
        if completion not in COMPLETION_VALUES:
            raise FinalizeError(f"invalid completion: {completion}")
        if satisfaction not in SATISFACTION_VALUES:
            raise FinalizeError(f"invalid satisfaction: {satisfaction}")
        if routing_quality not in ROUTING_QUALITY_VALUES:
            raise FinalizeError(f"invalid routing quality: {routing_quality}")
        if completion == "unknown" and satisfaction == "unknown" and routing_quality == "unknown":
            raise FinalizeError(
                "feedback requires completion, satisfaction or routing quality"
            )
        if expected_skill is not None:
            expected_skill = safe_segment(expected_skill, label="expected_skill")
            if routing_quality != "incorrect":
                raise FinalizeError(
                    "expected_skill requires routing_quality=incorrect"
                )
        now_iso = _now_iso()
        comment_text, redactions = redact_text(comment)
        with self.locked():
            pending = self.storage.derive_pending()
            selected_id = self._select_pending(
                task_id=task_id,
                project_id=project_id,
                cwd=cwd,
                items=pending,
            )
            path = self._find_task_path(selected_id)
            payload = self._read_json(path)
            if payload.get("schema_version") != SCHEMA_VERSION:
                raise FinalizeError(f"unsupported task record schema: {path}")
            feedback = payload.get("user_feedback")
            if not isinstance(feedback, dict):
                raise FinalizeError(f"task record missing user_feedback: {path}")
            responses = feedback.get("responses")
            if not isinstance(responses, list):
                responses = []
            responses.append(
                {
                    "completion": completion,
                    "satisfaction": satisfaction,
                    "routing_quality": routing_quality,
                    "expected_skill": expected_skill,
                    "comment": comment_text,
                    "recorded_at": now_iso,
                }
            )
            feedback.pop("resolution", None)
            feedback.update(
                {
                    "status": "received",
                    "question": None,
                    "completion": completion,
                    "satisfaction": satisfaction,
                    "routing_quality": routing_quality,
                    "expected_skill": expected_skill,
                    "comment": comment_text,
                    "responses": responses,
                    "received_at": now_iso,
                }
            )
            assessment = str((payload.get("agent_assessment") or {}).get("status") or "unknown")
            learning = dict(payload.get("learning_signal") or {})
            learning.update(
                self._learning_signal(
                    assessment=assessment,
                    completion=completion,
                    satisfaction=satisfaction,
                    routing_quality=routing_quality,
                    expectation_status=str(
                        ((payload.get("expectation") or {}).get("assessment") or {}).get(
                            "status"
                        )
                        or "unknown"
                    ),
                    criterion_statuses=[
                        str(item.get("status") or "not_evaluated")
                        for item in (payload.get("expectation") or {}).get(
                            "acceptance_criteria"
                        )
                        or []
                        if isinstance(item, dict)
                    ],
                )
            )
            learning.setdefault("candidate_refs", [])
            learning.setdefault("insight_refs", [])
            payload["learning_signal"] = learning
            payload["lifecycle_status"] = "closed"
            payload["updated_at"] = now_iso
            safety = payload.setdefault("safety", {})
            safety["redaction_count"] = int(safety.get("redaction_count") or 0) + redactions
            safety["redaction_applied"] = bool(safety["redaction_count"])
            record_errors = TaskRecordCodec.validate(payload)
            if record_errors:
                raise FinalizeError(f"invalid TaskRecord V2 after feedback: {'; '.join(record_errors)}")
            self._atomic_write(path, payload)
        return TaskWrite(payload=payload, path=path)

    @business_entry("sn-finalize", "resolve-pending")
    def resolve_pending(
        self,
        *,
        task_id: str,
        resolution_kind: str,
        resolved_by_task_id: str | None = None,
    ) -> TaskWrite:
        if not TASK_ID_RE.fullmatch(task_id):
            raise FinalizeError(f"invalid task_id: {task_id}")
        if resolution_kind not in PENDING_RESOLUTION_KINDS:
            raise FinalizeError(f"invalid pending resolution kind: {resolution_kind}")
        if resolved_by_task_id is not None and not TASK_ID_RE.fullmatch(
            resolved_by_task_id
        ):
            raise FinalizeError(
                f"invalid resolved_by_task_id: {resolved_by_task_id}"
            )
        if resolution_kind == "historical-backfill" and resolved_by_task_id:
            raise FinalizeError(
                "historical-backfill resolution must not specify resolved_by_task_id"
            )
        if resolution_kind == "resolved-by-followup" and not resolved_by_task_id:
            raise FinalizeError(
                "resolved-by-followup resolution requires resolved_by_task_id"
            )
        if task_id == resolved_by_task_id:
            raise FinalizeError("a pending task cannot resolve itself")

        with self.locked():
            path = self._find_task_path(task_id)
            payload = self._read_json(path)
            record_errors = TaskRecordCodec.validate(payload)
            if record_errors:
                raise FinalizeError(
                    f"invalid TaskRecord V2 before pending resolution: "
                    f"{'; '.join(record_errors)}"
                )
            feedback = payload.get("user_feedback") or {}
            normalized_kind = resolution_kind.replace("-", "_")
            canonical_resolver_id: str | None = None
            if resolution_kind == "resolved-by-followup":
                resolver_path = self._find_task_path(str(resolved_by_task_id))
                resolver = self._read_json(resolver_path)
                resolver_errors = TaskRecordCodec.validate(resolver)
                if resolver_errors:
                    raise FinalizeError(
                        f"invalid resolving TaskRecord V2: {'; '.join(resolver_errors)}"
                    )
                if (
                    resolver.get("lifecycle_status") != "closed"
                    or TaskRecordCodec.effective_outcome(resolver) != "success"
                ):
                    raise FinalizeError(
                        "resolved-by-followup requires a closed successful TaskRecord"
                    )
                canonical_resolver_id = str(resolver.get("task_id") or "")
                if canonical_resolver_id == payload.get("task_id"):
                    raise FinalizeError("a pending task cannot resolve itself")
            existing_resolution = {
                "kind": normalized_kind,
                "resolved_by_task_id": canonical_resolver_id,
            }
            if (
                payload.get("lifecycle_status") == "closed"
                and feedback.get("status") == "not_applicable"
                and feedback.get("resolution") == existing_resolution
            ):
                return TaskWrite(payload=payload, path=path)
            if (
                payload.get("lifecycle_status") != "pending_feedback"
                or feedback.get("status") != "pending"
            ):
                raise FinalizeError(
                    f"task is not waiting for feedback: {payload.get('task_id')}"
                )
            if feedback.get("responses") or feedback.get("received_at") is not None:
                raise FinalizeError(
                    "pending resolution cannot replace recorded user feedback"
                )

            if resolution_kind == "historical-backfill":
                tags = (payload.get("classification") or {}).get("tags") or []
                if "historical-backfill" not in tags:
                    raise FinalizeError(
                        "historical-backfill resolution requires historical-backfill tag"
                    )
                reason = (
                    "历史回填仅恢复已有执行证据，不将无法追溯的用户反馈作为当前待办。"
                )
            else:
                relations = payload.get("relations") or {}
                related_ids = list(relations.get("related_task_ids") or [])
                if canonical_resolver_id not in related_ids:
                    related_ids.append(canonical_resolver_id)
                relations["related_task_ids"] = related_ids
                payload["relations"] = relations
                reason = (
                    f"后续任务 {canonical_resolver_id} 已提供成功完成证据；"
                    "原任务评估保持不变，用户反馈仍为未知。"
                )

            resolution = {
                "kind": normalized_kind,
                "resolved_by_task_id": canonical_resolver_id,
            }
            feedback.update(
                {
                    "status": "not_applicable",
                    "reason": reason,
                    "question": None,
                    "completion": "unknown",
                    "satisfaction": "unknown",
                    "routing_quality": "unknown",
                    "expected_skill": None,
                    "comment": "",
                    "responses": [],
                    "received_at": None,
                    "resolution": resolution,
                }
            )
            payload["user_feedback"] = feedback
            payload["lifecycle_status"] = "closed"
            payload["updated_at"] = _now_iso()
            record_errors = TaskRecordCodec.validate(payload)
            if record_errors:
                raise FinalizeError(
                    f"invalid TaskRecord V2 after pending resolution: "
                    f"{'; '.join(record_errors)}"
                )
            self._atomic_write(path, payload)
        return TaskWrite(payload=payload, path=path)

    @business_entry("sn-finalize", "pending")
    def pending(self, *, project_id: str | None = None) -> list[dict[str, Any]]:
        items = self.storage.derive_pending()
        if project_id:
            items = [item for item in items if item.get("project_id") == project_id]
        return sorted(items, key=lambda item: str(item.get("created_at") or ""), reverse=True)

    @business_entry("sn-finalize", "show")
    def show(self, task_id: str) -> dict[str, Any]:
        payload = self._read_json(self._find_task_path(task_id))
        errors = TaskRecordCodec.validate(payload)
        if errors:
            raise FinalizeError(f"invalid TaskRecord V2: {'; '.join(errors)}")
        return payload

    def check_learning_writable(self, task_id: str) -> str:
        path = self._find_task_path(task_id)
        with self.locked():
            self._reject_non_learning_dirty(path)
            payload = self._read_json(path)
            errors = TaskRecordCodec.validate(payload)
            if errors:
                raise FinalizeError(
                    f"invalid TaskRecord V2 for learning write: {'; '.join(errors)}"
                )
        return _relative_or_absolute(path)

    @staticmethod
    def _copy_payload(payload: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(payload, ensure_ascii=False))

    def _validated_learning_payload(
        self,
        task_id: str,
        *,
        operation: str,
    ) -> tuple[Path, dict[str, Any]]:
        path = self._find_task_path(task_id)
        self._reject_non_learning_dirty(path)
        payload = self._read_json(path)
        errors = TaskRecordCodec.validate(payload)
        if errors:
            raise FinalizeError(
                f"invalid TaskRecord V2 before learning {operation}: "
                f"{'; '.join(errors)}"
            )
        return path, payload

    def _apply_compensating_learning_batch(
        self,
        changes: list[tuple[Path, dict[str, Any], dict[str, Any]]],
        *,
        operation: str,
    ) -> None:
        for path, expected, _target in changes:
            if self._read_json(path) != expected:
                raise FinalizeError(
                    f"TaskRecord changed before learning {operation}: "
                    f"{_relative_or_absolute(path)}"
                )
        attempted: list[tuple[Path, dict[str, Any], dict[str, Any]]] = []
        try:
            for path, expected, target in changes:
                attempted.append((path, expected, target))
                self._atomic_write(path, target)
                if self._read_json(path) != target:
                    raise FinalizeError(
                        f"TaskRecord readback mismatch after learning {operation}: "
                        f"{_relative_or_absolute(path)}"
                    )
        except BaseException as exc:
            rollback_errors: list[str] = []
            for path, expected, target in reversed(attempted):
                try:
                    current = self._read_json(path)
                    if current == expected:
                        continue
                    if current != target:
                        raise FinalizeError(
                            "TaskRecord changed during learning compensation"
                        )
                    self._atomic_write(path, expected)
                    if self._read_json(path) != expected:
                        raise FinalizeError(
                            "TaskRecord compensation readback mismatch"
                        )
                except BaseException as rollback_exc:
                    rollback_errors.append(
                        f"{_relative_or_absolute(path)}: {rollback_exc}"
                    )
            if rollback_errors:
                raise FinalizeError(
                    f"learning {operation} failed and compensation was incomplete: "
                    + "; ".join(rollback_errors)
                ) from exc
            raise

    def _rollback_learning_batch(
        self,
        changes: tuple[tuple[Path, dict[str, Any], dict[str, Any]], ...],
    ) -> None:
        if not changes:
            return
        with self.locked():
            self._apply_compensating_learning_batch(
                [
                    (path, after, before)
                    for path, before, after in changes
                ],
                operation="rollback",
            )

    @business_entry("sn-finalize", "link-learning")
    def link_learning_many(
        self,
        *,
        task_ids: list[str],
        candidate_id: str,
    ) -> TaskLearningBatch:
        if not LEARNING_CANDIDATE_RE.fullmatch(candidate_id):
            raise FinalizeError(f"invalid learning candidate_id: {candidate_id}")
        normalized_task_ids = sorted(set(task_ids))
        if not normalized_task_ids:
            raise FinalizeError("learning link batch requires at least one task_id")
        timestamp = _now_iso()
        with self.locked():
            plans: list[tuple[Path, dict[str, Any], dict[str, Any]]] = []
            writes: list[TaskWrite] = []
            for task_id in normalized_task_ids:
                path, before = self._validated_learning_payload(
                    task_id,
                    operation="link",
                )
                after = self._copy_payload(before)
                learning = dict(after.get("learning_signal") or {})
                refs = list(learning.get("candidate_refs") or [])
                if candidate_id not in refs:
                    refs.append(candidate_id)
                    learning["candidate_refs"] = sorted(set(refs))
                    after["learning_signal"] = learning
                    after["updated_at"] = timestamp
                    errors = TaskRecordCodec.validate(after)
                    if errors:
                        raise FinalizeError(
                            "invalid TaskRecord V2 after learning link: "
                            + "; ".join(errors)
                        )
                writes.append(TaskWrite(payload=after, path=path))
                if after != before:
                    plans.append((path, before, after))
            self._apply_compensating_learning_batch(
                plans,
                operation="link",
            )
        return TaskLearningBatch(
            writes=tuple(writes),
            _store=self,
            _changes=tuple(plans),
        )

    def link_learning(
        self,
        *,
        task_id: str,
        candidate_id: str,
    ) -> TaskWrite:
        batch = self.link_learning_many(
            task_ids=[task_id],
            candidate_id=candidate_id,
        )
        batch.commit()
        return batch.writes[0]

    @business_entry("sn-finalize", "resolve-learning")
    def resolve_learning_many(
        self,
        *,
        evidence: list[dict[str, str]],
        candidate_id: str,
        status: str,
        target_ref: str | None = None,
        resolved_at: str | None = None,
    ) -> TaskLearningBatch:
        if not evidence:
            raise FinalizeError(
                "learning resolution batch requires at least one evidence item"
            )
        if not LEARNING_CANDIDATE_RE.fullmatch(candidate_id):
            raise FinalizeError(f"invalid learning candidate_id: {candidate_id}")
        if status not in {"promoted", "rejected"}:
            raise FinalizeError(f"invalid learning resolution status: {status}")
        clean_target_ref: str | None
        if status == "promoted":
            clean_target_ref = str(target_ref or "").strip()
            if not is_portable_path(clean_target_ref):
                raise FinalizeError(
                    "promoted learning resolution requires a portable target_ref"
                )
            redacted, count = redact_text(clean_target_ref)
            if count or redacted != clean_target_ref:
                raise FinalizeError("learning target_ref contains sensitive text")
        else:
            if target_ref not in {None, ""}:
                raise FinalizeError(
                    "rejected learning resolution must not include target_ref"
                )
            clean_target_ref = None
        timestamp = resolved_at or _now_iso()
        try:
            parsed_at = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise FinalizeError("learning resolved_at must be ISO-8601") from exc
        if parsed_at.tzinfo is None:
            raise FinalizeError("learning resolved_at must include timezone")

        grouped: dict[str, set[str]] = {}
        seen_fingerprints: dict[str, str] = {}
        for index, item in enumerate(evidence):
            if not isinstance(item, dict) or set(item) != {
                "task_id",
                "fingerprint",
            }:
                raise FinalizeError(
                    f"learning resolution evidence[{index}] must contain "
                    "task_id and fingerprint"
                )
            task_id = str(item.get("task_id") or "")
            fingerprint = str(item.get("fingerprint") or "")
            if not TASK_ID_RE.fullmatch(task_id):
                raise FinalizeError(f"invalid task_id: {task_id}")
            if not LEARNING_FINGERPRINT_RE.fullmatch(fingerprint):
                raise FinalizeError(
                    f"invalid learning fingerprint: {fingerprint}"
                )
            previous_task = seen_fingerprints.setdefault(fingerprint, task_id)
            if previous_task != task_id:
                raise FinalizeError(
                    "one learning fingerprint cannot resolve multiple TaskRecords"
                )
            grouped.setdefault(task_id, set()).add(fingerprint)

        updated_at = _now_iso()
        with self.locked():
            plans: list[tuple[Path, dict[str, Any], dict[str, Any]]] = []
            writes: list[TaskWrite] = []
            for task_id in sorted(grouped):
                path, before = self._validated_learning_payload(
                    task_id,
                    operation="resolution",
                )
                after = self._copy_payload(before)
                learning = dict(after.get("learning_signal") or {})
                learning["candidate_refs"] = [
                    ref
                    for ref in learning.get("candidate_refs") or []
                    if ref != candidate_id
                ]
                after["learning_signal"] = learning
                extensions = dict(after.get("extensions") or {})
                wb_learning = dict(
                    extensions.get("wb_learning")
                    or {"schema_version": 1, "resolutions": []}
                )
                if wb_learning.get("schema_version") != 1:
                    raise FinalizeError(
                        "extensions.wb_learning.schema_version must be 1"
                    )
                rows = list(wb_learning.get("resolutions") or [])
                for fingerprint in sorted(grouped[task_id]):
                    row = {
                        "fingerprint": fingerprint,
                        "candidate_id": candidate_id,
                        "status": status,
                        "target_ref": clean_target_ref,
                        "resolved_at": timestamp,
                    }
                    rows = [
                        item
                        for item in rows
                        if not (
                            isinstance(item, dict)
                            and item.get("fingerprint") == fingerprint
                        )
                    ]
                    rows.append(row)
                rows.sort(key=lambda item: str(item.get("fingerprint") or ""))
                wb_learning["resolutions"] = rows
                extensions["wb_learning"] = wb_learning
                after["extensions"] = extensions
                if after != before:
                    after["updated_at"] = updated_at
                    errors = TaskRecordCodec.validate(after)
                    if errors:
                        raise FinalizeError(
                            "invalid TaskRecord V2 after learning resolution: "
                            + "; ".join(errors)
                        )
                writes.append(TaskWrite(payload=after, path=path))
                if after != before:
                    plans.append((path, before, after))
            self._apply_compensating_learning_batch(
                plans,
                operation="resolution",
            )
        return TaskLearningBatch(
            writes=tuple(writes),
            _store=self,
            _changes=tuple(plans),
        )

    def resolve_learning(
        self,
        *,
        task_id: str,
        fingerprint: str,
        candidate_id: str,
        status: str,
        target_ref: str | None = None,
        resolved_at: str | None = None,
    ) -> TaskWrite:
        batch = self.resolve_learning_many(
            evidence=[
                {
                    "task_id": task_id,
                    "fingerprint": fingerprint,
                }
            ],
            candidate_id=candidate_id,
            status=status,
            target_ref=target_ref,
            resolved_at=resolved_at,
        )
        batch.commit()
        return batch.writes[0]

    @business_entry("sn-finalize", "list-learning-resolutions")
    def list_learning_resolutions(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        sources: list[str] = []
        seen: dict[str, dict[str, Any]] = {}
        task_count = 0
        for path in self.storage.task_paths():
            task_count += 1
            payload = self._read_json(path)
            errors = TaskRecordCodec.validate(payload)
            if errors:
                raise FinalizeError(
                    f"{path}: invalid TaskRecord V2: {'; '.join(errors)}"
                )
            wb_learning = (payload.get("extensions") or {}).get("wb_learning")
            if not isinstance(wb_learning, dict):
                continue
            task_rows = wb_learning.get("resolutions") or []
            if task_rows:
                sources.append(_relative_or_absolute(path))
            for item in task_rows:
                row = {
                    **item,
                    "task_id": payload.get("task_id"),
                    "record_path": _relative_or_absolute(path),
                }
                fingerprint = str(item.get("fingerprint") or "")
                previous = seen.get(fingerprint)
                if previous is not None and previous != row:
                    raise FinalizeError(
                        f"conflicting learning resolution fingerprint: {fingerprint}"
                    )
                seen[fingerprint] = row
                rows.append(row)
        rows.sort(key=lambda item: (item["fingerprint"], item["task_id"]))
        return {
            "schema_version": 1,
            "status": "ok",
            "sources": sorted(set(sources)),
            "task_count": task_count,
            "resolution_count": len(rows),
            "resolved_fingerprints": sorted(seen),
            "resolutions": rows,
            "errors": [],
        }

    @business_entry("sn-finalize", "list")
    def iter_tasks(self, *, project_id: str | None = None, days: int | None = None) -> list[dict[str, Any]]:
        if days is not None and days < 1:
            raise FinalizeError("days must be at least 1")
        cutoff = _now() - timedelta(days=days) if days is not None else None
        records: list[dict[str, Any]] = []
        for path in self.storage.task_paths():
            payload = self._read_json(path)
            errors = TaskRecordCodec.validate(payload)
            if errors:
                raise FinalizeError(f"{path}: invalid TaskRecord V2: {'; '.join(errors)}")
            if project_id and project_id not in TaskRecordCodec.project_ids(payload) and payload.get("project_id") != project_id:
                continue
            if cutoff is not None:
                try:
                    created = datetime.fromisoformat(str(payload.get("created_at")))
                except (TypeError, ValueError):
                    continue
                if created < cutoff:
                    continue
            records.append(payload)
        return records

    @business_entry("sn-finalize", "review")
    def review(
        self,
        *,
        project_id: str | None = None,
        days: int = 30,
        terminal_receipts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        records = self.iter_tasks(project_id=project_id, days=days)
        assessment_counts: Counter[str] = Counter()
        effective_outcome_counts: Counter[str] = Counter()
        completion_counts: Counter[str] = Counter()
        satisfaction_counts: Counter[str] = Counter()
        lifecycle_counts: Counter[str] = Counter()
        evidence_source_counts: Counter[str] = Counter()
        input_completeness_counts: Counter[str] = Counter()
        git_status_counts: Counter[str] = Counter()
        expectation_source_counts: Counter[str] = Counter()
        expectation_status_counts: Counter[str] = Counter()
        criterion_status_counts: Counter[str] = Counter()
        authorization_scope_counts: Counter[str] = Counter()
        routing_status_counts: Counter[str] = Counter()
        router_source_counts: Counter[str] = Counter()
        match_type_counts: Counter[str] = Counter()
        routing_decision_counts: Counter[str] = Counter()
        routed_owner_counts: Counter[str] = Counter()
        routing_feedback_counts: Counter[str] = Counter()
        feedback_status_counts: Counter[str] = Counter()
        feedback_resolution_counts: Counter[str] = Counter()
        routing_mismatches: list[dict[str, Any]] = []
        skill_outcomes: dict[str, Counter[str]] = {}
        blocker_tasks: dict[str, set[str]] = {}
        context_coverage = Counter()
        component_failure_coverage = Counter()
        signals: list[dict[str, Any]] = []
        for record in records:
            assessment = str((record.get("agent_assessment") or {}).get("status") or "unknown")
            effective_outcome = TaskRecordCodec.effective_outcome(record)
            feedback = record.get("user_feedback") or {}
            completion = str(feedback.get("completion") or "unknown")
            satisfaction = str(feedback.get("satisfaction") or "unknown")
            routing_quality = str(feedback.get("routing_quality") or "unknown")
            feedback_status = str(feedback.get("status") or "unknown")
            assessment_counts[assessment] += 1
            effective_outcome_counts[effective_outcome] += 1
            completion_counts[completion] += 1
            satisfaction_counts[satisfaction] += 1
            routing_feedback_counts[routing_quality] += 1
            feedback_status_counts[feedback_status] += 1
            if feedback_status == "not_applicable":
                resolution = feedback.get("resolution") or {}
                feedback_resolution_counts[
                    str(resolution.get("kind") or "unknown")
                ] += 1
            lifecycle_counts[str(record.get("lifecycle_status") or "unknown")] += 1
            evidence = record.get("evidence_quality") or {}
            evidence_source_counts[str(evidence.get("source") or "unknown")] += 1
            input_completeness_counts[str(evidence.get("input_completeness") or "unknown")] += 1
            git_status_counts[str((record.get("git_evidence") or {}).get("status") or "unknown")] += 1
            expectation = record.get("expectation") or {}
            expectation_source_counts[str(expectation.get("source") or "unknown")] += 1
            expectation_assessment = expectation.get("assessment") or {}
            expectation_status_counts[
                str(expectation_assessment.get("status") or "unknown")
            ] += 1
            authorization_scope_counts[
                str(expectation.get("authorization_scope") or "unknown")
            ] += 1
            criteria = expectation.get("acceptance_criteria") or []
            if criteria:
                context_coverage["with_acceptance_criteria"] += 1
            for criterion in criteria:
                if isinstance(criterion, dict):
                    criterion_status_counts[
                        str(criterion.get("status") or "not_evaluated")
                    ] += 1
            routing = record.get("routing_trace") or {}
            routing_status = str(routing.get("status") or "unknown")
            routing_status_counts[routing_status] += 1
            entries = routing.get("entries") or []
            if routing_status == "recorded":
                context_coverage["with_routing_trace"] += 1
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                router_source_counts[str(entry.get("router_source") or "unknown")] += 1
                match_type_counts[str(entry.get("match_type") or "unknown")] += 1
                routing_decision_counts[str(entry.get("decision") or "unknown")] += 1
            final_owner = routing.get("final_owner") or {}
            final_owner_skill = str(final_owner.get("skill") or "")
            if final_owner_skill:
                routed_owner_counts[final_owner_skill] += 1
            decision_context = record.get("decision_context") or {}
            for key in ("decisions", "constraints", "contracts"):
                if decision_context.get(key):
                    context_coverage[f"with_{key}"] += 1
            if (record.get("execution_result") or {}).get("validations"):
                context_coverage["with_validations"] += 1
            task_id = str(record.get("task_id") or "")
            if routing_quality == "incorrect":
                routing_mismatches.append(
                    {
                        "task_id": task_id,
                        "title": record.get("title"),
                        "actual_skill": final_owner_skill or None,
                        "expected_skill": feedback.get("expected_skill"),
                    }
                )
            process = record.get("execution_process") or {}
            for step in process.get("steps") or []:
                skill = str(step.get("skill") or "unknown")
                status = str(step.get("status") or "unknown")
                skill_outcomes.setdefault(skill, Counter())[status] += 1
                if skill.startswith(("wb-", "sn-")) and status in {"failed", "partial"}:
                    component_failure_coverage["total"] += 1
                    if step.get("stage"):
                        component_failure_coverage["with_stage"] += 1
                    if step.get("failure_code"):
                        component_failure_coverage["with_failure_code"] += 1
                        component_failure_coverage["structured"] += 1
            for attempt in process.get("attempts") or []:
                for blocker in attempt.get("blockers") or []:
                    text = str(blocker).strip()
                    if text:
                        blocker_tasks.setdefault(text, set()).add(task_id)
            signal = record.get("learning_signal") or {}
            if signal.get("needs_review"):
                signals.append(
                    {
                        **_task_summary(record),
                        "cohort": _review_cohort(record),
                        "reasons": list(signal.get("reasons") or []),
                    }
                )
        received = sum(
            1 for record in records if (record.get("user_feedback") or {}).get("status") == "received"
        )
        requested = sum(
            1
            for record in records
            if (record.get("user_feedback") or {}).get("status") in {"received", "pending"}
        )
        confirmed_routes = (
            routing_feedback_counts["correct"] + routing_feedback_counts["incorrect"]
        )
        routable_tasks = (
            routing_status_counts["recorded"] + routing_status_counts["unavailable"]
        )
        component_failure_total = component_failure_coverage["total"]
        cohort_records = {
            name: [record for record in records if _review_cohort(record) == name]
            for name in ("current_native", "historical_backfill", "other")
        }
        return {
            "schema_version": SCHEMA_VERSION,
            "project_id": project_id,
            "days": days,
            "task_count": len(records),
            "evidence_window": _review_evidence_window(records),
            "cohorts": {
                name: _review_cohort_summary(items)
                for name, items in cohort_records.items()
            },
            "counts": {
                "agent_assessment": dict(sorted(assessment_counts.items())),
                "effective_outcome": dict(sorted(effective_outcome_counts.items())),
                "user_completion": dict(sorted(completion_counts.items())),
                "user_satisfaction": dict(sorted(satisfaction_counts.items())),
                "lifecycle": dict(sorted(lifecycle_counts.items())),
                "evidence_source": dict(sorted(evidence_source_counts.items())),
                "input_completeness": dict(sorted(input_completeness_counts.items())),
                "git_evidence": dict(sorted(git_status_counts.items())),
                "expectation_source": dict(sorted(expectation_source_counts.items())),
                "expectation_status": dict(sorted(expectation_status_counts.items())),
                "authorization_scope": dict(sorted(authorization_scope_counts.items())),
                "user_feedback_status": dict(sorted(feedback_status_counts.items())),
            },
            "feedback": {
                "requested": requested,
                "received": received,
                "response_rate": round(received / requested, 4) if requested else None,
                "not_applicable": feedback_status_counts["not_applicable"],
                "resolution": dict(sorted(feedback_resolution_counts.items())),
            },
            "expectation": {
                "criterion_status": dict(sorted(criterion_status_counts.items())),
                "tasks_with_criteria": context_coverage["with_acceptance_criteria"],
            },
            "routing": {
                "status": dict(sorted(routing_status_counts.items())),
                "router_source": dict(sorted(router_source_counts.items())),
                "match_type": dict(sorted(match_type_counts.items())),
                "decision": dict(sorted(routing_decision_counts.items())),
                "final_owner": dict(sorted(routed_owner_counts.items())),
                "user_quality": dict(sorted(routing_feedback_counts.items())),
                "confirmed_correct_rate": (
                    round(routing_feedback_counts["correct"] / confirmed_routes, 4)
                    if confirmed_routes
                    else None
                ),
                "mismatches": routing_mismatches,
            },
            "evidence_coverage": {
                "routing": {
                    "eligible_task_count": routable_tasks,
                    "recorded_task_count": routing_status_counts["recorded"],
                    "unavailable_task_count": routing_status_counts["unavailable"],
                    "not_applicable_task_count": routing_status_counts["not_applicable"],
                    "recorded_rate": (
                        round(routing_status_counts["recorded"] / routable_tasks, 4)
                        if routable_tasks
                        else None
                    ),
                },
                "component_failures": {
                    "total": component_failure_total,
                    "with_stage": component_failure_coverage["with_stage"],
                    "with_failure_code": component_failure_coverage["with_failure_code"],
                    "structured": component_failure_coverage["structured"],
                    "structured_rate": (
                        round(
                            component_failure_coverage["structured"]
                            / component_failure_total,
                            4,
                        )
                        if component_failure_total
                        else None
                    ),
                },
                "finalization": _finalization_coverage(records, terminal_receipts),
            },
            "coverage": dict(sorted(context_coverage.items())),
            "skill_outcomes": {
                skill: dict(sorted(counts.items())) for skill, counts in sorted(skill_outcomes.items())
            },
            "repeated_blockers": [
                {"summary": summary, "count": len(task_ids), "task_ids": sorted(task_ids)}
                for summary, task_ids in sorted(blocker_tasks.items())
                if len(task_ids) >= 2
            ],
            "review_candidates": signals,
        }

    @business_entry("sn-finalize", "doctor")
    def doctor(self) -> dict[str, Any]:
        errors: list[str] = TaskRecordCodec.schema_registry_errors()
        warnings: list[str] = []
        task_ids: set[str] = set()
        task_aliases: dict[str, str] = {}
        task_count = 0
        coverage: Counter[str] = Counter()
        for path in self.storage.task_paths():
            task_count += 1
            try:
                payload = self._read_json(path)
            except FinalizeError as exc:
                errors.append(str(exc))
                continue
            task_id = str(payload.get("task_id") or "")
            routing = payload.get("routing_trace") or {}
            expectation = payload.get("expectation") or {}
            coverage[f"routing_{routing.get('status') or 'missing'}"] += 1
            coverage[f"expectation_{expectation.get('source') or 'missing'}"] += 1
            errors.extend(f"{path}: {item}" for item in TaskRecordCodec.validate(payload))
            if not TASK_ID_RE.fullmatch(task_id):
                errors.append(f"{path}: invalid task_id")
            elif task_id in task_ids:
                errors.append(f"duplicate task_id: {task_id}")
            task_ids.add(task_id)
            historical = (payload.get("extensions") or {}).get("historical_backfill") or {}
            aliases = historical.get("previous_task_ids") or []
            if not isinstance(aliases, list):
                errors.append(f"{path}: historical_backfill.previous_task_ids must be a list")
                aliases = []
            for alias in aliases:
                if not isinstance(alias, str) or not TASK_ID_RE.fullmatch(alias):
                    errors.append(f"{path}: invalid historical task alias: {alias!r}")
                    continue
                if alias == task_id:
                    errors.append(f"{path}: historical task alias duplicates canonical task_id")
                    continue
                owner = task_aliases.get(alias)
                if owner and owner != task_id:
                    errors.append(f"duplicate historical task alias: {alias}")
                task_aliases[alias] = task_id
            serialized = json.dumps(payload, ensure_ascii=False)
            redacted_again, _ = redact_text(serialized)
            if redacted_again != serialized:
                errors.append(f"{path}: contains unredacted credential-shaped text")
        for alias, owner in sorted(task_aliases.items()):
            if alias in task_ids:
                errors.append(
                    f"historical task alias collides with canonical task_id: {alias} -> {owner}"
                )
        try:
            pending = self.pending()
        except FinalizeError as exc:
            pending = []
            errors.append(str(exc))
        for item in pending:
            task_id = str(item.get("task_id") or "")
            if item.get("record_schema_version") != SCHEMA_VERSION:
                errors.append(f"{task_id}: pending view record_schema_version must be {SCHEMA_VERSION}")
            try:
                path = self._find_task_path(task_id)
            except FinalizeError as exc:
                errors.append(str(exc))
                continue
            record = self._read_json(path)
            if record.get("lifecycle_status") != "pending_feedback":
                errors.append(f"{task_id}: pending view points to closed task")
        return {
            "ok": not errors,
            "root": _relative_or_absolute(self.root),
            "pending_source": "derived_from_task_records",
            "lock_path": _relative_or_absolute(self.lock_path),
            "task_count": task_count,
            "pending_count": len(pending),
            "coverage": dict(sorted(coverage.items())),
            "errors": errors,
            "warnings": warnings,
        }


def _journal_task_write(journal: run_journal.RunJournal, write: TaskWrite, *, action: str) -> None:
    journal.record_write(
        write.path,
        action="write" if action == "record" else "update",
    )


@business_entry("sn-finalize", "record")
def cmd_record(args: argparse.Namespace) -> int:
    project_id = _resolve_project(args.project)
    steps = parse_skill_steps(args.step_json)
    attempts = parse_attempts(args.attempt_json)
    git_repositories = parse_git_repositories(args.git_evidence_json)
    decisions = parse_decisions(args.decision_json)
    contracts = parse_contracts(args.contract_json)
    acceptance_criteria = parse_acceptance_criteria(args.acceptance_json)
    routing_entries = parse_routing_entries(args.routing_json)
    extensions = parse_extensions(args.extension_json)
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None if project_id == "global" else project_id,
        trigger="record",
    )
    try:
        write = TaskHistoryStore().record(
            project_id=project_id,
            title=args.title,
            goal=args.goal,
            original_inputs=args.input,
            routed_inputs=args.routed_input,
            image_understandings=args.image_understanding,
            expectation_summary=args.expectation_summary,
            expectation_source=args.expectation_source,
            acceptance_criteria=acceptance_criteria,
            expected_artifacts=args.expected_artifact,
            authorization_scope=args.authorization_scope,
            expectation_status=args.expectation_status,
            expectation_assessment_summary=args.expectation_assessment_summary,
            routing_entries=routing_entries,
            routing_status=args.routing_status,
            steps=steps,
            assessment=args.assessment,
            assessment_summary=args.assessment_summary,
            result_summary=args.result_summary,
            artifacts=args.artifact,
            changed_files=args.changed_file,
            validations=args.validation,
            risks=args.risk,
            next_steps=args.next_step,
            feedback_mode=args.feedback_mode,
            feedback_reason=args.feedback_reason,
            feedback_question=args.feedback_question,
            user_completion=args.user_completion,
            user_satisfaction=args.user_satisfaction,
            user_routing_quality=args.user_routing_quality,
            user_expected_skill=args.user_expected_skill,
            feedback_comment=args.feedback_comment,
            cwd=args.cwd,
            task_id=args.task_id,
            project_refs=args.project_ref,
            task_type=args.task_type,
            tags=args.tag,
            parent_task_id=args.parent_task_id,
            related_task_ids=args.related_task_id,
            supersedes_task_ids=args.supersedes_task_id,
            attempts=attempts,
            learning_refs=args.learning_ref,
            insight_refs=args.insight_ref,
            extensions=extensions,
            evidence_source=args.evidence_source,
            input_completeness=args.input_completeness,
            evidence_notes=args.evidence_note,
            git_status=args.git_status,
            git_repositories=git_repositories,
            decisions=decisions,
            constraints=args.constraint,
            contracts=contracts,
        )
        _journal_task_write(journal, write, action="record")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"record {write.payload['task_id']}")
    feedback = write.payload["user_feedback"]
    payload = {
        "ok": True,
        "task_id": write.payload["task_id"],
        "project_id": project_id,
        "path": _relative_or_absolute(write.path),
        "lifecycle_status": write.payload["lifecycle_status"],
        "expectation_status": write.payload["expectation"]["assessment"]["status"],
        "routing_status": write.payload["routing_trace"]["status"],
        "final_owner": write.payload["routing_trace"]["final_owner"],
        "follow_up_required": feedback["status"] == "pending",
        "follow_up_question": feedback.get("question"),
        "optional_feedback_hint": (
            DEFAULT_OPTIONAL_FEEDBACK_HINT
            if feedback["status"] == "not_requested"
            and write.payload["agent_assessment"]["status"] == "success"
            else None
        ),
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "record-result")
def cmd_record_result(args: argparse.Namespace) -> int:
    receipt = load_owner_result_receipt(args.file)
    project_id = str(receipt["project_id"])
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None if project_id == "global" else project_id,
        trigger="record-result",
    )
    try:
        write, deduplicated = TaskHistoryStore().record_owner_result(receipt)
        if not deduplicated:
            _journal_task_write(journal, write, action="record")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish(
        "success",
        summary=(
            f"deduplicated {write.payload['task_id']}"
            if deduplicated
            else f"record {write.payload['task_id']}"
        ),
    )
    print(
        json.dumps(
            {
                "ok": True,
                "contract": "WB_OWNER_RESULT_V1",
                "task_id": write.payload["task_id"],
                "project_id": project_id,
                "path": _relative_or_absolute(write.path),
                "deduplicated": deduplicated,
                "assessment": write.payload["agent_assessment"]["status"],
                "routing_status": write.payload["routing_trace"]["status"],
                "client_request_ids": sorted(
                    {
                        str(entry["client_request_id"])
                        for entry in write.payload["routing_trace"]["entries"]
                        if entry.get("client_request_id")
                    }
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "feedback")
def cmd_feedback(args: argparse.Namespace) -> int:
    project_id = _resolve_project(args.project) if args.project else None
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=project_id,
        trigger="feedback",
    )
    try:
        write = TaskHistoryStore().record_feedback(
            task_id=args.task_id,
            project_id=project_id,
            cwd=args.cwd or os.getcwd(),
            completion=args.completion,
            satisfaction=args.satisfaction,
            routing_quality=args.routing_quality,
            expected_skill=args.expected_skill,
            comment=args.comment,
        )
        _journal_task_write(journal, write, action="feedback")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"feedback {write.payload['task_id']}")
    print(
        json.dumps(
            {
                "ok": True,
                "task_id": write.payload["task_id"],
                "path": _relative_or_absolute(write.path),
                "lifecycle_status": write.payload["lifecycle_status"],
                "effective_outcome": TaskRecordCodec.effective_outcome(write.payload),
                "routing_quality": write.payload["user_feedback"]["routing_quality"],
                "learning_signal": write.payload["learning_signal"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "resolve-pending")
def cmd_resolve_pending(args: argparse.Namespace) -> int:
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None,
        trigger="resolve-pending",
    )
    try:
        write = TaskHistoryStore().resolve_pending(
            task_id=args.task_id,
            resolution_kind=args.reason,
            resolved_by_task_id=args.resolved_by_task_id,
        )
        _journal_task_write(journal, write, action="resolve-pending")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"resolve pending {write.payload['task_id']}")
    print(
        json.dumps(
            {
                "ok": True,
                "task_id": write.payload["task_id"],
                "path": _relative_or_absolute(write.path),
                "lifecycle_status": write.payload["lifecycle_status"],
                "feedback_status": write.payload["user_feedback"]["status"],
                "resolution": write.payload["user_feedback"]["resolution"],
                "effective_outcome": TaskRecordCodec.effective_outcome(write.payload),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "pending")
def cmd_pending(args: argparse.Namespace) -> int:
    project_id = _resolve_project(args.project) if args.project else None
    items = TaskHistoryStore().pending(project_id=project_id)
    print(json.dumps({"pending": items, "count": len(items)}, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "list")
def cmd_list(args: argparse.Namespace) -> int:
    project_id = _resolve_project(args.project) if args.project else None
    records = TaskHistoryStore().iter_tasks(project_id=project_id, days=args.days)
    print(
        json.dumps(
            {"tasks": [_task_summary(record) for record in records], "count": len(records)},
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "show")
def cmd_show(args: argparse.Namespace) -> int:
    print(json.dumps(TaskHistoryStore().show(args.task_id), ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "review")
def cmd_review(args: argparse.Namespace) -> int:
    project_id = _resolve_project(args.project) if args.project else None
    print(
        json.dumps(
            TaskHistoryStore().review(project_id=project_id, days=args.days),
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "link-learning")
def cmd_link_learning(args: argparse.Namespace) -> int:
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None,
        trigger="link-learning",
    )
    try:
        write = TaskHistoryStore().link_learning(
            task_id=args.task_id,
            candidate_id=args.candidate_id,
        )
        _journal_task_write(journal, write, action="link-learning")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"link learning {args.candidate_id}")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "linked",
                "sources": [_relative_or_absolute(write.path)],
                "task_id": args.task_id,
                "candidate_id": args.candidate_id,
                "errors": [],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "resolve-learning")
def cmd_resolve_learning(args: argparse.Namespace) -> int:
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None,
        trigger="resolve-learning",
    )
    try:
        write = TaskHistoryStore().resolve_learning(
            task_id=args.task_id,
            fingerprint=args.fingerprint,
            candidate_id=args.candidate_id,
            status=args.status,
            target_ref=args.target_ref,
        )
        _journal_task_write(journal, write, action="resolve-learning")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"resolve learning {args.fingerprint}")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "resolved",
                "sources": [_relative_or_absolute(write.path)],
                "task_id": args.task_id,
                "candidate_id": args.candidate_id,
                "fingerprint": args.fingerprint,
                "resolution": args.status,
                "target_ref": args.target_ref,
                "errors": [],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


@business_entry("sn-finalize", "list-learning-resolutions")
def cmd_list_learning_resolutions(_args: argparse.Namespace) -> int:
    payload = TaskHistoryStore().list_learning_resolutions()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "repair")
def cmd_repair(args: argparse.Namespace) -> int:
    store = TaskHistoryStore()
    if not args.write:
        print(json.dumps(store.repair(write=False), ensure_ascii=False, indent=2))
        return 0
    journal = run_journal.begin_configured_run(
        skill="sn-finalize",
        manager="sn-finalize",
        project_id=None,
        trigger="repair",
    )
    try:
        payload = store.repair(write=True)
        for raw_path in payload["paths"]:
            path = Path(raw_path)
            if not path.is_absolute():
                path = WB_ROOT / path
            journal.record_write(path, action="update")
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success", summary=f"repaired {payload['changed_count']} TaskRecords")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "doctor")
def cmd_doctor(_args: argparse.Namespace) -> int:
    payload = TaskHistoryStore().doctor()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


@business_entry("sn-finalize", "backfill-codex")
def cmd_backfill_codex(args: argparse.Namespace) -> int:
    from apps.agent.finalize_backfill import backfill_codex_history

    if not args.codex_home or not args.sn_runs_root:
        raise TaskHistoryError(
            "legacy backfill requires explicit --codex-home and --sn-runs-root"
        )
    store = TaskHistoryStore()
    journal = None
    if args.write:
        journal = run_journal.begin_configured_run(
            skill="sn-finalize",
            manager="sn-finalize",
            project_id=None,
            trigger="backfill-codex",
        )
    try:
        payload = backfill_codex_history(
            store,
            from_date=args.from_date,
            to_date=args.to_date,
            codex_homes=[Path(value).expanduser() for value in args.codex_home],
            sn_runs_root=Path(args.sn_runs_root).expanduser(),
            write=args.write,
            duplicate_policy=args.duplicate_policy,
        )
        if journal is not None:
            for item in payload["applied"]:
                journal.record_write(
                    WB_ROOT / item["path"],
                    action=item["action"],
                )
    except BaseException:
        if journal is not None:
            journal.finish("failed")
        raise
    if journal is not None:
        journal.finish(
            "success",
            summary=(
                f"migrated {payload['counts']['migrate']} and recovered "
                f"{payload['counts']['recover']} TaskRecords"
            ),
        )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


@business_entry("sn-finalize", "session-digests")
def cmd_session_digests(args: argparse.Namespace) -> int:
    """Export current-cycle Codex threads through the public app-server API."""
    from apps.agent.session_history import (
        CodexAppServerClient,
        SessionHistoryError,
        collect_session_digests,
    )

    try:
        start = datetime.fromisoformat(args.from_time)
        end = datetime.fromisoformat(args.to_time)
    except ValueError as exc:
        raise FinalizeError("--from/--to must be ISO-8601 timestamps") from exc
    if start.tzinfo is None or end.tzinfo is None or start >= end:
        raise FinalizeError("session digest window must be timezone-aware and increasing")
    allow_archive = args.archive and args.write
    if args.archive and args.confirm != "ARCHIVE":
        raise FinalizeError("session archive requires --confirm ARCHIVE")
    output = Path(args.output).expanduser().resolve(strict=False)
    session_root = (
        WB_ROOT / "runs" / "global" / "wb-finalize" / "session-digests"
    ).resolve(strict=False)
    try:
        output.relative_to(session_root)
    except ValueError as exc:
        raise FinalizeError(
            "session digest output must remain under runs/global/wb-finalize/session-digests"
        ) from exc
    try:
        with CodexAppServerClient() as client:
            payload = collect_session_digests(
                cycle_id=args.cycle_id,
                start=start,
                end=end,
                allow_archive=allow_archive,
                client=client,
            )
    except SessionHistoryError as exc:
        raise FinalizeError(str(exc)) from exc
    if args.write:
        write_json_atomic(output, payload)
    result = {
        **payload,
        "mode": "write" if args.write else "dry-run",
        "output_ref": _relative_or_absolute(output) if args.write else None,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not result["errors"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Persist redacted Workbench task records without depending on sn-cli."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    record = sub.add_parser("record", help="create one task record during sn-finalize")
    record.add_argument("--project", default="")
    record.add_argument("--task-id")
    record.add_argument("--project-ref", action="append", default=[])
    record.add_argument("--task-type", default="task")
    record.add_argument("--tag", action="append", default=[])
    record.add_argument("--parent-task-id")
    record.add_argument("--related-task-id", action="append", default=[])
    record.add_argument("--supersedes-task-id", action="append", default=[])
    record.add_argument("--title", required=True)
    record.add_argument("--goal", required=True)
    record.add_argument("--input", action="append", default=[], help="relevant original text input; repeatable")
    record.add_argument(
        "--routed-input",
        action="append",
        default=[],
        help="WORKBENCH_ROUTE_V1 envelope plus visible user input; repeatable",
    )
    record.add_argument(
        "--image-understanding",
        action="append",
        default=[],
        help="parsed image content only; never the source image or base64 payload",
    )
    record.add_argument("--expectation-summary")
    record.add_argument(
        "--expectation-source",
        choices=sorted(EXPECTATION_SOURCES),
        default="derived_from_goal",
    )
    record.add_argument(
        "--acceptance-json",
        action="append",
        default=[],
        help="JSON object with summary, status and optional evidence_refs; repeatable",
    )
    record.add_argument("--expected-artifact", action="append", default=[])
    record.add_argument(
        "--authorization-scope",
        choices=sorted(AUTHORIZATION_SCOPES),
        default="unknown",
    )
    record.add_argument(
        "--expectation-status",
        choices=sorted(EXPECTATION_STATUSES),
    )
    record.add_argument("--expectation-assessment-summary")
    record.add_argument(
        "--routing-json",
        action="append",
        default=[],
        help="routing envelope JSON object; repeatable",
    )
    record.add_argument(
        "--routing-status",
        choices=sorted(ROUTING_TRACE_STATUSES),
    )
    record.add_argument(
        "--step-json",
        action="append",
        required=True,
        help=(
            "JSON object with skill, why, what, how, result and optional "
            "status/stage/failure_code; repeatable"
        ),
    )
    record.add_argument(
        "--attempt-json",
        action="append",
        default=[],
        help="JSON object with status, summary, step_sequences and optional blockers; repeatable",
    )
    record.add_argument("--assessment", choices=sorted(ASSESSMENTS), required=True)
    record.add_argument("--assessment-summary", required=True)
    record.add_argument("--result-summary", required=True)
    record.add_argument("--artifact", action="append", default=[])
    record.add_argument("--changed-file", action="append", default=[])
    record.add_argument("--validation", action="append", default=[])
    record.add_argument("--risk", action="append", default=[])
    record.add_argument("--next-step", action="append", default=[])
    record.add_argument("--learning-ref", action="append", default=[])
    record.add_argument("--insight-ref", action="append", default=[])
    record.add_argument("--evidence-source", choices=("native", "derived"), default="native")
    record.add_argument(
        "--input-completeness",
        choices=("complete", "partial"),
        default="complete",
    )
    record.add_argument("--evidence-note", action="append", default=[])
    record.add_argument(
        "--git-status",
        choices=("not_applicable", "not_recorded", "recorded"),
        default="not_recorded",
    )
    record.add_argument(
        "--git-evidence-json",
        action="append",
        default=[],
        help="JSON repository evidence with portable paths and commit refs; repeatable",
    )
    record.add_argument(
        "--decision-json",
        action="append",
        default=[],
        help="JSON decision summary/rationale with optional alternatives and evidence_refs; repeatable",
    )
    record.add_argument("--constraint", action="append", default=[])
    record.add_argument(
        "--contract-json",
        action="append",
        default=[],
        help="JSON object with ref and summary; repeatable",
    )
    record.add_argument("--extension-json", action="append", default=[])
    record.add_argument("--feedback-mode", choices=sorted(FEEDBACK_MODES), required=True)
    record.add_argument("--feedback-reason", required=True)
    record.add_argument("--feedback-question", default=DEFAULT_FEEDBACK_QUESTION)
    record.add_argument("--user-completion", choices=sorted(COMPLETION_VALUES), default="unknown")
    record.add_argument("--user-satisfaction", choices=sorted(SATISFACTION_VALUES), default="unknown")
    record.add_argument(
        "--user-routing-quality",
        choices=sorted(ROUTING_QUALITY_VALUES),
        default="unknown",
    )
    record.add_argument("--user-expected-skill")
    record.add_argument("--feedback-comment", default="")
    record.add_argument("--cwd", default="")
    record.set_defaults(func=cmd_record)

    record_result = sub.add_parser(
        "record-result",
        help="persist one minimal WB_OWNER_RESULT_V1 receipt through sn-finalize",
    )
    record_result.add_argument("--file", required=True)
    record_result.set_defaults(func=cmd_record_result)

    feedback = sub.add_parser(
        "feedback",
        help="update a task with later user feedback; closed tasks require --task-id",
    )
    feedback.add_argument("--project", default="")
    feedback.add_argument("--task-id")
    feedback.add_argument("--completion", choices=sorted(COMPLETION_VALUES), default="unknown")
    feedback.add_argument("--satisfaction", choices=sorted(SATISFACTION_VALUES), default="unknown")
    feedback.add_argument(
        "--routing-quality",
        choices=sorted(ROUTING_QUALITY_VALUES),
        default="unknown",
    )
    feedback.add_argument("--expected-skill")
    feedback.add_argument("--comment", default="")
    feedback.add_argument("--cwd", default="")
    feedback.set_defaults(func=cmd_feedback)

    resolve_pending = sub.add_parser(
        "resolve-pending",
        help="close a non-actionable pending item without inventing user feedback",
    )
    resolve_pending.add_argument("--task-id", required=True)
    resolve_pending.add_argument(
        "--reason",
        choices=sorted(PENDING_RESOLUTION_KINDS),
        required=True,
    )
    resolve_pending.add_argument("--resolved-by-task-id")
    resolve_pending.set_defaults(func=cmd_resolve_pending)

    pending = sub.add_parser("pending", help="list tasks waiting for user feedback")
    pending.add_argument("--project", default="")
    pending.set_defaults(func=cmd_pending)

    list_cmd = sub.add_parser("list", help="list task record summaries")
    list_cmd.add_argument("--project", default="")
    list_cmd.add_argument("--days", type=int)
    list_cmd.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="show one complete redacted task record")
    show.add_argument("--task-id", required=True)
    show.set_defaults(func=cmd_show)

    review = sub.add_parser("review", help="summarize task outcomes for sn-learning")
    review.add_argument("--project", default="")
    review.add_argument("--days", type=int, default=30)
    review.set_defaults(func=cmd_review)

    link_learning = sub.add_parser(
        "link-learning",
        help="atomically link a pending learning candidate to one TaskRecord",
    )
    link_learning.add_argument("--task-id", required=True)
    link_learning.add_argument("--candidate-id", required=True)
    link_learning.set_defaults(func=cmd_link_learning)

    resolve_learning = sub.add_parser(
        "resolve-learning",
        help="atomically resolve one learning evidence fingerprint in its TaskRecord",
    )
    resolve_learning.add_argument("--task-id", required=True)
    resolve_learning.add_argument("--fingerprint", required=True)
    resolve_learning.add_argument("--candidate-id", required=True)
    resolve_learning.add_argument(
        "--status",
        choices=("promoted", "rejected"),
        required=True,
    )
    resolve_learning.add_argument("--target-ref")
    resolve_learning.set_defaults(func=cmd_resolve_learning)

    list_learning_resolutions = sub.add_parser(
        "list-learning-resolutions",
        help="derive all learning resolutions from the complete TaskRecord set",
    )
    list_learning_resolutions.add_argument("--json", action="store_true")
    list_learning_resolutions.set_defaults(func=cmd_list_learning_resolutions)

    repair = sub.add_parser(
        "repair",
        help="preview or apply deterministic current-contract repairs to TaskRecords",
    )
    repair.add_argument("--write", action="store_true")
    repair.set_defaults(func=cmd_repair)

    backfill = sub.add_parser(
        "backfill-codex",
        help="legacy migration only: backfill explicit private Codex and AgentRun roots",
    )
    backfill.add_argument("--from", dest="from_date", required=True)
    backfill.add_argument("--to", dest="to_date", required=True)
    backfill.add_argument(
        "--codex-home",
        action="append",
        default=[],
        help="explicit legacy Codex home to scan; repeatable; no implicit default",
    )
    backfill.add_argument(
        "--sn-runs-root",
        help="explicit legacy AgentRun task result root; no implicit default",
    )
    backfill.add_argument(
        "--duplicate-policy",
        choices=("strict", "merge-messages"),
        default="strict",
        help="How to handle one Session ID with divergent copies across Codex homes",
    )
    backfill.add_argument("--write", action="store_true")
    backfill.set_defaults(func=cmd_backfill_codex)

    sessions = sub.add_parser(
        "session-digests",
        help="export redacted SessionDigest records through the Codex app-server API",
    )
    sessions.add_argument("--cycle-id", required=True)
    sessions.add_argument("--from", dest="from_time", required=True)
    sessions.add_argument("--to", dest="to_time", required=True)
    sessions.add_argument("--output", required=True)
    sessions.add_argument("--write", action="store_true")
    sessions.add_argument("--archive", action="store_true")
    sessions.add_argument("--confirm", default="")
    sessions.set_defaults(func=cmd_session_digests)

    doctor = sub.add_parser("doctor", help="validate canonical TaskRecords and the derived pending view")
    doctor.set_defaults(func=cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        from apps.agent.stage_entry import enter_cli
        enter_cli("sn-finalize", args)
        return int(args.func(args))
    except (
        FinalizeError,
        OSError,
        project_scope.ProjectScopeError,
        run_journal.RunJournalError,
        workspace_paths.WorkspacePathError,
    ) as exc:
        print(f"sn-finalize: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
