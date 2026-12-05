"""Product-facing Runtime configuration helpers.

The browser selects trusted ``sn-cli`` profiles. Provider configuration,
environment variables, command argv and binary paths remain owned by Runtime
and are never copied into the API response.
"""
from __future__ import annotations

import threading
import time
from typing import Any

from apps.workspace.sn_cli import SnCLIClient, SnCLIError

from apps.api.workbench_support import CONFIG_PATH, read_json, write_json


SN_CLI = SnCLIClient()
PREFERRED_WEB_PROFILES = ("cx-deep", "cx-spark")
PROFILE_LABELS = {
    "cx-deep": "Codex 深度执行",
    "cx-spark": "Codex 快速执行",
    "api-cx": "通用 API 执行",
    "api-cc": "Claude API 执行",
}
_PROFILE_CACHE_LOCK = threading.Lock()
_PROFILE_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])
_PROFILE_CACHE_LOADED = False
_PROFILE_CACHE_GENERATION = 0
_PROFILE_CACHE_TTL_SECONDS = 5.0
_CAPABILITY_SPECS: dict[str, dict[str, Any]] = {
    "executors": {
        "label": "执行器管理",
        "entrypoint": "profile",
    },
    "conversation_submit": {
        "label": "发送消息",
        "operations": (
            ("session", "exec"),
            ("session", "call"),
        ),
    },
    "history_read": {
        "label": "查看对话记录",
        "operations": (
            ("session", "list"),
            ("session", "show"),
            ("session", "messages"),
        ),
    },
    "task_stop": {
        "label": "停止任务",
        "operations": (("job", "cancel"),),
    },
    "session_delete": {
        "label": "删除会话",
        "operations": (("session", "delete"),),
    },
    "interactive_start": {
        "label": "启动交互任务",
        "operations": (("session", "open"),),
    },
}


def _invalidate_profile_cache() -> None:
    global _PROFILE_CACHE, _PROFILE_CACHE_GENERATION, _PROFILE_CACHE_LOADED
    with _PROFILE_CACHE_LOCK:
        _PROFILE_CACHE_GENERATION += 1
        _PROFILE_CACHE_LOADED = False
        _PROFILE_CACHE = (0.0, [])


def _profile_id(choice: dict[str, Any]) -> str:
    return str(choice.get("id") or "").strip()


def _safe_profile(choice: dict[str, Any]) -> dict[str, Any] | None:
    profile_id = _profile_id(choice)
    if not profile_id:
        return None
    kind = str(choice.get("kind") or "").strip()
    ready_for_web = bool(choice.get("ready_for_web"))
    ready = bool(choice.get("ready", ready_for_web))
    safe: dict[str, Any] = {
        "id": profile_id,
        "kind": kind,
        "label": str(PROFILE_LABELS.get(profile_id) or choice.get("label") or profile_id),
        "ready": ready,
        "ready_for_web": ready_for_web,
    }
    for key, value in (
        ("model", choice.get("model")),
        ("driver", choice.get("driver")),
    ):
        if isinstance(value, str) and value.strip():
            safe[key] = value.strip()
    return safe


def _safe_profiles(choices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    profiles: list[dict[str, Any]] = []
    seen: set[str] = set()
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        safe = _safe_profile(choice)
        if not safe or safe["id"] in seen:
            continue
        seen.add(safe["id"])
        profiles.append(safe)
    profiles.sort(key=lambda item: (item["id"] not in PREFERRED_WEB_PROFILES, item["id"]))
    return profiles


def _raw_profiles() -> list[dict[str, Any]]:
    global _PROFILE_CACHE, _PROFILE_CACHE_LOADED
    with _PROFILE_CACHE_LOCK:
        cached_at, cached = _PROFILE_CACHE
        if (
            _PROFILE_CACHE_LOADED
            and time.monotonic() - cached_at < _PROFILE_CACHE_TTL_SECONDS
        ):
            return [dict(item) for item in cached]
        probe_generation = _PROFILE_CACHE_GENERATION
    try:
        choices = list(SN_CLI.config_choices(include_all=True))
    except (OSError, SnCLIError):
        return []
    snapshot = [dict(item) for item in choices]
    with _PROFILE_CACHE_LOCK:
        if _PROFILE_CACHE_GENERATION == probe_generation:
            _PROFILE_CACHE = (time.monotonic(), snapshot)
            _PROFILE_CACHE_LOADED = True
    return [dict(item) for item in snapshot]


def _all_profiles() -> list[dict[str, Any]]:
    return _safe_profiles(_raw_profiles())


def _web_profiles(
    raw_choices: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    return [
        item
        for item in _safe_profiles(
            _raw_profiles() if raw_choices is None else raw_choices,
        )
        if item["ready"] and item["ready_for_web"]
    ]


def _preferred_profile(choices: list[dict[str, Any]]) -> str:
    ids = {_profile_id(item) for item in choices}
    for profile_id in PREFERRED_WEB_PROFILES:
        if profile_id in ids:
            return profile_id
    for choice in choices:
        if choice.get("ready") and choice.get("ready_for_web"):
            return _profile_id(choice)
    return ""


def _default_config(
    choices: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    choices = _web_profiles() if choices is None else choices
    preferred = _preferred_profile(choices)
    return {"chat_profile": preferred}


def _runtime_for_profile(profile_id: str, default: str = "cli") -> str:
    for choice in _all_profiles():
        if _profile_id(choice) != profile_id:
            continue
        kind = str(choice.get("kind") or "").strip()
        return kind if kind in {"api", "cli"} else default
    return default


def _sanitize_config(
    data: dict[str, Any],
    *,
    profiles: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    source = data if isinstance(data, dict) else {}
    if "chat_profile" in source:
        chat_profile = str(source.get("chat_profile") or "").strip()
    else:
        chat_profile = _default_config(profiles)["chat_profile"]
    return {"chat_profile": chat_profile}


def _persistable_config(config: dict[str, Any]) -> dict[str, str]:
    return {"chat_profile": str(config.get("chat_profile") or "")}


def workbench_config() -> dict[str, str]:
    return _sanitize_config(read_json(CONFIG_PATH, {}))


def save_workbench_config(data: dict[str, Any]) -> dict[str, Any]:
    current = read_json(CONFIG_PATH, {})
    merged = dict(current) if isinstance(current, dict) else {}
    if isinstance(data, dict) and "chat_profile" in data:
        merged["chat_profile"] = data["chat_profile"]
    config = _sanitize_config(merged)
    write_json(CONFIG_PATH, _persistable_config(config))
    validation = _validate_selected_profiles(config)
    _invalidate_profile_cache()
    return runtime_config_payload(config, validation=validation)


def _profile_for_selection(
    config: dict[str, Any],
    value: str | None,
) -> str:
    selected = str(value or config.get("chat_profile") or "").strip()
    if not selected:
        raise RuntimeError("尚未选择执行器，请先在 Agent 设置中选择可用 Profile。")
    return selected


def _safe_validation(payload: dict[str, Any], profile_id: str = "") -> dict[str, Any]:
    ok = bool(payload.get("ok"))
    checked = payload.get("checked")
    if isinstance(checked, list):
        checked_count = len(checked)
    elif isinstance(checked, int) and not isinstance(checked, bool):
        checked_count = checked
    else:
        checked_count = 1 if profile_id and ok else 0
    return {
        "ok": ok,
        "profile_id": profile_id,
        "checked": checked_count,
        "message": "执行器可用" if ok else "执行器当前不可用，请检查 sn-cli Profile。",
    }


def _validate_selected_profiles(config: dict[str, Any]) -> dict[str, Any]:
    results = []
    for profile in (config.get("chat_profile"),):
        value = str(profile or "")
        if not value:
            continue
        try:
            raw = SN_CLI.validate_config(profile_id=value)
            results.append(_safe_validation(raw, value))
        except (OSError, SnCLIError):
            results.append(_safe_validation({"ok": False}, value))
    return {"ok": all(item["ok"] for item in results) if results else True, "results": results}


def validate_runtime_config(data: dict[str, Any] | None = None) -> dict[str, Any]:
    profile_id = str((data or {}).get("profile") or "").strip()
    try:
        validation = _safe_validation(
            SN_CLI.validate_config(profile_id=profile_id or None),
            profile_id,
        )
    except (OSError, SnCLIError):
        validation = _safe_validation({"ok": False}, profile_id)
    _invalidate_profile_cache()
    return runtime_config_payload(validation=validation)


def _entrypoint_state(payload: dict[str, Any], namespace: str) -> str:
    if not payload.get("available"):
        return "unsupported"
    entrypoint = (payload.get("entrypoints") or {}).get(namespace)
    if isinstance(entrypoint, dict):
        state = entrypoint.get("state")
        if state in {"supported", "unsupported", "unknown"}:
            return str(state)
        available = entrypoint.get("available")
    else:
        available = entrypoint
    if available is True:
        return "supported"
    if available is False:
        return "unsupported"
    return "unknown"


def _operation_state(
    payload: dict[str, Any],
    namespace: str,
    operation: str,
) -> str:
    entrypoint_state = _entrypoint_state(payload, namespace)
    if entrypoint_state == "unsupported":
        return "unsupported"
    operation_states = payload.get("operation_states")
    if isinstance(operation_states, dict):
        namespace_states = operation_states.get(namespace)
        if isinstance(namespace_states, dict):
            state = namespace_states.get(operation)
            if state in {"supported", "unsupported", "unknown"}:
                return str(state)
    return "unknown"


def _combined_state(states: list[str]) -> str:
    if any(state == "unsupported" for state in states):
        return "unsupported"
    if states and all(state == "supported" for state in states):
        return "supported"
    return "unknown"


def _safe_capability(
    capability_id: str,
    spec: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    entrypoint = spec.get("entrypoint")
    if isinstance(entrypoint, str):
        state = _entrypoint_state(payload, entrypoint)
    else:
        operations = spec.get("operations")
        states = [
            _operation_state(payload, namespace, operation)
            for namespace, operation in operations
        ] if isinstance(operations, tuple) else []
        state = _combined_state(states)
    label = str(spec.get("label") or capability_id)
    messages = {
        "supported": f"{label}可用",
        "unsupported": f"{label}暂不可用",
        "unknown": f"{label}尚未确认，当前不可执行",
    }
    return {
        "state": state,
        "available": state == "supported",
        "confirmed": state != "unknown",
        "label": label,
        "message": messages[state],
    }


def _interface_status() -> dict[str, Any]:
    try:
        payload = SN_CLI.interface_status()
        if payload.get("ok"):
            try:
                payload["readiness"] = SN_CLI.readiness()
            except (SnCLIError, OSError) as exc:
                payload["readiness"] = {"execution_ready": False}
                payload["readiness_message"] = SN_CLI._sanitize_error_text(exc)
        return payload
    except Exception:  # noqa: BLE001 - config reads must remain product-readable.
        try:
            binary_available = SN_CLI.available()
        except Exception:  # noqa: BLE001
            binary_available = False
        return {
            "ok": False,
            "available": binary_available,
            "entrypoints": {},
            "warnings": ["interface probe failed"],
        }


def _safe_service(payload: dict[str, Any]) -> dict[str, Any]:
    binary_available = bool(payload.get("available"))
    warnings = payload.get("warnings")
    warning_count = len(warnings) if isinstance(warnings, list) else 0
    capabilities = {
        capability_id: _safe_capability(capability_id, spec, payload)
        for capability_id, spec in _CAPABILITY_SPECS.items()
    }
    readiness = payload.get("readiness") or {}
    execution_ready = readiness.get("execution_ready") is True
    if not execution_ready:
        capabilities["conversation_submit"].update(
            available=False, state="unsupported", message="Runtime HTTP 未就绪或尚未确认")
    features = {
        "executors": capabilities["executors"]["available"],
        "conversations": capabilities["conversation_submit"]["available"],
        "interactive_tasks": capabilities["interactive_start"]["available"],
    }
    if not binary_available:
        status = "unavailable"
        message = "sn-cli 未安装或不可执行"
    elif (
        not payload.get("ok")
        or warning_count
        or any(
            item["state"] != "supported"
            for item in capabilities.values()
        )
    ):
        status = "degraded"
        if warning_count:
            message = f"基础任务接口可用，{warning_count} 项辅助能力暂不可用"
        else:
            message = payload.get("readiness_message") or "本地任务接口部分能力尚未确认或暂不可用"
    else:
        status = "ready"
        message = "任务服务接口可用"
    return {
        "ok": bool(payload.get("ok")),
        "status": status,
        "message": message,
        "warning_count": warning_count,
        "binary_available": binary_available,
        "contract_matches": payload.get("contract_matches") is True,
        "server_running": readiness.get("server_running") is True,
        "http_ready": readiness.get("http_ready") is True,
        "execution_ready": execution_ready,
        "features": features,
        "capabilities": capabilities,
    }


def runtime_config_payload(
    config: dict[str, Any] | None = None,
    *,
    validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_choices = _raw_profiles()
    all_choices = _safe_profiles(raw_choices)
    choices = [
        item
        for item in all_choices
        if item["ready"] and item["ready_for_web"]
    ]
    source = read_json(CONFIG_PATH, {}) if config is None else config
    internal = _sanitize_config(source, profiles=choices)
    preference = internal["chat_profile"]
    selected = next(
        (
            item
            for item in all_choices
            if item["id"] == preference
            and item.get("ready")
            and item.get("ready_for_web")
        ),
        None,
    )
    if selected is not None:
        effective_status = "ready"
        effective_reason = "已选择可用执行器"
    elif preference:
        effective_status = "unavailable"
        effective_reason = "所选执行器当前未发现、尚未验证或暂不可用"
    else:
        effective_status = "unselected"
        effective_reason = "尚未选择执行器"
    return {
        "config": _persistable_config(internal),
        "effective": {
            "owner": "sn-cli",
            "profile": selected,
            "status": effective_status,
            "reason": effective_reason,
        },
        "session_runtime_owner": "sn-cli",
        "profiles": choices,
        "service": _safe_service(_interface_status()),
        "validation": validation or {},
    }
