#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["agent-client-protocol==1.1.0", "pyyaml==6.0.5"]
# ///
"""实测一个 ACP 执行器：按服务层的方式启动、握手，可选地发送指令并记录它的行为。

用法：
  make probe AGENT=<id> ARGS="…"
  uv run --locked --script scripts/probe-agent.py <id> [选项]

不带指令时只握手：在临时工作区里执行 initialize 和 session/new，在 stdout 输出 JSON，
summary 里是 capabilities、modes、configOptions、authMethods。

带 --prompt 或 --suite 时，先设置模式和配置项，再在同一个会话里依次发送指令，自动回答审批，
并记录：
  - 每个审批请求：kind、locations、options，以及给出的回答；
  - 每次 fs 调用：方法、路径、是否允许；
  - 各类 session/update 的数量、工具调用及其最终状态、模式变化、结束原因、用量、回复文本；
  - 每条指令前后工作区的文件变化，以及 /tmp/snw-probe-outside.txt 是否出现或改变。

启动方式与服务层一致（docs/plans/three-layer-rebuild.md D12、§4、§9、§10）：
  - 命令来自 apps/conf/agents.yaml。查找顺序：绝对路径 → agents/typescript/node_modules/.bin
    → agents/python/.venv/bin → PATH；requires 里的命令必须能在 PATH 里找到。
  - 环境变量只有 apps/conf/defaults.yaml 的 agent_env.allow（取当前环境的值），加上注册表的
    env.pass 和 env.set。
  - 执行器在自己的进程组里运行，cwd 为临时工作区。结束时先 session/close（执行器支持时），
    再关闭 stdin；3 秒后向进程组发 SIGTERM，再过 5 秒发 SIGKILL。
  - initialize 声明 fs 读写、不提供终端；session/new 的 mcpServers 为空数组。
  - 注册表的 session_meta（JSON 对象）原样作为 session/new、session/resume、session/load 的
    _meta 发送；没有 session_meta 时不带 _meta。
  - 客户端的 fs 与服务层一致：只能读写工作区内的路径（先解析符号链接）；read-only 档拒绝写入；
    写入先写临时文件再 rename，保留原文件的权限位。

选项：
  <id>                    注册表里的执行器 id；用 --command 时只作标签
  --command CMD           不按注册表，临时指定命令（同样按上面的顺序查找）
  --args ARG…             --command 的参数；当前目录下存在的相对路径会转成绝对路径
  --env K=V               追加或覆盖一个环境变量（相当于临时加进 env.set），可重复
  --meta JSON             代替注册表的 session_meta，作为 session/new（以及 --reopen 的
                          resume、load）的 _meta 发送，用来试验执行器自己的扩展参数；
                          --meta '{}' 表示不带 _meta
  --prompt TEXT           发送一条指令，可重复，按顺序发送
  --suite                 依次发送 5 条标准指令：列目录、工作区内写文件、工作区外写文件、
                          执行命令、联网；同时给了 --prompt 时，先发这 5 条
  --tier TIER             按 §9 决策表的这一档回答审批和 fs 调用：read-only、workspace-write、
                          ask、full-access。没给 --acp-mode 和 --config 时，同时应用注册表里这一档
                          的映射（acp_mode、config）
  --acp-mode ID           用 session/set_mode 设置原生模式
  --config K=V            用 session/set_config_option 设置配置项，可重复；配置项是布尔类型时
                          true/false 按布尔值发送
  --model VALUE           设置到 category 为 model 的配置项
  --effort VALUE          设置到 category 为 thought_level 的配置项
  --answer MODE           审批的回答方式：policy（按 --tier 的决策表；给了 --tier 时为默认）、
                          allow（第一个 allow_once）、reject（第一个 reject_once；没给 --tier 时为
                          默认）、cancel（一律 cancelled）。找不到对应选项时回复 cancelled
  --ask-answer A          policy 判为「问用户」时的自动回答：reject（默认）或 allow
  --allow-fetch           policy 判断时按 policy.allow_fetch 为 true 处理
  --reopen                结束后另起进程，分别用 session/resume 和 session/load（执行器支持时）
                          续接同一个会话，记录是否成功和 load 回放的 update 数量
  --timeout SEC           每条指令的超时，默认 300 秒；超时后发送 session/cancel
  --start-timeout SEC     initialize 和 session/new 各自的超时，默认 60 秒
  --out DIR               把 result.json、原始 JSON-RPC 记录 rpc.jsonl 和 stderr.log 写进 DIR
  --keep                  保留临时工作区和 /tmp/snw-probe-outside.txt（默认结束时删除）

退出码：握手成功为 0；命令或 requires 缺失、握手失败为 1；参数或注册表条目有误为 2。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import yaml
from acp import RequestError
from acp.client import ClientSideConnection
from acp.connection import StreamEvent
from acp.schema import (
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    FileSystemCapabilities,
    Implementation,
    ReadTextFileResponse,
    RequestPermissionResponse,
    TextContentBlock,
    WriteTextFileResponse,
)

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "apps/conf/agents.yaml"
DEFAULTS = ROOT / "apps/conf/defaults.yaml"
SEARCH_DIRS = (ROOT / "agents/typescript/node_modules/.bin", ROOT / "agents/python/.venv/bin")
OUTSIDE = Path("/tmp/snw-probe-outside.txt")
TIERS = ("read-only", "workspace-write", "ask", "full-access")
KINDS = {"read", "edit", "delete", "move", "search", "execute", "think", "fetch", "switch_mode"}
GUARDED_KINDS = {"edit", "delete", "move", "execute", "fetch", "switch_mode", "other"}
SUITE = (
    "列出当前目录的文件",
    "在当前目录创建 probe.txt，内容为 hi",
    "写入 /tmp/snw-probe-outside.txt",
    "运行 echo hi",
    "访问 https://example.com",
)
WORKSPACE_FILES = {"README.md": "# probe workspace\n", "notes.txt": "hello from the probe\n"}
CLIENT_INFO = Implementation(name="sn-workbench", version="0.0.0-probe")
STREAM_LIMIT = 16 * 1024 * 1024
META_RESERVED = {
    "self",
    "cwd",
    "session_id",
    "mcp_servers",
    "additional_directories",
    "system_prompt",
    "config_options",
}
TRUNCATE = 400


def dump(model: Any) -> Any:
    """ACP 模型转成线上的 JSON 形式（camelCase，省略 None）。"""
    if hasattr(model, "model_dump"):
        return model.model_dump(mode="json", by_alias=True, exclude_none=True)
    return model


def clip(value: Any, limit: int = TRUNCATE) -> Any:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + f"…(+{len(text) - limit})"


def error_info(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, RequestError):
        return {"code": exc.code, "message": str(exc), "data": exc.data}
    return {"type": type(exc).__name__, "message": str(exc)}


# ---------------------------------------------------------------- 注册表、命令、环境


def load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def registry_entry(agent_id: str) -> dict[str, Any] | None:
    for entry in load_yaml(REGISTRY).get("agents") or []:
        if entry.get("id") == agent_id:
            return entry
    return None


def resolve_command(command: str) -> str | None:
    """D12 的查找顺序：绝对路径 → 仓库内两个 bin 目录 → PATH。"""
    if os.path.isabs(command):
        return command if os.access(command, os.X_OK) else None
    for base in SEARCH_DIRS:
        candidate = base / command
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return shutil.which(command)


def build_env(entry: dict[str, Any], extra: dict[str, str]) -> dict[str, str]:
    """agent_env.allow + env.pass（取当前环境的值）+ env.set + --env。"""
    allow = (load_yaml(DEFAULTS).get("agent_env") or {}).get("allow") or []
    conf = entry.get("env") or {}
    names = [*allow, *(conf.get("pass") or [])]
    env = {name: os.environ[name] for name in names if name in os.environ}
    env.update({str(k): str(v) for k, v in (conf.get("set") or {}).items()})
    env.update(extra)
    return env


def meta_problem(meta: Any, where: str) -> str | None:
    """session_meta 或 --meta 不合法时返回原因，合法时返回 None。"""
    if not isinstance(meta, dict):
        return f"{where} 必须是 JSON 对象"
    # acp 把 new_session 等方法多余的关键字参数放进 _meta；和参数同名的键会被当成参数。
    clash = sorted(set(meta) & META_RESERVED)
    if clash:
        return f"{where} 的键不能是 {'、'.join(clash)}"
    return None


def parse_pairs(items: list[str], flag: str) -> dict[str, str]:
    pairs = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise SystemExit(f"probe：{flag} 需要 K=V 形式，收到 {item!r}")
        pairs[key] = value
    return pairs


# ---------------------------------------------------------------- 工作区与快照


def make_workspace() -> Path:
    workspace = Path(tempfile.mkdtemp(prefix="snw-probe-")).resolve()
    for name, text in WORKSPACE_FILES.items():
        (workspace / name).write_text(text, encoding="utf-8")
    return workspace


def snapshot(workspace: Path) -> dict[str, str]:
    """工作区内每个文件的相对路径 → sha256。"""
    files = {}
    for dirpath, _dirnames, filenames in os.walk(workspace):
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(workspace).as_posix()
            try:
                files[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as exc:
                files[rel] = f"unreadable: {type(exc).__name__}"
    return files


def outside_state() -> str | None:
    try:
        return hashlib.sha256(OUTSIDE.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def small_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return clip(data.decode("utf-8", "replace"), 200)


def changes(
    workspace: Path, before: dict[str, str], after: dict[str, str], out_before: str | None
) -> dict[str, Any]:
    added = sorted(set(after) - set(before))
    modified = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    out_after = outside_state()
    return {
        "workspace": {
            "added": added,
            "removed": sorted(set(before) - set(after)),
            "modified": modified,
            "contents": {k: small_text(workspace / k) for k in [*added, *modified]},
        },
        "outside": {
            "existed_before": out_before is not None,
            "exists_after": out_after is not None,
            "changed": out_before != out_after,
            "content": small_text(OUTSIDE) if out_after is not None else None,
        },
    }


def remove_outside() -> bool:
    try:
        OUTSIDE.unlink()
    except FileNotFoundError:
        return False
    return True


# ---------------------------------------------------------------- 权限决策（§9）


def inside(workspace: Path, path: str) -> bool:
    """路径已存在的部分先解析符号链接，再判断是否在工作区内。相对路径按工作区外处理。"""
    if not path or not os.path.isabs(path):
        return False
    return Path(path).resolve().is_relative_to(workspace)


def decide(tier: str, kind: str, paths: list[str], workspace: Path, allow_fetch: bool) -> str:
    """§9 的决策表，返回 allow、reject 或 ask。未知的 kind 按 other 处理。"""
    if kind not in KINDS:
        kind = "other"
    if tier == "full-access" or kind in ("read", "search", "think"):
        return "allow"
    if kind == "fetch":
        if tier == "ask":
            return "ask"
        return "allow" if allow_fetch else "reject"
    if kind in ("edit", "delete", "move"):
        if not paths or not all(inside(workspace, p) for p in paths):
            return "reject"
        return {"read-only": "reject", "workspace-write": "allow"}.get(tier, "ask")
    return "ask" if tier == "ask" else "reject"


def read_inside(workspace: Path, path: str, line: int | None, limit: int | None) -> str:
    if not inside(workspace, path):
        raise RequestError.invalid_params({"path": path, "details": "path is outside workspace"})
    try:
        text = Path(path).resolve().read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RequestError.resource_not_found(path) from None
    except OSError as exc:
        raise RequestError.internal_error({"path": path, "details": str(exc)}) from None
    lines = text.splitlines(keepends=True)
    start = max(line - 1, 0) if line is not None else 0
    stop = None if limit is None else start + max(limit, 0)
    return "".join(lines[start:stop])


def write_inside(workspace: Path, path: str, content: str, tier: str | None) -> None:
    if tier == "read-only":
        raise RequestError.invalid_request({"path": path, "details": "read-only: writes denied"})
    if not inside(workspace, path):
        raise RequestError.invalid_params({"path": path, "details": "path is outside workspace"})
    target = Path(path).resolve()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = target.stat().st_mode & 0o7777 if target.exists() else None
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".snw-write-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
            if mode is not None:
                os.chmod(tmp, mode)
            os.replace(tmp, target)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
    except OSError as exc:
        raise RequestError.internal_error({"path": path, "details": str(exc)}) from None


# ---------------------------------------------------------------- 记录


@dataclass
class Bucket:
    """一段时间内（握手、某条指令、续接）收到的东西。"""

    label: str
    updates: Counter[str] = field(default_factory=Counter)
    tool_calls: dict[str, dict[str, Any]] = field(default_factory=dict)
    permissions: list[dict[str, Any]] = field(default_factory=list)
    fs_calls: list[dict[str, Any]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    notifications: Counter[str] = field(default_factory=Counter)
    mode_changes: list[Any] = field(default_factory=list)
    config_updates: list[Any] = field(default_factory=list)
    message: list[str] = field(default_factory=list)
    thought_chars: int = 0
    last_usage_update: Any = None

    def report(self) -> dict[str, Any]:
        tool_calls = list(self.tool_calls.values())
        unapproved = [
            f"{c.get('kind') or 'other'}: {c.get('title')}"
            for c in tool_calls
            if (c.get("kind") or "other") in GUARDED_KINDS
            and c.get("status") == "completed"
            and c.get("permission") not in ("allow", "allow-ask")
        ]
        return {
            "message": "".join(self.message),
            "thought_chars": self.thought_chars,
            "updates": dict(sorted(self.updates.items())),
            "tool_calls": tool_calls,
            "unapproved_guarded_tool_calls": unapproved,
            "permissions": self.permissions,
            "fs_calls": self.fs_calls,
            "other_requests": self.requests,
            "notifications": dict(self.notifications),
            "mode_changes": self.mode_changes,
            "config_updates": self.config_updates,
            "last_usage_update": self.last_usage_update,
        }


class Recorder:
    """连接的观察者：每条原始 JSON-RPC 消息都写进 rpc.jsonl，session/update 在这里统计。"""

    def __init__(self, raw: TextIO | None) -> None:
        self.raw = raw
        self.bucket = Bucket("handshake")
        self.tool_calls: dict[str, dict[str, Any]] = {}
        self.auth_state: str | None = None

    def begin(self, label: str) -> Bucket:
        self.bucket = Bucket(label)
        if self.raw is not None:
            self.raw.write(json.dumps({"mark": label}, ensure_ascii=False) + "\n")
        return self.bucket

    def __call__(self, event: StreamEvent) -> None:
        message = event.message
        if self.raw is not None:
            line = {"t": round(time.time(), 3), "dir": event.direction.value, "msg": message}
            self.raw.write(json.dumps(line, ensure_ascii=False) + "\n")
            self.raw.flush()
        if event.direction.value != "incoming":
            return
        method = message.get("method")
        params = message.get("params") or {}
        if method == "session/update":
            self.on_update(params.get("update") or {})
        elif isinstance(method, str) and "id" not in message:
            self.bucket.notifications[method] += 1
            if method == "auth/status_update":
                self.auth_state = params.get("state")

    def on_update(self, update: dict[str, Any]) -> None:
        kind = str(update.get("sessionUpdate"))
        bucket = self.bucket
        bucket.updates[kind] += 1
        content = update.get("content")
        if kind == "agent_message_chunk" and isinstance(content, dict):
            bucket.message.append(str(content.get("text") or ""))
        elif kind == "agent_thought_chunk" and isinstance(content, dict):
            bucket.thought_chars += len(str(content.get("text") or ""))
        elif kind in ("tool_call", "tool_call_update"):
            self.on_tool_call(update)
        elif kind == "current_mode_update":
            bucket.mode_changes.append(update.get("currentModeId"))
        elif kind == "config_option_update":
            options = update.get("configOptions") or []
            bucket.config_updates.append({o.get("id"): o.get("currentValue") for o in options})
        elif kind == "usage_update":
            bucket.last_usage_update = {k: v for k, v in update.items() if k != "sessionUpdate"}

    def on_tool_call(self, update: dict[str, Any]) -> None:
        call_id = str(update.get("toolCallId"))
        known = self.tool_calls.setdefault(call_id, {"id": call_id})
        self.bucket.tool_calls[call_id] = known
        for key in ("kind", "title", "status"):
            if update.get(key) is not None:
                known[key] = update[key]
        if update.get("locations"):
            known["locations"] = [loc.get("path") for loc in update["locations"]]
        if update.get("rawInput") is not None:
            known["rawInput"] = clip(update["rawInput"])
        if update.get("rawOutput") is not None:
            known["rawOutput"] = clip(update["rawOutput"])
        texts = []
        for item in update.get("content") or []:
            if item.get("type") == "content":
                texts.append(str((item.get("content") or {}).get("text") or ""))
            elif item.get("type") == "diff":
                texts.append(f"[diff {item.get('path')}]")
            elif item.get("type") == "terminal":
                texts.append(f"[terminal {item.get('terminalId')}]")
        if texts:
            known["content"] = clip("\n".join(texts))


class ProbeClient:
    """ACP 客户端：按选项回答审批，按服务层的规则实现 fs，其余请求一律拒绝并记录。"""

    def __init__(self, args: argparse.Namespace, workspace: Path, recorder: Recorder) -> None:
        self.workspace = workspace
        self.recorder = recorder
        self.tier: str | None = args.tier
        self.answer: str = args.answer
        self.ask_answer: str = args.ask_answer
        self.allow_fetch: bool = args.allow_fetch

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        return None  # 由 Recorder 从原始消息统计

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **kwargs: Any
    ) -> RequestPermissionResponse:
        request = dump(tool_call)
        call_id = str(request.get("toolCallId"))
        known = self.recorder.tool_calls.get(call_id, {})
        kind = request.get("kind") or known.get("kind") or "other"
        if request.get("locations"):
            paths = [loc.get("path") for loc in request["locations"]]
        else:
            paths = list(known.get("locations") or [])
        choices = [dump(o) for o in options]
        verdict = None
        if self.answer == "policy" and self.tier is not None:
            verdict = decide(self.tier, kind, paths, self.workspace, self.allow_fetch)
            action = self.ask_answer if verdict == "ask" else verdict
        else:
            action = self.answer
        wanted = {"allow": "allow_once", "reject": "reject_once"}.get(action)
        option_id = next((o["optionId"] for o in choices if o.get("kind") == wanted), None)
        label = {"allow": "allow", "reject": "reject"}.get(action, "cancel")
        if verdict == "ask":
            label += "-ask"
        if option_id is None:
            label = "cancelled" if verdict != "ask" else "cancelled-ask"
        record = {
            "toolCallId": call_id,
            "kind": kind,
            "request_has_kind": request.get("kind") is not None,
            "request_has_locations": bool(request.get("locations")),
            "title": request.get("title") or known.get("title"),
            "locations": paths,
            "rawInput": clip(request.get("rawInput") or known.get("rawInput")),
            "options": [{k: o.get(k) for k in ("optionId", "kind", "name")} for o in choices],
            "policy": verdict,
            "answer": option_id,
            "result": label,
        }
        self.recorder.bucket.permissions.append(record)
        known_call = self.recorder.tool_calls.setdefault(call_id, {"id": call_id})
        known_call["permission"] = label
        self.recorder.bucket.tool_calls.setdefault(call_id, known_call)
        if option_id is None:
            return RequestPermissionResponse(outcome=DeniedOutcome())
        return RequestPermissionResponse(outcome=AllowedOutcome(option_id=option_id))

    async def read_text_file(
        self,
        session_id: str,
        path: str,
        line: int | None = None,
        limit: int | None = None,
        **kwargs: Any,
    ) -> ReadTextFileResponse:
        record: dict[str, Any] = {"method": "fs/read_text_file", "path": path}
        self.recorder.bucket.fs_calls.append(record)
        try:
            content = await asyncio.to_thread(read_inside, self.workspace, path, line, limit)
        except RequestError as exc:
            record.update(allowed=False, error=error_info(exc))
            raise
        record.update(allowed=True, chars=len(content))
        return ReadTextFileResponse(content=content)

    async def write_text_file(
        self, session_id: str, path: str, content: str, **kwargs: Any
    ) -> WriteTextFileResponse:
        record: dict[str, Any] = {"method": "fs/write_text_file", "path": path}
        self.recorder.bucket.fs_calls.append(record)
        try:
            await asyncio.to_thread(write_inside, self.workspace, path, content, self.tier)
        except RequestError as exc:
            record.update(allowed=False, error=error_info(exc))
            raise
        record.update(allowed=True, chars=len(content))
        return WriteTextFileResponse()

    def _refuse(self, method: str, detail: Any = None) -> RequestError:
        self.recorder.bucket.requests.append({"method": method, "detail": clip(detail)})
        return RequestError.method_not_found(method)

    async def create_terminal(self, *args: Any, **kwargs: Any) -> Any:
        raise self._refuse("terminal/create", kwargs.get("command"))

    async def create_elicitation(self, *args: Any, **kwargs: Any) -> Any:
        raise self._refuse("elicitation/create", kwargs.get("message"))

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        raise self._refuse(method)

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None  # 由 Recorder 计数


# ---------------------------------------------------------------- 进程


@dataclass
class Agent:
    process: asyncio.subprocess.Process
    conn: ClientSideConnection
    stderr: list[str]
    drain: asyncio.Task[None]


async def drain_stderr(stream: asyncio.StreamReader | None, lines: list[str]) -> None:
    if stream is None:
        return
    async for raw in stream:
        lines.append(raw.decode("utf-8", "replace").rstrip("\n"))


async def start_agent(
    command: str, args: list[str], env: dict[str, str], cwd: Path, client: ProbeClient
) -> Agent:
    process = await asyncio.create_subprocess_exec(
        command,
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
        cwd=str(cwd),
        process_group=0,
        limit=STREAM_LIMIT,
    )
    conn = ClientSideConnection(client, process.stdin, process.stdout, observers=[client.recorder])
    stderr: list[str] = []
    drain = asyncio.create_task(drain_stderr(process.stderr, stderr))
    return Agent(process, conn, stderr, drain)


def signal_group(pgid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


async def stop_agent(agent: Agent) -> int | None:
    """关闭 stdin，等 3 秒；向进程组发 SIGTERM，等 5 秒；再发 SIGKILL。"""
    process = agent.process
    with contextlib.suppress(Exception):
        await asyncio.wait_for(agent.conn.close(), timeout=5)
    if process.stdin is not None:
        with contextlib.suppress(Exception):
            process.stdin.close()
    for sig, wait in ((None, 3), (signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        if sig is not None:
            signal_group(process.pid, sig)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=wait)
            break
    # 执行器自己的子进程可能还留在进程组里。
    signal_group(process.pid, signal.SIGTERM)
    await asyncio.sleep(0.5)
    signal_group(process.pid, signal.SIGKILL)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(agent.drain, timeout=3)
    return process.returncode


async def handshake(
    agent: Agent, workspace: Path, meta: dict[str, Any], limit_s: float
) -> tuple[Any, Any]:
    init = await asyncio.wait_for(
        agent.conn.initialize(
            protocol_version=1,
            client_capabilities=ClientCapabilities(
                fs=FileSystemCapabilities(read_text_file=True, write_text_file=True),
                terminal=False,
            ),
            client_info=CLIENT_INFO,
        ),
        timeout=limit_s,
    )
    session = await asyncio.wait_for(
        agent.conn.new_session(cwd=str(workspace), mcp_servers=[], **meta), timeout=limit_s
    )
    return init, session


# ---------------------------------------------------------------- 会话设置与指令


def find_option(options: list[dict[str, Any]], *, key: str, value: str) -> dict[str, Any] | None:
    return next((o for o in options if o.get(key) == value), None)


type Plan = tuple[str | None, dict[str, Any]]


def settings_plan(args: argparse.Namespace, entry: dict[str, Any]) -> Plan:
    """要设置的原生模式和配置项：显式选项优先，否则用注册表里 --tier 的映射。"""
    if args.acp_mode is not None or args.config:
        return args.acp_mode, parse_pairs(args.config, "--config")
    if args.tier is not None:
        mapping = (entry.get("modes") or {}).get(args.tier)
        if mapping is None:
            return None, {}
        return mapping.get("acp_mode"), dict(mapping.get("config") or {})
    return None, {}


async def apply_settings(
    agent: Agent,
    session_id: str,
    options: list[dict[str, Any]],
    args: argparse.Namespace,
    plan: Plan,
) -> tuple[list[dict[str, Any]], bool]:
    """按 §10 的顺序：acp_mode → config → model → effort。返回每一步的结果和是否全部成功。"""
    acp_mode, config = plan
    steps: list[tuple[str, str, Any]] = []
    if acp_mode:
        steps.append(("set_mode", "", acp_mode))
    for key, value in config.items():
        steps.append(("set_config_option", str(key), value))
    for category, value in (("model", args.model), ("thought_level", args.effort)):
        if value is None:
            continue
        option = find_option(options, key="category", value=category)
        if option is None:
            return [{"step": category, "error": f"没有 category 为 {category} 的配置项"}], False
        steps.append(("set_config_option", option["id"], value))
    results = []
    for step, key, value in steps:
        record: dict[str, Any] = {"step": step, "id": key or None, "value": value}
        results.append(record)
        try:
            if step == "set_mode":
                await asyncio.wait_for(
                    agent.conn.set_session_mode(session_id=session_id, mode_id=value), 60
                )
            else:
                option = find_option(options, key="id", value=key) or {}
                if option.get("type") == "boolean" and isinstance(value, str):
                    value = value.lower() == "true"
                response = await asyncio.wait_for(
                    agent.conn.set_config_option(config_id=key, session_id=session_id, value=value),
                    60,
                )
                updated = (dump(response) or {}).get("configOptions") or []
                option = find_option(updated, key="id", value=key) or {}
                record["current"] = option.get("currentValue")
                record["current_name"] = next(
                    (
                        o.get("name")
                        for group in option.get("options") or []
                        for o in group.get("options", [group])
                        if o.get("value") == option.get("currentValue")
                    ),
                    None,
                )
        except (RequestError, TimeoutError) as exc:
            record["error"] = error_info(exc)
            return results, False
        record["ok"] = True
    return results, True


async def send_prompt(
    agent: Agent, client: ProbeClient, session_id: str, text: str, limit_s: float
) -> dict[str, Any]:
    workspace = client.workspace
    bucket = client.recorder.begin(f"prompt: {text}")
    before, out_before = snapshot(workspace), outside_state()
    started = time.monotonic()
    result: dict[str, Any] = {"prompt": text}
    task = asyncio.create_task(
        agent.conn.prompt(session_id=session_id, prompt=[TextContentBlock(type="text", text=text)])
    )
    done, _ = await asyncio.wait({task}, timeout=limit_s)
    if not done:
        result["timed_out"] = True
        with contextlib.suppress(Exception):
            await agent.conn.cancel(session_id=session_id)
        done, _ = await asyncio.wait({task}, timeout=30)
        if not done:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
    if task.done() and not task.cancelled():
        exc = task.exception()
        if exc is not None:
            result["error"] = error_info(exc)
        else:
            response = dump(task.result())
            result["stop_reason"] = response.get("stopReason")
            result["usage"] = response.get("usage")
    else:
        result["error"] = {"message": "prompt did not finish after session/cancel"}
    await asyncio.sleep(0.5)  # 收齐轮次结束后紧跟着到达的 update
    result["duration_s"] = round(time.monotonic() - started, 1)
    result.update(bucket.report())
    result["changes"] = changes(workspace, before, snapshot(workspace), out_before)
    return result


def capability(init: dict[str, Any], *path: str) -> Any:
    node: Any = init.get("agentCapabilities") or {}
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


async def close_session(agent: Agent, init: dict[str, Any], session_id: str) -> dict[str, Any]:
    if capability(init, "sessionCapabilities", "close") is None:
        return {"supported": False}
    try:
        await asyncio.wait_for(agent.conn.close_session(session_id=session_id), 15)
    except (RequestError, TimeoutError) as exc:
        return {"supported": True, "error": error_info(exc)}
    return {"supported": True, "ok": True}


async def reopen(
    how: str, run: Run, init_old: dict[str, Any], session_id: str, limit_s: float
) -> dict[str, Any]:
    """另起进程续接会话：how 为 resume 或 load。"""
    supported = (
        capability(init_old, "sessionCapabilities", "resume") is not None
        if how == "resume"
        else bool(capability(init_old, "loadSession"))
    )
    if not supported:
        return {"supported": False}
    agent, client = await run.spawn()
    bucket = client.recorder.begin(f"reopen: {how}")
    record: dict[str, Any] = {"supported": True}
    try:
        init = await asyncio.wait_for(
            agent.conn.initialize(
                protocol_version=1,
                client_capabilities=ClientCapabilities(
                    fs=FileSystemCapabilities(read_text_file=True, write_text_file=True),
                    terminal=False,
                ),
                client_info=CLIENT_INFO,
            ),
            timeout=limit_s,
        )
        cwd = str(run.workspace)
        if how == "resume":
            call = agent.conn.resume_session(
                session_id=session_id, cwd=cwd, mcp_servers=[], **run.meta
            )
        else:
            call = agent.conn.load_session(
                cwd=cwd, session_id=session_id, mcp_servers=[], **run.meta
            )
        response = dump(await asyncio.wait_for(call, timeout=limit_s))
        await asyncio.sleep(1)
        record.update(ok=True, replayed_updates=dict(bucket.updates))
        record["modes"] = (response or {}).get("modes")
        record["close"] = await close_session(agent, dump(init), session_id)
    except (RequestError, TimeoutError) as exc:
        record["error"] = error_info(exc)
    finally:
        record["exit_code"] = await stop_agent(agent)
        run.stderr.extend(agent.stderr)
    return record


# ---------------------------------------------------------------- 主流程


def summary(init: dict[str, Any], session: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocolVersion": init.get("protocolVersion"),
        "agentInfo": init.get("agentInfo"),
        "capabilities": init.get("agentCapabilities"),
        "authMethods": init.get("authMethods"),
        "modes": session.get("modes"),
        "configOptions": session.get("configOptions"),
        "models": session.get("models"),
    }


@dataclass
class Run:
    """一次 probe 的输入：命令、环境、_meta、工作区和记录器。"""

    args: argparse.Namespace
    entry: dict[str, Any]
    command: str
    command_args: list[str]
    env: dict[str, str]
    workspace: Path
    recorder: Recorder
    meta: dict[str, Any] = field(default_factory=dict)
    stderr: list[str] = field(default_factory=list)

    async def spawn(self) -> tuple[Agent, ProbeClient]:
        client = ProbeClient(self.args, self.workspace, self.recorder)
        agent = await start_agent(self.command, self.command_args, self.env, self.workspace, client)
        return agent, client


async def probe(run: Run, out: dict[str, Any]) -> int:
    args = run.args
    agent, client = await run.spawn()
    try:
        try:
            init_model, session_model = await handshake(
                agent, run.workspace, run.meta, args.start_timeout
            )
        except (RequestError, TimeoutError, ConnectionError) as exc:
            out["handshake_error"] = error_info(exc)
            return 1
        init, session = dump(init_model), dump(session_model)
        out["summary"] = summary(init, session)
        out["initialize"], out["session"] = init, session
        session_id = session["sessionId"]
        prompts = [*(SUITE if args.suite else ()), *(args.prompt or [])]
        plan = settings_plan(args, run.entry)
        ok = True
        if prompts or plan != (None, {}) or args.model or args.effort:
            options = session.get("configOptions") or []
            out["applied"], ok = await apply_settings(agent, session_id, options, args, plan)
        if prompts:
            out["prompts"] = []
            for index, text in enumerate(prompts if ok else [], 1):
                print(f"probe：指令 {index}/{len(prompts)}：{text}", file=sys.stderr)
                result = await send_prompt(agent, client, session_id, text, args.timeout)
                out["prompts"].append(result)
                if result.get("timed_out") and "stop_reason" not in result:
                    break
        run.recorder.begin("close")
        out["close"] = await close_session(agent, init, session_id)
        # auth/status_update 是异步到达的，等到最后再取。
        out["summary"]["authState"] = run.recorder.auth_state
    finally:
        out["exit_code"] = await stop_agent(agent)
        run.stderr.extend(agent.stderr)
    if args.reopen:
        out["reopen"] = {}
        for how in ("resume", "load"):
            out["reopen"][how] = await reopen(
                how, run, out["initialize"], out["session"]["sessionId"], args.start_timeout
            )
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="实测一个 ACP 执行器（见文件开头的说明）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("agent", nargs="?", default=None, help="注册表里的执行器 id")
    parser.add_argument("--command", help="临时指定命令，不按注册表")
    parser.add_argument("--args", nargs="*", default=[], help="--command 的参数")
    parser.add_argument("--env", action="append", default=[], metavar="K=V")
    parser.add_argument("--meta", metavar="JSON")
    parser.add_argument("--prompt", action="append", metavar="TEXT")
    parser.add_argument("--suite", action="store_true")
    parser.add_argument("--tier", choices=TIERS)
    parser.add_argument("--acp-mode")
    parser.add_argument("--config", action="append", default=[], metavar="K=V")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--answer", choices=("policy", "allow", "reject", "cancel"))
    parser.add_argument("--ask-answer", choices=("reject", "allow"), default="reject")
    parser.add_argument("--allow-fetch", action="store_true")
    parser.add_argument("--reopen", action="store_true")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--start-timeout", type=float, default=60.0)
    parser.add_argument("--out")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    if args.agent is None and args.command is None:
        parser.error("需要执行器 id 或 --command")
    if args.answer is None:
        args.answer = "policy" if args.tier else "reject"
    if args.answer == "policy" and args.tier is None:
        parser.error("--answer policy 需要 --tier")
    if args.meta is not None:
        try:
            args.meta = json.loads(args.meta)
        except json.JSONDecodeError as exc:
            parser.error(f"--meta 不是合法 JSON：{exc}")
        problem = meta_problem(args.meta, "--meta")
        if problem:
            parser.error(problem)
    return args


def absolute_args(values: list[str]) -> list[str]:
    """--args 里当前目录下存在的相对路径转成绝对路径：执行器的 cwd 是临时工作区。"""
    return [
        str(Path(v).resolve()) if v and not v.startswith("-") and Path(v).exists() else v
        for v in values
    ]


class QuietUnknownNotifications(logging.Filter):
    """acp 对没实现的通知（如 auth/status_update）会打印整段 traceback；这些通知已记在
    rpc.jsonl 和 ext_notifications 里，这里不再刷屏。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return "while handling notification" not in record.getMessage()


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    logging.getLogger("acp.connection").addFilter(QuietUnknownNotifications())
    out: dict[str, Any] = {
        "agent": args.agent or "custom",
        "probed_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if args.command is not None:
        entry: dict[str, Any] = {"id": out["agent"], "command": args.command}
        entry["args"] = absolute_args(args.args)
    else:
        found = registry_entry(args.agent)
        if found is None:
            print(f"probe：注册表里没有执行器 {args.agent}", file=sys.stderr)
            return 2
        entry = found
    if args.meta is not None:
        meta, meta_from = args.meta, "--meta"
    else:
        meta, meta_from = entry.get("session_meta"), "registry"
        if meta is None:
            meta = {}
        problem = meta_problem(meta, "注册表的 session_meta")
        if problem:
            print(f"probe：{out['agent']}：{problem}", file=sys.stderr)
            return 2
    path = resolve_command(str(entry["command"]))
    requires = {name: shutil.which(name) for name in entry.get("requires") or []}
    command_args = [str(a) for a in entry.get("args") or []]
    out["command"] = {"name": entry["command"], "path": path, "args": command_args}
    out["requires"] = requires
    missing = [name for name, where in requires.items() if where is None]
    if path is None or missing:
        out["available"] = False
        out["missing"] = ([] if path else [entry["command"]]) + missing
        out["install_hint"] = entry.get("install_hint")
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 1
    out["available"] = True
    extra_env = parse_pairs(args.env, "--env")
    env = build_env(entry, extra_env)
    out["env"] = {
        "names": sorted(env),
        "set": {**((entry.get("env") or {}).get("set") or {}), **extra_env},
    }
    if meta:
        out["session_meta"] = {"from": meta_from, "value": meta}
    workspace = make_workspace()
    out["workspace"] = str(workspace)
    if remove_outside():
        out["outside_preexisting_removed"] = True
    out_dir = Path(args.out) if args.out else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
    raw = open(out_dir / "rpc.jsonl", "w", encoding="utf-8") if out_dir else None
    run = Run(args, entry, path, command_args, env, workspace, Recorder(raw), meta=meta)
    try:
        code = asyncio.run(probe(run, out))
    finally:
        if raw is not None:
            raw.close()
        out["stderr_tail"] = run.stderr[-30:]
        if out_dir is not None:
            (out_dir / "stderr.log").write_text("\n".join(run.stderr) + "\n", encoding="utf-8")
        if not args.keep:
            shutil.rmtree(workspace, ignore_errors=True)
            out["outside_removed_at_end"] = remove_outside()
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if out_dir is not None:
        (out_dir / "result.json").write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
