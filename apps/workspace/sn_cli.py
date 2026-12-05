"""Workbench BFF client for the Go Runtime Session/History contract.

This module never reads or writes ``~/.sn`` directly.  All mutations and reads
go through public v9 CLI/HTTP so the Go runtime remains the single session owner.
"""
from __future__ import annotations

import json
import ipaddress
import os
import re
import signal
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRuntimeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SnCLIError("Runtime redirect is forbidden", code="upstream_redirect", status=502)


# Ignore proxy env: the Runtime transport is loopback-only. Never forward its token.
urlopen = build_opener(ProxyHandler({}), _NoRuntimeRedirect()).open

from apps.workspace.config_store import load_machine_config
from apps.workspace.paths import WB_ROOT


RUNTIME_CONTRACT_PATH = WB_ROOT / "apps" / "agent" / "conf" / "runtime.yaml"
RUNTIME_CONTRACT = load_machine_config("runtime").data
PRIMARY_ENTRYPOINTS = tuple(
    str(value) for value in RUNTIME_CONTRACT["primary_entrypoints"]
)
PROBE_OPERATIONS = {
    str(namespace): frozenset(str(value) for value in values)
    for namespace, values in RUNTIME_CONTRACT["probe_operations"].items()
}
WEB_PROFILE_ALLOWLIST = frozenset(
    str(value) for value in RUNTIME_CONTRACT["web_profile_allowlist"]
)
DEFAULT_CALL_TIMEOUT_SECONDS = 15.0
SERVER_CALL_TIMEOUT_SECONDS = 5.0
HTTP_CALL_TIMEOUT_SECONDS = 15.0
HTTP_RESPONSE_LIMIT_BYTES = 4 * 1024 * 1024
HTTP_STREAM_LINE_LIMIT_BYTES = 512 * 1024
PROCESS_TERMINATION_GRACE_SECONDS = 3.0
_NEGATIVE_CAPABILITY_LOCK = threading.RLock()
_NEGATIVE_CAPABILITIES: dict[tuple[Any, ...], set[tuple[str, str]]] = {}
_NEGATIVE_CAPABILITY_GENERATIONS: dict[tuple[Any, ...], int] = {}
_NEGATIVE_FINGERPRINTS_BY_PATH: dict[str, tuple[Any, ...]] = {}


def _clear_negative_capability_registry() -> None:
    """Reset process-local capability evidence; intended for isolated tests."""

    with _NEGATIVE_CAPABILITY_LOCK:
        _NEGATIVE_CAPABILITIES.clear()
        _NEGATIVE_CAPABILITY_GENERATIONS.clear()
        _NEGATIVE_FINGERPRINTS_BY_PATH.clear()


class SnCLIError(RuntimeError):
    def __init__(self, message: str, *, code: str = "upstream_error",
                 status: int = 502, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable

    def product_error(self) -> dict:
        return {"code": self.code, "message": SnCLIClient._sanitize_error_text(self),
                "retryable": self.retryable}


def _run_session_process(
    command: list[str],
    *,
    input_text: str | None,
    timeout_seconds: float,
) -> subprocess.CompletedProcess[str]:
    """Run synchronous Session work with signal-aware process cleanup."""

    proc = subprocess.Popen(
        command,
        cwd=WB_ROOT,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(
            input=input_text,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=PROCESS_TERMINATION_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
        raise
    return subprocess.CompletedProcess(
        command,
        proc.returncode,
        stdout,
        stderr,
    )


def resolve_sn_cli_binary(
    binary: str | Path | None = None,
    *,
    env: dict[str, str] | None = None,
) -> str:
    """Resolve sn-cli without depending on an interactive shell PATH."""

    runtime_env = os.environ if env is None else env
    configured = str(binary or runtime_env.get("SN_CLI_BIN") or "").strip()
    search_path = runtime_env.get("PATH")
    if configured:
        configured_path = Path(configured).expanduser()
        if configured_path.is_absolute() or configured_path.parent != Path("."):
            return str(configured_path)
        return shutil.which(configured, path=search_path) or configured

    if runtime_env.get("SN_CLI_HOME"):
        installed = Path(runtime_env["SN_CLI_HOME"]).expanduser() / "bin" / "sn-cli"
        if installed.is_file() and os.access(installed, os.X_OK):
            return str(installed.resolve())

    discovered = shutil.which("sn-cli", path=search_path)
    if discovered:
        return discovered

    home = Path(runtime_env.get("HOME") or Path.home()).expanduser()
    for candidate in (
        home / ".local" / "bin" / "sn-cli",
        home / ".sn" / "bin" / "sn-cli",
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "sn-cli"


class SnCLIClient:
    def __init__(self, binary: str | Path | None = None) -> None:
        self.binary = resolve_sn_cli_binary(binary)
        self._probe_cache: tuple[float, dict[str, Any]] = (0.0, {})
        self._probe_lock = threading.RLock()
        self._binary_fingerprint = self._current_binary_fingerprint()
        self._negative_generation = self._activate_binary_fingerprint(
            self._binary_fingerprint
        )
        self._http_base_cache: tuple[float, str] = (0.0, "")

    def _current_binary_fingerprint(self) -> tuple[Any, ...]:
        path = Path(self.binary).expanduser()
        if not path.is_absolute() and path.parent == Path("."):
            discovered = shutil.which(self.binary)
            if discovered:
                path = Path(discovered)
        try:
            stat = path.stat()
        except OSError:
            return (str(path), None)
        return (
            str(path.resolve()),
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
        )

    @staticmethod
    def _activate_binary_fingerprint(
        fingerprint: tuple[Any, ...],
    ) -> int:
        path_key = str(fingerprint[0])
        with _NEGATIVE_CAPABILITY_LOCK:
            previous = _NEGATIVE_FINGERPRINTS_BY_PATH.get(path_key)
            if previous != fingerprint:
                if previous is not None:
                    _NEGATIVE_CAPABILITIES.pop(previous, None)
                    _NEGATIVE_CAPABILITY_GENERATIONS.pop(previous, None)
                _NEGATIVE_FINGERPRINTS_BY_PATH[path_key] = fingerprint
            _NEGATIVE_CAPABILITIES.setdefault(fingerprint, set())
            return _NEGATIVE_CAPABILITY_GENERATIONS.setdefault(fingerprint, 0)

    def _negative_capability_snapshot(
        self,
    ) -> tuple[set[tuple[str, str]], int]:
        with _NEGATIVE_CAPABILITY_LOCK:
            return (
                set(_NEGATIVE_CAPABILITIES.get(self._binary_fingerprint, set())),
                _NEGATIVE_CAPABILITY_GENERATIONS.get(
                    self._binary_fingerprint,
                    0,
                ),
            )

    def _refresh_binary_fingerprint(self) -> bool:
        current = self._current_binary_fingerprint()
        if current == self._binary_fingerprint:
            _, generation = self._negative_capability_snapshot()
            changed = generation != self._negative_generation
            self._negative_generation = generation
            return changed
        self._binary_fingerprint = current
        self._negative_generation = self._activate_binary_fingerprint(current)
        self._probe_cache = (0.0, {})
        self._http_base_cache = (0.0, "")
        return True

    def available(self) -> bool:
        path = Path(self.binary).expanduser()
        if path.is_absolute() or path.parent != Path("."):
            return path.is_file() and os.access(path, os.X_OK)
        return shutil.which(self.binary) is not None

    def doctor(self) -> dict[str, Any]:
        self.ensure_available()
        return self._call(["doctor"])

    def server_info(self) -> dict[str, Any]:
        self._require_operation("server", "info")
        return self._call(["server", "info"])

    def server_status(self) -> dict[str, Any]:
        self._require_operation("server", "status")
        return self._call(["server", "status"])

    def server_start(self) -> dict[str, Any]:
        self._require_operation("server", "start")
        return self._call(["server", "start"])

    def readiness(self) -> dict[str, Any]:
        interface = self.ensure_available()
        status = self.server_status()
        result = {"binary_available": True, "contract_matches": True,
                  "server_running": status.get("running") is True,
                  "http_ready": False, "execution_ready": False}
        # A process can be launched directly (no CLI PID record). HTTP is an
        # independent check, never proof obtained from this binary's server info.
        probe = self._http_json("GET", "/readyz")
        if probe != {"status": "ready"}:
            raise SnCLIError("Runtime HTTP 尚未就绪", code="runtime_not_ready", status=503)
        # v8 rejects these exact correlation filters; an empty result is valid.
        # Never use an imaginary HTTP version endpoint.
        self.list_runs(session_id="session_00000000000000000000000000000000", task_id="workbench-v9-readiness", limit=1)
        result.update(http_ready=True, execution_ready=bool(interface.get("ok")))
        return result

    def ensure_server_running(self) -> dict[str, Any]:
        """Read-only gate. Workbench must never install, activate or auto-start."""
        return self.readiness()

    def _runtime_http_base(self, *, refresh: bool = False) -> str:
        cached_at, cached = self._http_base_cache
        if not refresh and cached and time.monotonic() - cached_at < 5:
            return cached
        info = self.server_info()
        address = str(
            info.get("configured_address")
            or info.get("address")
            or "127.0.0.1:8080"
        ).strip()
        parsed = urlsplit(address if "://" in address else f"http://{address}")
        host = parsed.hostname or ""
        try:
            port = parsed.port
        except ValueError:
            port = None
        if (
            parsed.scheme != "http"
            or not host
            or not port
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise SnCLIError("sn-cli Runtime server address is invalid")
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.lower() == "localhost"
        if not loopback:
            raise SnCLIError("Workbench only connects to a loopback sn-server")
        base = f"http://{parsed.netloc}"
        self._http_base_cache = (time.monotonic(), base)
        return base

    def _http_request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        accept: str = "application/json",
    ) -> Request:
        if not path.startswith("/v1/") and path != "/readyz":
            raise SnCLIError("Runtime HTTP path is not allowed")
        query_values = {
            key: value
            for key, value in (query or {}).items()
            if value is not None and value != ""
        }
        suffix = f"?{urlencode(query_values)}" if query_values else ""
        data = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if body is not None
            else None
        )
        headers = {"Accept": accept}
        if data is not None:
            headers["Content-Type"] = "application/json"
        token = os.environ.get("SN_SERVER_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return Request(
            f"{self._runtime_http_base()}{path}{suffix}",
            data=data,
            headers=headers,
            method=method,
        )

    @classmethod
    def _http_error_message(cls, raw: bytes, fallback: str) -> str:
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        message = cls._error_message(payload) if isinstance(payload, dict) else ""
        return message or cls._sanitize_error_text(fallback) or "Runtime HTTP request failed"

    def _http_json(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        timeout_seconds: float = HTTP_CALL_TIMEOUT_SECONDS,
    ) -> dict[str, Any]:
        request = self._http_request(method, path, body=body, query=query)
        try:
            with urlopen(request, timeout=max(1.0, timeout_seconds)) as response:
                raw = response.read(HTTP_RESPONSE_LIMIT_BYTES + 1)
        except HTTPError as exc:
            try:
                raw = exc.read(HTTP_RESPONSE_LIMIT_BYTES)
            finally:
                exc.close()
            message = self._http_error_message(raw, f"HTTP {exc.code}")
            try:
                failure = json.loads(raw).get("error", {})
            except (ValueError, AttributeError):
                failure = {}
            code = failure.get("code") if isinstance(failure, dict) else ""
            status = exc.code if exc.code in {400, 404, 409, 422, 503, 504} else 502
            raise SnCLIError(message, code=code or "upstream_error", status=status,
                             retryable=bool(failure.get("retryable")) if isinstance(failure, dict) else False) from None
        except (URLError, OSError) as exc:
            raise SnCLIError(
                "Runtime HTTP request failed: "
                f"{self._sanitize_error_text(getattr(exc, 'reason', exc))}",
                code="upstream_timeout" if isinstance(getattr(exc, "reason", exc), TimeoutError) else "upstream_unavailable",
                status=504 if isinstance(getattr(exc, "reason", exc), TimeoutError) else 502,
            ) from None
        if len(raw) > HTTP_RESPONSE_LIMIT_BYTES:
            raise SnCLIError("Runtime HTTP response exceeded the size limit")
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise SnCLIError("Runtime HTTP returned invalid JSON") from None
        if not isinstance(payload, dict):
            raise SnCLIError("Runtime HTTP returned a non-object response")
        return payload

    async def async_watch(self, resource: str, identity: str, *, after_seq: int = 0):
        """Cancellation closes HTTP upstream even while waiting for a heartbeat."""
        import httpx

        if resource not in {"sessions", "runs"}:
            raise ValueError("unsupported watch resource")
        suffix = "watch" if resource == "sessions" else "events"
        request = self._http_request("GET", f"/v1/{resource}/{identity}/{suffix}",
                                     query={"after_seq": str(after_seq)}, accept="text/event-stream")
        try:
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                          timeout=httpx.Timeout(15.0, read=30.0)) as client:
                async with client.stream("GET", request.full_url, headers=dict(request.header_items())) as response:
                    if response.status_code != 200:
                        raise SnCLIError("Runtime watch 未就绪", status=502)
                    if not response.headers.get("content-type", "").startswith("text/event-stream"):
                        raise SnCLIError("Runtime watch content type 无效")
                    buffer = bytearray()
                    async for chunk in response.aiter_bytes():
                        buffer.extend(chunk)
                        while b"\n" in buffer:
                            line, _, rest = buffer.partition(b"\n")
                            if len(line) > HTTP_STREAM_LINE_LIMIT_BYTES:
                                raise SnCLIError("Runtime watch event exceeded the size limit")
                            buffer = bytearray(rest)
                            yield line.decode("utf-8").rstrip("\r")
                        if len(buffer) > HTTP_STREAM_LINE_LIMIT_BYTES:
                            raise SnCLIError("Runtime watch event exceeded the size limit")
                    if buffer:
                        yield buffer.decode("utf-8")
        except httpx.HTTPError:
            raise SnCLIError("Runtime watch connection interrupted", code="upstream_unavailable") from None

    def interface_status(self, *, refresh: bool = False) -> dict[str, Any]:
        with self._probe_lock:
            refresh = self._refresh_binary_fingerprint() or refresh
            at, cached = self._probe_cache
            if not refresh and cached and time.monotonic() - at < 5:
                return json.loads(json.dumps(cached))
            result: dict[str, Any] = {
                "ok": False, "available": self.available(), "contract_matches": False,
                "entrypoints": {}, "operations": {}, "operation_states": {},
                "unknown_operations": {}, "unsupported_operations": {}, "warnings": [],
            }
            if not result["available"]:
                result["warnings"] = ["sn-cli 未安装或不可执行"]
            else:
                try:
                    self._call(["version"])
                    result["contract_matches"] = True
                    for namespace, expected in PROBE_OPERATIONS.items():
                        topic = self._call(["help", namespace]).get("topic")
                        if not isinstance(topic, dict) or topic.get("name") != namespace:
                            raise SnCLIError("Runtime machine help DTO 无效", code="runtime_incompatible", status=503)
                        # Operations are the single supported v9 contract, not
                        # guessed from a missing-argument error or human help.
                        states = {name: "supported" for name in expected}
                        result["entrypoints"][namespace] = {
                            "available": True, "probe_known": True, "operations": list(expected),
                            "operation_states": states, "unknown_operations": [],
                            "unsupported_operations": [], "missing_operations": [],
                        }
                        result["operations"][namespace] = list(expected)
                        result["operation_states"][namespace] = states
                    result["ok"] = True
                except (SnCLIError, OSError) as exc:
                    result["warnings"] = [self._sanitize_error_text(exc)]
            evidence, _ = self._negative_capability_snapshot()
            self._apply_negative_capabilities(result, evidence)
            self._probe_cache = (time.monotonic(), result)
            return json.loads(json.dumps(result))

    def ensure_available(self) -> dict[str, Any]:
        if not self.available():
            raise SnCLIError(
                "sn-cli 未安装或不可执行: "
                f"{self._sanitize_error_text(self.binary)}"
            )
        status = self.interface_status()
        if not status.get("ok"):
            raise SnCLIError("Runtime v9 接口未确认或不兼容", code="runtime_incompatible", status=503)
        return status

    def operation_available(self, namespace: str, operation: str) -> bool | None:
        status = self.interface_status()
        entrypoint = status.get("entrypoints", {}).get(namespace, {})
        state = (
            status.get("operation_states", {})
            .get(namespace, {})
            .get(operation)
            or entrypoint.get("operation_states", {}).get(operation)
        )
        if state == "unsupported":
            return False
        if state == "supported":
            return True
        return None

    def _mark_operation_unavailable(
        self,
        namespace: str,
        operation: str,
    ) -> None:
        with self._probe_lock:
            self._refresh_binary_fingerprint()
            with _NEGATIVE_CAPABILITY_LOCK:
                evidence = _NEGATIVE_CAPABILITIES.setdefault(
                    self._binary_fingerprint,
                    set(),
                )
                if (namespace, operation) not in evidence:
                    evidence.add((namespace, operation))
                    generation = (
                        _NEGATIVE_CAPABILITY_GENERATIONS.get(
                            self._binary_fingerprint,
                            0,
                        )
                        + 1
                    )
                    _NEGATIVE_CAPABILITY_GENERATIONS[
                        self._binary_fingerprint
                    ] = generation
                else:
                    generation = _NEGATIVE_CAPABILITY_GENERATIONS.get(
                        self._binary_fingerprint,
                        0,
                    )
            self._negative_generation = generation
            cached_at, cached = self._probe_cache
            if not cached:
                return
            status = json.loads(json.dumps(cached))
            self._apply_negative_capabilities(
                status,
                {(namespace, operation)},
            )
            self._probe_cache = (cached_at, status)

    @staticmethod
    def _apply_negative_capabilities(
        status: dict[str, Any],
        evidence: set[tuple[str, str]],
    ) -> None:
        entrypoints = status.setdefault("entrypoints", {})
        for namespace, operation in evidence:
            entrypoint = entrypoints.setdefault(
                namespace,
                {
                    "available": True,
                    "probe_known": False,
                    "operations": [],
                    "operation_states": {},
                    "unknown_operations": [],
                    "unsupported_operations": [],
                    "missing_operations": [],
                },
            )
            entrypoint["operations"] = [
                item
                for item in entrypoint.get("operations") or []
                if item != operation
            ]
            entrypoint.setdefault("operation_states", {})[
                operation
            ] = "unsupported"
            entrypoint["unknown_operations"] = [
                item
                for item in entrypoint.get("unknown_operations") or []
                if item != operation
            ]
            unsupported = sorted({
                *[
                    str(item)
                    for item in entrypoint.get("unsupported_operations") or []
                ],
                operation,
            })
            entrypoint["unsupported_operations"] = unsupported
            entrypoint["missing_operations"] = unsupported
            status.setdefault("operations", {})[namespace] = list(
                entrypoint["operations"]
            )
            status.setdefault("operation_states", {}).setdefault(
                namespace,
                {},
            )[operation] = "unsupported"
            status.setdefault("unknown_operations", {})[namespace] = list(
                entrypoint["unknown_operations"]
            )
            status.setdefault("unsupported_operations", {})[
                namespace
            ] = unsupported
            warning = f"{namespace} {operation} 不可用，已从可用能力移除"
            warnings = status.setdefault("warnings", [])
            if warning not in warnings:
                warnings.append(warning)

    @staticmethod
    def _is_unsupported_operation_error(
        namespace: str,
        operation: str,
        message: str,
    ) -> bool:
        lowered = message.lower()
        namespace_only = bool(
            re.search(
                rf"unknown\s+(?:[\w-]+\s+)?"
                rf"(?:action|command|operation)\s+"
                rf"[\"'`]?{re.escape(namespace.lower())}(?:[\"'`\s]|$)",
                lowered,
            )
        )
        return (
            "unknown" in lowered
            and (operation.lower() in lowered or namespace_only)
            and any(
                marker in lowered
                for marker in (
                    f"{namespace.lower()} action",
                    f"{namespace.lower()} command",
                    "unknown action",
                    "unknown command",
                    "unknown operation",
                )
            )
        )

    def _require_operation(self, namespace: str, operation: str) -> None:
        self.ensure_available()
        if self.operation_available(namespace, operation) is not True:
            raise SnCLIError(
                f"sn-cli 当前未提供 `{namespace} {operation}`；"
                "该子命令已从可用能力移除"
            )

    @staticmethod
    def _sanitize_error_text(value: object) -> str:
        text = re.sub(
            r"\x1b\[[0-9;]*[A-Za-z]",
            "",
            str(value or ""),
        ).strip()
        if not text:
            return ""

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
        text = text.replace(str(Path.home()), "<home>")
        text = re.sub(r"/(?:Users|home)/[^/\s]+", "<home>", text)
        text = re.sub(
            r"(?i)\b(token|secret|password|api[_-]?key)"
            r"(\s*[:=]\s*)[^\s,;]+",
            r"\1\2[redacted]",
            text,
        )
        text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)
        return text[:2000]

    @classmethod
    def _error_message(cls, payload: dict[str, Any]) -> str:
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return cls._sanitize_error_text(error["message"])
        if isinstance(error, str) and error.strip():
            return cls._sanitize_error_text(error)
        message = payload.get("message")
        return cls._sanitize_error_text(message)

    @classmethod
    def _safe_plain_error(cls, text: str) -> str:
        return cls._sanitize_error_text(text)

    def _call(
        self,
        args: list[str],
        *,
        input_text: str | None = None,
        check: bool = True,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        machine_args = args if args[:1] == ["--json"] else ["--json", *args]
        command_args = args[1:] if args[:1] == ["--json"] else args
        default_timeout = (
            SERVER_CALL_TIMEOUT_SECONDS
            if command_args[:1] == ["server"]
            else DEFAULT_CALL_TIMEOUT_SECONDS
        )
        effective_timeout = max(
            1.0,
            float(default_timeout if timeout_seconds is None else timeout_seconds),
        )
        try:
            if (
                command_args[:2] in (["session", "exec"], ["session", "call"])
                and "--queue" not in command_args
            ):
                proc = _run_session_process(
                    [self.binary, *machine_args],
                    input_text=input_text,
                    timeout_seconds=effective_timeout,
                )
            else:
                proc = subprocess.run(
                    [self.binary, *machine_args],
                    cwd=WB_ROOT,
                    input=input_text,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=effective_timeout,
                )
        except subprocess.TimeoutExpired:
            # TimeoutExpired carries the full argv and captured output. Do not
            # chain it into a product-facing error where paths or credentials
            # could be exposed.
            timeout_label = f"{effective_timeout:g}"
            raise SnCLIError(
                f"sn-cli 请求超时（{timeout_label} 秒）", code="upstream_timeout", status=504
            ) from None
        payload: dict[str, Any] = {}
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        stdout_is_json = False
        if stdout:
            try:
                decoded = json.loads(stdout)
                payload = decoded if isinstance(decoded, dict) else {"value": decoded}
                stdout_is_json = True
            except json.JSONDecodeError as exc:
                if proc.returncode == 0:
                    raise SnCLIError(f"sn-cli returned invalid JSON: {exc}") from exc
        error_payload: dict[str, Any] = {}
        stderr_is_json = False
        if stderr:
            try:
                decoded_error = json.loads(stderr)
                if isinstance(decoded_error, dict):
                    error_payload = decoded_error
                    stderr_is_json = True
            except json.JSONDecodeError:
                error_payload = {}
        envelope = error_payload if error_payload else payload
        if (type(envelope.get("schema_version")) is not int or envelope["schema_version"] != 1
                or type(envelope.get("contract_version")) is not int or envelope["contract_version"] != 9):
            raise SnCLIError("Runtime machine envelope 需要 schema_version=1, contract_version=9",
                             code="runtime_incompatible", status=503)
        if proc.returncode != 0:
            message = (
                self._error_message(error_payload)
                or self._error_message(payload)
                or (
                    self._safe_plain_error(stderr)
                    if stderr and not stderr_is_json
                    else ""
                )
                or (
                    self._safe_plain_error(stdout)
                    if stdout and not stdout_is_json
                    else ""
                )
                or "sn-cli 请求失败"
            )
            namespace = str(command_args[0] if command_args else "")
            operation = str(command_args[1] if len(command_args) > 1 else "")
            unsupported = (
                operation in PROBE_OPERATIONS.get(namespace, ())
                and self._is_unsupported_operation_error(
                    namespace,
                    operation,
                    message,
                )
            )
            if unsupported:
                self._mark_operation_unavailable(namespace, operation)
                raise SnCLIError(message)
            if check:
                failure = envelope.get("error") or {}
                code = failure.get("code") or "upstream_error"
                raise SnCLIError(message, code=code, status={"invalid_request": 400, "not_found": 404, "conflict": 409}.get(code, 502), retryable=bool(failure.get("retryable")))
        if not payload and error_payload:
            payload = error_payload
        payload.setdefault("returncode", proc.returncode)
        return payload

    def create_session(
        self, *, session_id: str = "", project_id: str, cwd: str, title: str, profile: str,
        content: str, retention: str = "standard", tags: tuple[str, ...] = ("workbench",),
        memory: list[dict[str, Any]] | None = None, wait_seconds: float = 0,
        labels: dict[str, str] | None = None,
    ) -> dict:
        del title, tags
        return self.submit_turn(
            session_id,
            profile=profile,
            project_id=project_id,
            cwd=cwd,
            content=content,
            retention=retention,
            memory=memory,
            wait_seconds=wait_seconds,
            labels=labels,
        )

    def config_choices(self, *, include_all: bool = False) -> list[dict]:
        self.ensure_available()
        warnings: list[str] = []
        listed: list[dict[str, Any]] = []
        list_succeeded = False
        list_unavailable = (
            self.operation_available("profile", "list") is False
        )
        if list_unavailable:
            warnings.append(
                "profile list 不可用，将使用 Web allowlist 并在调用时确认"
            )
        if not list_unavailable:
            try:
                listed = [
                    item
                    for item in self._call(["profile", "list"]).get("profiles") or []
                    if isinstance(item, dict)
                ]
                list_succeeded = True
            except SnCLIError as exc:
                safe_error = self._sanitize_error_text(exc)
                warnings.append(f"profile list 不可用：{safe_error}")
                list_unavailable = True
        if list_succeeded and not listed:
            return []
        if list_unavailable:
            # 保留 allowlist 项只用于诊断展示；没有 Runtime 返回的明确
            # api/cli kind 时一律不可执行，避免猜测语义 namespace。
            listed = [{"id": profile_id, "kind": ""} for profile_id in WEB_PROFILE_ALLOWLIST]
        choices: list[dict[str, Any]] = []
        for listed_choice in listed:
            profile_id = str(listed_choice.get("id") or "").strip()
            if not profile_id:
                continue
            detail: dict[str, Any] = {
                "id": profile_id,
                "kind": listed_choice.get("kind"),
            }
            checked: dict[str, Any] | None = None
            choice_warnings = list(warnings)
            if self.operation_available("profile", "show") is not False:
                try:
                    detail = self._call(["profile", "show", profile_id])
                except SnCLIError as exc:
                    safe_error = self._sanitize_error_text(exc)
                    if self.operation_available("profile", "show") is False:
                        choice_warnings.append(
                            f"profile show 不可用：{safe_error}"
                        )
                    else:
                        detail = {
                            "id": profile_id,
                            "kind": listed_choice.get("kind"),
                            "ok": False,
                            "error": safe_error,
                        }
                        choice_warnings.append(
                            f"profile show 失败：{safe_error}"
                        )
            if self.operation_available("profile", "check") is not False:
                try:
                    checked = self._call(["profile", "check", profile_id])
                except SnCLIError as exc:
                    safe_error = self._sanitize_error_text(exc)
                    if self.operation_available("profile", "check") is False:
                        choice_warnings.append(
                            f"profile check 不可用：{safe_error}"
                        )
                    else:
                        checked = {
                            "ok": False,
                            "checked": [profile_id],
                            "error": safe_error,
                        }
                        choice_warnings.append(
                            f"profile check 失败：{safe_error}"
                        )
            choice = self._normalize_profile(
                detail,
                listed_choice=listed_choice,
                check_payload=checked,
            )
            choice["warnings"] = choice_warnings
            if include_all or choice["ready_for_web"]:
                choices.append(choice)
        choices.sort(key=lambda choice: (
            0 if choice.get("allowlisted_for_web") else 1,
            str(choice.get("id") or ""),
        ))
        return choices

    def validate_config(self, *, provider_type: str | None = None, name: str | None = None, profile_id: str | None = None) -> dict:
        target = str(profile_id or name or "").strip()
        choices = self.config_choices(include_all=True)
        if target:
            choice = next(
                (item for item in choices if item.get("id") == target),
                {"id": target, "profile": target, "ready_for_web": False},
            )
            return {
                "ok": bool(choice.get("ready_for_web")),
                "profile": target,
                "ready_for_web": bool(choice.get("ready_for_web")),
                "web_unavailable_reason": choice.get("web_unavailable_reason") or "",
                "warnings": list(choice.get("warnings") or []),
            }
        if provider_type:
            choices = [
                item for item in choices
                if str(item.get("provider_type") or "") == provider_type
            ]
        ready = [item for item in choices if item.get("ready_for_web")]
        return {
            "ok": bool(ready),
            "profiles": choices,
            "validated": len(choices),
            "web_ready": len(ready),
            "warnings": sorted({
                str(warning)
                for item in choices
                for warning in item.get("warnings") or []
                if str(warning)
            }),
        }

    def command_preview(self, profile: str) -> dict:
        if self.operation_available("profile", "show") is True:
            try:
                return self._normalize_profile(
                    self._call(["profile", "show", profile])
                )
            except SnCLIError:
                pass
        return next(
            (
                choice
                for choice in self.config_choices(include_all=True)
                if choice.get("id") == profile
            ),
            self._normalize_profile({"id": profile}),
        )

    def _normalize_profile(
        self,
        payload: dict[str, Any],
        *,
        listed_choice: dict[str, Any] | None = None,
        check_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        listed_choice = listed_choice or {}
        check_performed = check_payload is not None
        check_payload = check_payload or {}
        profile_id = str(payload.get("id") or listed_choice.get("id") or "")
        kind = str(payload.get("kind") or listed_choice.get("kind") or "")
        profile = payload.get("profile") if isinstance(payload.get("profile"), dict) else {}
        allowlisted = profile_id in WEB_PROFILE_ALLOWLIST
        supported_kind = kind in {"api", "cli"}
        checked_ids = check_payload.get("checked")
        check_ok = (not check_performed) or (
            bool(check_payload.get("ok"))
            and (
                not isinstance(checked_ids, list)
                or profile_id in checked_ids
            )
        )
        detail_ok = payload.get("ok") is not False
        ready = detail_ok and check_ok and supported_kind
        reason = ""
        if not detail_ok and payload.get("error"):
            reason = str(payload["error"])
        elif check_performed and check_payload.get("error"):
            reason = str(check_payload["error"])
        elif not supported_kind:
            reason = "Profile 类型不能用于 Workbench 对话"
        elif not check_ok:
            reason = "Profile 依赖检查未通过"
        model = str(profile.get("model") or "")
        effort = str(profile.get("effort") or "")
        command = str(profile.get("command") or "")
        driver = str(profile.get("driver") or "")
        return {
            "id": profile_id,
            "kind": kind,
            "driver": driver,
            "model": model,
            "effort": effort,
            "provider": _provider_label(command=command, driver=driver),
            "allowlisted_for_web": allowlisted,
            "ready_for_web": ready,
            "web_unavailable_reason": reason,
        }

    def _web_profile(self, profile_id: str) -> dict[str, Any]:
        return self._managed_profile(profile_id)

    def profile_kind(self, profile_id: str) -> str:
        """Return the installed task transport without exposing profile details."""

        return str(self._web_profile(profile_id).get("kind") or "")

    def _managed_profile(self, profile_id: str) -> dict[str, Any]:
        self.ensure_available()
        checked: dict[str, Any] | None = None
        detail: dict[str, Any] = {"id": profile_id}
        if self.operation_available("profile", "show") is True:
            detail = self._call(["profile", "show", profile_id])
        else:
            detail = next(
                (
                    item
                    for item in self.config_choices(include_all=True)
                    if item.get("id") == profile_id
                ),
                detail,
            )
        if self.operation_available("profile", "check") is True:
            checked = self._call(["profile", "check", profile_id])
        choice = self._normalize_profile(
            detail,
            check_payload=checked,
        )
        checked_ids = checked.get("checked") if checked else None
        check_ok = checked is None or (
            bool(checked.get("ok"))
            and (not isinstance(checked_ids, list) or profile_id in checked_ids)
        )
        if detail.get("ok") is False:
            reason = str(detail.get("error") or "profile 无法加载")
            raise SnCLIError(f"sn-cli profile {profile_id!r} 不可用于 managed Session: {reason}")
        if not check_ok:
            reason = str((checked or {}).get("error") or "Profile 依赖检查未通过")
            raise SnCLIError(f"sn-cli profile {profile_id!r} 不可用于 managed Session: {reason}")
        if choice.get("kind") not in {"api", "cli"}:
            raise SnCLIError(
                f"sn-cli profile {profile_id!r} 不可用于 managed Session: "
                "Profile 类型必须明确为 api 或 cli"
            )
        return choice

    def task_run_command(
        self, *, profile: str, project_id: str = "", cwd: str = "", run_id: str = "",
        session_id: str = "", deadline_seconds: int = 0, record_mode: str = "",
        retention: str = "", provider_overrides: dict[str, Any] | None = None,
        model: str = "", reasoning_effort: str = "", raw_cli_args: list[str] | None = None,
        force: bool = False, queue: bool = False, queue_timeout_seconds: int = 0,
        profile_kind: str = "",
    ) -> list[str]:
        if provider_overrides:
            raise ValueError("provider_overrides 不属于 sn-cli Session 接口；请改用 Profile 配置")
        if raw_cli_args:
            raise ValueError("raw_cli_args 不属于 sn-cli Session 接口；请改用 Profile 配置")
        if run_id or deadline_seconds or record_mode or queue_timeout_seconds or force:
            raise ValueError("传入了 sn-cli Session 接口不支持的参数")
        kind = profile_kind or str(self.command_preview(profile).get("kind") or "")
        if kind not in {"api", "cli"}:
            raise ValueError(f"不支持的 sn-cli Profile 类型: {kind or '<empty>'}")
        action = "exec" if kind == "cli" else "call"
        args = [self.binary, "--json", "session", action, profile]
        if queue:
            args.append("--queue")
        for option, value in (
            ("--session-id", session_id),
            ("--task-id", project_id),
            ("--retention", retention or "standard"),
        ):
            if value:
                args.extend([option, str(value)])
        if kind == "cli" and cwd:
            args.extend(["--cwd", cwd])
        if kind == "cli" and model:
            args.extend(["--model", model])
        if kind == "cli" and reasoning_effort:
            args.extend(["--effort", reasoning_effort])
        return args

    def task_result(self, run_id: str) -> dict:
        return _normalize_run_result(
            self._http_json("GET", f"/v1/runs/{run_id}")
        )

    def get_run(self, run_id: str, *, check: bool = True) -> dict:
        try:
            return normalize_run(self._http_json("GET", f"/v1/runs/{run_id}"))
        except SnCLIError as exc:
            if check:
                raise
            return {
                "run_id": run_id,
                "returncode": 1,
                "error": self._sanitize_error_text(exc),
            }

    def run_events(self, run_id: str, *, after_seq: int = 0, check: bool = True) -> list[dict]:
        try:
            payload = self._http_json(
                "GET",
                f"/v1/runs/{run_id}/events",
                query={"after_seq": after_seq if after_seq > 0 else None},
            )
        except SnCLIError:
            if check:
                raise
            return []
        return [
            normalize_event(item)
            for item in payload.get("events") or []
            if isinstance(item, dict)
        ]

    def cancel_run(self, run_id: str, *, check: bool = True) -> dict:
        try:
            return normalize_run(
                self._http_json("POST", f"/v1/runs/{run_id}:cancel", body={})
            )
        except SnCLIError:
            if check:
                raise
            return {"run_id": run_id, "returncode": 1}

    def reconcile_run(self, run_id: str, *, check: bool = True) -> dict:
        try:
            return normalize_run(
                self._http_json("POST", f"/v1/runs/{run_id}:reconcile", body={})
            )
        except SnCLIError as exc:
            if check:
                raise
            return {
                "run_id": run_id,
                "returncode": 1,
                "error": self._sanitize_error_text(exc),
            }

    def list_runs(
        self, *, state: str = "", kind: str = "", session_id: str = "",
        task_id: str = "", profile_id: str = "", before_run_id: str = "", limit: int = 100,
    ) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        payload = self._http_json("GET", "/v1/runs", query={
            "state": state or None, "kind": kind or None, "session_id": session_id or None,
            "task_id": task_id or None, "profile_id": profile_id or None,
            "before_run_id": before_run_id or None, "limit": limit,
        })
        values = payload.get("runs")
        # Go marshals a nil slice as null; it is distinct from a missing key.
        if "runs" not in payload or (values is not None and not isinstance(values, list)):
            raise SnCLIError("Runtime Run list DTO 无效", code="invalid_upstream_dto")
        return [normalize_run(item) for item in values or []]

    def session_runs(self, session_id: str, *, task_id: str = "", budget: int = 10000) -> list[dict]:
        """Exhaust bounded correlated pages, or fail unknown (never absent)."""
        records: list[dict] = []
        cursor = ""
        while len(records) < budget:
            page = self.list_runs(session_id=session_id, task_id=task_id,
                                  before_run_id=cursor, limit=min(100, budget - len(records)))
            records.extend(page)
            if len(page) < min(100, budget - len(records) + len(page)):
                return records
            next_cursor = page[-1]["run_id"]
            if next_cursor == cursor:
                break
            cursor = next_cursor
        raise SnCLIError("Session Run 检索边界已到，结果尚未确认", code="query_incomplete", status=503)

    def reconcile_runs(self, *, dry_run: bool = True) -> dict:
        candidates = self.list_runs(state="needs_reconciliation", limit=1000)
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "run_ids": [str(item.get("run_id") or "") for item in candidates],
            }
        reconciled = [
            self.reconcile_run(str(item["run_id"]))
            for item in candidates
            if item.get("run_id")
        ]
        return {"ok": True, "dry_run": False, "runs": reconciled}

    def run_profile(
        self, *, profile: str, prompt: str, cwd: str | Path, timeout_seconds: int,
        provider_overrides: dict[str, Any] | None = None, env: dict[str, str] | None = None,
        raw_cli_args: list[str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        self.ensure_available()
        if provider_overrides:
            raise ValueError("provider_overrides 已退出公共 sn-cli 契约；请改用 profile 配置")
        command = [self.binary, profile]
        if raw_cli_args:
            raise ValueError("raw_cli_args 已退出一次性 profile 契约；请写入 Command Profile")
        process_env = None if env is None else {**os.environ, **env}
        return subprocess.run(
            command, cwd=str(cwd), input=prompt, text=True, capture_output=True,
            timeout=timeout_seconds + 10 if timeout_seconds > 0 else None,
            env=process_env, check=False,
        )

    def list_sessions(self, project_id: str | None = None, limit: int = 200, tag: str | None = None) -> list[dict]:
        # Runtime HTTP 只提供 state/interface filter；project/tag 由 Workbench 投影层收窄。
        del tag
        payload = self._http_json(
            "GET",
            "/v1/sessions",
            query={"interface": "managed"},
        )
        sessions = [
            _normalize_session(item)
            for item in payload.get("sessions") or []
            if isinstance(item, dict)
        ]
        latest_by_session: dict[str, dict] = {}
        for session in sessions:
            session_id = str(session.get("session_id") or "")
            page = self.list_runs(session_id=session_id, task_id=project_id or "", limit=1)
            if page:
                latest_by_session[session_id] = page[0]
        enriched = [
            _enrich_session(session, latest_by_session.get(str(session.get("session_id") or "")))
            for session in sessions
        ]
        if project_id:
            enriched = [
                item
                for item in enriched
                if item.get("project_id") == project_id
                or item.get("task_id") == project_id
            ]
        return enriched[: max(0, limit)]

    def run_task(
        self, *, profile: str, project_id: str, cwd: str, prompt: str, timeout_seconds: int,
        run_id: str = "", provider_overrides: dict[str, Any] | None = None, force: bool = False,
    ) -> dict:
        selected = self._web_profile(profile)
        action = "exec" if selected.get("kind") == "cli" else "call"
        self._require_operation("session", action)
        command = self.task_run_command(
            profile=profile,
            profile_kind=str(selected.get("kind") or ""),
            project_id=project_id,
            cwd=cwd,
            model=str(selected.get("model") or ""),
            reasoning_effort=str(selected.get("effort") or ""),
            provider_overrides=provider_overrides,
        )
        if run_id or force:
            raise ValueError("run_id/force 不属于 sn-cli Session 同步执行接口")
        run = self._call(
            command[1:],
            input_text=prompt,
            check=False,
            timeout_seconds=max(
                DEFAULT_CALL_TIMEOUT_SECONDS,
                float(timeout_seconds) + 10,
            ),
        )
        if int(run.get("returncode") or 0) != 0:
            error_message = self._error_message(run) or "sn-cli task failed"
            return {
                "ok": False, "state": run.get("state") or "failed",
                "run": run, "result": {},
                "error": error_message,
            }
        runtime_run_id = str(run.get("run_id") or "")
        synthetic_run = normalize_run({
            "run_id": runtime_run_id,
            "state": run.get("state"),
            "request": {
                "kind": "session",
                "profile_id": profile,
                "session_id": run.get("session_id"),
                "task_id": project_id,
                "cwd": cwd,
            },
            "result": run,
        })
        return {
            "ok": run.get("state") == "completed",
            "state": run.get("state"),
            "run": synthetic_run,
            "result": _normalize_run_result({
                "run_id": runtime_run_id,
                "state": run.get("state"),
                "result": run,
                "error": run.get("error"),
            }),
        }

    def start_runtime_run(
        self, *, profile: str, project_id: str, cwd: str, prompt: str,
        timeout_seconds: int, provider_overrides: dict[str, Any] | None = None,
    ) -> dict:
        if provider_overrides:
            raise ValueError("provider_overrides 已退出公共 sn-cli 契约；请改用 profile 配置")
        del timeout_seconds
        submission = self.submit_turn(
            "",
            profile=profile,
            project_id=project_id,
            cwd=cwd,
            content=prompt,
            retention="standard",
        )
        session_id = str(submission.get("session_id") or "")
        run_id = str(submission.get("run_id") or "")
        return submission

    def runtime_run_status(self, session_id: str, *, queued_run: dict | None = None) -> dict:
        rows = [queued_run] if queued_run is not None else self.list_runs(session_id=session_id, kind="session", limit=1)
        if rows:
            run_id = str(rows[0].get("run_id") or "")
            current = self.get_run(run_id)  # A failed query never becomes cached success.
            if current.get("session_id") != session_id:
                raise SnCLIError("Runtime Run does not match Session", code="invalid_upstream_dto")
            return {**current, "profile_id": current.get("profile_id") or current.get("profile") or "",
                    "usage": aggregate_usage(current)}
        session = self.show(session_id).get("session") or {}
        return {"run_id": "", "session_id": session_id, "state": session.get("state") or "idle",
                "profile_id": session.get("profile_id") or "", "usage": {"available": False}}

    def send_runtime_run(self, session_id: str, text: str) -> dict:
        session = self.show(session_id).get("session") or {}
        return self.submit_turn(
            session_id,
            profile=str(session.get("profile_id") or ""),
            project_id=str(session.get("project_id") or ""), content=text,
        )

    def show(self, session_id: str) -> dict:
        session_payload = self._http_json("GET", f"/v1/sessions/{session_id}")
        session = _normalize_session(session_payload)
        messages = self.session_messages(session_id)
        events = self.session_events(session_id)
        executions = self.session_executions(session_id)
        attempts = self.session_runs(session_id)
        session = _enrich_session(session, attempts[0] if attempts else None)
        return {
            "session": session,
            "messages": messages,
            "events": events,
            "attempts": list(reversed(attempts)),
            "executions": executions,
            "latest_context": None,
            "usage": aggregate_usage(messages, events, attempts, executions),
        }

    def session_messages(self, session_id: str, *, after_seq: int = 0) -> list[dict]:
        payload = self._http_json(
            "GET",
            f"/v1/sessions/{session_id}/messages",
            query={"after_seq": after_seq if after_seq > 0 else None},
        )
        return [
            normalize_message(item)
            for item in payload.get("messages") or []
            if isinstance(item, dict)
        ]

    def session_events(self, session_id: str, *, after_seq: int = 0) -> list[dict]:
        payload = self._http_json(
            "GET",
            f"/v1/sessions/{session_id}/events",
            query={"after_seq": after_seq if after_seq > 0 else None},
        )
        return [
            normalize_event(item)
            for item in payload.get("events") or []
            if isinstance(item, dict)
        ]

    def session_executions(self, session_id: str) -> list[dict]:
        payload = self._http_json(
            "GET",
            f"/v1/sessions/{session_id}/executions",
        )
        return [
            _normalize_execution(item)
            for item in payload.get("executions") or []
            if isinstance(item, dict)
        ]

    def configure(self, session_id: str, runtime: str, profile: str) -> dict:
        del session_id, runtime, profile
        raise SnCLIError(
            "sn-cli Session 不持久化默认 Profile；请在下一次提交时选择 Profile"
        )

    def delete(self, session_id: str) -> dict:
        self._require_operation("session", "delete")
        return self._call(["session", "delete", "--session-id", session_id])

    def submit_turn(
        self,
        session_id: str,
        *,
        profile: str,
        project_id: str,
        content: str,
        cwd: str | Path | None = None,
        retention: str = "standard",
        memory: list[dict[str, Any]] | None = None,
        wait_seconds: float = 0,
        labels: dict[str, str] | None = None,
    ) -> dict:
        return self._submit_turn(
            session_id,
            profile=profile,
            project_id=project_id,
            content=content,
            cwd=cwd,
            retention=retention,
            memory=memory,
            wait_seconds=wait_seconds,
            labels=labels,
            web_only=True,
        )

    def submit_managed_turn(
        self,
        session_id: str,
        *,
        profile: str,
        project_id: str,
        content: str,
        cwd: str | Path | None = None,
        retention: str = "standard",
        wait_seconds: float = 0,
        labels: dict[str, str] | None = None,
    ) -> dict:
        """Submit an internal managed Session without widening the Web allowlist."""

        return self._submit_turn(
            session_id,
            profile=profile,
            project_id=project_id,
            content=content,
            cwd=cwd,
            retention=retention,
            memory=None,
            wait_seconds=wait_seconds,
            labels=labels,
            web_only=False,
        )

    def _submit_turn(
        self,
        session_id: str,
        *,
        profile: str,
        project_id: str,
        content: str,
        cwd: str | Path | None,
        retention: str,
        memory: list[dict[str, Any]] | None,
        wait_seconds: float,
        web_only: bool,
        labels: dict[str, str] | None,
    ) -> dict:
        selected = (
            self._web_profile(profile)
            if web_only
            else self._managed_profile(profile)
        )
        self.ensure_server_running()
        del memory
        if retention != "standard":
            raise SnCLIError(
                "queued Runtime HTTP Session currently supports standard retention only"
            )
        resolved_cwd = str(cwd or WB_ROOT)
        kind = str(selected.get("kind") or "")
        if kind not in {"api", "cli"}:
            raise SnCLIError(
                f"sn-cli profile {profile!r} 缺少可路由的 api/cli 类型"
            )
        request: dict[str, Any] = {
            "kind": "session",
            "profile_id": profile,
            "input": content,
        }
        if project_id:
            request["task_id"] = project_id
        if kind == "cli":
            request["cwd"] = resolved_cwd
        if session_id:
            request["session_id"] = session_id
        if labels:
            request["labels"] = {
                str(key): str(value)
                for key, value in labels.items()
                if str(key) and str(value)
            }
        request.setdefault("labels", {})["workbench_workspace_cwd"] = resolved_cwd
        raw_submission = self._http_json("POST", "/v1/runs", body=request)
        submission = _normalize_submission(raw_submission, profile=profile, project_id=project_id)
        run_id = str(submission.get("run_id") or "")
        resolved_session_id = str(submission.get("session_id") or "")
        if not run_id or not resolved_session_id or (session_id and session_id != resolved_session_id):
            raise SnCLIError("提交结果身份未确认；请刷新，勿自动重提", code="submission_unknown", status=502)
        if wait_seconds > 0:
            deadline = time.monotonic() + wait_seconds
            current: dict[str, Any] = {}
            while time.monotonic() < deadline:
                current = self.get_run(run_id, check=False)
                if _terminal_state(current.get("state")):
                    latest = self.show(resolved_session_id)
                    latest["submission"] = {**submission, "state": current.get("state")}
                    return latest
                time.sleep(0.1)
            latest = self.show(resolved_session_id)
            latest["submission"] = {
                **submission,
                "state": current.get("state") or submission.get("state") or "queued",
            }
            return latest
        return submission

    def stop(self, session_id: str) -> dict:
        active = next((item for item in self.session_runs(session_id)
                       if _active_state(item.get("state"))), None)
        if active:
            run_id = str(active.get("run_id") or "")
            if not run_id:
                raise SnCLIError(
                    f"session {session_id!r} 的 active run 缺少 run_id"
                )
            return self.cancel_run(run_id)

        view = self.show(session_id)
        active = self._active_run_from_session_view(view)
        if not active:
            return {"ok": True, "state": "not_running"}
        run_id = str(active.get("run_id") or "")
        return self.cancel_run(run_id)

    @staticmethod
    def _active_run_from_session_view(
        view: dict[str, Any],
    ) -> dict[str, Any] | None:
        session = (
            view.get("session")
            if isinstance(view.get("session"), dict)
            else {}
        )
        candidates: list[tuple[dict[str, Any], bool]] = []

        def add(value: Any, *, implied_active: bool = False) -> None:
            if isinstance(value, dict):
                candidates.append((value, implied_active))
            elif isinstance(value, str) and value.strip():
                candidates.append(({"run_id": value.strip()}, implied_active))

        add(view.get("active_run"), implied_active=True)
        add(view.get("active_run_id"), implied_active=True)
        add(session.get("active_run"), implied_active=True)
        add(session.get("active_run_id"), implied_active=True)
        add(session.get("current_run"), implied_active=True)
        add(session.get("current_run_id"), implied_active=True)
        add(view.get("submission"))
        for item in view.get("attempts") or []:
            add(item)
        for item in view.get("executions") or []:
            add(item)

        latest_state = session.get("latest_run_state")
        if session.get("latest_run_id") and _active_state(latest_state):
            add({
                "run_id": session["latest_run_id"],
                "state": latest_state,
            })
        if session.get("run_id") and _active_state(session.get("state")):
            add({
                "run_id": session["run_id"],
                "state": session.get("state"),
            })

        for candidate, implied_active in candidates:
            if not implied_active and not _active_state(candidate.get("state")):
                continue
            run_id = str(candidate.get("run_id") or candidate.get("id") or "")
            if not run_id:
                raise SnCLIError("session view 中的 active run 缺少 run_id")
            return {**candidate, "run_id": run_id}

        if _active_state(session.get("state")):
            raise SnCLIError(
                "session 处于 active 状态，但 session view 未提供可取消的 run_id"
            )
        return None

    def logs(self, session_id: str, max_bytes: int = 40_000) -> dict:
        view = self.show(session_id)
        attempts = list(view.get("attempts") or [])
        events = list(view.get("events") or [])
        if attempts:
            run_id = str(attempts[-1].get("run_id") or "")
            if run_id:
                events.extend(self.run_events(run_id, check=False))
        text = "\n".join(_event_log_line(item) for item in events if item)
        if len(text.encode("utf-8")) > max_bytes:
            text = text.encode("utf-8")[-max_bytes:].decode("utf-8", errors="replace")
        return {"ok": True, "text": text, "events": events}


def normalize_message(message: dict) -> dict:
    nested = message.get("message") if isinstance(message.get("message"), dict) else message
    metadata = nested.get("metadata") if isinstance(nested.get("metadata"), dict) else {}
    sequence = message.get("sequence")
    turn_id = str(message.get("turn_id") or nested.get("turn_id") or "")
    role = str(nested.get("role") or message.get("role") or "")
    message_id = (
        nested.get("message_id")
        or message.get("message_id")
        or (f"{turn_id}:{sequence}:{role}" if turn_id or sequence is not None else "")
    )
    return {
        **message,
        "id": message_id,
        "message_id": message_id,
        "sequence": sequence,
        "role": role,
        "content": nested.get("content") or "",
        "tool_calls": nested.get("tool_calls") or [],
        "tool_call_id": nested.get("tool_call_id") or "",
        "turn_id": turn_id,
        "run_id": message.get("run_id") or "",
        "execution_id": message.get("execution_id") or "",
        "profile_id": message.get("profile_id") or metadata.get("profile", ""),
        "ts": message.get("time") or message.get("timestamp"),
        "model": metadata.get("model", ""),
        "summary": metadata.get("summary", ""),
        "artifacts": metadata.get("artifacts", []),
        "pending": False,
    }


def normalize_event(event: dict) -> dict:
    detail = event.get("detail")
    if isinstance(detail, str):
        try:
            decoded = json.loads(detail)
            detail = decoded if isinstance(decoded, dict) else {"value": decoded}
        except json.JSONDecodeError:
            detail = {"text": detail}
    if not isinstance(detail, dict):
        detail = {}
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    state = (
        event.get("state")
        or data.get("state")
        or detail.get("state")
        or ((event.get("run") or {}).get("state") if isinstance(event.get("run"), dict) else "")
        or ((event.get("agent") or {}).get("state") if isinstance(event.get("agent"), dict) else "")
    )
    return {
        **event,
        "detail": detail,
        "ts": event.get("time") or event.get("timestamp"),
        "status": state or "",
    }


def normalize_run(run: dict) -> dict:
    if (not isinstance(run, dict) or not isinstance(run.get("run_id"), str)
            or not run["run_id"] or not isinstance(run.get("request"), dict)
            or run.get("state") not in {"queued", "running", "paused", "needs_reconciliation",
                                        "completed", "failed", "cancelled"}):
        raise SnCLIError("Runtime HTTP Run DTO 无效", code="invalid_upstream_dto")
    envelope = run
    request = run["request"]
    if not isinstance(request.get("profile_id"), str) or request.get("kind") not in {"session", "agent", "native_tui"}:
        raise SnCLIError("Runtime HTTP Run Request DTO 无效", code="invalid_upstream_dto")
    error = run.get("error") if isinstance(run.get("error"), dict) else {}
    result = run.get("result") if isinstance(run.get("result"), dict) else {}
    state = str(run.get("state") or result.get("state") or "")
    return {
        **run,
        "run_id": run.get("run_id") or "",
        "state": state,
        "run_type": request.get("kind") or run.get("run_type") or "",
        "kind": request.get("kind") or run.get("kind") or "",
        "profile": request.get("profile_id") or run.get("profile") or "",
        "profile_id": request.get("profile_id") or run.get("profile_id") or "",
        "session_id": request.get("session_id") or run.get("session_id") or result.get("session_id") or "",
        "project_id": (
            request.get("task_id")
            or ""
        ),
        "task_id": request.get("task_id") or run.get("task_id") or "",
        "cwd": (request.get("labels") or {}).get("workbench_workspace_cwd") or request.get("cwd") or "",
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "error_code": error.get("code") or "",
        "message": error.get("message") or "",
        "retryable": bool(error.get("retryable")),
        "usage": aggregate_usage(result),
        "returncode": envelope.get("returncode", 0),
    }


def _normalize_run_result(payload: dict) -> dict:
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    message: dict[str, Any] = {}
    if isinstance(result.get("message"), dict):
        message = result["message"]
    elif isinstance(result.get("outcome"), dict) and isinstance(result["outcome"].get("message"), dict):
        message = result["outcome"]["message"]
    return {
        **payload,
        "run_id": payload.get("run_id") or result.get("run_id") or "",
        "state": payload.get("state") or result.get("state") or "",
        "result": result,
        "message": message,
        "content": message.get("content") or "",
        "usage": aggregate_usage(payload),
        "error_code": error.get("code") or "",
        "retryable": bool(error.get("retryable")),
    }


def _normalize_submission(
    payload: dict,
    *,
    profile: str,
    project_id: str,
) -> dict:
    normalized = normalize_run(payload)
    session_id = str(payload.get("session_id") or normalized.get("session_id") or "")
    return {
        **normalized,
        "session_id": session_id,
        "run_id": normalized.get("run_id") or "",
        "state": normalized.get("state") or "queued",
        "run_type": normalized.get("run_type") or "session",
        "profile": normalized.get("profile") or profile,
        "profile_id": normalized.get("profile_id") or profile,
        "project_id": normalized.get("project_id") or project_id,
        "submission": payload,
    }


def _normalize_session(session: dict) -> dict:
    if not isinstance(session, dict) or not isinstance(session.get("session_id"), str) or not session["session_id"]:
        raise SnCLIError("Runtime HTTP Session DTO 无效", code="invalid_upstream_dto")
    profile = str(session.get("last_profile_id") or session.get("profile") or "")
    profile_kind = str(session.get("last_profile_kind") or "")
    return {
        **session,
        "session_id": session["session_id"],
        "profile_id": profile,
        "profile_kind": profile_kind,
        "project_id": session.get("project_id") or "",
        "cwd": session.get("cwd") or "",
    }


def _normalize_execution(execution: dict) -> dict:
    raw_state = str(execution.get("state") or "")
    outcome = str(execution.get("outcome") or "")
    state = (
        outcome
        if raw_state == "settled"
        and outcome in {"completed", "failed", "cancelled"}
        else raw_state
    )
    error = execution.get("error") if isinstance(execution.get("error"), dict) else {}
    stdout = execution.get("stdout") if isinstance(execution.get("stdout"), dict) else {}
    stderr = execution.get("stderr") if isinstance(execution.get("stderr"), dict) else {}
    summary = str(stdout.get("summary") or stderr.get("summary") or "")
    return {
        "execution_id": str(execution.get("execution_id") or ""),
        "session_id": str(execution.get("session_id") or ""),
        "turn_id": str(execution.get("turn_id") or ""),
        "run_id": str(execution.get("run_id") or ""),
        "profile_id": str(execution.get("profile_id") or ""),
        "profile": str(execution.get("profile_id") or ""),
        "profile_kind": str(execution.get("profile_kind") or ""),
        "kind": str(execution.get("profile_kind") or ""),
        "execution_state": raw_state,
        "state": state,
        "outcome": outcome,
        "exit_code": execution.get("exit_code"),
        "summary": summary,
        "error_code": str(error.get("code") or ""),
        "message": str(error.get("message") or ""),
        "created_at": execution.get("created_at"),
        "updated_at": execution.get("updated_at"),
    }


def _enrich_session(session: dict, run: dict | None) -> dict:
    if not run:
        return session
    profile = str(run.get("profile_id") or session.get("profile_id") or "")
    request = run.get("request") if isinstance(run.get("request"), dict) else {}
    labels = request.get("labels") if isinstance(request.get("labels"), dict) else {}
    return {
        **session,
        "title": labels.get("workbench_title") or session.get("title") or "",
        "profile_id": profile,
        "project_id": run.get("project_id") or session.get("project_id") or "",
        "task_id": run.get("task_id") or session.get("task_id") or "",
        "cwd": run.get("cwd") or session.get("cwd") or "",
        "input": request.get("input") or run.get("input") or session.get("input") or "",
        "latest_run_id": run.get("run_id") or "",
        "latest_run_state": run.get("state") or "",
        "latest_run_created_at": run.get("created_at"),
        "latest_run_updated_at": run.get("updated_at"),
    }


def aggregate_usage(*values: Any) -> dict[str, Any]:
    token_fields = (
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "total_tokens",
    )
    totals = {field: 0 for field in token_fields}
    seen = False
    sources: set[str] = set()
    completeness: set[str] = set()

    def visit(value: Any) -> None:
        nonlocal seen
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        usage = value.get("usage")
        if isinstance(usage, dict):
            has_counter = any(type(usage.get(field)) is int for field in token_fields)
            has_metadata = bool(usage.get("source") or usage.get("completeness"))
            if usage.get("available") is not False and (has_counter or has_metadata):
                seen = True
                for field in token_fields:
                    raw = usage.get(field)
                    if type(raw) is int:
                        totals[field] += raw
                if usage.get("source"):
                    sources.add(str(usage["source"]))
                if usage.get("completeness"):
                    completeness.add(str(usage["completeness"]))
        for key, nested in value.items():
            if key != "usage":
                visit(nested)

    for value in values:
        visit(value)
    if not seen:
        return {}
    if totals["total_tokens"] == 0:
        totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    return {
        **totals,
        "source": next(iter(sources)) if len(sources) == 1 else ("mixed" if sources else ""),
        "completeness": (
            next(iter(completeness))
            if len(completeness) == 1
            else ("partial" if completeness else "")
        ),
    }


def _active_state(state: Any) -> bool:
    return str(state or "") in {
        "queued",
        "running",
        "paused",
        "needs_reconciliation",
    }


def _terminal_state(state: Any) -> bool:
    return str(state or "") in {"completed", "failed", "cancelled"}


def _provider_label(*, command: str, driver: str) -> str:
    value = f"{command} {driver}".lower()
    if "codex" in value or "openai" in value:
        return "OpenAI"
    if "claude" in value or "anthropic" in value:
        return "Anthropic"
    return driver or command


def _event_log_line(event: dict) -> str:
    sequence = event.get("sequence")
    event_type = str(event.get("type") or "event")
    status = str(event.get("status") or event.get("state") or "")
    error = event.get("error") if isinstance(event.get("error"), dict) else {}
    detail = str(error.get("message") or "")
    prefix = f"[{sequence}] " if sequence is not None else ""
    suffix = " ".join(value for value in (status, detail) if value)
    return f"{prefix}{event_type}{(' ' + suffix) if suffix else ''}"
