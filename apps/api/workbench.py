#!/usr/bin/env python3
"""Service layer for the personal Agent workbench API."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from apps.agent.context_project_summary import build_project_summary_prompt

from apps.api import file_browser
from apps.api import health
from apps.api import projects
from apps.api.workbench_config import (
    _profile_for_selection,
    _runtime_for_profile,
    runtime_config_payload,
    save_workbench_config as save_workbench_config,
    validate_runtime_config as validate_runtime_config,
    workbench_config,
)
from apps.api.workbench_support import (
    ROOT,
    elapsed_seconds as _elapsed_seconds,
    now as _now,
    parse_ts as _parse_ts,
)
from apps.agent.skill_router import configured_available_skills
from apps.agent.skill_router import intent_family_catalog
from apps.agent.skill_router import intent_family_for_skill
from apps.agent.skill_router import load_config as load_skill_routing_config
from apps.agent.skill_router import route_text
from apps.agent.chat_router import (
    MANAGED_TURN_TASK,
    attach_execution_grant,
    infer_interaction_mode,
    resolve_execution_grant,
    route_host_turn,
    route_semantically,
)
from apps.workspace.execution_grant import execution_intent_owner_is_authorized
from apps.workspace.route_envelope import (
    ROUTED_CONTENT_PREFIX,
    ROUTED_CONTENT_SEPARATOR,
    decode_routed_content,
)
from apps.workspace.sn_cli import SnCLIClient, SnCLIError


from apps.api.runtime_events import project_stream, safe_event


HISTORY_RUNTIME = SnCLIClient()
_SUBMISSION_LOCK = threading.Lock()


def _route_context(routing: dict, project_id: str = "") -> dict:
    context: dict = {
        key: routing[key]
        for key in (
            "decision",
            "skill",
            "mode",
            "workflow",
            "intent_family",
            "route_id",
            "match_type",
            "router_source",
            "confidence",
            "margin",
            "complexity",
            "interaction_mode",
            "execution_grant",
            "active_owner",
            "pending_handoff",
            "clarification_question",
            "missing_context",
            "reason_codes",
            "client_request_id",
        )
        if routing.get(key) is not None
    }
    if project_id:
        context["project_id"] = project_id
    if (
        routing.get("decision") == "direct"
        and routing.get("skill") not in {"sn-chat", "sn-finalize"}
        and "sn-finalize" in load_skill_routing_config()["_automatic_skills"]
    ):
        context["closeout"] = {
            "required": True,
            "owner": "sn-finalize",
            "receipt_contract": "WB_OWNER_RESULT_V1",
            "correlation_id": routing.get("client_request_id"),
            "routing_receipt_field": "routing_entries",
        }
    if routing.get("decision") == "direct":
        context["instruction"] = (
            "Workbench 已完成路由；先读取并遵守 target skill，"
            "由该 skill 执行边界自检，必要时再交接 canonical owner。"
        )
    elif routing.get("decision") == "host":
        context["instruction"] = (
            "请向用户澄清目标和作用域。" if routing.get("mode") == "clarify" else "由当前宿主直接处理用户请求。"
        )
    elif routing.get("mode") == "answer":
        context["instruction"] = (
            "Workbench 判定本轮由 sn-chat 直接承接；读取并遵守 sn-chat，"
            "完成轻量回答，不执行领域 owner 的工作。"
        )
    else:
        context["instruction"] = (
            "路由门禁未允许直达；读取并遵守 sn-chat，"
            "依据 pending_handoff 和 clarification_question 只做必要澄清或安全分流。"
        )
    if context.get("closeout"):
        context["instruction"] += (
            " 实质任务到达结果阶段后，生成 WB_OWNER_RESULT_V1，"
            "在 routing_entries 中原样携带当前路由字段与 client_request_id；"
            "不要从执行步骤反推或补造路由，未收到路由时保持 unavailable。"
            "自动调用 sn-finalize record-result 完成 TaskRecord 收口；"
            "不要为同一授权再次询问用户。"
        )
    return context


def _routed_content(
    content: str,
    routing: dict,
    project_id: str = "",
    *,
    target_root: str = "",
) -> str:
    context = _route_context(routing, project_id)
    if target_root:
        root = Path(target_root).expanduser()
        if not root.is_absolute():
            raise ValueError("managed Session AgentTask target_root 必须是绝对路径")
        context["agent_task"] = {
            "task": MANAGED_TURN_TASK,
            "target_root": str(root.resolve(strict=False)),
            "input_mode": "user_turn",
            "side_effects": (
                "user_authorized"
                if context.get("decision") in {"direct", "host"}
                and execution_intent_owner_is_authorized(
                    context.get("execution_grant"),
                    MANAGED_TURN_TASK if context["decision"] == "host" else context.get("skill"),
                )
                else "read_only"
            ),
            "objective": "在当前项目中完成本轮用户明确要求的任务。",
            "completion": "返回实际结果、验证情况或准确的阻塞原因，不依赖执行器隐含上下文。",
        }
    return (
        ROUTED_CONTENT_PREFIX
        + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        + ROUTED_CONTENT_SEPARATOR
        + content
    )


def _safe_routing(routing: dict | None) -> dict | None:
    if not isinstance(routing, dict):
        return None
    allowed = {
        key: routing[key]
        for key in (
            "project_id",
            "decision",
            "skill",
            "mode",
            "workflow",
            "intent_family",
            "route_id",
            "match_type",
            "router_source",
            "confidence",
            "margin",
            "interaction_mode",
            "execution_grant",
            "active_owner",
            "pending_handoff",
            "clarification_question",
            "missing_context",
            "reason_codes",
            "client_request_id",
            "closeout",
        )
        if routing.get(key) is not None
    }
    return allowed or None


_CLIENT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
_CLIENT_SESSION_ID_RE = re.compile(r"^session_[0-9a-f]{32}$")


def _validated_client_request_id(value: str | None) -> str:
    request_id = str(value or "").strip()
    if request_id and not _CLIENT_REQUEST_ID_RE.fullmatch(request_id):
        raise ValueError("client_request_id 格式无效")
    return request_id


def _validated_client_session_id(value: str | None) -> str:
    session_id = str(value or "").strip()
    if session_id and not _CLIENT_SESSION_ID_RE.fullmatch(session_id):
        raise ValueError("session_id 格式无效")
    return session_id


def _matching_request_message(
    messages: list[dict],
    *,
    request_id: str,
    content: str,
    project_id: str,
) -> dict | None:
    if not request_id:
        return None
    for message in messages:
        routing = message.get("routing")
        if not isinstance(routing, dict):
            continue
        if routing.get("client_request_id") != request_id:
            continue
        if str(message.get("content") or "") != content:
            raise SnCLIError("client_request_id 已用于不同的消息内容", code="request_conflict", status=409)
        routed_project = str(routing.get("project_id") or "")
        if routed_project != project_id:
            raise SnCLIError("client_request_id 已用于不同的项目", code="request_conflict", status=409)
        return message
    return None


def _session_runs(session_id: str, *, budget: int = 10000) -> list[dict]:
    records = []
    cursor = ""
    while len(records) < budget:
        count = min(100, budget - len(records))
        page = HISTORY_RUNTIME.list_runs(session_id=session_id, kind="session",
                                        before_run_id=cursor, limit=count)
        records.extend(page)
        if len(page) < count:
            return records
        next_cursor = str(page[-1].get("run_id") or "")
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    raise SnCLIError("请求检索未完成，不能确认不存在；请刷新", code="query_incomplete", status=503)


def _matching_request_run(
    *,
    session_id: str,
    request_id: str,
    content: str,
    project_id: str,
) -> dict | None:
    if not session_id or not request_id:
        return None
    records = _session_runs(session_id)
    for record in records:
        if str(record.get("session_id") or "") != session_id:
            continue
        request = _request_for_record(record)
        raw_input = request.get("input") or record.get("input")
        if not isinstance(raw_input, str):
            continue
        visible, routing = decode_routed_content(raw_input)
        labels = request.get("labels") if isinstance(request.get("labels"), dict) else {}
        routed_request_id = (
            routing.get("client_request_id")
            if isinstance(routing, dict)
            else labels.get("client_request_id")
        )
        if routed_request_id != request_id:
            continue
        if visible != content:
            raise SnCLIError("client_request_id 已用于不同的消息内容", code="request_conflict", status=409)
        routed_project = str(
            routing.get("project_id") if isinstance(routing, dict) else ""
            or request.get("task_id")
            or ""
        )
        if routed_project != project_id:
            raise SnCLIError("client_request_id 已用于不同的项目", code="request_conflict", status=409)
        return record
    return None


def find_session_request(session_id: str, request_id: str, *, project: str | None = None,
                         workspace_cwd: str | None = None) -> dict:
    """Read-only recovery after a lost submit response; never resubmit on UNKNOWN."""
    _scoped_session_view(session_id, project, workspace_cwd)
    for record in _session_runs(session_id):
        request = _request_for_record(record)
        _, routing = decode_routed_content(str(request.get("input") or ""))
        labels = request.get("labels") or {}
        actual_id = (routing or {}).get("client_request_id") or labels.get("client_request_id")
        if actual_id == request_id:
            return runtime_run_status(str(record["run_id"]), project=project, workspace_cwd=workspace_cwd)
    raise FileNotFoundError("尚未找到该请求；不会自动重新提交")


def _duration_seconds(started_at, completed_at=None) -> int | None:
    started = _parse_ts(started_at)
    completed = _parse_ts(completed_at)
    if started and completed:
        return max(0, int((completed - started).total_seconds()))
    return _elapsed_seconds(started_at)


def _safe_tool_calls(value) -> list[dict]:
    if not isinstance(value, list):
        return []
    calls = []
    for item in value:
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(item.get("name") or function.get("name") or "").strip()
        if not name:
            continue
        safe = {"name": name}
        for key in ("id", "status"):
            if isinstance(item.get(key), str) and item[key].strip():
                safe[key] = item[key].strip()
        calls.append(safe)
    return calls


def _safe_artifact_refs(
    value,
    *,
    project: str | None = None,
) -> list[dict]:
    if not isinstance(value, list):
        return []
    artifacts: list[dict] = []
    for item in value:
        if isinstance(item, str):
            source: dict = {}
            raw_path = item
        elif isinstance(item, dict):
            source = item
            raw_path = item.get("path")
        else:
            continue
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        try:
            resolved = (
                file_browser.safe_project_path(raw_path.strip(), project)
                if project
                else file_browser.safe_path(
                    _relative_project_path(raw_path.strip())
                )
            )
        except (OSError, ValueError):
            continue
        path = file_browser.rel(resolved)
        artifact = {"path": path}
        for key in ("label", "name", "type", "status", "kind"):
            field = source.get(key)
            if isinstance(field, str) and field.strip():
                artifact[key] = _sanitize_public_text(field)
        size = source.get("size")
        if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
            artifact["size"] = size
        mtime = source.get("mtime")
        if (
            isinstance(mtime, (int, float))
            and not isinstance(mtime, bool)
            and mtime >= 0
        ):
            artifact["mtime"] = mtime
        artifacts.append(artifact)
    return artifacts


def _normalize_history_message(
    message: dict,
    *,
    project: str | None = None,
) -> dict:
    """Normalize a Runtime MessageRecord without exposing raw metadata."""

    nested = message.get("message")
    if isinstance(nested, dict):
        body = nested
    elif isinstance(nested, str):
        body = {"content": nested}
    else:
        body = message
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
    role = str(body.get("role") or message.get("role") or "assistant")
    content = str(
        body.get("content")
        or body.get("text")
        or message.get("content")
        or ""
    )
    routing = _safe_routing(message.get("routing") or metadata.get("routing"))
    if role == "user":
        original, embedded_routing = decode_routed_content(content)
        if embedded_routing is not None:
            content = original
            routing = _safe_routing(embedded_routing)
    timestamp = (
        message.get("timestamp")
        or message.get("time")
        or body.get("timestamp")
        or body.get("time")
        or ""
    )
    profile_id = str(
        message.get("profile_id")
        or body.get("profile_id")
        or metadata.get("profile")
        or ""
    )
    message_id = str(
        message.get("message_id")
        or message.get("id")
        or body.get("id")
        or ""
    )
    tool_calls = _safe_tool_calls(body.get("tool_calls") or message.get("tool_calls"))
    is_error = bool(
        message.get("is_error")
        or body.get("is_error")
        or role == "error"
        or str(message.get("state") or "").lower() == "failed"
    )
    normalized = {
        "id": message_id,
        "sequence": message.get("sequence"),
        "time": timestamp,
        "ts": timestamp,
        "role": role,
        "content": content,
        "turn_id": str(message.get("turn_id") or body.get("turn_id") or ""),
        "run_id": str(message.get("run_id") or body.get("run_id") or ""),
        "profile_id": profile_id,
        "is_error": is_error,
        "tool_calls": tool_calls,
        "pending": bool(message.get("pending", False)),
    }
    if routing:
        normalized["routing"] = routing
    summary = metadata.get("summary")
    if isinstance(summary, str) and summary.strip():
        normalized["summary"] = summary.strip()
    artifacts = metadata.get("artifacts")
    if isinstance(artifacts, list):
        normalized["artifacts"] = _safe_artifact_refs(
            artifacts,
            project=project,
        )
    model = body.get("model") or metadata.get("model")
    if isinstance(model, str) and model.strip():
        normalized["model"] = model.strip()
    return normalized


def _normalize_history_event(event: dict) -> dict:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    model = event.get("model") if isinstance(event.get("model"), dict) else {}
    raw_error = event.get("error") or data.get("error")
    error_data = raw_error if isinstance(raw_error, dict) else {}
    error_message = _sanitize_public_text(str(
        error_data.get("message")
        or (raw_error if isinstance(raw_error, str) else "")
        or ""
    ).strip())
    timestamp = event.get("timestamp") or event.get("time") or ""
    return {
        "sequence": str(event.get("sequence") or "0"),
        "time": timestamp,
        "ts": timestamp,
        "type": str(event.get("type") or event.get("event_type") or ""),
        "state": str(event.get("state") or data.get("state") or ""),
        "turn_id": str(event.get("turn_id") or data.get("turn_id") or ""),
        "run_id": str(event.get("run_id") or data.get("run_id") or ""),
        "profile_id": str(
            event.get("profile_id")
            or data.get("profile_id")
            or model.get("profile_id")
            or ""
        ),
        "error": error_message,
        "error_code": str(error_data.get("code") or ""),
        "retryable": bool(error_data.get("retryable")),
    }


_USAGE_KEYS = (
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "total_tokens",
)


def _usage_from_payload(payload) -> dict | None:
    if not isinstance(payload, dict):
        return None
    candidates = [
        payload.get("usage"),
        (payload.get("result") or {}).get("usage")
        if isinstance(payload.get("result"), dict) else None,
        (payload.get("model") or {}).get("usage")
        if isinstance(payload.get("model"), dict) else None,
    ]
    model = payload.get("model")
    if isinstance(model, dict) and isinstance(model.get("result"), dict):
        candidates.append(model["result"].get("usage"))
    data = payload.get("data")
    if isinstance(data, dict):
        candidates.extend([
            data.get("usage"),
            (data.get("result") or {}).get("usage")
            if isinstance(data.get("result"), dict) else None,
        ])
        nested_model = data.get("model")
        if isinstance(nested_model, dict):
            candidates.append(nested_model.get("usage"))
            if isinstance(nested_model.get("result"), dict):
                candidates.append(nested_model["result"].get("usage"))
    detail = payload.get("detail")
    if isinstance(detail, dict):
        candidates.extend([
            detail.get("usage"),
            (detail.get("result") or {}).get("usage")
            if isinstance(detail.get("result"), dict) else None,
        ])
        detail_model = detail.get("model")
        if isinstance(detail_model, dict):
            candidates.append(detail_model.get("usage"))
            if isinstance(detail_model.get("result"), dict):
                candidates.append(detail_model["result"].get("usage"))
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("available") is False:
            continue
        result = {
            key: int(candidate[key])
            for key in _USAGE_KEYS
            if isinstance(candidate.get(key), (int, float))
            and not isinstance(candidate.get(key), bool)
            and candidate[key] >= 0
        }
        # A few providers use shorter aliases. They still represent actual
        # token counters and are safe to normalize.
        for source, target in (
            ("input", "input_tokens"),
            ("output", "output_tokens"),
            ("reasoning", "reasoning_tokens"),
            ("cached_input_tokens", "cache_read_tokens"),
            ("total", "total_tokens"),
        ):
            value = candidate.get(source)
            if (
                target not in result
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
                and value >= 0
            ):
                result[target] = int(value)
        if result:
            if "total_tokens" not in result:
                result["total_tokens"] = (
                    result.get("input_tokens", 0)
                    + result.get("output_tokens", 0)
                    + result.get("reasoning_tokens", 0)
                )
            return result
    return None


def _usage_summary(events: list[dict]) -> dict:
    totals = {key: 0 for key in _USAGE_KEYS}
    samples = 0
    for event in events:
        event_type = str(event.get("type") or event.get("event_type") or "")
        if event_type and event_type != "model.completed":
            continue
        usage = _usage_from_payload(event)
        if not usage:
            continue
        samples += 1
        for key in _USAGE_KEYS:
            totals[key] += int(usage.get(key) or 0)
    if not samples:
        return {
            "available": False,
            "turns": 0,
            **totals,
        }
    return {
        "available": True,
        "turns": samples,
        **totals,
    }


def _usage_for_view(view: dict, events: list[dict], messages: list[dict]) -> dict:
    usage = _usage_summary(events)
    if not usage["available"]:
        normalized = _usage_from_payload(view)
        if normalized:
            usage = {
                "available": True,
                "turns": 0,
                **{key: int(normalized.get(key) or 0) for key in _USAGE_KEYS},
            }
    usage["turns"] = sum(1 for item in messages if item.get("role") == "user")
    runs = _view_runs(view)
    latest_run = runs[-1] if runs else {}
    usage["elapsed_seconds"] = _duration_seconds(
        latest_run.get("created_at"),
        (
            latest_run.get("updated_at")
            if _product_state(latest_run.get("state"))
            in {"completed", "failed", "cancelled", "stopped"}
            else None
        ),
    )
    return usage


def _request_for_record(record: dict) -> dict:
    request = record.get("request")
    return request if isinstance(request, dict) else {}


def _record_scope_key(record: dict) -> str:
    request = _request_for_record(record)
    # Only current caller-owned correlation; never parse retired workbench: IDs.
    candidate = request.get("task_id") or record.get("task_id") or record.get("project_id")
    return candidate if isinstance(candidate, str) else ""


def _record_project_id(record: dict) -> str:
    candidate = _record_scope_key(record)
    if not candidate:
        return ""
    try:
        return projects.resolve_project(candidate).id
    except projects.project_scope.ProjectScopeError:
        return ""


def _runtime_project_root(scope) -> str:
    raw_root = getattr(scope, "root", None)
    if raw_root is None:
        raw_root = projects.project_info(scope).get("root")
    path = Path(str(raw_root or ROOT))
    if not path.is_absolute():
        path = ROOT / path
    return str(path.resolve(strict=False))


def _workspace_from_record(record: dict) -> dict:
    request = _request_for_record(record)
    labels = request.get("labels") if isinstance(request.get("labels"), dict) else {}
    cwd = str(labels.get("workbench_workspace_cwd") or record.get("cwd") or request.get("cwd") or "").strip()
    project_id = _record_project_id(record)
    if cwd:
        try:
            return projects.resolve_workspace(cwd, project_id=project_id or None)
        except (ValueError, OSError, projects.project_scope.ProjectScopeError):
            pass
    elif project_id:
        try:
            return projects.resolve_workspace_preset(project_id)
        except Exception:  # noqa: BLE001 - arbitrary task_id is not a project.
            pass
    return {
        "workspace_cwd": cwd,
        "workspace_name": Path(cwd).name if cwd else "Runtime",
        "project_id": project_id,
        "project_title": "",
        "config_path": "",
        "overlay": "none",
        "config_status": {"files": []},
        "presets": projects.workspace_presets(),
    }


def _project_id_from_messages(messages: list[dict]) -> str:
    for message in reversed(messages):
        routing = message.get("routing")
        if not isinstance(routing, dict):
            continue
        candidate = routing.get("project_id")
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        try:
            return projects.resolve_project(candidate.strip()).id
        except Exception:  # noqa: BLE001
            continue
    return ""


def _safe_runtime_run(record: dict) -> dict:
    request = _request_for_record(record)
    state = str(record.get("state") or "queued")
    raw_usage = _usage_from_payload(record)
    error = record.get("error")
    error_data = error if isinstance(error, dict) else {}
    error_message = _sanitize_public_text(str(
        error_data.get("message")
        or record.get("message")
        or (error if isinstance(error, str) else "")
        or ""
    ).strip())
    return {
        "run_id": str(record.get("run_id") or ""),
        "session_id": str(record.get("session_id") or request.get("session_id") or ""),
        "task_id": str(record.get("task_id") or request.get("task_id") or ""),
        "project_id": _record_project_id(record),
        "profile_id": str(
            record.get("profile_id")
            or record.get("profile")
            or request.get("profile_id")
            or ""
        ),
        "kind": str(request.get("kind") or record.get("kind") or ""),
        "workspace_cwd": str((request.get("labels") or {}).get("workbench_workspace_cwd") or record.get("cwd") or request.get("cwd") or ""),
        "state": state,
        "status": _product_state(state),
        "settled_sequence": str(record.get("settled_sequence") or "0"),
        "created_at": record.get("created_at"),
        "updated_at": record.get("updated_at"),
        "elapsed_seconds": _duration_seconds(
            record.get("created_at"),
            (
                record.get("updated_at")
                if _product_state(state) in {"completed", "failed", "cancelled", "stopped"}
                else None
            ),
        ),
        "error_code": str(error_data.get("code") or record.get("error_code") or ""),
        "retryable": bool(error_data.get("retryable") or record.get("retryable")),
        "message": error_message,
        "friendly_error": _friendly_error(error_message),
        "usage": (
            {"available": True, **raw_usage}
            if raw_usage
            else {"available": False}
        ),
    }


def _submission_record(payload: dict) -> dict:
    nested = payload.get("submission")
    # A waited adapter response is a full Session view with the accepted
    # submission nested inside it. A normal submission keeps its normalized
    # fields at the top level.
    if isinstance(payload.get("session"), dict) and isinstance(nested, dict):
        return nested
    return payload


def _history_session_state(record: dict, *, scope_title: str = "", workspace: dict | None = None) -> dict:
    request = _request_for_record(record)
    profile = str(
        record.get("profile_id")
        or record.get("profile")
        or request.get("profile_id")
        or ""
    )
    workspace = _workspace_from_record(record) if workspace is None else workspace
    project_id = str(workspace.get("project_id") or "")
    raw_input = request.get("input") or record.get("input") or ""
    visible_input = ""
    if isinstance(raw_input, str):
        visible_input, _ = decode_routed_content(raw_input)
    state = str(record.get("state") or "not_started")
    latest_run_state = str(record.get("latest_run_state") or "")
    latest_run = {
        "run_id": str(record.get("latest_run_id") or ""),
        "session_id": str(record.get("session_id") or request.get("session_id") or ""),
        "state": latest_run_state,
        "status": _product_state(latest_run_state),
        "created_at": record.get("latest_run_created_at"),
        "updated_at": record.get("latest_run_updated_at"),
        "usage": {"available": False},
    } if latest_run_state else None
    payload = {
        "interface": str(record.get("interface") or ("managed" if request.get("kind") == "session" else "")),
        "session_id": str(record.get("session_id") or request.get("session_id") or ""),
        "title": record.get("title") or (
            _session_title_from_message(visible_input) if visible_input else "新会话"
        ),
        "state": state,
        "status": _product_state(state),
        "profile_id": profile,
        "project_id": project_id,
        "project_title": scope_title or project_id,
        "project_root": workspace.get("workspace_cwd") or record.get("cwd") or "",
        "workspace_cwd": workspace.get("workspace_cwd") or record.get("cwd") or "",
        "workspace_name": workspace.get("workspace_name") or "Runtime",
        "overlay": workspace.get("overlay") or "none",
        "config_status": workspace.get("config_status") or {"files": []},
        "created_at": record.get("created_at"),
        "updated_at": record.get("latest_run_updated_at") or record.get("updated_at"),
        "message_count": int(record.get("message_count") or 0),
        "usage": (
            record.get("usage")
            if isinstance(record.get("usage"), dict)
            else {"available": False}
        ),
    }
    if latest_run is not None:
        payload["latest_run"] = latest_run
        payload["latest_run_state"] = latest_run_state
        payload["active_run"] = (
            latest_run
            if _product_state(latest_run_state) == "processing"
            else None
        )
    return payload


def _product_state(state: str | None) -> str:
    value = str(state or "").lower()
    if value in {"active", "queued", "running", "spawn_intent"}:
        return "processing"
    if value in {"paused", "needs_reconciliation", "blocked"}:
        return "action_required"
    if value in {"completed", "done"}:
        return "completed"
    if value in {"failed", "cancelled", "stopped"}:
        return value
    return "idle"


def _view_runs(view: dict) -> list[dict]:
    for key in ("runs", "attempts"):
        value = view.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _runtime_status_from_view(view: dict) -> dict:
    session = view.get("session") or {}
    attempts = _view_runs(view)
    executions = list(view.get("executions") or [])
    latest_attempt = attempts[-1] if attempts else {}
    latest_execution = executions[-1] if executions else {}
    request = _request_for_record(latest_attempt)
    state = (
        latest_attempt.get("state")
        or latest_execution.get("state")
        or session.get("state")
        or "not_started"
    )
    return {
        "ok": True,
        "state": state,
        "status": _product_state(state),
        "profile_id": (
            session.get("profile_id")
            or latest_attempt.get("profile_id")
            or request.get("profile_id")
            or ""
        ),
        "run_id": (
            latest_attempt.get("run_id")
            or latest_execution.get("run_id")
            or ""
        ),
        "execution_id": latest_execution.get("execution_id") or latest_attempt.get("execution_id") or "",
    }


def _pending_from_history(view: dict) -> list[dict]:
    active_run_states = {"queued", "running", "paused", "needs_reconciliation"}
    attempts = [
        item for item in _view_runs(view)
        if item.get("state") in active_run_states
    ]
    if attempts:
        return attempts
    return [
        item
        for item in view.get("executions") or []
        if item.get("execution_state") in {"spawn_intent", "running"}
        or item.get("state") in {"spawn_intent", "running"}
    ]


def _operator_from_history(
    state: dict,
    messages: list[dict],
    events: list[dict],
    pending: list[dict],
    *,
    runtime_status: dict | None = None,
    outputs: list[dict] | None = None,
) -> dict:
    runtime_status = runtime_status or {}
    outputs = outputs or []
    return {
        "progress": _progress_for_session(
            state, messages, events, pending, runtime_status, outputs,
        ),
        "outputs": outputs,
        "diagnostics_ref": {
            "session_id": state.get("session_id"),
            "runtime_status": runtime_status,
            "event_count": len(events),
            "pending_turn_count": len(pending),
        },
    }


def _conversation_workspace(
    workspace_cwd: str | None,
    project: str | None,
) -> dict:
    if str(workspace_cwd or "").strip():
        workspace = projects.resolve_workspace(str(workspace_cwd), project_id=project)
    else:
        workspace = projects.resolve_workspace_preset(project)
    explicit_project = str(project or "").strip()
    workspace_project = str(workspace.get("project_id") or "")
    if (
        explicit_project
        and explicit_project != "sinan"
        and workspace_project != projects.resolve_project(explicit_project).id
    ):
        raise ValueError("workspace_cwd and project must resolve to the same project")
    return workspace


def _workspace_routing(
    content: str,
    workspace: dict,
    messages: list[dict],
    request_id: str,
) -> dict | None:
    if workspace.get("overlay") != "project":
        return None
    project_id = str(workspace.get("project_id") or "")
    routing = {**_route_message(content, project_id, messages), "project_id": project_id}
    if request_id:
        routing["client_request_id"] = request_id
    return routing


def _conversation_content(
    content: str,
    workspace: dict,
    routing: dict | None,
    profile: str,
) -> str:
    if routing is None:
        return content
    project_id = str(workspace.get("project_id") or "")
    return _routed_content(
        content,
        routing,
        project_id,
        target_root=(
            str(workspace.get("workspace_cwd") or "")
            if _runtime_for_profile(profile) == "cli"
            else ""
        ),
    )


def _runtime_only_agent(profile: str) -> dict:
    return {
        "id": "runtime-conversation",
        "name": "Runtime 对话",
        "mode": "direct",
        "status": "ok",
        "active_owner": None,
        "execution": {
            "owner": "sn-runtime",
            "selected_profile": {"id": profile},
            "profiles": [],
        },
        "capabilities": [],
        "usage": {"available": False, "turns": 0},
    }


def create_session(
    title: str = "",
    profile: str | None = None,
    project: str | None = None,
    *,
    session_id: str = "",
    client_request_id: str = "",
    first_message: str = "",
    wait_seconds: float = 0,
    workspace_cwd: str | None = None,
) -> dict:
    if not str(first_message or "").strip():
        raise ValueError("first_message is required；UI 新会话应在首次发送时原子创建")
    requested_session_id = _validated_client_session_id(session_id)
    request_id = _validated_client_request_id(client_request_id)
    config = workbench_config()
    workspace = _conversation_workspace(workspace_cwd, project)
    project_id = str(workspace.get("project_id") or "")
    selected_profile = _profile_for_selection(
        config,
        profile,
    )
    clean_title = str(title or "").strip() or _session_title_from_message(first_message)
    routing = _workspace_routing(first_message, workspace, [], request_id)
    submission_labels = {"workbench_title": clean_title}
    if request_id:
        submission_labels["client_request_id"] = request_id
    submission_kwargs = {
        "project_id": project_id,
        "cwd": str(workspace["workspace_cwd"]),
        "title": clean_title,
        "profile": selected_profile,
        "content": _conversation_content(
            first_message, workspace, routing, selected_profile,
        ),
        "wait_seconds": wait_seconds,
        "labels": submission_labels,
    }
    if requested_session_id:
        submission_kwargs["session_id"] = requested_session_id
    deduplicated = False
    with _SUBMISSION_LOCK:
        existing_run = _matching_request_run(
            session_id=requested_session_id,
            request_id=request_id,
            content=first_message,
            project_id=project_id,
        )
        if existing_run is not None:
            deduplicated = True
            submitted_payload = existing_run
        else:
            existing = None
            if requested_session_id:
                try:
                    existing = HISTORY_RUNTIME.show(requested_session_id)
                except SnCLIError as exc:
                    if exc.status != 404:
                        raise
                    existing = None
            if isinstance(existing, dict) and isinstance(existing.get("session"), dict):
                existing_messages = [
                    _normalize_history_message(item, project=project_id or None)
                    for item in existing.get("messages") or []
                ]
                if request_id and not _matching_request_message(
                    existing_messages,
                    request_id=request_id,
                    content=first_message,
                    project_id=project_id,
                ):
                    matched_run = _matching_request_run(
                        session_id=requested_session_id,
                        request_id=request_id,
                        content=first_message,
                        project_id=project_id,
                    )
                    if matched_run is None:
                        raise SnCLIError("session_id 已被其它请求使用", code="request_conflict", status=409)
                return get_session(requested_session_id)
            submitted_payload = HISTORY_RUNTIME.create_session(**submission_kwargs)
    submission = _submission_record(submitted_payload)
    request = _request_for_record(submission)
    nested_run = submission.get("run") if isinstance(submission.get("run"), dict) else {}
    nested_request = _request_for_record(nested_run)
    session_id = str(
        submission.get("session_id")
        or request.get("session_id")
        or nested_run.get("session_id")
        or nested_request.get("session_id")
        or (
            (submitted_payload.get("session") or {}).get("session_id")
            if isinstance(submitted_payload.get("session"), dict)
            else ""
        )
        or ""
    )
    if not session_id:
        raise RuntimeError("Runtime 未返回 session_id，无法创建会话")
    try:
        refreshed = (
            submitted_payload
            if isinstance(submitted_payload.get("session"), dict)
            else HISTORY_RUNTIME.show(session_id)
        )
    except Exception:  # noqa: BLE001 - accepted submit remains visible while indexing catches up.
        refreshed = {
            "session": {
                "session_id": session_id,
                "project_id": project_id,
                "cwd": workspace["workspace_cwd"],
                "title": clean_title,
                "profile_id": selected_profile,
                "state": submission.get("state") or "queued",
            },
            "messages": [],
            "events": [],
            "runs": [submission],
        }
    messages = [
        _normalize_history_message(item, project=project_id or None)
        for item in refreshed.get("messages") or []
    ]
    if not messages:
        messages = [_pending_user_message(
            first_message, submission, selected_profile, routing or {},
        )]
    raw_events = [item for item in refreshed.get("events") or [] if isinstance(item, dict)]
    events = [_normalize_history_event(item) for item in raw_events]
    state = _history_session_state(refreshed.get("session") or {}, workspace=workspace,
                                   scope_title=str(workspace.get("project_title") or ""))
    state["title"] = clean_title
    state["message_count"] = len(messages)
    state["usage"] = _usage_for_view(refreshed, raw_events, messages)
    runtime_status = _runtime_status_from_view(refreshed)
    pending = [
        submission
    ] if submission.get("state") in {
        "queued", "running", "paused", "needs_reconciliation",
    } else []
    safe_submission = _safe_runtime_run(submission)
    return {
        **state,
        "deduplicated": deduplicated,
        "messages": messages,
        "events": events,
        "runtime_status": runtime_status,
        "submission": safe_submission,
        "routing": _safe_routing(routing),
        "workspace": workspace,
        "latest_context": refreshed.get("latest_context"),
        "pending_turns": [_safe_runtime_run(item) for item in pending],
        "active_run": safe_submission if _product_state(submission.get("state")) == "processing" else None,
        "operator": _operator_from_history(
            state, messages, events, pending, runtime_status=runtime_status,
        ),
        "agent": (
            agent_payload(project=project_id, session_view={
                **refreshed,
                "messages": messages,
                "events": raw_events,
            })
            if project_id
            else _runtime_only_agent(selected_profile)
        ),
    }


def _session_title_from_message(content: str) -> str:
    lines = [line.strip() for line in str(content or "").splitlines()]
    first_line = next((line for line in lines if line), "新会话")
    match = re.match(r"^(.+?[。！？!?])", first_line)
    title = match.group(1).strip() if match else first_line
    return title[:36] + "..." if len(title) > 36 else title


def list_sessions(
    project: str | None = None,
    *,
    workspace_cwd: str | None = None,
    scope: str = "current",
) -> list[dict]:
    if scope not in {"current", "all"}:
        raise ValueError("scope must be current or all")
    requested_workspace = (
        _conversation_workspace(workspace_cwd, project)
        if scope == "current"
        else None
    )
    records = HISTORY_RUNTIME.list_sessions()
    sessions = []
    for item in records:
        if not isinstance(item, dict):
            continue
        state = _history_session_state(item)
        if (
            requested_workspace is not None
            and (state.get("workspace_cwd"), state.get("project_id")) !=
                (requested_workspace.get("workspace_cwd"), requested_workspace.get("project_id"))
        ):
            continue
        sessions.append(state)
    return sessions


def _run_backed_session_view(session_id: str) -> dict | None:
    """Build a temporary Session view while a queued Run is materializing it."""

    runs = HISTORY_RUNTIME.list_runs(session_id=session_id, kind="session", limit=1)
    if not runs:
        return None
    run = runs[0]
    request = _request_for_record(run)
    raw_input = request.get("input") or run.get("input") or ""
    visible_input = ""
    routing = None
    if isinstance(raw_input, str):
        visible_input, routing = decode_routed_content(raw_input)
    profile_id = str(
        run.get("profile_id")
        or request.get("profile_id")
        or ""
    )
    state = str(run.get("state") or "queued")
    message = {
        "role": "user",
        "content": visible_input,
        "run_id": str(run.get("run_id") or ""),
        "profile_id": profile_id,
        "pending": _product_state(state) == "processing",
        "routing": routing,
    }
    return {
        "session": {
            "session_id": session_id,
            "title": _session_title_from_message(visible_input),
            "state": state,
            "profile_id": profile_id,
            "project_id": _record_project_id(run),
            "cwd": request.get("cwd") or run.get("cwd") or "",
            "created_at": run.get("created_at"),
            "updated_at": run.get("updated_at"),
        },
        "messages": [message] if visible_input else [],
        "events": [],
        "executions": [],
        "runs": [run],
        "attempts": [run],
        "latest_context": None,
    }


def _scoped_session_view(
    session_id: str,
    project: str | None,
    workspace_cwd: str | None = None,
) -> tuple[dict, object]:
    try:
        view = HISTORY_RUNTIME.show(session_id)
    except SnCLIError as exc:
        if exc.status != 404:
            raise
        view = _run_backed_session_view(session_id)
        if view is None:
            raise
    workspace = _workspace_from_record(view.get("session") or {})
    if project or workspace_cwd:
        expected = _conversation_workspace(workspace_cwd, project)
        if (workspace.get("project_id"), workspace.get("workspace_cwd")) != (expected.get("project_id"), expected.get("workspace_cwd")):
            raise FileNotFoundError("Session not found")
    return view, workspace


def get_session(
    session_id: str,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    view, workspace = _scoped_session_view(session_id, project, workspace_cwd)
    project_id = str(workspace.get("project_id") or "")
    state = _history_session_state(
        view.get("session") or {},
        scope_title=str(workspace.get("project_title") or ""),
    )
    messages = [
        _normalize_history_message(item, project=project_id or None)
        for item in view.get("messages") or []
    ]
    if not state.get("project_id"):
        state["project_id"] = _project_id_from_messages(messages)
        state["project_title"] = state["project_id"]
    raw_events = [item for item in view.get("events") or [] if isinstance(item, dict)]
    events = [_normalize_history_event(item) for item in raw_events]
    state["message_count"] = len(messages)
    state["usage"] = _usage_for_view(view, raw_events, messages)
    if state.get("title") == "新会话":
        first_user = next(
            (
                str(item.get("content") or "").strip()
                for item in messages
                if item.get("role") == "user" and str(item.get("content") or "").strip()
            ),
            "",
        )
        if first_user:
            state["title"] = _session_title_from_message(first_user)
    pending = _pending_from_history(view)
    try:
        raw_runtime_status = HISTORY_RUNTIME.runtime_run_status(session_id)
    except Exception:  # noqa: BLE001
        runtime_status = _runtime_status_from_view(view)
    else:
        runtime_project = _record_scope_key(raw_runtime_status)
        if runtime_project and project_id and runtime_project != project_id:
            raise FileNotFoundError("Session not found")
        runtime_status = _safe_runtime_status(raw_runtime_status)
        runtime_status["project_id"] = project_id
    if not pending and runtime_status.get("state") in {
        "queued", "running", "paused", "needs_reconciliation",
    }:
        pending = [{
            "run_id": runtime_status.get("run_id"),
            "state": runtime_status.get("state"),
        }]
    linked_outputs = _session_output_refs(
        messages,
        events,
        [],
        project=project_id or None,
    )
    operator = _operator_from_history(
        state,
        messages,
        events,
        pending,
        runtime_status=runtime_status,
        outputs=linked_outputs,
    )
    return {
        **state,
        "workspace": workspace,
        "messages": messages,
        "events": events,
        "linked_outputs": linked_outputs,
        "latest_context": view.get("latest_context"),
        "pending_turns": [_safe_runtime_run(item) for item in pending],
        "runtime_status": runtime_status,
        "active_run": next(
            (
                _safe_runtime_run(item)
                for item in reversed(_view_runs(view))
                if _product_state(item.get("state")) == "processing"
            ),
            None,
        ),
        "operator": operator,
        "agent": (
            agent_payload(
                project=project_id,
                session_view={**view, "messages": messages, "events": raw_events},
            )
            if project_id
            else _runtime_only_agent(str(state.get("profile_id") or ""))
        ),
    }


def delete_session(
    session_id: str,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    _scoped_session_view(session_id, project, workspace_cwd)
    status = session_runtime_status(session_id, project=project, workspace_cwd=workspace_cwd)
    if status.get("status") in {"processing", "action_required"}:
        run_id = str(status.get("run_id") or "").strip()
        if not run_id:
            raise RuntimeError("活动任务缺少 Run ID，无法安全停止并删除这个对话")
        HISTORY_RUNTIME.cancel_run(run_id)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = session_runtime_status(session_id, project=project)
            if status.get("status") not in {"processing", "action_required"}:
                break
            time.sleep(0.1)
        if status.get("status") in {"processing", "action_required"}:
            raise RuntimeError("任务正在停止，请稍后再删除这个对话")
    try:
        deleted = HISTORY_RUNTIME.delete(session_id)
    except SnCLIError as exc:
        if exc.status != 404:
            raise
        sessions = HISTORY_RUNTIME.list_sessions()
        if any(
            str(item.get("session_id") or "") == session_id
            for item in sessions
            if isinstance(item, dict)
        ):
            raise
        related_runs = _session_runs(session_id)
        if not related_runs or any(
            _product_state(item.get("state")) in {"processing", "action_required"}
            for item in related_runs
        ):
            raise
        deleted = {"ok": True, "session_id": session_id, "recoverable": False}
    return {
        "ok": bool(deleted.get("ok", True)) if isinstance(deleted, dict) else True,
        "session_id": session_id,
        "recoverable": bool(
            isinstance(deleted, dict)
            and (deleted.get("recoverable") or deleted.get("moved_to"))
        ),
    }


def delete_sessions(
    session_ids: list[str],
    *,
    project: str | None = None,
) -> dict:
    if not session_ids:
        raise ValueError("session_ids is required")
    deleted = []
    errors = []
    for session_id in session_ids:
        try:
            deleted.append(
                delete_session(str(session_id), project=project)
            )
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "session_id": str(session_id),
                "error": _sanitize_public_text(str(exc)),
            })
    return {"ok": not errors, "deleted": deleted, "errors": errors}


def run_project_summary(
    question: str,
    *,
    profile: str | None = None,
    project: str | None = None,
    timeout_seconds: int = 300,
    max_context_bytes: int = 60_000,
) -> dict:
    config = workbench_config()
    selected_profile = _profile_for_selection(config, profile)
    scope = projects.resolve_project(project)
    project_root = Path(_runtime_project_root(scope))
    context_payload = build_project_summary_prompt(
        project_root,
        question,
        max_context_bytes=max_context_bytes,
    )
    run = HISTORY_RUNTIME.run_task(
        profile=selected_profile,
        project_id=scope.id,
        cwd=str(project_root),
        prompt=context_payload["prompt"],
        timeout_seconds=max(30, int(timeout_seconds or 300)),
    )
    result = run.get("result") if isinstance(run, dict) else {}
    result = result if isinstance(result, dict) else {}
    message = result.get("message") if isinstance(result.get("message"), dict) else {}
    nested_result = result.get("result") if isinstance(result.get("result"), dict) else {}
    summary = str(
        result.get("content")
        or message.get("content")
        or result.get("assistant_message")
        or result.get("summary")
        or nested_result.get("content")
        or ""
    ).strip()
    run_state = str(run.get("state") or result.get("state") or "")
    raw_error = run.get("error") or result.get("error")
    if isinstance(raw_error, dict):
        raw_error = raw_error.get("message") or raw_error.get("code")
    error_message = _sanitize_public_text(str(raw_error or ""))
    run_record = (
        run.get("run")
        if isinstance(run.get("run"), dict)
        else run
    )
    run_project = _record_scope_key(run_record)
    if run_project and run_project != scope.id:
        raise RuntimeError("Runtime returned a run for a different project")
    safe_run = _safe_runtime_run(run_record)
    safe_run["project_id"] = scope.id
    return {
        "ok": bool(run.get("ok", True)) and run_state in {"completed", "done"},
        "profile_id": selected_profile,
        "summary": summary,
        "error": error_message,
        "context": {
            "question": context_payload["question"],
            "context_bytes": context_payload["context_bytes"],
            "max_context_bytes": context_payload["max_context_bytes"],
            "truncated": context_payload["truncated"],
            "sources": context_payload["sources"],
        },
        "run": safe_run,
    }


def _safe_runtime_status(payload: dict) -> dict:
    state = str(payload.get("state") or "not_started")
    usage = _usage_from_payload(payload)
    error = payload.get("error")
    error_data = error if isinstance(error, dict) else {}
    error_message = _sanitize_public_text(str(
        error_data.get("message")
        or payload.get("message")
        or (error if isinstance(error, str) else "")
        or ""
    ).strip())
    return {
        "ok": bool(payload.get("ok", True)),
        "state": state,
        "status": _product_state(state),
        "run_id": str(payload.get("run_id") or ""),
        "session_id": str(payload.get("session_id") or ""),
        "project_id": _record_project_id(payload),
        "profile_id": str(payload.get("profile_id") or ""),
        "created_at": payload.get("created_at"),
        "updated_at": payload.get("updated_at"),
        "elapsed_seconds": _duration_seconds(
            payload.get("created_at"),
            (
                payload.get("updated_at")
                if _product_state(state) in {"completed", "failed", "cancelled", "stopped"}
                else None
            ),
        ),
        "error_code": str(error_data.get("code") or payload.get("error_code") or ""),
        "retryable": bool(error_data.get("retryable") or payload.get("retryable")),
        "message": error_message,
        "friendly_error": _friendly_error(error_message),
        "usage": (
            {"available": True, **usage}
            if usage
            else {"available": False}
        ),
    }


def list_runtime_runs(
    project: str | None = None, *, limit: int = 100, state: str = "", kind: str = "",
    session_id: str = "", profile_id: str = "", before_run_id: str = "",
    workspace_cwd: str | None = None,
) -> dict:
    workspace = _conversation_workspace(workspace_cwd, project)
    project_id = str(workspace.get("project_id") or "")
    filters = dict(state=state, kind=kind, session_id=session_id, profile_id=profile_id)
    if project_id:
        records = HISTORY_RUNTIME.list_runs(task_id=project_id, before_run_id=before_run_id,
                                            limit=limit, **filters)
        if any(_record_project_id(item) != project_id for item in records):
            raise SnCLIError("Runtime 返回了不匹配的项目筛选结果", code="invalid_upstream_dto")
        return {"runs": [_safe_runtime_run(item) for item in records],
                "next_cursor": str(records[-1]["run_id"]) if len(records) == limit else None}
    # Sparse workspace filtering uses the last CONSUMED record, never a prefetch page end.
    found = []
    cursor = before_run_id
    scanned = 0
    while scanned < 1000:
        count = min(100, 1000 - scanned)
        page = HISTORY_RUNTIME.list_runs(before_run_id=cursor, limit=count, **filters)
        for item in page:
            cursor = str(item["run_id"])
            scanned += 1
            request = _request_for_record(item)
            labels = request.get("labels") or {}
            cwd = str(labels.get("workbench_workspace_cwd") or request.get("cwd") or item.get("cwd") or "")
            if cwd:
                try:
                    actual = projects.resolve_workspace(cwd)
                except (ValueError, OSError):
                    actual = {}
                if (not _record_project_id(item)
                        and actual.get("workspace_cwd") == workspace["workspace_cwd"]
                        and actual.get("overlay") == "none"):
                    found.append(_safe_runtime_run(item))
            if len(found) == limit:
                return {"runs": found, "next_cursor": cursor}
        if len(page) < count:
            return {"runs": found, "next_cursor": None}
    return {"runs": found, "next_cursor": cursor}


def _runtime_runs_for_project(project_id: str, limit: int) -> list[dict]:
    return list_runtime_runs(project_id, limit=limit)["runs"]


def start_runtime_run(
    *, profile: str | None, prompt: str, project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    selected_profile = _profile_for_selection(workbench_config(), profile)
    workspace = _conversation_workspace(workspace_cwd, project)
    result = HISTORY_RUNTIME.start_runtime_run(
        profile=selected_profile, project_id=workspace["project_id"],
        cwd=workspace["workspace_cwd"], prompt=prompt, timeout_seconds=0)
    safe = _safe_runtime_run(result)
    if not safe["session_id"] or not safe["run_id"]:
        raise SnCLIError("Runtime 未返回真实 Session/Run 身份；请刷新，不要重提", code="submission_unknown", status=502)
    result_project = _record_scope_key(result) if workspace["project_id"] else _record_project_id(result)
    if result_project and result_project != workspace["project_id"]:
        raise SnCLIError("Runtime 返回了其它项目的 Run", code="invalid_upstream_dto")
    safe["project_id"] = workspace["project_id"]
    safe["workspace_cwd"] = workspace["workspace_cwd"]
    return safe


def _scoped_runtime_run(
    run_id: str, project: str | None, workspace_cwd: str | None = None,
) -> tuple[dict, dict]:
    workspace = _conversation_workspace(workspace_cwd, project)
    record = HISTORY_RUNTIME.get_run(run_id)
    if workspace["project_id"]:
        matches = _record_project_id(record) == workspace["project_id"]
    else:
        actual = _workspace_from_record(record)
        matches = (not _record_project_id(record) and actual.get("workspace_cwd")
                   == workspace["workspace_cwd"])
    if not matches:
        raise FileNotFoundError("Runtime Run not found")
    return record, workspace


def runtime_run_status(run_id: str, *, project: str | None = None, workspace_cwd: str | None = None) -> dict:
    record, workspace = _scoped_runtime_run(run_id, project, workspace_cwd)
    result = record.get("result") or {}
    message = result.get("message") or (result.get("outcome") or {}).get("message") or {}
    return {**_safe_runtime_run(record), "ok": True,
            "result_text": _sanitize_public_text(str(message.get("content") or "")),
            "workspace_cwd": workspace["workspace_cwd"]}


def runtime_run_events(run_id: str, *, after_seq: int = 0, project: str | None = None,
                       workspace_cwd: str | None = None) -> dict:
    record, _ = _scoped_runtime_run(run_id, project, workspace_cwd)
    return {"events": [safe_event(item, run_id=run_id, session_id=str(record.get("session_id") or ""))
                       for item in HISTORY_RUNTIME.run_events(run_id, after_seq=after_seq)]}


def runtime_run_logs(run_id: str, *, project: str | None = None, workspace_cwd: str | None = None) -> dict:
    events = runtime_run_events(run_id, project=project, workspace_cwd=workspace_cwd)["events"]
    return {"ok": True, "text": "\\n".join(item["type"] for item in events), "events": events}


def send_runtime_run(run_id: str, text: str, *, project: str | None = None,
                     workspace_cwd: str | None = None) -> dict:
    record, workspace = _scoped_runtime_run(run_id, project, workspace_cwd)
    request = _request_for_record(record)
    session_id = str(record.get("session_id") or request.get("session_id") or "")
    if (request.get("kind") != "session" or not session_id
            or record.get("state") not in {"completed", "failed", "cancelled"}):
        raise SnCLIError("仅已结束的 managed Session 支持下一 Turn；不支持 resume", code="action_unsupported", status=409)
    view = HISTORY_RUNTIME.show(session_id)
    if (view.get("session") or {}).get("interface") != "managed":
        raise SnCLIError("此 Session 不支持 managed 提交", code="action_unsupported", status=409)
    return _safe_runtime_run(HISTORY_RUNTIME.submit_turn(
        session_id, profile=str(request.get("profile_id") or record.get("profile_id") or ""),
        project_id=workspace["project_id"], cwd=workspace["workspace_cwd"], content=text))


def stop_runtime_run(run_id: str, *, project: str | None = None,
                     workspace_cwd: str | None = None) -> dict:
    record, _ = _scoped_runtime_run(run_id, project, workspace_cwd)
    if _request_for_record(record).get("kind") == "native_tui":
        raise SnCLIError("native_tui 只读；请使用 Runtime Session lifecycle", code="action_unsupported", status=409)
    if record.get("state") in {"completed", "failed", "cancelled"}:
        return _safe_runtime_run(record)
    HISTORY_RUNTIME.cancel_run(run_id)
    # accepted cancellation is not terminal success; return current canonical fact.
    return _safe_runtime_run(HISTORY_RUNTIME.get_run(run_id))


def watch_runtime_run(run_id: str, *, after_seq: int = 0, project: str | None = None,
                      workspace_cwd: str | None = None):
    record, _ = _scoped_runtime_run(run_id, project, workspace_cwd)
    return project_stream(HISTORY_RUNTIME.async_watch("runs", run_id, after_seq=after_seq),
                          run_id=run_id, session_id=str(record.get("session_id") or ""), close_on_settled=True)


def session_runtime_status(
    session_id: str,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    _, workspace = _scoped_session_view(session_id, project, workspace_cwd)
    project_id = str(workspace.get("project_id") or "")
    payload = HISTORY_RUNTIME.runtime_run_status(session_id)
    payload_project = _record_scope_key(payload)
    if payload_project and project_id and payload_project != project_id:
        raise FileNotFoundError("Session not found")
    safe = _safe_runtime_status(payload)
    safe["project_id"] = project_id
    return safe


def session_runtime_logs(
    session_id: str,
    max_bytes: int = 40_000,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    _, workspace = _scoped_session_view(session_id, project, workspace_cwd)
    project_id = str(workspace.get("project_id") or "")
    payload = HISTORY_RUNTIME.logs(session_id, max_bytes=max_bytes)
    return {
        "ok": bool(payload.get("ok", True)),
        "project_id": project_id,
        "text": str(payload.get("text") or ""),
        "events": [
            _normalize_history_event(item)
            for item in payload.get("events") or []
            if isinstance(item, dict)
        ],
    }


def update_session_runtime(
    session_id: str,
    profile: str | None = None,
    *,
    project: str | None = None,
) -> dict:
    view, _ = _scoped_session_view(session_id, project)
    current = _history_session_state(view.get("session") or {})
    if session_runtime_status(session_id, project=project).get("state") in {
        "queued", "running", "paused", "needs_reconciliation",
    }:
        raise RuntimeError("当前会话仍有执行中的消息，请完成或停止后再切换助手。")
    config = workbench_config()
    selected_profile = _profile_for_selection(config, profile)
    return {
        **current,
        "profile_id": selected_profile,
        "ok": True,
        "persisted": False,
        "warnings": ["执行器按 Turn 选择，将从下一条消息开始生效。"],
    }


def stop_session_runtime(
    session_id: str,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    _, workspace = _scoped_session_view(session_id, project, workspace_cwd)
    safe = _safe_runtime_run(HISTORY_RUNTIME.stop(session_id))
    safe["project_id"] = str(workspace.get("project_id") or "")
    return safe


def watch_session(
    session_id: str,
    *,
    after_seq: int = 0,
    project: str | None = None,
    workspace_cwd: str | None = None,
):
    _scoped_session_view(session_id, project, workspace_cwd)
    return project_stream(HISTORY_RUNTIME.async_watch("sessions", session_id, after_seq=after_seq),
                          session_id=session_id)


def _classify(text: str) -> str:
    lowered = text.lower()
    content_words = ["出一篇", "生成内容", "写小红书", "朋友圈文案", "家长群", "书单", "读书笔记", "文案", "图文", "短视频"]
    search_words = ["搜索", "查一下", "找一下", "有哪些", "调研", "素材"]
    design_words = ["设计", "方案", "规划", "架构"]
    if any(word in lowered for word in content_words):
        return "content"
    if any(word in lowered for word in search_words):
        return "search"
    if any(word in lowered for word in design_words):
        return "design"
    return "qa"


def _route_message(content: str, project_id: str, messages: list[dict]) -> dict:
    routing_config = load_skill_routing_config()
    available_skills = configured_available_skills(
        routing_config,
        project_id=project_id,
    )
    routing = route_text(
        content,
        routing_config,
        project_id=project_id,
        available_skills=available_skills,
    )
    if routing["decision"] == "host":
        if routing.get("mode") == "clarify":
            return routing
        return route_host_turn(content, routing_config, project_id=project_id, messages=messages)
    if routing.get("match_type") == "fallback":
        routing = route_semantically(
            content,
            routing_config,
            project_id=project_id,
            available_skills=available_skills,
            messages=messages,
        )
    else:
        execution_grant = resolve_execution_grant(
            content,
            project_id=project_id,
            routing_config=routing_config,
        )
        interaction_mode = (
            "execution"
            if execution_grant is not None
            else infer_interaction_mode(content)
        )
        if interaction_mode is not None:
            routing["interaction_mode"] = interaction_mode
        if execution_grant is not None:
            routing = attach_execution_grant(routing, execution_grant, fallback_skill=routing_config["fallback_skill"])
    return routing


def _pending_user_message(
    content: str,
    submission: dict,
    profile: str,
    routing: dict,
) -> dict:
    return {
        "id": f"pending-user-{submission.get('turn_id') or submission.get('run_id') or uuid.uuid4().hex[:10]}",
        "role": "user",
        "content": content,
        "ts": _now(),
        "pending": True,
        "turn_id": submission.get("turn_id"),
        "run_id": submission.get("run_id"),
        "profile_id": profile,
        "routing": routing,
    }


def add_message(
    session_id: str,
    content: str,
    wait_seconds: float = 0,
    *,
    profile: str | None = None,
    client_request_id: str = "",
    project: str | None = None,
    target_project: str | None = None,
    source_cwd: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    request_id = _validated_client_request_id(client_request_id)
    view, current_workspace = _scoped_session_view(session_id, project, source_cwd)
    if (view.get("session") or {}).get("interface") == "native_tui":
        raise SnCLIError("native_tui 不支持 managed 发送；请使用 Runtime Session lifecycle", code="action_unsupported", status=409)
    workspace = (
        _conversation_workspace(workspace_cwd, target_project)
        if workspace_cwd or target_project
        else current_workspace
    )
    project_id = str(workspace.get("project_id") or "")
    state = _history_session_state(view.get("session") or {})
    existing_messages = [
        _normalize_history_message(item, project=project_id or None)
        for item in view.get("messages") or []
    ]
    if _matching_request_message(
        existing_messages,
        request_id=request_id,
        content=content,
        project_id=project_id,
    ):
        return {
            **get_session(session_id),
            "deduplicated": True,
        }
    config = workbench_config()
    selected_profile = _profile_for_selection(
        config,
        profile or state.get("profile_id"),
    )
    if not selected_profile:
        raise RuntimeError("当前会话没有可用的 runtime profile")
    routing = _workspace_routing(
        content, workspace, existing_messages, request_id,
    )
    submission_labels = {
        "workbench_title": str(state.get("title") or "新会话"),
    }
    if request_id:
        submission_labels["client_request_id"] = request_id
    deduplicated = False
    with _SUBMISSION_LOCK:
        existing_run = _matching_request_run(
            session_id=session_id,
            request_id=request_id,
            content=content,
            project_id=project_id,
        )
        if existing_run is not None:
            deduplicated = True
            submitted_payload = existing_run
        else:
            if any(item.get("state") in {"paused", "needs_reconciliation"} for item in _view_runs(view)):
                raise SnCLIError("当前 Run 需要显式处理；不会自动 resume", code="action_unsupported", status=409)
            submitted_payload = HISTORY_RUNTIME.submit_turn(
                session_id,
                profile=selected_profile,
                project_id=project_id,
                cwd=str(workspace.get("workspace_cwd") or ""),
                content=_conversation_content(
                    content, workspace, routing, selected_profile,
                ),
                wait_seconds=wait_seconds,
                labels=submission_labels,
            )
    submission = _submission_record(submitted_payload)
    try:
        refreshed = (
            submitted_payload
            if isinstance(submitted_payload.get("session"), dict)
            else HISTORY_RUNTIME.show(session_id)
        )
    except Exception:  # noqa: BLE001
        refreshed = view
    messages = [
        _normalize_history_message(item, project=project_id or None)
        for item in refreshed.get("messages") or []
    ]
    submitted_turn_id = str(submission.get("turn_id") or "")
    has_submitted_message = (
        any(str(message.get("turn_id") or "") == submitted_turn_id for message in messages)
        if submitted_turn_id
        else any(
            message.get("role") == "user" and str(message.get("content") or "") == content
            for message in messages[-2:]
        )
    )
    if not has_submitted_message:
        messages.append(_pending_user_message(
            content, submission, selected_profile, routing or {},
        ))
    raw_events = [item for item in refreshed.get("events") or [] if isinstance(item, dict)]
    events = [_normalize_history_event(item) for item in raw_events]
    runtime_status = _runtime_status_from_view(refreshed)
    pending = [
        submission
    ] if submission.get("state") in {
        "queued", "running", "paused", "needs_reconciliation",
    } else []
    placeholder = {
        "id": f"pending-{submission.get('run_id') or uuid.uuid4().hex[:10]}",
        "role": "assistant",
        "content": "已提交给 runtime provider，正在后台执行。",
        "ts": _now(),
        "pending": True,
        "turn_id": submission.get("turn_id"),
        "run_id": submission.get("run_id"),
        "profile_id": selected_profile,
    }
    session_state = _history_session_state(refreshed.get("session") or {}, workspace=workspace)
    safe_run = _safe_runtime_run(submission)
    return {
        **session_state,
        "session_id": session_id,
        "deduplicated": deduplicated,
        "message": messages[-1] if messages and messages[-1].get("role") == "assistant" else placeholder,
        "messages": messages,
        "events": events,
        "runtime": safe_run,
        "routing": _safe_routing(routing),
        "workspace": workspace,
        "session": session_state,
        "latest_context": refreshed.get("latest_context"),
        "pending_turns": [_safe_runtime_run(item) for item in pending],
        "operator": _operator_from_history(
            state, messages, events, pending, runtime_status=runtime_status,
        ),
        "active_run": safe_run if _product_state(submission.get("state")) == "processing" else None,
        "agent": (
            agent_payload(
                project=project_id,
                session_view={**refreshed, "messages": messages, "events": raw_events},
            )
            if project_id
            else _runtime_only_agent(selected_profile)
        ),
    }

def kb_search(query: str, modality: str = "all", topk: int = 10, *, project: str | None = None, workspace_cwd: str | None = None) -> dict:
    if not query.strip():
        return {"ok": False, "error": "query is required"}
    workspace = _conversation_workspace(workspace_cwd, project)
    if not workspace["project_id"]:
        return {"ok": True, "rows": [], "message": "纯 Runtime 工作区不加载项目知识"}
    from apps.workspace.paths import agent_python_cmd
    cmd = agent_python_cmd("kb-runtime", "--project", workspace["project_id"], "search",
                           "--query", query, "--modality", modality, "--topk", str(topk), "--json")
    proc = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=60, check=False)
    if proc.returncode != 0:
        raise SnCLIError("知识 owner 暂不可用", code="knowledge_unavailable", status=503)
    try:
        payload = json.loads(proc.stdout or "{}")
        return {"ok": True, "rows": payload.get("results", []), "retrieval": payload.get("retrieval", {})}
    except Exception as exc:  # noqa: BLE001
        raise SnCLIError("知识 owner 返回无效响应", code="invalid_owner_response", status=502) from exc


def _provider_label(runtime: str | None) -> str:
    if runtime == "cli":
        return "CLI"
    if runtime == "api":
        return "API"
    return "任务服务"


def _operator_status_label(status: str | None) -> str:
    return {
        "queued": "排队中",
        "starting": "正在启动助手",
        "idle": "助手已就绪",
        "running": "正在处理",
        "waiting_result": "正在整理结果",
        "done": "已完成",
        "failed": "失败",
        "blocked": "等待处理",
        "cancelled": "已取消",
        "stopped": "已停止",
        "not_started": "未启动",
    }.get(status or "", status or "未启动")


def _sanitize_public_text(value: str | None) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = text.replace(str(Path.home()), "<home>")
    text = re.sub(r"/(?:Users|home)/[^/\s]+", "<home>", text)
    text = re.sub(
        r"(?i)\b(token|secret|password|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[redacted]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)

    def redact_url(match: re.Match[str]) -> str:
        try:
            parsed = urlsplit(match.group(0))
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            netloc = f"{host}:{parsed.port}" if parsed.port else host
            return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
        except ValueError:
            return "<url>"

    text = re.sub(r"https?://[^\s,;]+", redact_url, text)
    if ROUTED_CONTENT_PREFIX in text:
        return "Runtime 未能完成本次任务，请根据错误码检查执行器状态。"
    return text[:497] + ("..." if len(text) > 500 else "")


def _friendly_error(error: str | None) -> str:
    text = _sanitize_public_text(error)
    if not text:
        return ""
    if "did not become idle before prompt submission" in text:
        return "助手还没有准备好接收这次输入。可以重试，或打开诊断查看 CLI 是否卡在启动页。"
    if "not found" in text and ("codex" in text.lower() or "claude" in text.lower()):
        return "当前助手命令不可用，请到设置里检查 Codex / Claude 是否已安装。"
    if "pane is not running" in text:
        return "底层终端会话已经退出，可以重新发送或新建会话。"
    return text


def _latest_user_text(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user" and str(message.get("content") or "").strip():
            return str(message["content"])
    return ""


def _intent_label(text: str) -> tuple[str, str]:
    lowered = text.lower()
    if any(word in lowered for word in ["同步知识库", "知识库", "ingest", "index"]):
        return "knowledge_sync", "同步知识库"
    if any(word in lowered for word in ["素材", "图片", "视频", "产品资料"]):
        return "asset_prepare", "准备素材"
    if any(word in lowered for word in ["合规", "审核", "检查"]):
        return "compliance_review", "审核合规"
    kind = _classify(text)
    if kind == "content":
        return "content_generate", "生成草稿"
    if kind == "search":
        return "knowledge_search", "检索素材"
    if kind == "design":
        return "design", "整理方案"
    return "chat", "理解需求"


def _latest_event(events: list[dict], *, status: str | None = None, event_type: str | None = None) -> dict | None:
    for event in reversed(events):
        if status:
            event_state = str(event.get("state") or event.get("status") or "")
            if event_state != status and _product_state(event_state) != status:
                continue
        if event_type and event.get("type") != event_type:
            continue
        return event
    return None


def _relative_project_path(value: str | None) -> str:
    if not value:
        return ""
    text = str(value)
    try:
        path = Path(text)
        if path.is_absolute():
            return str(path.resolve().relative_to(ROOT))
    except Exception:  # noqa: BLE001
        return text
    return text


def _output_type(path: str, label: str = "") -> str:
    text = f"{path} {label}".lower()
    if "xiaohongshu" in text or "小红书" in text:
        return "小红书图文"
    if "moments" in text or "朋友圈" in text:
        return "朋友圈文案"
    if "wechat" in text or "群话术" in text or "家长群" in text:
        return "家长群话术"
    if "compliance" in text or "审核" in text:
        return "合规审核报告"
    if "campaign" in text or "活动" in text:
        return "活动计划"
    if "profile" in text or "档案" in text:
        return "图书档案"
    if "knowledge" in text or "sync" in text or "ingest" in text:
        return "知识库同步报告"
    if "script" in text or "video" in text or "短视频" in text:
        return "短视频脚本"
    if "checklist" in text:
        return "发布检查清单"
    if text.endswith(".json"):
        return "数据文件"
    return "运营产出"


def _output_status(path: str, source: dict | None = None) -> str:
    source = source or {}
    explicit = source.get("status")
    if explicit in {"草稿", "待审核", "可手动发布", "需修改", "已归档"}:
        return explicit
    text = path.lower()
    if "compliance" in text or "审核" in text:
        return "待审核"
    if "checklist" in text or "publish" in text:
        return "可手动发布"
    return "草稿"


def _normalize_output_ref(
    item,
    *,
    project: str | None = None,
) -> dict | None:
    if not item:
        return None
    if isinstance(item, str):
        path = item
        label = Path(item).name or item
        source = {}
    elif isinstance(item, dict):
        if str(item.get("type") or "") in {
            "log", "native_snapshot", "context_snapshot", "transcript_log",
        }:
            return None
        path = item.get("path") or item.get("file") or item.get("output_path") or item.get("href")
        label = item.get("label") or item.get("title") or item.get("name") or (Path(str(path)).name if path else "")
        source = item
    else:
        return None
    if not path:
        return None
    try:
        resolved = (
            file_browser.safe_project_path(str(path), project)
            if project
            else file_browser.safe_path(_relative_project_path(str(path)))
        )
    except (OSError, ValueError):
        return None
    rel_path = file_browser.rel(resolved)
    label = str(label or Path(rel_path).name or rel_path)
    return {
        "label": label,
        "path": rel_path,
        "type": _output_type(rel_path, label),
        "status": _output_status(rel_path, source),
    }


def _session_output_refs(
    messages: list[dict],
    events: list[dict],
    linked_outputs: list,
    *,
    project: str | None = None,
) -> list[dict]:
    refs: list[dict] = []
    for item in linked_outputs or []:
        normalized = _normalize_output_ref(item, project=project)
        if normalized:
            refs.append(normalized)
    for message in messages:
        for item in message.get("artifacts") or []:
            normalized = _normalize_output_ref(item, project=project)
            if normalized:
                refs.append(normalized)
        result = message.get("result") or {}
        for item in result.get("outputs") or []:
            normalized = _normalize_output_ref(item, project=project)
            if normalized:
                refs.append(normalized)
    for event in events:
        data = event.get("data") or {}
        for item in data.get("outputs") or []:
            normalized = _normalize_output_ref(item, project=project)
            if normalized:
                refs.append(normalized)
    deduped = []
    seen = set()
    for ref in refs:
        key = ref["path"]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(ref)
    return deduped


def _operator_activity(runtime_status: dict, pending: list[dict], status: str, provider: str) -> str:
    if status == "failed":
        return "任务失败，原始错误已放到诊断。"
    if status == "done":
        return "任务已完成，可以查看产出。"
    if status == "queued":
        return "任务已入队，正在等待助手接收。"
    if not pending:
        return "当前没有运行中的任务。"
    bytes_per_sec = float(runtime_status.get("bytes_per_sec") or 0)
    idle_seconds = runtime_status.get("idle_seconds")
    if bytes_per_sec > 1:
        return f"{provider} 正在输出，最近仍有活动。"
    if idle_seconds is not None:
        idle = int(float(idle_seconds))
        if idle < 120:
            return f"{provider} 已 {idle} 秒无新输出，可能正在思考或整理结果。"
        return f"{provider} 已超过 {idle // 60} 分钟无新输出，可能等待输入或卡住。"
    return f"{provider} 正在处理。"


def _progress_for_session(state: dict, messages: list[dict], events: list[dict],
                          pending: list[dict], runtime_status: dict,
                          outputs: list[dict]) -> dict:
    last_user_text = _latest_user_text(messages)
    intent, default_step = _intent_label(last_user_text)
    profile_id = state.get("profile_id") or runtime_status.get("profile_id") or ""
    runtime = _runtime_for_profile(str(profile_id)) if profile_id else ""
    provider = _provider_label(runtime)
    last_failed = _latest_event(events, status="failed")
    last_done = (
        _latest_event(events, status="completed")
        or _latest_event(events, event_type="run.completed")
        or _latest_event(events, event_type="turn.done")
    )
    if pending:
        turn = pending[0]
        raw_status = turn.get("state") or runtime_status.get("state") or "running"
        status = (
            "queued"
            if raw_status == "queued"
            else (
                "blocked"
                if raw_status in {"paused", "needs_reconciliation"}
                else "running"
            )
        )
        current_step = "正在启动助手" if status == "queued" else default_step
        started_at = turn.get("created_at") or state.get("updated_at")
        diagnostic = {
            "session_id": state.get("session_id"),
            "turn_id": turn.get("turn_id"),
            "run_id": runtime_status.get("run_id"),
        }
    elif last_failed:
        status = "failed"
        current_step = "处理失败"
        started_at = state.get("updated_at")
        diagnostic = {
            "session_id": state.get("session_id"),
            "turn_id": last_failed.get("turn_id"),
            "run_id": runtime_status.get("run_id"),
        }
    elif last_done:
        status = "done"
        current_step = "整理产出"
        started_at = last_done.get("ts") or state.get("updated_at")
        diagnostic = {
            "session_id": state.get("session_id"),
            "turn_id": last_done.get("turn_id"),
            "run_id": runtime_status.get("run_id"),
        }
    else:
        runtime_state = str(runtime_status.get("state") or state.get("state") or "not_started")
        status = runtime_state if runtime_state in {"idle", "stopped", "done", "failed", "blocked", "cancelled"} else "not_started"
        current_step = "整理产出" if status == "done" else "等待输入"
        started_at = state.get("updated_at")
        diagnostic = {
            "session_id": state.get("session_id"),
            "turn_id": runtime_status.get("current_turn_id"),
            "run_id": runtime_status.get("run_id"),
        }
    raw_error = ""
    if last_failed:
        raw_error = str(last_failed.get("error") or "")
    if not raw_error:
        raw_error = str(
            runtime_status.get("message")
            or runtime_status.get("error")
            or ""
        )
    actions = []
    if status in {"failed", "running", "queued"}:
        actions.append({"label": "打开诊断", "action": "diagnostics"})
    if status in {"running", "queued"}:
        actions.append({"label": "停止任务", "action": "stop_session_runtime", "style": "danger"})
    return {
        "task_id": f"{state.get('session_id', '')}:{diagnostic.get('turn_id') or 'latest'}",
        "title": state.get("title") or _session_title_from_message(last_user_text),
        "intent": intent,
        "status": status,
        "status_label": _operator_status_label(status),
        "current_step": current_step,
        "provider": runtime,
        "provider_label": provider,
        "started_at": started_at,
        "elapsed_seconds": (
            runtime_status.get("elapsed_seconds")
            if runtime_status.get("elapsed_seconds") is not None
            else (
                _elapsed_seconds(started_at)
                if status in {"queued", "running"}
                else None
            )
        ),
        "activity": _operator_activity(runtime_status, pending, status, provider),
        "action_required": None,
        "friendly_error": _friendly_error(raw_error),
        "raw_error": raw_error,
        "outputs": outputs,
        "actions": actions,
        "diagnostic": diagnostic,
    }


def _settings_summary(config: dict, health_payload: dict) -> dict:
    checks = {item.get("id"): item for item in health_payload.get("checks", [])}
    sn_cli = checks.get("sn-cli-interface", {})
    return {
        "chat_provider": config.get("chat_provider"),
        "chat_profile": config.get("chat_profile"),
        "chat_provider_label": _provider_label(config.get("chat_provider")),
        "mode": "sn-cli managed session",
        "project_root": ".",
        "checks": {
            "task_service": sn_cli.get("status", "missing"),
        },
    }


def operator_view(
    session_id: str,
    *,
    project: str | None = None,
) -> dict:
    view, workspace = _scoped_session_view(session_id, project)
    project_id = str(workspace.get("project_id") or "")
    state = _history_session_state(view.get("session") or {})
    messages = [
        _normalize_history_message(item, project=project_id or None)
        for item in view.get("messages") or []
    ]
    events = [
        _normalize_history_event(item)
        for item in view.get("events") or []
        if isinstance(item, dict)
    ]
    pending = _pending_from_history(view)
    runtime_status = _runtime_status_from_view(view)
    outputs = _session_output_refs(
        messages,
        events,
        [],
        project=project_id or None,
    )
    health_payload = health.collect_health()
    config = workbench_config()
    return {
        "progress": _progress_for_session(state, messages, events, pending, runtime_status, outputs),
        "materials": [],
        "outputs": outputs,
        "settings_summary": {
            **_settings_summary(config, health_payload),
            "project_root": workspace.get("workspace_cwd") or "",
        },
        "diagnostics_ref": {
            "session_id": session_id,
            "runtime_status": runtime_status,
            "event_count": len(events),
            "pending_turn_count": len(pending),
        },
    }


def open_allowed_path(
    rel_path: str,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    workspace = _conversation_workspace(workspace_cwd, project)
    path = file_browser.safe_workspace_path(rel_path, workspace["workspace_cwd"], workspace["project_id"])
    if not path.exists():
        raise FileNotFoundError("path does not exist")
    target = path if path.is_dir() else path.parent
    subprocess.run(["open", str(target)], cwd=ROOT, check=True)
    return {"ok": True, "opened": file_browser.rel(target)}


def _display_path(path: Path) -> str:
    return file_browser.rel(path)


def _read_json_file(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _markdown_title_from_file(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    except UnicodeDecodeError:
        return ""
    return ""


def _scheduler_registry_payload(catalog_root: Path | None = None) -> dict:
    """经 `scheduler` 命令 id 子进程读取注册表（跨 app 通道，字段契约见 _job_payload）。"""
    from apps.workspace.paths import agent_python_cmd

    proc = subprocess.run(
        agent_python_cmd("scheduler", "list", "--json", "--all-projects", *(["--catalog-root", str(catalog_root)] if catalog_root else [])),
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or "").strip() or "scheduler list failed")
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"scheduler list returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise RuntimeError("scheduler list payload is missing jobs")
    return payload


def workbench_tasks_payload(project: str | None = None) -> dict:
    scope = projects.resolve_project(project)
    owner = scope.config_path.parents[2]
    catalog_only = owner != ROOT
    registry = _scheduler_registry_payload(owner) if catalog_only else _scheduler_registry_payload()
    jobs = list(registry["jobs"])
    scoped_jobs = [item for item in jobs if (item.get("owner_project") or "global") == scope.id]
    degraded_sections = []
    try:
        runtime_runs = _runtime_runs_for_project(scope.id, 20)
    except Exception:  # noqa: BLE001
        runtime_runs = []
        degraded_sections.append({
            "id": "runtime_runs",
            "message": "Runtime 任务暂时不可用，计划任务信息仍可查看。",
        })
    return {
        "project": projects.project_info(scope),
        "source": str(owner / "configs/schedule.yaml") if catalog_only else "configs/schedule.yaml",
        "catalog_only": catalog_only,
        "sources": list(registry.get("job_sources") or []),
        "summary": {
            "total": len(scoped_jobs),
            "enabled": sum(1 for item in scoped_jobs if item.get("enabled") is True),
            "all_projects_total": len(jobs),
        },
        "tasks": scoped_jobs,
        "runtime_runs": runtime_runs,
        "degraded_sections": degraded_sections,
    }


def workbench_skills_payload(project: str | None = None) -> dict:
    from apps.workspace.skill_access import CONFIG as SKILLS_CONFIG
    from apps.workspace.skill_access import configured_skills

    source = ROOT / "skills" / "index.json"
    payload = _read_json_file(source, {})
    raw_skills = payload.get("skills", []) if isinstance(payload, dict) else []
    skill_config = configured_skills()
    routing_config = load_skill_routing_config()
    skills = []
    for item in raw_skills:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        source_path = str(item.get("source") or "")
        config = skill_config.get(name, {})
        structure = config.get("structure") if isinstance(config.get("structure"), dict) else {}
        skills.append({
            "name": name,
            "display_name": str(item.get("display_name") or name),
            "category": str(item.get("category") or "public"),
            "short_description": str(item.get("short_description") or ""),
            "description": str(item.get("description") or ""),
            "default_prompt": str(item.get("default_prompt") or ""),
            "enabled": bool(config.get("enabled", item.get("enabled", False))),
            "scope": str(structure.get("scope") or item.get("scope") or ""),
            "project": structure.get("project") or item.get("project"),
            "dependencies": list(structure.get("dependencies") or item.get("dependencies") or []),
            "contract_mode": config.get("contract_mode", item.get("contract_mode", "local")),
            "entry_stages": dict(config.get("entry_stages") or {}),
            "projection": str(item.get("projection") or ""),
            "explicit_user": str((config.get("invocation") or {}).get("explicit_user") or item.get("explicit_user") or ""),
            "projects": list(config.get("projects") or item.get("projects") or []),
            "owner": config.get("owner"),
            "intent_family": intent_family_for_skill(routing_config, name),
            "surface": (
                "retired"
                if item.get("host_retired")
                else "automatic"
                if name in routing_config.get("_automatic_skills", set())
                else "user"
                if intent_family_for_skill(routing_config, name)
                else "specialist"
            ),
            "data": dict(config.get("data") or {}),
            "options": dict(config.get("options") or {}),
            "source": source_path,
            "path": f"{source_path}/SKILL.md" if source_path else "",
            "source_exists": bool(source_path and (ROOT / source_path / "SKILL.md").exists()),
        })
    if project:
        selected = projects.resolve_project(project)
        owner_root = selected.config_path.parents[2]
        if owner_root != ROOT:
            from apps.api.expert_projects import entries
            allowed = {ref.parent.name for ref, _ in entries(selected.root / "skills", "skills") if len(ref.parts) == 2}
            for item in projects.skill_catalog(selected).values():
                if item.get("scope") != "project" or item.get("name") not in allowed:
                    continue
                name = item["name"]
                folder = selected.root / "skills" / name
                skills.append({
                    **item, "surface": "retired" if item.get("host_retired") else item.get("surface") or "specialist",
                    "projection": str(item.get("projection") or ""),
                    "source": str(folder), "path": str(folder / "SKILL.md"), "source_exists": True,
                })
    groups: dict[str, int] = {}
    scope_groups: dict[str, int] = {}
    for item in skills:
        groups[item["category"]] = groups.get(item["category"], 0) + 1
        scope = item["scope"] or "unconfigured"
        scope_groups[scope] = scope_groups.get(scope, 0) + 1
    return {
        "source": _display_path(source),
        "configuration_source": _display_path(SKILLS_CONFIG),
        "schema_version": payload.get("schema_version") if isinstance(payload, dict) else None,
        "count": len(skills),
        "configured_count": len(skill_config),
        "enabled_count": sum(1 for item in skills if item["enabled"]),
        "groups": groups,
        "scope_groups": scope_groups,
        "intent_families": intent_family_catalog(routing_config),
        "automatic_skills": sorted(routing_config.get("_automatic_skills", set())),
        "skills": skills,
    }


def list_skills() -> list[dict]:
    return [item for item in workbench_skills_payload()["skills"] if item["surface"] != "retired"]


def _active_owner_from_messages(messages: list[dict]) -> dict | None:
    for raw in reversed(messages):
        message = (
            raw
            if "content" in raw and "role" in raw and "message" not in raw
            else _normalize_history_message(raw)
        )
        if message.get("role") != "user":
            continue
        routing = message.get("routing")
        if not isinstance(routing, dict):
            continue
        if routing.get("decision") == "host":
            return None
        owner = routing.get("active_owner")
        if isinstance(owner, dict) and owner.get("skill"):
            return {
                "skill": str(owner["skill"]),
                "mode": owner.get("mode"),
                "workflow": owner.get("workflow"),
            }
        if routing.get("skill"):
            return {
                "skill": str(routing["skill"]),
                "mode": routing.get("mode"),
                "workflow": routing.get("workflow"),
            }
    return None


def _agent_capabilities(project_id: str) -> list[dict]:
    routing_config = load_skill_routing_config()
    available = configured_available_skills(
        routing_config,
        project_id=project_id,
    )
    skills = workbench_skills_payload().get("skills") or []
    capabilities = []
    for item in skills:
        if (
            item.get("name") not in available
            or item.get("enabled") is not True
            or item.get("source_exists") is not True
            or item.get("explicit_user") == "deny"
        ):
            continue
        capabilities.append({
            "id": str(item.get("name") or ""),
            "name": str(item.get("display_name") or item.get("name") or ""),
            "description": str(
                item.get("short_description") or item.get("description") or ""
            ),
            "category": str(item.get("category") or "public"),
        })
    return capabilities


def agent_payload(
    project: str | None = None,
    session_id: str | None = None,
    *,
    session_view: dict | None = None,
    config_payload: dict | None = None,
) -> dict:
    scope = projects.resolve_project(project)
    view = session_view or {}
    if session_id and not view:
        view, _ = _scoped_session_view(session_id, scope.id)
    raw_messages = [
        item for item in view.get("messages") or [] if isinstance(item, dict)
    ]
    messages = [
        _normalize_history_message(item, project=scope.id)
        for item in raw_messages
    ]
    raw_events = [
        item for item in view.get("events") or [] if isinstance(item, dict)
    ]
    active_owner = _active_owner_from_messages(messages)
    degraded: list[str] = []
    try:
        capabilities = _agent_capabilities(scope.id)
        if active_owner and active_owner["skill"] not in {item["id"] for item in capabilities}:
            active_owner = None
    except Exception:  # noqa: BLE001
        capabilities = []
        degraded.append("capabilities")
    try:
        resolved_config = config_payload or runtime_config_payload()
        execution_profiles = list(resolved_config.get("profiles") or [])
        selected_profile_id = str(
            (
                view.get("session") or {}
            ).get("profile_id")
            or (
                view.get("session") or {}
            ).get("profile")
            or (resolved_config.get("config") or {}).get("chat_profile")
            or ""
        )
        selected_profile = next(
            (
                item
                for item in execution_profiles
                if item.get("id") == selected_profile_id
            ),
            None,
        )
    except Exception:  # noqa: BLE001
        execution_profiles = []
        selected_profile_id = ""
        selected_profile = None
        degraded.append("execution")
    usage = _usage_for_view(view, raw_events, messages)
    runs = _view_runs(view)
    is_processing = any(
        _product_state(item.get("state")) == "processing" for item in runs
    )
    capability_index = {item["id"]: item for item in capabilities}
    owner_view = None
    if active_owner:
        capability = capability_index.get(active_owner["skill"], {})
        owner_view = {
            "id": active_owner["skill"],
            "name": capability.get("name") or active_owner["skill"],
            "description": capability.get("description") or "",
            "mode": active_owner.get("mode"),
            "workflow": active_owner.get("workflow"),
        }
    return {
        "id": "workbench",
        "name": "Workbench 助手",
        "mode": "automatic",
        "status": (
            "working"
            if is_processing
            else ("degraded" if degraded else "ready")
        ),
        "active_project": {
            "id": scope.id,
            "title": scope.title,
        },
        "active_owner": owner_view,
        "execution": {
            "owner": "sn-cli",
            "selected_profile": selected_profile,
            "profiles": execution_profiles,
        },
        "capabilities": capabilities,
        "usage": usage,
        "degraded_sections": degraded,
    }


def _rule_file(name: str) -> Path:
    clean = str(name or "").strip()
    if not clean:
        raise FileNotFoundError("rule not found")
    path = Path(clean)
    if path.name != clean or path.name in {".", ".."} or ".." in path.parts:
        raise FileNotFoundError("rule not found")
    candidate = (ROOT / "rules" / clean).resolve(strict=False)
    rules_root = (ROOT / "rules").resolve(strict=False)
    if candidate.parent != rules_root or candidate.suffix.lower() not in {".md", ".json"}:
        raise FileNotFoundError("rule not found")
    return candidate


def _rule_entry(path: Path) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "path": _display_path(path),
        "kind": path.suffix.lower().lstrip("."),
        "title": _markdown_title_from_file(path) or path.name,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
    }


def workbench_rules_payload() -> dict:
    rules_root = ROOT / "rules"
    rules = []
    if rules_root.exists():
        for path in sorted(rules_root.iterdir(), key=lambda item: item.name.lower()):
            if path.is_file() and path.suffix.lower() in {".md", ".json"}:
                rules.append(_rule_entry(path))
    return {
        "source": _display_path(rules_root),
        "count": len(rules),
        "rules": rules,
    }


def workbench_rule_doc(name: str) -> dict:
    path = _rule_file(name)
    if not path.exists() or not path.is_file():
        raise FileNotFoundError("rule not found")
    entry = _rule_entry(path)
    return {
        **entry,
        "content": path.read_text(encoding="utf-8"),
    }


def _dir_summary(path: Path) -> dict:
    if not path.exists():
        return {"path": _display_path(path), "exists": False, "files": 0, "dirs": 0}
    files = 0
    dirs = 0
    for child in path.rglob("*"):
        if child.is_dir():
            dirs += 1
        elif child.is_file():
            files += 1
    return {
        "path": _display_path(path),
        "exists": True,
        "files": files,
        "dirs": dirs,
    }


def workbench_knowledge_payload(project: str | None = None, *, workspace_cwd: str | None = None) -> dict:
    workspace = _conversation_workspace(workspace_cwd, project)
    if not workspace["project_id"]:
        return {"buckets": [], "recent_outputs": [], "index": {}}
    scope = projects.resolve_project(workspace["project_id"])
    bucket_names = ("inbox", "mirror", "domains", "archive", "index")
    buckets = [_dir_summary(scope.knowledge_root / name) for name in bucket_names]
    recent_outputs = file_browser.list_outputs(limit=20, project=scope.id)["entries"]
    return {
        "project": projects.project_info(scope),
        "documents_root": _display_path(scope.documents_root),
        "knowledge_root": _display_path(scope.knowledge_root),
        "outputs_root": _display_path(scope.outputs_root),
        "runs_root": _display_path(scope.knowledge_runs_root),
        "buckets": buckets,
        "recent_outputs": recent_outputs,
        "index": {
            "fts": _dir_summary(scope.knowledge_root / "index" / "fts"),
            "vector": _dir_summary(scope.knowledge_root / "index" / "vector"),
            "graph": _dir_summary(scope.knowledge_root / "index" / "graph"),
            "catalog": _dir_summary(scope.knowledge_root / "index" / "catalog"),
        },
    }


def state_payload(
    project: str | None = None,
    *,
    workspace_cwd: str | None = None,
) -> dict:
    workspace = _conversation_workspace(workspace_cwd, project)
    project_id = str(workspace.get("project_id") or "")
    scope = projects.resolve_project(project_id) if project_id else None
    degraded_sections: list[dict] = []

    def safe_load(section: str, loader, fallback, message: str):
        try:
            return loader()
        except Exception:  # noqa: BLE001 - each optional state section degrades independently.
            degraded_sections.append({"id": section, "message": message})
            return fallback

    sessions = safe_load(
        "sessions",
        lambda: list_sessions(workspace_cwd=str(workspace["workspace_cwd"])),
        [],
        "会话列表暂时不可用，可以稍后重试。",
    )
    outputs = safe_load(
        "outputs",
        (
            (lambda: file_browser.list_outputs(limit=20, project=project_id)["entries"])
            if project_id
            else (lambda: [])
        ),
        [],
        "文件列表暂时不可用。",
    )
    runtime_runs = safe_load(
        "runtime_runs",
        (
            (lambda: _runtime_runs_for_project(project_id, 10))
            if project_id
            else (lambda: list_runtime_runs(workspace_cwd=workspace["workspace_cwd"], limit=10)["runs"])
        ),
        [],
        "任务状态暂时不可用，不影响项目导航。",
    )
    config = safe_load(
        "runtime_config",
        runtime_config_payload,
        {
            "config": {},
            "effective": {
                "profile": None,
                "status": "unavailable",
                "reason": "执行器配置暂时不可用",
            },
            "profiles": [],
            "service": {"ok": False, "message": "任务服务接口暂时不可用"},
            "validation": {},
        },
        "执行器配置暂时不可用。",
    )
    skills = safe_load(
        "skills",
        list_skills if project_id else lambda: [],
        [],
        "能力清单暂时不可用。",
    )
    agent = safe_load(
        "agent",
        (
            (lambda: agent_payload(project=project_id, config_payload=config))
            if project_id
            else (lambda: _runtime_only_agent(
                str((config.get("config") or {}).get("chat_profile") or "")
            ))
        ),
        {
            "id": "workbench",
            "name": "Workbench 助手",
            "mode": "automatic",
            "status": "degraded",
            "active_project": (
                {"id": scope.id, "title": scope.title}
                if scope is not None
                else None
            ),
            "active_owner": None,
            "execution": {"owner": "sn-cli", "selected_profile": None, "profiles": []},
            "capabilities": [],
            "usage": {"available": False, "turns": 0},
            "degraded_sections": ["agent"],
        },
        "助手信息暂时不可用。",
    )
    return {
        "project_root": workspace["workspace_cwd"],
        "workspace": workspace,
        "workspace_presets": workspace.get("presets") or [],
        "active_project": (
            projects.project_info(scope) if scope is not None else None
        ),
        "available_projects": projects.available_projects(),
        "sessions": sessions,
        "outputs": outputs,
        "runtime_runs": runtime_runs,
        "runtime_config": config,
        "skills": skills,
        "agent": agent,
        "degraded_sections": degraded_sections,
    }
