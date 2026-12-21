#!/usr/bin/env python3
"""Local service manager for the Agent workbench.

This is intentionally small and repo-local. It gives the workbench a
brew-services-like surface without hiding runtime state inside tmux sessions.
Managed service state lives under runs/global/api/state/current/services/.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import signal
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from apps.workspace.paths import WB_ROOT, wb_venv_bin
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

ROOT = WB_ROOT
WEB_DIR = ROOT / "ui"
RUN_ROOT = ROOT / "runs" / "global" / "api"
STATE_DIR = RUN_ROOT / "state" / "current"
SERVICES_DIR = STATE_DIR / "services"
API_SERVICE_PREFIX = "agent_workbench_api"
WEB_SERVICE_PREFIX = "agent_workbench_web"
DEFAULT_HOST = os.environ.get("AGENT_WORKBENCH_API_HOST", "127.0.0.1")
DEFAULT_API_PORT = int(os.environ.get("AGENT_WORKBENCH_API_PORT", "8765"))
DEFAULT_WEB_PORT = int(os.environ.get("AGENT_WORKBENCH_WEB_PORT", "5678"))
STATE_VERSION = 2


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ensure_dirs() -> None:
    SERVICES_DIR.mkdir(parents=True, exist_ok=True)


def service_name(port: int) -> str:
    return f"{API_SERVICE_PREFIX}_{port}"


def web_service_name(port: int) -> str:
    return f"{WEB_SERVICE_PREFIX}_{port}"


def infer_port(name: str | None, port: int | None) -> int:
    if port is not None:
        return port
    if name:
        match = re.fullmatch(rf"{re.escape(API_SERVICE_PREFIX)}_(\d+)", name)
        if match:
            return int(match.group(1))
    return DEFAULT_API_PORT


def infer_web_port(name: str | None, port: int | None) -> int:
    if port is not None:
        return port
    if name:
        match = re.fullmatch(rf"{re.escape(WEB_SERVICE_PREFIX)}_(\d+)", name)
        if match:
            return int(match.group(1))
    return DEFAULT_WEB_PORT


def normalize_name(name: str | None, port: int) -> str:
    return name or service_name(port)


def state_path(name: str) -> Path:
    return SERVICES_DIR / f"{name}.json"


def default_log_path(port: int) -> Path:
    return STATE_DIR / "logs" / f"server-{port}.log"


def default_web_log_path(port: int) -> Path:
    return STATE_DIR / "logs" / f"web-{port}.log"


def load_state(name: str) -> dict[str, Any] | None:
    path = state_path(name)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"name": name, "status": "invalid-state", "state_path": str(path)}


def save_state(state: dict[str, Any]) -> None:
    ensure_dirs()
    state["version"] = STATE_VERSION
    state_path(str(state["name"])).write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def managed_states() -> list[dict[str, Any]]:
    if not SERVICES_DIR.exists():
        return []
    states: list[dict[str, Any]] = []
    for path in sorted(SERVICES_DIR.glob("*.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            state = {"name": path.stem, "status": "invalid-state"}
        states.append(state)
    return states


def _state_pid(state: dict[str, Any]) -> int:
    return int(state.get("pid", 0)) if str(state.get("pid", "")).isdigit() else 0


def process_identity(pid: int):
    """只识别独立进程组组长，使用内核启动时间区分复用的 PID。"""
    try:
        if pid <= 1 or os.getpgid(pid) != pid:
            return None
        if sys.platform == "darwin":
            # Darwin proc_bsdinfo 的 PID、状态及微秒级启动时间。
            layout = struct.Struct("=12I16s32s6I2Q")
            buf = ctypes.create_string_buffer(layout.size)
            size = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo(pid, 3, 0, buf, len(buf))
            if size != layout.size:
                return None
            row = layout.unpack(buf.raw)
            if row[3] != pid or row[1] == 5 or row[15] != pid:
                return None
            return f"{row[-2]}.{row[-1]:06d}"
        if sys.platform.startswith("linux"):
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            if fields[0] == "Z" or int(fields[2]) != pid:
                return None
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            return f"{boot}/{fields[19]}"
    except (OSError, ValueError, IndexError):
        return None
    return None


def managed_identity(state):
    if state.get("status") != "running" or state.get("manager") != "workbench_service":
        return None
    pid = _state_pid(state)
    actual = process_identity(pid)
    if not actual:
        return None
    if state.get("process_identity"):
        return actual if actual == state["process_identity"] else None
    # v1 的 macOS 记录仅在启动秒、服务命令、工作目录和监听进程组均吻合时可接管。
    if state.get("version") != 1 or sys.platform != "darwin":
        return None
    try:
        started = int(datetime.fromisoformat(state["started_at"]).timestamp())
        if started - int(actual.split(".")[0]) not in (0, 1):
            return None
        command = process_command(pid)
        port = int(state["port"])
        is_web = state["name"].startswith(WEB_SERVICE_PREFIX + "_")
        if ("npm run dev" if is_web else "-m uvicorn apps.api.main:app") not in command or f"--port {port}" not in command:
            return None
        cwd = run_quiet(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"]).stdout.splitlines()
        if "n" + str(WEB_DIR if is_web else ROOT) not in cwd:
            return None
        if any(os.getpgid(int(item["pid"])) == pid for item in listener_records(port)):
            return actual
    except (OSError, ValueError, KeyError):
        pass
    return None


def started_identity(process):
    identity = process_identity(process.pid)
    if not identity:
        # Popen 尚持有本次创建的子进程，回收后不留下无法安全停止的服务。
        if process.poll() is None:
            process.kill()
        process.wait()
        print("无法核实服务组长的启动身份，启动失败", file=sys.stderr)
    return identity


def _running_role_states(prefix: str, *, exclude_name: str = "") -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for state in managed_states():
        name = str(state.get("name", ""))
        if not name.startswith(f"{prefix}_") or name == exclude_name:
            continue
        if managed_identity(state):
            records.append(state)
    return records


def _restart_singleton_role(prefix: str, timeout: float) -> bool:
    running = _running_role_states(prefix)
    if not running:
        return True
    role = "Web" if prefix == WEB_SERVICE_PREFIX else "API"
    ok = True
    for state in running:
        name = str(state.get("name", ""))
        pid = _state_pid(state)
        if pid:
            if stop_pid(state, timeout):
                print(f"stopped existing {role} service {name} pid={pid}")
            else:
                print(f"failed to stop existing {role} service {name} pid={pid}", file=sys.stderr)
                ok = False
                continue
        state["status"] = "stopped"
        state["stopped_at"] = utc_now()
        save_state(state)
    return ok


def run_quiet(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=False)


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_command(pid: int | None) -> str:
    if not pid:
        return ""
    result = run_quiet(["ps", "-p", str(pid), "-o", "command="])
    return result.stdout.strip() if result.returncode == 0 else ""


def listener_records(port: int) -> list[dict[str, str]]:
    result = run_quiet(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-F", "pcn"])
    if result.returncode != 0:
        return []
    records: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            if current:
                records.append(current)
            current = {"pid": value}
        elif tag == "c":
            current["command"] = value
        elif tag == "n":
            current["name"] = value
    if current:
        records.append(current)
    for record in records:
        record["process_command"] = process_command(int(record["pid"]))
    return records


def wait_for_http(host: str, port: int, path: str, timeout_seconds: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    url = f"http://{host}:{port}{path}"
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=1.0) as response:  # noqa: S310 - local URL only.
                if 200 <= response.status < 500:
                    return True
        except (OSError, URLError):
            time.sleep(0.25)
    return False


def wait_for_health(host: str, port: int, timeout_seconds: float = 8.0) -> bool:
    return wait_for_http(host, port, "/api/health", timeout_seconds)


def wait_for_web(host: str, port: int, timeout_seconds: float = 8.0) -> bool:
    return wait_for_http(host, port, "/", timeout_seconds)


def python_bin() -> str:
    return sys.executable


def build_env(*, load_dotenv: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    if load_dotenv:
        _load_dotenv_into(env, ROOT / ".env")
    env["PYTHONUNBUFFERED"] = "1"
    python_paths = [str(ROOT)]
    env["PYTHONPATH"] = (
        os.pathsep.join(python_paths)
        if not env.get("PYTHONPATH")
        else f"{os.pathsep.join(python_paths)}{os.pathsep}{env['PYTHONPATH']}"
    )
    venv_bin = wb_venv_bin()
    if venv_bin.exists():
        env["PATH"] = f"{venv_bin}{os.pathsep}{env.get('PATH', '')}"
    return env


def _load_dotenv_into(env: dict[str, str], path: Path) -> int:
    if not path.is_file():
        return 0
    loaded = 0
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or env.get(key):
            continue
        env[key] = _parse_dotenv_value(value.strip())
        loaded += 1
    return loaded


def _parse_dotenv_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def start_service(args: argparse.Namespace) -> int:
    from apps.api.expert_projects import check_migration
    from apps.api.expert_store import ExpertError

    port = infer_port(args.name, args.port)
    name = normalize_name(args.name, port)
    host = args.host
    log_path = Path(args.log) if args.log else default_log_path(port)
    env = build_env(load_dotenv=True)
    try:
        check_migration(env)
    except (ExpertError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    ensure_dirs()

    if not _restart_singleton_role(API_SERVICE_PREFIX, getattr(args, "timeout", 8.0)):
        return 2

    state = load_state(name)
    listeners = listener_records(port)
    if listeners:
        detail = ", ".join(f"pid={item['pid']} command={item.get('process_command', item.get('command', ''))}" for item in listeners)
        print(f"port {port} is already listening: {detail}", file=sys.stderr)
        return 2

    command = [
        python_bin(),
        "-m",
        "uvicorn",
        "apps.api.main:app",
        "--host",
        host,
        "--port",
        str(port),
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab", buffering=0) as log_file:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            close_fds=True,
            start_new_session=True,
        )

    identity = started_identity(process)
    if not identity:
        return 1
    new_state = {
        "name": name,
        "manager": "workbench_service",
        "status": "running",
        "host": host,
        "port": port,
        "pid": process.pid,
        "process_identity": identity,
        "command": command,
        "cwd": str(ROOT),
        "log_path": str(log_path),
        "started_at": utc_now(),
    }
    save_state(new_state)

    time.sleep(0.4)
    if process.poll() is not None:
        new_state["status"] = "failed"
        new_state["stopped_at"] = utc_now()
        save_state(new_state)
        print(f"{name} failed to start. See {log_path}", file=sys.stderr)
        return 1

    health_ok = wait_for_health(host, port)
    print(f"started {name} pid={process.pid} url=http://{host}:{port} log={log_path}")
    if not health_ok:
        print(f"warning: /api/health did not respond before timeout", file=sys.stderr)
    return 0 if health_ok else 1


def start_web_service(args: argparse.Namespace) -> int:
    port = infer_web_port(args.name, args.port)
    name = args.name or web_service_name(port)
    host = args.host
    log_path = Path(args.log) if args.log else default_web_log_path(port)
    ensure_dirs()

    if not _restart_singleton_role(WEB_SERVICE_PREFIX, getattr(args, "timeout", 8.0)):
        return 2

    state = load_state(name)
    listeners = listener_records(port)
    if listeners:
        detail = ", ".join(
            f"pid={item['pid']} command={item.get('process_command', item.get('command', ''))}"
            for item in listeners
        )
        print(f"port {port} is already listening: {detail}", file=sys.stderr)
        return 2

    command = [
        "npm",
        "run",
        "dev",
        "--",
        "--host",
        host,
        "--port",
        str(port),
    ]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab", buffering=0) as log_file:
        process = subprocess.Popen(
            command,
            cwd=WEB_DIR,
            env=build_env(),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            close_fds=True,
            start_new_session=True,
        )

    identity = started_identity(process)
    if not identity:
        return 1
    new_state = {
        "name": name,
        "manager": "workbench_service",
        "status": "running",
        "host": host,
        "port": port,
        "pid": process.pid,
        "process_identity": identity,
        "command": command,
        "cwd": str(WEB_DIR),
        "log_path": str(log_path),
        "started_at": utc_now(),
    }
    save_state(new_state)

    time.sleep(0.4)
    if process.poll() is not None:
        new_state["status"] = "failed"
        new_state["stopped_at"] = utc_now()
        save_state(new_state)
        print(f"{name} failed to start. See {log_path}", file=sys.stderr)
        return 1

    web_ok = wait_for_web(host, port)
    print(f"started {name} pid={process.pid} url=http://{host}:{port} log={log_path}")
    if not web_ok:
        print(f"warning: web service did not respond before timeout", file=sys.stderr)
    return 0 if web_ok else 1


def stop_pid(state, timeout_seconds: float) -> bool:
    pid = _state_pid(state)
    expected = managed_identity(state)
    if not expected:
        return False
    for sig, timeout in ((signal.SIGTERM, timeout_seconds), (signal.SIGKILL, 1)):
        if process_identity(pid) != expected:
            return True
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if process_identity(pid) != expected:
                return True
            time.sleep(0.05)
    return process_identity(pid) != expected


def stop_service(args: argparse.Namespace) -> int:
    port = infer_port(args.name, args.port)
    name = normalize_name(args.name, port)
    return 0 if stop_named_service(name, args.timeout) else 1


def stop_named_service(name: str, timeout: float) -> bool:
    state = load_state(name)
    if not state or state.get("status") == "stopped":
        print(f"{name} is not running")
        return True
    pid = _state_pid(state)
    stopped = False
    if state.get("status") == "running" and process_alive(pid):
        if not stop_pid(state, timeout):
            print(f"failed to stop {name} pid={pid}", file=sys.stderr)
            return False
        stopped = True
        print(f"stopped {name} pid={pid}")
    state["status"] = "stopped"
    state["stopped_at"] = utc_now()
    save_state(state)
    if not stopped:
        print(f"{name} is not running")
    return True


def stop_web_service(args: argparse.Namespace) -> int:
    port = infer_web_port(args.name, args.port)
    name = args.name or web_service_name(port)
    return 0 if stop_named_service(name, args.timeout) else 1


def restart_service(args: argparse.Namespace) -> int:
    start_args = argparse.Namespace(
        name=args.name,
        port=args.port,
        host=args.host,
        log=args.log,
        timeout=args.timeout,
    )
    return start_service(start_args)


def restart_web_service(args: argparse.Namespace) -> int:
    start_args = argparse.Namespace(
        name=args.name,
        port=args.port,
        host=args.host,
        log=args.log,
        timeout=args.timeout,
    )
    return start_web_service(start_args)


def stop_all_services(args: argparse.Namespace) -> int:
    ok = True
    for state in managed_states():
        name = str(state.get("name", ""))
        if name.startswith((API_SERVICE_PREFIX, WEB_SERVICE_PREFIX)):
            ok = stop_named_service(name, args.timeout) and ok
    return 0 if ok else 1


def managed_record(state: dict[str, Any]) -> dict[str, Any]:
    name = str(state.get("name", ""))
    pid = _state_pid(state)
    running = managed_identity(state)
    status = state.get("status", "unknown")
    if running:
        status = "running"
    elif status == "running":
        status = "stale"
    port = state.get("port", "")
    host = state.get("host", "")
    return {
        "name": name,
        "status": status,
        "pid": str(pid) if pid else "",
        "port": str(port) if port else "",
        "host": host,
        "url": f"http://{host}:{port}" if host and port else "",
        "source": "managed",
        "log_path": state.get("log_path", ""),
        "command": " ".join(state.get("command", [])) if isinstance(state.get("command"), list) else state.get("command", ""),
        "started_at": state.get("started_at", ""),
        "stopped_at": state.get("stopped_at", ""),
    }


def collect_services() -> list[dict[str, Any]]:
    records = [
        record
        for state in managed_states()
        if (record := managed_record(state)).get("status") != "stopped"
    ]
    return sorted(records, key=lambda item: (str(item.get("name", "")), str(item.get("source", ""))))


def print_table(records: list[dict[str, Any]]) -> None:
    columns = [
        ("Name", "name"),
        ("Status", "status"),
        ("PID", "pid"),
        ("Port", "port"),
        ("Source", "source"),
        ("URL", "url"),
        ("Log", "log_path"),
    ]
    widths = [
        max([len(title), *(len(str(record.get(key, ""))) for record in records)])
        for title, key in columns
    ]
    header = "  ".join(title.ljust(width) for (title, _), width in zip(columns, widths))
    print(header)
    print("  ".join("-" * width for width in widths))
    for record in records:
        print("  ".join(str(record.get(key, "")).ljust(width) for (_, key), width in zip(columns, widths)))


def list_services(args: argparse.Namespace) -> int:
    records = collect_services()
    if args.json:
        print(json.dumps({"services": records}, ensure_ascii=False, indent=2))
    else:
        print_table(records)
    return 0


def status_service(args: argparse.Namespace) -> int:
    port = infer_port(args.name, args.port)
    name = normalize_name(args.name, port)
    matches = [record for record in collect_services() if record["name"] == name]
    if not matches:
        record = {
            "name": name,
            "status": "stopped",
            "pid": "",
            "port": str(port),
            "source": "managed",
            "url": f"http://{args.host}:{port}",
            "log_path": str(default_log_path(port)),
        }
        matches = [record]
    if args.json:
        print(json.dumps(matches[0], ensure_ascii=False, indent=2))
    else:
        print_table(matches)
    return 0


def status_web_service(args: argparse.Namespace) -> int:
    port = infer_web_port(args.name, args.port)
    name = args.name or web_service_name(port)
    matches = [record for record in collect_services() if record["name"] == name]
    if not matches:
        record = {
            "name": name,
            "status": "stopped",
            "pid": "",
            "port": str(port),
            "source": "managed",
            "url": f"http://{args.host}:{port}",
            "log_path": str(default_web_log_path(port)),
        }
        matches = [record]
    if args.json:
        print(json.dumps(matches[0], ensure_ascii=False, indent=2))
    else:
        print_table(matches)
    return 0


def tail_lines(path: Path, lines: int) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as file:
        file.seek(0, os.SEEK_END)
        end = file.tell()
        block_size = 4096
        data = b""
        while end > 0 and data.count(b"\n") <= lines:
            step = min(block_size, end)
            end -= step
            file.seek(end)
            data = file.read(step) + data
    return b"\n".join(data.splitlines()[-lines:]).decode("utf-8", errors="replace")


def logs_service(args: argparse.Namespace) -> int:
    port = infer_port(args.name, args.port)
    name = normalize_name(args.name, port)
    state = load_state(name)
    log_path = Path(state.get("log_path")) if state and state.get("log_path") else default_log_path(port)
    output = tail_lines(log_path, args.lines)
    if not output:
        print(f"no log found at {log_path}", file=sys.stderr)
        return 1
    print(output)
    return 0


def logs_web_service(args: argparse.Namespace) -> int:
    port = infer_web_port(args.name, args.port)
    name = args.name or web_service_name(port)
    state = load_state(name)
    log_path = Path(state.get("log_path")) if state and state.get("log_path") else default_web_log_path(port)
    output = tail_lines(log_path, args.lines)
    if not output:
        print(f"no log found at {log_path}", file=sys.stderr)
        return 1
    print(output)
    return 0


def add_common_service_args(parser: argparse.ArgumentParser, *, include_host: bool = False, include_log: bool = False) -> None:
    parser.add_argument("name", nargs="?", help="service name, for example agent_workbench_api_8765")
    parser.add_argument("--port", type=int, help=f"API port, default {DEFAULT_API_PORT}")
    if include_host:
        parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind host, default {DEFAULT_HOST}")
    if include_log:
        parser.add_argument("--log", help="log path, default runs/global/api/state/current/logs/server-<port>.log")


def add_web_service_args(parser: argparse.ArgumentParser, *, include_host: bool = False, include_log: bool = False) -> None:
    parser.add_argument("name", nargs="?", help="service name, for example agent_workbench_web_5678")
    parser.add_argument("--port", type=int, help=f"Web port, default {DEFAULT_WEB_PORT}")
    if include_host:
        parser.add_argument("--host", default=DEFAULT_HOST, help=f"bind host, default {DEFAULT_HOST}")
    if include_log:
        parser.add_argument("--log", help="log path, default runs/global/api/state/current/logs/web-<port>.log")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage local Agent workbench services.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="list managed workbench services")
    list_parser.add_argument("--json", action="store_true", help="print JSON")
    list_parser.set_defaults(func=list_services)

    start_parser = subparsers.add_parser("start", help="restart the API singleton as a background service")
    add_common_service_args(start_parser, include_host=True, include_log=True)
    start_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    start_parser.set_defaults(func=start_service)

    stop_parser = subparsers.add_parser("stop", help="stop a managed service")
    add_common_service_args(stop_parser)
    stop_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    stop_parser.set_defaults(func=stop_service)

    stop_all_parser = subparsers.add_parser("stop-all", help="stop all managed workbench services")
    stop_all_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    stop_all_parser.set_defaults(func=stop_all_services)

    restart_parser = subparsers.add_parser("restart", help="restart a managed service")
    add_common_service_args(restart_parser, include_host=True, include_log=True)
    restart_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    restart_parser.set_defaults(func=restart_service)

    status_parser = subparsers.add_parser("status", help="show one service")
    add_common_service_args(status_parser, include_host=True)
    status_parser.add_argument("--json", action="store_true", help="print JSON")
    status_parser.set_defaults(func=status_service)

    logs_parser = subparsers.add_parser("logs", help="tail service logs")
    add_common_service_args(logs_parser)
    logs_parser.add_argument("--lines", type=int, default=80, help="lines to print")
    logs_parser.set_defaults(func=logs_service)

    web_start_parser = subparsers.add_parser("web-start", help="restart the Web singleton as a background service")
    add_web_service_args(web_start_parser, include_host=True, include_log=True)
    web_start_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    web_start_parser.set_defaults(func=start_web_service)

    web_stop_parser = subparsers.add_parser("web-stop", help="stop a managed Web service")
    add_web_service_args(web_stop_parser)
    web_stop_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    web_stop_parser.set_defaults(func=stop_web_service)

    web_restart_parser = subparsers.add_parser("web-restart", help="restart a managed Web service")
    add_web_service_args(web_restart_parser, include_host=True, include_log=True)
    web_restart_parser.add_argument("--timeout", type=float, default=8.0, help="seconds before SIGKILL")
    web_restart_parser.set_defaults(func=restart_web_service)

    web_status_parser = subparsers.add_parser("web-status", help="show one Web service")
    add_web_service_args(web_status_parser, include_host=True)
    web_status_parser.add_argument("--json", action="store_true", help="print JSON")
    web_status_parser.set_defaults(func=status_web_service)

    web_logs_parser = subparsers.add_parser("web-logs", help="tail Web service logs")
    add_web_service_args(web_logs_parser)
    web_logs_parser.add_argument("--lines", type=int, default=80, help="lines to print")
    web_logs_parser.set_defaults(func=logs_web_service)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
