#!/usr/bin/env python3
"""Dispatch a self-contained portable request through a headless model."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from typing import Mapping

from apps.agent import skill_execution
from apps.agent.agent_task import (
    AgentTaskError,
    validate_model_execution_request,
)


DEFAULT_CONFIG = skill_execution.DEFAULT_CONFIG
LIVE_PROGRESS_INTERVAL_SECONDS = 10.0
PROFILE_KIND_TIMEOUT_SECONDS = 15
RETRYABLE_PROFILE_FAILURE_EXIT_CODE = 75
MISSING_ENV_PATTERNS = (
    re.compile(r"环境变量未设置:\s*([A-Z_][A-Z0-9_]*)"),
    re.compile(r"environment variable\s+([A-Z_][A-Z0-9_]*)\s+is not set", re.IGNORECASE),
)
PROVIDER_HTTP_PATTERN = re.compile(r"provider API returned HTTP\s+(\d{3})", re.IGNORECASE)
UNKNOWN_PROFILE_PATTERN = re.compile(
    r'unknown profile\s+"?([a-z0-9][a-z0-9._-]*)"?',
    re.IGNORECASE,
)


class DispatchError(RuntimeError):
    """Raised when dispatch configuration or execution is invalid."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def load_config(path: Path | None = None) -> skill_execution.ExecutionPolicy:
    try:
        return skill_execution.load_policy(path)
    except skill_execution.SkillExecutionError as exc:
        raise DispatchError(str(exc)) from exc


def emit_live_progress(
    profile: str,
    state: str,
    started_at: float,
    *,
    exit_code: int | None = None,
    reason: str | None = None,
    retryable: bool | None = None,
    diagnostic_id: str | None = None,
) -> None:
    elapsed_seconds = max(0, int(time.monotonic() - started_at))
    suffix = f" exit={exit_code}" if exit_code is not None else ""
    if reason is not None:
        suffix += f" reason={reason}"
    if retryable is not None:
        suffix += f" retryable={str(retryable).lower()}"
    if diagnostic_id is not None:
        suffix += f" diagnostic_id={diagnostic_id}"
    print(
        f"[sn-model] profile={profile} {state} elapsed={elapsed_seconds}s{suffix}",
        file=sys.stderr,
        flush=True,
    )
    payload: dict[str, object] = {
        "schema_version": 1,
        "profile": profile,
        "state": state,
        "elapsed_seconds": elapsed_seconds,
    }
    if exit_code is not None:
        payload["exit_code"] = exit_code
    if reason is not None:
        payload["reason"] = reason
    if retryable is not None:
        payload["retryable"] = retryable
    if diagnostic_id is not None:
        payload["diagnostic_id"] = diagnostic_id
    print(
        "WB_MODEL_PROGRESS "
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        file=sys.stderr,
        flush=True,
    )


def live_progress_heartbeat(
    profile: str,
    started_at: float,
    finished: threading.Event,
) -> None:
    while not finished.wait(LIVE_PROGRESS_INTERVAL_SECONDS):
        emit_live_progress(profile, "running", started_at)


def classify_profile_failure(stderr: str) -> dict[str, str]:
    diagnostic_id = hashlib.sha256(stderr.encode("utf-8", errors="replace")).hexdigest()[:12]

    def result(reason: str, *, retryable: bool, **details: str) -> dict[str, str]:
        return {
            "reason": reason,
            "retryable": str(retryable).lower(),
            "diagnostic_id": diagnostic_id,
            **details,
        }

    match = UNKNOWN_PROFILE_PATTERN.search(stderr)
    if match:
        return result(
            "profile-not-found",
            retryable=False,
            profile=match.group(1),
        )
    for pattern in MISSING_ENV_PATTERNS:
        match = pattern.search(stderr)
        if match:
            return result(
                "missing-env",
                retryable=False,
                variable=match.group(1),
            )
    match = PROVIDER_HTTP_PATTERN.search(stderr)
    if match:
        status = match.group(1)
        return result(
            "provider-http",
            retryable=int(status) in {408, 409, 425, 429} or int(status) >= 500,
            status=status,
        )
    lowered = stderr.lower()
    if "failed to refresh available models" in lowered:
        return result("model-catalog-refresh", retryable=True)
    if (
        "request/context_overflow" in lowered
        or "prompt input exceeds" in lowered
    ):
        return result("context-overflow", retryable=False)
    if "context deadline exceeded" in lowered or "timed out" in lowered:
        return result("provider-timeout", retryable=True)
    if (
        "response contains no text output" in lowered
        or "decode provider api response" in lowered
    ):
        return result("invalid-provider-response", retryable=True)
    return result("profile-exit", retryable=True)


def render_failure_details(details: dict[str, str]) -> str:
    values = [f"reason={details['reason']}"]
    for field in (
        "profile",
        "variable",
        "status",
        "retryable",
        "diagnostic_id",
    ):
        if field in details:
            values.append(f"{field}={details[field]}")
    return ", ".join(values)


def normalize_profile_output(raw_output: str) -> str:
    output = raw_output.strip()
    if not output:
        return ""
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return output
    if not isinstance(payload, dict):
        return output
    result = payload.get("result")
    message = result.get("message") if isinstance(result, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(item.get("text") or "").strip()
            for item in content
            if isinstance(item, dict)
            and str(item.get("text") or "").strip()
        ]
        if parts:
            return "\n".join(parts)
    return output


def resolve_profile_kind(sn_cli: str, profile: str) -> str:
    return str(inspect_profile(sn_cli, profile)["kind"])


def inspect_profile(sn_cli: str, profile: str, *, env: Mapping[str, str] | None = None) -> dict:
    """Resolve the Runtime-owned profile kind through its public control plane."""

    try:
        result = subprocess.run(
            [sn_cli, "--json", "profile", "show", profile],
            text=True,
            capture_output=True,
            check=False,
            timeout=PROFILE_KIND_TIMEOUT_SECONDS,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise DispatchError(
            f"profile {profile} 类型查询超时",
            retryable=True,
        ) from exc
    except OSError as exc:
        raise DispatchError(
            f"无法查询 profile {profile} 类型: {exc.__class__.__name__}"
        ) from exc
    if result.returncode != 0:
        details = classify_profile_failure(result.stderr)
        raise DispatchError(
            f"profile {profile} 类型查询失败(exit={result.returncode}, "
            f"{render_failure_details(details)})",
            retryable=details["retryable"] == "true",
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise DispatchError(f"profile {profile} 类型查询返回无效 JSON") from exc
    if not isinstance(payload, dict):
        raise DispatchError(f"profile {profile} 类型查询返回无效结构")
    nested = payload.get("profile")
    kind = str(
        payload.get("kind")
        or (nested.get("kind") if isinstance(nested, dict) else "")
        or ""
    ).strip()
    if kind not in {"cli", "api"}:
        raise DispatchError(
            f"profile {profile} 类型必须是 cli 或 api，实际为 {kind or '<empty>'}"
        )
    command = nested.get("command") if isinstance(nested, dict) else payload.get("command")
    return {"kind": kind, "command": command}


def build_profile_command(
    sn_cli: str,
    profile: str,
    *,
    profile_kind: str,
    effort: str | None = None,
) -> list[str]:
    if profile_kind == "cli":
        namespace = "exec"
    elif profile_kind == "api":
        namespace = "req"
    else:
        raise DispatchError(
            f"profile {profile} 类型必须是 cli 或 api，实际为 {profile_kind or '<empty>'}"
        )
    command = [sn_cli, namespace, profile]
    if effort is not None:
        command.extend(["--effort", effort])
    return command


def _terminate_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.communicate(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    process.communicate()


def _run_profile_process(
    command: list[str],
    *,
    prompt: str,
    timeout_seconds: int,
) -> subprocess.CompletedProcess[str]:
    process = subprocess.Popen(
        command,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(
            input=prompt,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        _terminate_process_group(process)
        raise
    except BaseException:
        _terminate_process_group(process)
        raise
    return subprocess.CompletedProcess(
        args=command,
        returncode=process.returncode,
        stdout=stdout,
        stderr=stderr,
    )


def invoke_profile(
    sn_cli: str,
    profile: str,
    prompt: str,
    *,
    effort: str | None = None,
    expected_kind: str | None = None,
    timeout_seconds: int = skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS,
    live_progress: bool = False,
) -> str:
    started_at = time.monotonic()
    finished = threading.Event()
    heartbeat: threading.Thread | None = None
    if live_progress:
        emit_live_progress(profile, "started", started_at)
        heartbeat = threading.Thread(
            target=live_progress_heartbeat,
            args=(profile, started_at, finished),
            daemon=True,
        )
        heartbeat.start()
    try:
        profile_kind = resolve_profile_kind(sn_cli, profile)
        if expected_kind is not None and profile_kind != expected_kind:
            raise DispatchError(
                f"profile {profile} 类型必须是 {expected_kind}，实际为 {profile_kind}"
            )
        command = build_profile_command(
            sn_cli,
            profile,
            profile_kind=profile_kind,
            effort=effort,
        )
        result = _run_profile_process(
            command,
            prompt=prompt,
            timeout_seconds=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        if live_progress:
            emit_live_progress(
                profile,
                "failed",
                started_at,
                reason="model-timeout",
            )
        raise DispatchError(
            f"profile {profile} 执行超时(timeout={timeout_seconds}s)",
            retryable=True,
        ) from exc
    except OSError as exc:
        if live_progress:
            emit_live_progress(profile, "failed", started_at)
        raise DispatchError(f"无法执行 profile {profile}: {exc.__class__.__name__}") from exc
    finally:
        finished.set()
        if heartbeat is not None:
            heartbeat.join()
    if result.returncode != 0:
        details = classify_profile_failure(result.stderr)
        if live_progress:
            emit_live_progress(
                profile,
                "failed",
                started_at,
                exit_code=result.returncode,
                reason=details["reason"],
                retryable=details["retryable"] == "true",
                diagnostic_id=details["diagnostic_id"],
            )
        raise DispatchError(
            f"profile {profile} 执行失败(exit={result.returncode}, "
            f"{render_failure_details(details)})",
            retryable=details["retryable"] == "true",
        )
    output = normalize_profile_output(result.stdout)
    if not output:
        if live_progress:
            emit_live_progress(profile, "failed", started_at, exit_code=result.returncode)
        raise DispatchError(
            f"profile {profile} 返回空输出",
            retryable=True,
        )
    if live_progress:
        emit_live_progress(profile, "completed", started_at, exit_code=result.returncode)
    return output


def print_resolved_commands(
    *,
    sn_cli: str,
    primary: str,
    fallback: str | None,
    effort: str | None,
    timeout_seconds: int,
    fallback_enabled: bool,
    failure_recovery: skill_execution.FailureRecoverySettings | None,
) -> None:
    primary_command = build_profile_command(
        sn_cli,
        primary,
        profile_kind=resolve_profile_kind(sn_cli, primary),
        effort=effort,
    )
    print(f"primary: {shlex.join(primary_command)}")
    if not fallback_enabled or fallback is None or fallback == primary:
        print("fallback: disabled")
    else:
        fallback_command = build_profile_command(
            sn_cli,
            fallback,
            profile_kind=resolve_profile_kind(sn_cli, fallback),
            effort=effort,
        )
        print(f"fallback: {shlex.join(fallback_command)}")
    if failure_recovery is None:
        print("failure-recovery: disabled")
    else:
        print("failure-recovery-host: handoff")
        recovery_kind = resolve_profile_kind(
            sn_cli,
            failure_recovery.headless_profile,
        )
        if recovery_kind != "cli":
            raise DispatchError(
                "headless recovery profile "
                f"{failure_recovery.headless_profile} 类型必须是 cli，"
                f"实际为 {recovery_kind}"
            )
        recovery_command = build_profile_command(
            sn_cli,
            failure_recovery.headless_profile,
            profile_kind=recovery_kind,
            effort=effort,
        )
        print(f"failure-recovery-headless: {shlex.join(recovery_command)}")
    print("prompt-delivery: stdin")
    print(f"timeout-seconds: {timeout_seconds}")


def dispatch(
    *,
    sn_cli: str,
    primary_profile: str,
    fallback_profile: str | None,
    prompt: str,
    fallback_enabled: bool,
    effort: str | None = None,
    timeout_seconds: int = skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS,
    live_progress: bool = False,
) -> str:
    del fallback_profile, fallback_enabled
    return invoke_profile(
        sn_cli, primary_profile, prompt, effort=effort, expected_kind=None,
        timeout_seconds=timeout_seconds, live_progress=live_progress,
    )


def resolve_sn_cli_binary(env: Mapping[str, str] | None = None) -> str | None:
    """解析 sn-cli 可执行文件；SN_CLI_BIN 优先，不可探测时返回 None。"""

    values = os.environ if env is None else env
    candidate = str(values.get("SN_CLI_BIN") or "").strip() or "sn-cli"
    return shutil.which(candidate)


def dispatch_with_recovery(
    *,
    stage: str,
    sn_cli: str,
    primary_profile: str,
    fallback_profile: str | None,
    prompt: str,
    fallback_enabled: bool,
    failure_recovery: skill_execution.FailureRecoverySettings | None,
    effort: str | None = None,
    timeout_seconds: int = skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS,
    live_progress: bool = False,
) -> str:
    del stage, failure_recovery
    return dispatch(
        sn_cli=sn_cli, primary_profile=primary_profile, fallback_profile=fallback_profile,
        prompt=prompt, fallback_enabled=False, effort=effort,
        timeout_seconds=timeout_seconds, live_progress=live_progress,
    )


def _read_request(path: str | None) -> dict[str, object]:
    try:
        raw = (
            Path(path).expanduser().resolve().read_text(encoding="utf-8")
            if path
            else sys.stdin.read()
        )
        return validate_model_execution_request(json.loads(raw))
    except (OSError, json.JSONDecodeError, AgentTaskError) as exc:
        raise DispatchError(f"ModelExecutionRequest/v1 无效: {exc}") from exc


def resolve_request(
    request: Mapping[str, object],
    *,
    config_path: Path | None = None,
    profile: str | None = None,
    fallback_profile: str | None | object = skill_execution._UNSET,
    live_progress: bool | None = None,
) -> skill_execution.ExecutionSettings:
    source = request["source"]
    hints = request["execution_hints"]
    effects = request["effects"]
    requirements = request.get("execution_requirements", {})
    assert isinstance(source, dict) and isinstance(hints, dict)
    assert isinstance(effects, dict) and isinstance(requirements, dict)
    if requirements.get("isolation") == "required":
        raise DispatchError("sn-model 无法证明 required context isolation")
    if requirements.get("durability") == "durable":
        raise DispatchError("sn-model 是 ephemeral extension；durable 任务必须使用 Session/Workflow")
    policy = load_config(config_path)
    effect = str(effects["class"])
    if effect not in policy.supported_effects:
        raise DispatchError(f"sn-model 不支持 effects.class={effect}")
    stage = f"{source['skill']}.{source['stage']}"
    try:
        return policy.resolve(
            stage,
            quality=str(hints["quality"]),
            durability=str(hints["durability"]),
            profile=profile,
            fallback_profile=fallback_profile,
            live_progress=live_progress,
        )
    except skill_execution.SkillExecutionError as exc:
        raise DispatchError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dispatch one self-contained ModelExecutionRequest/v1"
    )
    parser.add_argument("--request-file", help="request JSON path; defaults to stdin")
    parser.add_argument("--receipt-file", help="Host-owned execution receipt path; never a model output")
    parser.add_argument("--timeout-seconds", type=int, help="Host invocation deadline")
    parser.add_argument("--config", help="optional sn-model profiles policy")
    parser.add_argument("--profile", help="deployment-level primary profile override")
    parser.add_argument("--fallback-profile", help="deployment-level fallback override")
    parser.add_argument("--no-fallback", action="store_true")
    parser.add_argument("--no-recovery", action="store_true", help="do not replay a failed request through the recovery profile")
    parser.add_argument(
        "--live-progress",
        action=argparse.BooleanOptionalAction,
        default=None,
    )
    parser.add_argument("--print-config", action="store_true")
    parser.add_argument("--print-command", action="store_true")
    parser.add_argument("--print-prompt", action="store_true")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-model", args, operation="dispatch")

    try:
        request = _read_request(args.request_file)
        fallback_value: str | None | object = skill_execution._UNSET
        if args.fallback_profile is not None:
            fallback_value = args.fallback_profile
        if args.no_fallback:
            fallback_value = None
        config_path = Path(args.config).expanduser().resolve() if args.config else None
        resolved = resolve_request(
            request,
            config_path=config_path,
            profile=args.profile,
            fallback_profile=fallback_value,
            live_progress=args.live_progress,
        )
        # Configuration is deployment policy, not authority to replay an owner
        # operation. Retain legacy CLI switches, but every invocation runs once.
        resolved = replace(resolved, failure_recovery=None, fallback_profile=None)
        if args.timeout_seconds is not None:
            if args.timeout_seconds <= 0:
                raise DispatchError("timeout-seconds must be positive")
            resolved = replace(resolved, timeout_seconds=args.timeout_seconds)
        prompt = str(request["prompt"])
        if args.print_prompt:
            print(prompt)
            return 0
        if args.print_config:
            payload = resolved.as_dict()
            payload["source"] = request["source"]
            payload["effects"] = request["effects"]
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        sn_cli = resolve_sn_cli_binary()
        if sn_cli is None:
            raise DispatchError("sn-cli 不可探测；sn-model headless extension fail-closed")
        if resolved.profile is None:
            raise DispatchError("sn-model policy 缺少 primary profile")
        if args.print_command:
            print_resolved_commands(
                sn_cli=sn_cli,
                primary=resolved.profile,
                fallback=resolved.fallback_profile,
                effort=resolved.effort,
                timeout_seconds=resolved.timeout_seconds
                or skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS,
                fallback_enabled=resolved.fallback_profile is not None,
                failure_recovery=resolved.failure_recovery,
            )
            return 0
        receipt = {
            "schema_version": "ModelExecutionReceipt/v1",
            "source": request["source"], "executor": "headless", "runner": "sn_cli",
            "profile": resolved.profile, "request_digest": request["content_digest"],
            "attempt_id": uuid.uuid4().hex, "status": "failed", "result_digest": None,
        }
        # Preflight before starting: no overwrite of another attempt's receipt.
        receipt_stream = None
        if args.receipt_file:
            receipt_stream = Path(args.receipt_file).open("x", encoding="utf-8")
        try:
            output = invoke_profile(
                sn_cli, resolved.profile, prompt, effort=resolved.effort,
                timeout_seconds=resolved.timeout_seconds or skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS,
                live_progress=resolved.live_progress,
            ) + "\n"
            receipt.update(status="succeeded", result_digest="sha256:" + hashlib.sha256(output.encode()).hexdigest())
        finally:
            if receipt_stream is not None:
                with receipt_stream:
                    json.dump(receipt, receipt_stream, ensure_ascii=False, sort_keys=True)
                    receipt_stream.flush()
                    os.fsync(receipt_stream.fileno())
        print(output, end="")
        return 0
    except (DispatchError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return RETRYABLE_PROFILE_FAILURE_EXIT_CODE if getattr(exc, "retryable", False) else 2


if __name__ == "__main__":
    raise SystemExit(main())
