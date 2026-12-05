"""Task service entrypoint for command, workflow, and runtime tasks."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from apps.workspace.task import content_delivery
from apps.workspace.sn_cli import SnCLIClient, resolve_sn_cli_binary
from apps.workspace import runs_layout
from apps.workspace.paths import WB_ROOT, agent_python_cmd, wb_runtime_path


ROOT = WB_ROOT
DEFAULT_TIMEOUT_SECONDS = 3600


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    return json.loads(text)


def resolve_path(raw: str | Path | None, default: str = ".") -> Path:
    path = Path(raw or default).expanduser()
    return path if path.is_absolute() else ROOT / path


def new_run_id(prefix: str = "task") -> str:
    return f"{prefix}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _run_dir(spec: dict[str, Any], run_id: str) -> Path:
    category = str(spec.get("type") or spec.get("kind") or "task").strip() or "task"
    return runs_layout.run_dir(_project_id_for_task(spec, None), "task", category, run_id)


def _write_status(run_dir: Path, status: str, **extra: Any) -> None:
    write_json(run_dir / "status.json", {"status": status, "updated_at": now(), **extra})


def _prepare_run(spec: dict[str, Any], trigger: dict[str, Any] | None) -> tuple[str, Path]:
    run_id = str(spec.get("run_id") or new_run_id())
    project_id = _project_id_for_task(spec, trigger)
    category = str(spec.get("type") or spec.get("kind") or "task").strip() or "task"
    run_dir = runs_layout.run_dir(project_id, "task", category, run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    request = {
        "run_id": run_id,
        "project_id": project_id,
        "type": spec.get("type") or spec.get("kind"),
        "spec": spec,
        "trigger": trigger or {},
        "created_at": now(),
        "run_dir": rel(run_dir),
    }
    write_json(run_dir / "request.json", request)
    _write_status(run_dir, "running", request=request)
    return run_id, run_dir


def _project_id_for_task(spec: dict[str, Any], trigger: dict[str, Any] | None) -> str:
    raw = spec.get("project_id") or (trigger or {}).get("owner_project") or runs_layout.GLOBAL_PROJECT
    return str(raw).strip() or runs_layout.GLOBAL_PROJECT


def run_task(spec: dict[str, Any], *, trigger: dict[str, Any] | None = None) -> dict[str, Any]:
    task_type = str(spec.get("type") or spec.get("kind") or "").strip()
    if task_type == "command":
        return run_command_task(spec, trigger=trigger)
    if task_type == "workflow":
        return run_workflow_task(spec, trigger=trigger)
    if task_type == "runtime":
        return run_runtime_task(spec, trigger=trigger)
    raise ValueError(f"unsupported task type: {task_type or '<missing>'}")


def run_command_task(spec: dict[str, Any], *, trigger: dict[str, Any] | None = None) -> dict[str, Any]:
    command = _command_from_spec(spec)
    cwd = resolve_path(spec.get("cwd"))
    env = _env_from_spec(spec)
    timeout = int(spec.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    run_id, run_dir = _prepare_run(spec, trigger)
    started_at = now()
    stdout_path = run_dir / "stdout.log"
    stderr_path = run_dir / "stderr.log"
    try:
        proc = subprocess.run(
            command,
            cwd=cwd,
            env=_command_env(env),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        stdout_path.write_text(proc.stdout, encoding="utf-8")
        stderr_path.write_text(proc.stderr, encoding="utf-8")
        status = "success" if proc.returncode == 0 else "failed"
        result = {
            "run_id": run_id,
            "type": "command",
            "status": status,
            "returncode": proc.returncode,
            "command": command,
            "cwd": str(cwd),
            "trigger": trigger or {},
            "stdout": rel(stdout_path),
            "stderr": rel(stderr_path),
            "started_at": started_at,
            "finished_at": now(),
        }
    except subprocess.TimeoutExpired as exc:
        stdout_path.write_text(_to_text(exc.stdout), encoding="utf-8")
        stderr_path.write_text(_to_text(exc.stderr), encoding="utf-8")
        result = {
            "run_id": run_id,
            "type": "command",
            "status": "failed",
            "returncode": None,
            "command": command,
            "cwd": str(cwd),
            "trigger": trigger or {},
            "stdout": rel(stdout_path),
            "stderr": rel(stderr_path),
            "started_at": started_at,
            "finished_at": now(),
            "errors": [f"command timed out after {timeout} seconds"],
        }
    write_json(run_dir / "result.json", result)
    _write_status(run_dir, result["status"], result=result)
    return result


def run_workflow_task(spec: dict[str, Any], *, trigger: dict[str, Any] | None = None) -> dict[str, Any]:
    run_id, run_dir = _prepare_run(spec, trigger)
    workflow = str(spec.get("workflow") or "").strip()
    action = str(spec.get("action") or "start").strip()
    payload = spec.get("payload") or {}
    try:
        if not isinstance(payload, dict):
            raise ValueError("workflow task payload must be an object")
        if workflow != content_delivery.WORKFLOW:
            raise ValueError(f"unsupported workflow: {workflow or '<missing>'}")
        workflow_result = _run_content_delivery_action(action, payload)
        result = {
            "run_id": run_id,
            "type": "workflow",
            "status": "success",
            "workflow": workflow,
            "action": action,
            "trigger": trigger or {},
            "workflow_result": workflow_result,
            "finished_at": now(),
        }
    except Exception as exc:  # noqa: BLE001
        result = {
            "run_id": run_id,
            "type": "workflow",
            "status": "failed",
            "workflow": workflow,
            "action": action,
            "trigger": trigger or {},
            "errors": [str(exc)],
            "finished_at": now(),
        }
    write_json(run_dir / "result.json", result)
    _write_status(run_dir, str(result["status"]), result=result)
    return result


def _render_agent_task_prompt(cwd: Path, prompt_path: Path) -> str:
    """经 `agent-task` 命令 id 子进程渲染自包含任务信封（跨 app 通道）。"""
    proc = subprocess.run(
        agent_python_cmd(
            "agent-task",
            "render",
            "--task", "workbench.runtime_task",
            "--target-root", str(cwd),
            "--objective", "在任务指定目录中完成当前 runtime task。",
            "--instructions-file", str(prompt_path),
            "--input-mode", "user_turn",
            "--side-effects", "user_authorized",
            "--completion", "返回实际任务结果、验证情况或准确的失败原因。",
        ),
        cwd=str(WB_ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            (proc.stderr or proc.stdout or "").strip()
            or f"agent-task render failed: returncode={proc.returncode}"
        )
    return proc.stdout


def run_runtime_task(spec: dict[str, Any], *, trigger: dict[str, Any] | None = None) -> dict[str, Any]:
    run_id, run_dir = _prepare_run(spec, trigger)
    prompt = str(spec.get("prompt") or "").strip()
    prompt_file = spec.get("prompt_file")
    try:
        if prompt_file:
            prompt_path = resolve_path(prompt_file)
        else:
            if not prompt:
                raise ValueError("runtime task requires prompt or prompt_file")
            prompt_path = run_dir / "prompt.md"
            prompt_path.write_text(prompt, encoding="utf-8")
        profile = str(spec.get("provider_profile") or spec.get("profile") or "cx")
        cwd = resolve_path(spec.get("cwd"))
        client = SnCLIClient()
        if client.profile_kind(profile) == "cli":
            task_prompt = _render_agent_task_prompt(cwd, prompt_path)
        else:
            task_prompt = prompt_path.read_text(encoding="utf-8")
        runtime_result = client.run_task(
            profile=profile,
            project_id=_project_id_for_task(spec, trigger),
            run_id=str(spec.get("runtime_run_id") or ""),
            cwd=str(cwd),
            prompt=task_prompt,
            timeout_seconds=int(spec.get("deadline_seconds") or spec.get("timeout_seconds") or 1800),
            provider_overrides=spec.get("provider_overrides") if isinstance(spec.get("provider_overrides"), dict) else None,
            force=bool(spec.get("force", False)),
        )
        state = str(runtime_result.get("state") or (runtime_result.get("run") or {}).get("state") or "")
        outcome = str((runtime_result.get("result") or {}).get("outcome") or "")
        status = "success" if runtime_result.get("ok") and outcome in {"", "succeeded"} else "failed"
        result = {
            "run_id": run_id,
            "type": "runtime",
            "status": status,
            "trigger": trigger or {},
            "runtime_result": runtime_result,
            "finished_at": now(),
        }
    except Exception as exc:  # noqa: BLE001
        result = {
            "run_id": run_id,
            "type": "runtime",
            "status": "failed",
            "trigger": trigger or {},
            "errors": [str(exc)],
            "finished_at": now(),
        }
    write_json(run_dir / "result.json", result)
    _write_status(run_dir, str(result["status"]), result=result)
    return result


def _run_content_delivery_action(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action == "start":
        return content_delivery.start(
            str(payload.get("brief") or ""),
            platform=str(payload.get("platform") or "xiaohongshu"),
            style=str(payload.get("style") or "知识科普"),
            sources=payload.get("sources") if isinstance(payload.get("sources"), list) else None,
        )
    run_id = str(payload.get("run_id") or "").strip()
    if not run_id:
        raise ValueError(f"{action} workflow action requires payload.run_id")
    if action == "get":
        return content_delivery.get(run_id)
    if action == "cancel":
        return content_delivery.cancel(run_id, reason=str(payload.get("reason") or ""))
    return content_delivery.continue_run(run_id, action, payload.get("payload") if isinstance(payload.get("payload"), dict) else payload)


def _command_from_spec(spec: dict[str, Any]) -> list[str]:
    command = spec.get("command")
    if not isinstance(command, list) or not command:
        raise ValueError("command task requires non-empty command array")
    return [str(item) for item in command]


def _env_from_spec(spec: dict[str, Any]) -> dict[str, str]:
    value = spec.get("env") or {}
    if not isinstance(value, dict):
        raise ValueError("task env must be an object")
    return {str(key): str(val) for key, val in value.items()}


def _command_env(overrides: dict[str, str]) -> dict[str, str]:
    env = {**os.environ, **overrides}
    env.setdefault("WB_ROOT", str(ROOT))
    env["PATH"] = wb_runtime_path(env.get("PATH") or os.defpath)
    env.setdefault("SN_CLI_BIN", resolve_sn_cli_binary(env=env))
    return env


def _to_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _load_spec(raw: str) -> dict[str, Any]:
    if raw.startswith("@"):
        data = read_json(resolve_path(raw[1:]))
    else:
        data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("task spec must be a JSON object")
    return data


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workbench-task")
    sub = parser.add_subparsers(dest="command", required=True)

    run_spec = sub.add_parser("run-spec", help="按 JSON task spec 执行任务")
    run_spec.add_argument("--spec", required=True, help="JSON object 或 @file")
    run_spec.add_argument("--trigger", default="{}", help="JSON object 或 @file")
    run_spec.add_argument("--json", action="store_true", help="输出 JSON")

    args = parser.parse_args(argv)
    if args.command == "run-spec":
        spec = _load_spec(args.spec)
        trigger = _load_spec(args.trigger)
        result = run_task(spec, trigger=trigger)
        if args.json:
            _print_json(result)
        else:
            print(f"{result['status']} {result['run_id']}")
        return 0 if result.get("status") == "success" else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
