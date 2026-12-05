"""Deterministic historical TaskRecord recovery for local Codex sessions."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from apps.agent.task_history import TASK_ID_RE, TaskHistoryError, TaskRecordCodec
from apps.workspace.paths import WB_ROOT


AGENTRUN_ID_RE = re.compile(r"^task-(\d{8})-(\d{6})-([0-9a-f]{6})$")
AGENTRUN_ID_SEARCH_RE = re.compile(r"\btask-\d{8}-\d{6}-[0-9a-f]{6}\b")
TARGET_REPO_RE = re.compile(r"(?m)^目标仓库：\s*(\S+)\s*$")
HISTORICAL_SOURCE_KINDS = {"codex_rollout"}
OUTCOME_TO_ASSESSMENT = {
    "succeeded": "success",
    "partial": "partial",
    "failed": "failed",
    "blocked": "blocked",
    "cancelled": "failed",
}


@dataclass(frozen=True)
class SessionEvidence:
    session_id: str
    started_at: datetime
    cwd: str
    messages: tuple[dict[str, str], ...]
    content_hash: str
    source_path: Path


@dataclass(frozen=True)
class BackfillAction:
    kind: str
    source_id: str
    old_path: Path | None
    new_path: Path
    payload: dict[str, Any]


def _parse_date(value: str, *, label: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise TaskHistoryError(f"{label} must be YYYY-MM-DD: {value!r}") from exc


def _parse_timestamp(value: object, *, label: str) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise TaskHistoryError(f"{label} is required")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TaskHistoryError(f"{label} must be ISO-8601: {text!r}") from exc
    if parsed.tzinfo is None:
        raise TaskHistoryError(f"{label} must include timezone information")
    return parsed


def _fingerprint(*values: str) -> str:
    digest = hashlib.sha256()
    for value in values:
        digest.update(value.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _canonical_task_id(observed_at: datetime, fingerprint: str, timezone: ZoneInfo) -> str:
    local = observed_at.astimezone(timezone)
    return f"task-{local.strftime('%Y%m%d-%H%M%S')}-{fingerprint[:8]}"


def _relative(path: Path) -> str:
    try:
        return path.relative_to(WB_ROOT).as_posix()
    except ValueError:
        return str(path)


def _default_codex_homes() -> list[Path]:
    return [Path.home() / ".codex", Path.home() / ".codex-aip"]


def _load_sessions(
    codex_homes: Iterable[Path],
    *,
    start: date,
    end: date,
    timezone: ZoneInfo,
    duplicate_policy: str = "strict",
) -> tuple[list[SessionEvidence], int, list[str]]:
    if duplicate_policy not in {"strict", "merge-messages"}:
        raise TaskHistoryError(
            "duplicate session policy must be strict or merge-messages"
        )
    sessions: dict[str, SessionEvidence] = {}
    duplicate_count = 0
    warnings: list[str] = []
    divergent_session_ids: set[str] = set()
    for home in codex_homes:
        session_root = home / "sessions"
        if not session_root.is_dir():
            warnings.append(f"Codex session 目录不存在，已跳过：{home}")
            continue
        for path in sorted(session_root.glob("*/*/*/*.jsonl")):
            session_id = ""
            started_at: datetime | None = None
            cwd = ""
            messages: list[dict[str, str]] = []
            raw_digest = hashlib.sha256()
            try:
                with path.open(encoding="utf-8") as handle:
                    for raw_line in handle:
                        raw_digest.update(raw_line.encode("utf-8"))
                        try:
                            row = json.loads(raw_line)
                        except json.JSONDecodeError as exc:
                            raise TaskHistoryError(f"invalid Codex JSONL: {path}: {exc}") from exc
                        if row.get("type") == "session_meta":
                            payload = row.get("payload") or {}
                            session_id = str(payload.get("id") or payload.get("session_id") or "")
                            started_at = _parse_timestamp(
                                row.get("timestamp") or payload.get("timestamp"),
                                label=f"{path} session timestamp",
                            )
                            cwd = str(payload.get("cwd") or "")
                        elif row.get("type") == "event_msg":
                            payload = row.get("payload") or {}
                            message_type = payload.get("type")
                            if message_type not in {"user_message", "agent_message"}:
                                continue
                            messages.append(
                                {
                                    "role": "user" if message_type == "user_message" else "assistant",
                                    "timestamp": str(row.get("timestamp") or ""),
                                    "message": str(payload.get("message") or ""),
                                }
                            )
            except OSError as exc:
                raise TaskHistoryError(f"cannot read Codex session: {path}: {exc}") from exc
            if not session_id or started_at is None:
                warnings.append(f"Codex session 缺少 session_meta，已跳过：{path.name}")
                continue
            if not start <= started_at.astimezone(timezone).date() <= end:
                continue
            evidence = SessionEvidence(
                session_id=session_id,
                started_at=started_at,
                cwd=cwd,
                messages=tuple(messages),
                content_hash=raw_digest.hexdigest(),
                source_path=path,
            )
            prior = sessions.get(session_id)
            if prior is None:
                sessions[session_id] = evidence
                continue
            duplicate_count += 1
            if prior.content_hash == evidence.content_hash:
                continue
            prior_bytes = prior.source_path.read_bytes()
            current_bytes = evidence.source_path.read_bytes()
            if current_bytes.startswith(prior_bytes):
                sessions[session_id] = evidence
            elif prior_bytes.startswith(current_bytes):
                continue
            elif duplicate_policy == "merge-messages":
                merged_messages = tuple(
                    {
                        (item["role"], item["timestamp"], item["message"]): item
                        for item in (*prior.messages, *evidence.messages)
                    }[key]
                    for key in sorted(
                        {
                            (item["role"], item["timestamp"], item["message"])
                            for item in (*prior.messages, *evidence.messages)
                        },
                        key=lambda item: (item[1], item[0], item[2]),
                    )
                )
                cwd_values = sorted({value for value in (prior.cwd, evidence.cwd) if value})
                sessions[session_id] = SessionEvidence(
                    session_id=session_id,
                    started_at=min(prior.started_at, evidence.started_at),
                    cwd=cwd_values[0] if cwd_values else "",
                    messages=merged_messages,
                    content_hash=_fingerprint(*sorted((prior.content_hash, evidence.content_hash))),
                    source_path=min(
                        (prior.source_path, evidence.source_path), key=lambda item: str(item)
                    ),
                )
                if session_id not in divergent_session_ids:
                    warnings.append(
                        "Codex session 在多个 home 中分叉，已按消息 identity 合并："
                        f"{session_id}"
                    )
                    divergent_session_ids.add(session_id)
            else:
                raise TaskHistoryError(
                    f"duplicate Codex session diverges across homes: {session_id}"
                )
    return sorted(sessions.values(), key=lambda item: item.started_at), duplicate_count, warnings


def _migration_action(
    store: Any,
    *,
    path: Path,
    payload: dict[str, Any],
    timezone: ZoneInfo,
    migration_time: datetime,
) -> BackfillAction | None:
    historical = deepcopy((payload.get("extensions") or {}).get("historical_backfill") or {})
    if historical.get("source_kind") not in HISTORICAL_SOURCE_KINDS:
        return None
    observed_at = _parse_timestamp(
        historical.get("observed_at"),
        label=f"{path} historical_backfill.observed_at",
    )
    source_fingerprint = str(historical.get("source_fingerprint") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", source_fingerprint):
        raise TaskHistoryError(f"{path}: invalid historical source_fingerprint")
    new_task_id = _canonical_task_id(observed_at, source_fingerprint, timezone)
    new_path = store._task_path(
        project_id=str(payload.get("project_id") or ""),
        task_id=new_task_id,
        date_text=observed_at.astimezone(timezone).strftime("%Y-%m-%d"),
    )
    old_task_id = str(payload.get("task_id") or "")
    if (
        old_task_id == new_task_id
        and path == new_path
        and payload.get("created_at") == observed_at.astimezone(timezone).isoformat(timespec="seconds")
    ):
        return None
    migrated = deepcopy(payload)
    migrated["task_id"] = new_task_id
    aliases = list(historical.get("previous_task_ids") or [])
    if old_task_id != new_task_id and old_task_id not in aliases:
        aliases.append(old_task_id)
    historical["previous_task_ids"] = aliases
    historical.setdefault("recorded_at", payload.get("created_at"))
    historical["migrated_at"] = migration_time.isoformat(timespec="seconds")
    migrated.setdefault("extensions", {})["historical_backfill"] = historical
    occurred_iso = observed_at.astimezone(timezone).isoformat(timespec="seconds")
    migrated["created_at"] = occurred_iso
    migrated["finalized_at"] = occurred_iso
    migrated["updated_at"] = migration_time.isoformat(timespec="seconds")
    errors = TaskRecordCodec.validate(migrated)
    if errors:
        raise TaskHistoryError(f"{path}: migrated TaskRecord is invalid: {'; '.join(errors)}")
    return BackfillAction(
        kind="migrate",
        source_id=old_task_id,
        old_path=path,
        new_path=new_path,
        payload=migrated,
    )


def _agentrun_observed_at(run_id: str, timezone: ZoneInfo) -> datetime:
    match = AGENTRUN_ID_RE.fullmatch(run_id)
    if match is None:
        raise TaskHistoryError(f"invalid AgentRun id: {run_id}")
    return datetime.strptime(
        f"{match.group(1)}{match.group(2)}",
        "%Y%m%d%H%M%S",
    ).replace(tzinfo=timezone)


def _result_path(sn_runs_root: Path, run_id: str) -> Path:
    match = AGENTRUN_ID_RE.fullmatch(run_id)
    if match is None:
        raise TaskHistoryError(f"invalid AgentRun id: {run_id}")
    raw_date = match.group(1)
    return (
        sn_runs_root
        / f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
        / run_id
        / "result.json"
    )


def _read_agentrun_result(path: Path, run_id: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TaskHistoryError(f"invalid AgentRun result: {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("run_id") != run_id:
        raise TaskHistoryError(f"AgentRun result run_id mismatch: {path}")
    outcome = str(payload.get("outcome") or "")
    if outcome not in OUTCOME_TO_ASSESSMENT:
        raise TaskHistoryError(f"AgentRun result has invalid outcome: {path}: {outcome!r}")
    if not str(payload.get("summary") or "").strip():
        raise TaskHistoryError(f"AgentRun result summary is required: {path}")
    return payload


def _session_agentruns(
    sessions: Iterable[SessionEvidence],
) -> dict[str, tuple[SessionEvidence, str]]:
    runs: dict[str, tuple[SessionEvidence, str]] = {}
    for session in sessions:
        for event in session.messages:
            if event["role"] != "user" or "AGENTRUN_RESULT_FILE" not in event["message"]:
                continue
            for run_id in AGENTRUN_ID_SEARCH_RE.findall(event["message"]):
                prior = runs.get(run_id)
                if prior is not None and prior[0].session_id != session.session_id:
                    raise TaskHistoryError(f"AgentRun id appears in multiple Codex sessions: {run_id}")
                runs[run_id] = (session, event["message"])
    return runs


def _recovery_action(
    store: Any,
    *,
    session: SessionEvidence,
    prompt: str,
    run_id: str,
    result: dict[str, Any],
    start: date,
    end: date,
    timezone: ZoneInfo,
    migration_time: datetime,
    migration_window: str,
    known_source_ids: set[str],
) -> BackfillAction | None:
    if run_id in known_source_ids:
        return None
    observed_at = _agentrun_observed_at(run_id, timezone)
    if not start <= observed_at.date() <= end:
        return None
    result_fingerprint = _fingerprint(
        session.session_id,
        run_id,
        json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
    )
    new_task_id = _canonical_task_id(observed_at, result_fingerprint, timezone)
    repo_match = TARGET_REPO_RE.search(prompt)
    repository = Path(repo_match.group(1)).name if repo_match else "工作区"
    outcome = str(result["outcome"])
    assessment = OUTCOME_TO_ASSESSMENT[outcome]
    summary = str(result["summary"]).strip()
    goal = f"检查 {repository} whole-worktree 变化，按功能边界创建本地 commit，并保持不执行 push。"
    validation = result.get("validation") or {}
    validation_passed = validation.get("passed") is True
    feedback_mode = "not-needed" if assessment == "success" else "request"
    feedback_reason = (
        "历史回填：AgentRun result.json 可确定结果，不追补当时未收集的用户反馈。"
        if feedback_mode == "not-needed"
        else "历史回填结果未完全成功，需要后续确认。"
    )
    with tempfile.TemporaryDirectory() as temp_root:
        temp_store = type(store)(Path(temp_root))
        write = temp_store.record(
            project_id="global",
            title=f"检查并提交 {repository} 工作区变更",
            goal=goal,
            original_inputs=[goal],
            expectation_summary=goal,
            expectation_source="derived_from_goal",
            authorization_scope="git_local",
            routing_status="unavailable",
            steps=[
                {
                    "skill": "wb-git",
                    "why": "历史 AgentRun 输入授权处理目标仓库 whole-worktree 变化",
                    "what": "检查变化并按功能边界创建本地 commit",
                    "how": "依据历史 AgentRun result.json 重建语义结果；不复制 Provider transcript 或工具日志",
                    "status": "completed" if assessment == "success" else "partial",
                    "result": summary,
                }
            ],
            assessment=assessment,
            assessment_summary=summary,
            result_summary=summary,
            validations=[
                (
                    "历史 AgentRun result.json 报告 validation.passed=true。"
                    if validation_passed
                    else "历史 AgentRun result.json 未报告 validation.passed=true。"
                )
            ],
            risks=["历史结果来自派生记录，未重新执行当时的 Git 操作或验证命令。"],
            feedback_mode=feedback_mode,
            feedback_reason=feedback_reason,
            cwd=session.cwd,
            task_id=new_task_id,
            task_type="git",
            tags=["historical-backfill"],
            extensions={
                "historical_backfill": {
                    "source_kind": "codex_rollout_agentrun",
                    "source_fingerprint": result_fingerprint,
                    "source_session_fingerprint": _fingerprint(session.session_id),
                    "source_run_id": run_id,
                    "observed_at": observed_at.isoformat(timespec="seconds"),
                    "recorded_at": migration_time.isoformat(timespec="seconds"),
                    "migration_window": migration_window,
                }
            },
            evidence_source="derived",
            input_completeness="partial",
            evidence_notes=[
                "由历史 Codex AgentRun 输入与 result.json 重建；未复制 Provider transcript、原始工具日志或完整执行器 prompt。"
            ],
            git_status="not_recorded",
            occurred_at=observed_at,
        )
    recovered_payload = deepcopy(write.payload)
    recovered_payload["updated_at"] = migration_time.isoformat(timespec="seconds")
    errors = TaskRecordCodec.validate(recovered_payload)
    if errors:
        raise TaskHistoryError(
            f"recovered TaskRecord is invalid for {run_id}: {'; '.join(errors)}"
        )
    new_path = store._task_path(
        project_id="global",
        task_id=new_task_id,
        date_text=observed_at.strftime("%Y-%m-%d"),
    )
    return BackfillAction(
        kind="recover",
        source_id=run_id,
        old_path=None,
        new_path=new_path,
        payload=recovered_payload,
    )


def _apply_actions(store: Any, actions: list[BackfillAction]) -> list[dict[str, str]]:
    applied: list[dict[str, str]] = []
    created_paths: list[Path] = []
    removed_records: list[tuple[Path, dict[str, Any]]] = []
    with store.locked():
        for action in actions:
            if action.new_path.exists() and action.new_path != action.old_path:
                raise TaskHistoryError(f"backfill target already exists: {action.new_path}")
        try:
            for action in actions:
                store._atomic_write(action.new_path, action.payload)
                if action.new_path != action.old_path:
                    created_paths.append(action.new_path)
                applied.append({"action": "write", "path": _relative(action.new_path)})
            for action in actions:
                if action.old_path is None or action.old_path == action.new_path:
                    continue
                old_payload = store._read_json(action.old_path)
                action.old_path.unlink()
                removed_records.append((action.old_path, old_payload))
                applied.append({"action": "delete", "path": _relative(action.old_path)})
        except BaseException:
            for path in reversed(created_paths):
                path.unlink(missing_ok=True)
            for path, payload in removed_records:
                store._atomic_write(path, payload)
            raise
    return applied


def backfill_codex_history(
    store: Any,
    *,
    from_date: str,
    to_date: str,
    codex_homes: list[Path] | None = None,
    sn_runs_root: Path | None = None,
    write: bool = False,
    duplicate_policy: str = "strict",
) -> dict[str, Any]:
    """Plan or apply deterministic historical Codex TaskRecord recovery."""
    start = _parse_date(from_date, label="--from")
    end = _parse_date(to_date, label="--to")
    if start > end:
        raise TaskHistoryError("--from must be on or before --to")
    timezone = ZoneInfo("Asia/Shanghai")
    migration_time = datetime.now(timezone).replace(microsecond=0)
    migration_window = f"{start.isoformat()}..{end.isoformat()}"
    if not codex_homes:
        raise TaskHistoryError(
            "legacy Codex backfill requires at least one explicit --codex-home"
        )
    if sn_runs_root is None:
        raise TaskHistoryError(
            "legacy Codex backfill requires an explicit --sn-runs-root"
        )
    homes = list(codex_homes)
    runs_root = sn_runs_root

    sessions, duplicate_sessions, warnings = _load_sessions(
        homes,
        start=start,
        end=end,
        timezone=timezone,
        duplicate_policy=duplicate_policy,
    )
    actions: list[BackfillAction] = []
    known_source_ids: set[str] = set()
    for path in store.storage.task_paths():
        payload = store._read_json(path)
        historical = (payload.get("extensions") or {}).get("historical_backfill") or {}
        source_run_id = historical.get("source_run_id")
        if isinstance(source_run_id, str):
            known_source_ids.add(source_run_id)
        if historical.get("source_kind") not in HISTORICAL_SOURCE_KINDS:
            continue
        observed_at = _parse_timestamp(
            historical.get("observed_at"),
            label=f"{path} historical_backfill.observed_at",
        )
        if not start <= observed_at.astimezone(timezone).date() <= end:
            continue
        action = _migration_action(
            store,
            path=path,
            payload=payload,
            timezone=timezone,
            migration_time=migration_time,
        )
        if action is not None:
            actions.append(action)

    missing_results: list[str] = []
    for run_id, (session, prompt) in sorted(_session_agentruns(sessions).items()):
        result_path = _result_path(runs_root, run_id)
        result = _read_agentrun_result(result_path, run_id)
        if result is None:
            missing_results.append(run_id)
            continue
        action = _recovery_action(
            store,
            session=session,
            prompt=prompt,
            run_id=run_id,
            result=result,
            start=start,
            end=end,
            timezone=timezone,
            migration_time=migration_time,
            migration_window=migration_window,
            known_source_ids=known_source_ids,
        )
        if action is not None:
            actions.append(action)

    canonical_ids: dict[str, str] = {}
    target_paths: set[Path] = set()
    for action in actions:
        task_id = str(action.payload["task_id"])
        owner = canonical_ids.get(task_id)
        if owner is not None:
            raise TaskHistoryError(
                f"backfill task_id collision: {task_id} from {owner} and {action.source_id}"
            )
        canonical_ids[task_id] = action.source_id
        if action.new_path in target_paths:
            raise TaskHistoryError(f"backfill path collision: {action.new_path}")
        target_paths.add(action.new_path)

    applied = _apply_actions(store, actions) if write else []
    counts = {
        "migrate": sum(action.kind == "migrate" for action in actions),
        "recover": sum(action.kind == "recover" for action in actions),
        "total": len(actions),
    }
    return {
        "ok": True,
        "mode": "write" if write else "dry-run",
        "window": migration_window,
        "codex_homes": [str(path) for path in homes],
        "session_count": len(sessions),
        "duplicate_session_count": duplicate_sessions,
        "duplicate_policy": duplicate_policy,
        "counts": counts,
        "actions": [
            {
                "kind": action.kind,
                "source_id": action.source_id,
                "task_id": action.payload["task_id"],
                "from_path": _relative(action.old_path) if action.old_path else None,
                "to_path": _relative(action.new_path),
            }
            for action in actions
        ],
        "missing_result_run_ids": missing_results,
        "warnings": warnings,
        "applied": applied,
    }
