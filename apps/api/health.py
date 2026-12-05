#!/usr/bin/env python3
"""Workbench health checks.

Only reports product-facing availability. It must not expose tokens, auth
state, environment variable values, binary paths or protocol/build versions.
"""
from __future__ import annotations

import importlib.util
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from apps.workspace.paths import WB_ROOT

from apps.api.workbench_config import _safe_service
from apps.workspace.sn_cli import SnCLIClient, SnCLIError
from apps.workspace import project_scope

ROOT = WB_ROOT
SN_CLI = SnCLIClient()

_RUNTIME_FEATURES = (
    ("executors", "executors", "执行器管理"),
    ("conversations", "conversation_submit", "对话任务"),
    ("interactive_tasks", "interactive_start", "交互任务"),
)


def _run_version(cmd: list[str], timeout: int = 4) -> str:
    try:
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return str(exc)
    text = (proc.stdout or proc.stderr or "").strip().splitlines()
    return text[0] if text else f"exit={proc.returncode}"


def _command_check(command: str, label: str, version_args: list[str] | None = None) -> dict:
    path = shutil.which(command)
    if not path:
        return {"id": command, "label": label, "status": "missing", "detail": "not found"}
    detail = "已安装"
    if version_args is not None:
        detail = _run_version([command, *version_args])
    return {"id": command, "label": label, "status": "ok", "detail": detail}


def _module_check(module: str, label: str, required: bool = False) -> dict:
    found = importlib.util.find_spec(module) is not None
    return {
        "id": module,
        "label": label,
        "status": "ok" if found else ("missing" if required else "warn"),
        "detail": "installed" if found else "not installed",
    }


def _path_check(path: Path, label: str, required: bool = True) -> dict:
    exists = path.exists()
    return {
        "id": str(path.relative_to(ROOT)),
        "label": label,
        "status": "ok" if exists else ("missing" if required else "warn"),
        "detail": str(path.relative_to(ROOT)) if exists else "not found",
    }


def _project_knowledge_checks() -> list[dict]:
    return [
        _path_check(project.path("knowledge"), f"{project.id}/knowledge")
        for project in project_scope.projects().values()
    ]


def _safe_count(value: object, fallback: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return fallback
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float) and value.is_integer():
        return max(int(value), 0)
    if isinstance(value, (list, tuple, set)):
        return len(value)
    if isinstance(value, str):
        text = value.strip()
        return int(text) if text.isdigit() else fallback
    if isinstance(value, dict):
        for key in ("count", "total", "validated", "checked", "profile_count"):
            if key in value:
                return _safe_count(value.get(key), fallback)
    return fallback


def _runtime_interface_health() -> tuple[dict, dict, list[dict]]:
    try:
        interface = SN_CLI.interface_status()
    except Exception:  # noqa: BLE001 - health endpoints must degrade independently.
        try:
            binary_available = SN_CLI.available()
        except Exception:  # noqa: BLE001
            binary_available = False
        interface = {
            "ok": False,
            "available": binary_available,
            "entrypoints": {},
            "warnings": ["interface probe failed"],
        }

    safe = _safe_service(interface)
    binary_available = safe["status"] != "unavailable"
    product_status = str(safe["status"])
    detail = str(safe["message"])
    if product_status == "unavailable":
        check_status = "missing"
    elif product_status == "degraded":
        check_status = "warn"
    else:
        check_status = "ok"

    entrypoint_checks = []
    for product_id, capability_id, label in _RUNTIME_FEATURES:
        capability = safe["capabilities"][capability_id]
        state = capability["state"]
        entrypoint_checks.append({
            "id": f"sn-cli-{product_id.replace('_', '-')}",
            "label": label,
            "status": (
                "ok"
                if state == "supported"
                else ("warn" if binary_available else "missing")
            ),
            "detail": str(capability["message"]),
        })
    return safe, {
        "id": "sn-cli-interface",
        "label": "任务服务接口",
        "status": check_status,
        "detail": detail,
    }, entrypoint_checks


def _runtime_dependency_health(*, binary_available: bool) -> tuple[dict, dict]:
    if not binary_available:
        ok = False
        status = "missing"
        profile_count = 0
        detail = "sn-cli 未安装或不可执行"
    else:
        try:
            doctor = SN_CLI.doctor()
            ok = bool(doctor.get("ok"))
            status = "ok" if ok else "warn"
            checked = doctor.get("profile_count") or doctor.get("checked") or 0
            profile_count = _safe_count(checked)
            detail = (
                f"{profile_count} 个执行器通过依赖检查"
                if ok
                else "部分 Runtime 依赖不可用"
            )
        except Exception:  # noqa: BLE001
            ok = False
            status = "warn"
            profile_count = 0
            detail = "暂时无法完成 Runtime 依赖检查"
    safe = {
        "ok": ok,
        "status": status,
        "profile_count": profile_count,
        "message": detail,
    }
    return safe, {
        "id": "sn-cli-dependencies",
        "label": "Runtime 依赖",
        "status": status,
        "detail": detail,
    }


def _runtime_server_health(*, binary_available: bool) -> tuple[dict, dict]:
    if not binary_available:
        running = False
        status = "missing"
        detail = "sn-cli 未安装或不可执行"
    else:
        try:
            status_payload = SN_CLI.readiness()
            running = status_payload.get("server_running") is True
            status = "ok" if status_payload.get("execution_ready") is True else "warn"
            detail = "任务服务 HTTP 已就绪" if status == "ok" else "任务服务未就绪；请由操作者启动"

        except Exception:  # noqa: BLE001
            running = False
            status = "warn"
            detail = "暂时无法查询任务服务"
    safe = {
        "ok": status == "ok",
        "status": status,
        "running": running,
        "message": detail,
    }
    return safe, {
        "id": "sn-cli-server",
        "label": "Runtime 任务服务",
        "status": status,
        "detail": detail,
    }


def collect_health() -> dict:
    interface, interface_check, entrypoint_checks = _runtime_interface_health()
    binary_available = interface["status"] != "unavailable"
    dependencies, dependency_check = _runtime_dependency_health(
        binary_available=binary_available,
    )
    server, server_check = _runtime_server_health(
        binary_available=binary_available,
    )
    if not binary_available:
        config_status = "missing"
        config_detail = "sn-cli 未安装或不可执行"
    else:
        try:
            config_validation = SN_CLI.validate_config()
            config_status = "ok" if config_validation.get("ok") else "warn"
            checked = (
                config_validation.get("validated")
                or config_validation.get("checked")
                or dependencies.get("profile_count")
                or 0
            )
            validated = _safe_count(checked)
            config_detail = f"validated={validated}"
        except (OSError, SnCLIError):
            config_status = "warn"
            config_detail = "执行器配置暂时无法校验"
    checks = [
        {
            "id": "python",
            "label": "Python",
            "status": "ok" if sys.version_info >= (3, 11) else "missing",
            "detail": platform.python_version(),
        },
        interface_check,
        *entrypoint_checks,
        dependency_check,
        server_check,
        {
            "id": "sn-cli-config",
            "label": "sn-cli profiles",
            "status": config_status,
            "detail": config_detail,
        },
        _command_check("ffmpeg", "ffmpeg", ["-version"]),
        _module_check("lancedb", "LanceDB", required=False),
        _module_check("sentence_transformers", "sentence-transformers", required=False),
        _module_check("jieba", "jieba", required=False),
        _module_check("apscheduler", "APScheduler", required=False),
        _module_check("PIL", "Pillow", required=False),
        *_project_knowledge_checks(),
        _path_check(ROOT / "outputs", "outputs"),
        _path_check(ROOT / "runs", "runs", required=False),
    ]
    counts = {"ok": 0, "warn": 0, "missing": 0}
    for check in checks:
        counts[check["status"]] = counts.get(check["status"], 0) + 1
    return {
        "checks": checks,
        "summary": counts,
        "runtime": {
            "interface": interface,
            "dependencies": dependencies,
            "server": server,
        },
    }
