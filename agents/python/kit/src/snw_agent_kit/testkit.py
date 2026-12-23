"""测试工具：启动 agent 子进程，用一个会记录的 ACP 客户端驱动它。

    from snw_agent_kit import testkit

    allow = testkit.pick("allow_once")
    async with testkit.spawn(command, cwd=workspace, on_permission=allow) as agent:
        await agent.initialize()
        session = await agent.new_session(workspace)
        result = await agent.prompt(session.session_id, "hello")
        assert agent.message_text(session.session_id) == "hello"

客户端（RecordingClient）会：
- 记录收到的 session/update、审批请求和 fs 调用；
- 按 on_permission 回调回答审批请求：回调返回选项 ID，返回 None 表示回复 cancelled；
- 在 fs_root 内实现 fs/read_text_file 和 fs/write_text_file，根目录外的路径一律拒绝。
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal, cast

import acp
from acp import RequestError
from acp.client import ClientSideConnection
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    FileSystemCapabilities,
    Implementation,
    InitializeResponse,
    NewSessionResponse,
    PermissionOption,
    PermissionOptionKind,
    PromptResponse,
    ReadTextFileResponse,
    RequestPermissionRequest,
    RequestPermissionResponse,
    SessionNotification,
    TextContentBlock,
    ToolCallUpdate,
    WriteTextFileResponse,
)

type PermissionHandler = Callable[[RequestPermissionRequest], str | None | Awaitable[str | None]]
"""审批回调：返回选中的 option_id；返回 None 表示回复 cancelled。可以是同步或异步函数。"""


def pick(kind: PermissionOptionKind) -> PermissionHandler:
    """审批回调：选第一个 kind 匹配的选项；没有匹配的选项时回复 cancelled。"""

    def handler(request: RequestPermissionRequest) -> str | None:
        return next((o.option_id for o in request.options if o.kind == kind), None)

    return handler


@dataclass
class PermissionCall:
    """一次审批请求。answered 为真且 option_id 为 None，表示回复了 cancelled。"""

    request: RequestPermissionRequest
    answered: bool = False
    option_id: str | None = None


@dataclass(frozen=True)
class FsCall:
    """一次 fs 调用。read 的 content 是返回的内容，write 的 content 是要写的内容。"""

    method: Literal["read", "write"]
    path: str
    content: str | None
    error: RequestError | None = None


class RecordingClient:
    """记录型 ACP 客户端。只实现 session/update、审批和 fs 读写，不提供终端。"""

    def __init__(self, *, on_permission: PermissionHandler | None, fs_root: Path | None) -> None:
        self.updates: list[SessionNotification] = []
        self.permissions: list[PermissionCall] = []
        self.fs_calls: list[FsCall] = []
        self.fs_root = fs_root.resolve() if fs_root is not None else None
        self.changed = asyncio.Event()
        self._on_permission = on_permission
        self._pending: dict[str, set[asyncio.Task[str | None]]] = {}

    def cancel_pending(self, session_id: str) -> None:
        """把这个会话还没回复的审批请求回复为 cancelled。"""
        for task in list(self._pending.get(session_id, ())):
            task.cancel()

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.updates.append(SessionNotification(session_id=session_id, update=update))
        self.changed.set()

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        record = PermissionCall(
            RequestPermissionRequest(session_id=session_id, tool_call=tool_call, options=options)
        )
        self.permissions.append(record)
        self.changed.set()
        decision = asyncio.create_task(self._decide(record.request))
        pending = self._pending.setdefault(session_id, set())
        pending.add(decision)
        try:
            option_id = await decision
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            option_id = None  # cancel_pending 取消了回调：按 ACP 回复 cancelled
        finally:
            pending.discard(decision)
        record.answered = True
        record.option_id = option_id
        self.changed.set()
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
        try:
            content = await asyncio.to_thread(self._read, path, line, limit)
        except RequestError as exc:
            self._record(FsCall("read", path, None, exc))
            raise
        self._record(FsCall("read", path, content))
        return ReadTextFileResponse(content=content)

    async def write_text_file(
        self, session_id: str, path: str, content: str, **kwargs: Any
    ) -> WriteTextFileResponse:
        try:
            await asyncio.to_thread(self._write, path, content)
        except RequestError as exc:
            self._record(FsCall("write", path, content, exc))
            raise
        self._record(FsCall("write", path, content))
        return WriteTextFileResponse()

    async def _decide(self, request: RequestPermissionRequest) -> str | None:
        if self._on_permission is None:
            return None
        answer = self._on_permission(request)
        if inspect.isawaitable(answer):
            return await answer
        return answer

    def _record(self, call: FsCall) -> None:
        self.fs_calls.append(call)
        self.changed.set()

    def _resolve(self, path: str) -> Path:
        """解析符号链接和 ..，确认目标在 fs_root 内。"""
        if self.fs_root is None:
            raise RequestError.invalid_request({"path": path, "details": "fs is disabled"})
        if not os.path.isabs(path):
            raise RequestError.invalid_params({"path": path, "details": "path must be absolute"})
        target = Path(path).resolve()
        if not target.is_relative_to(self.fs_root):
            raise RequestError.invalid_params({"path": path, "details": "path is outside fs root"})
        return target

    def _read(self, path: str, line: int | None, limit: int | None) -> str:
        target = self._resolve(path)
        try:
            text = target.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise RequestError.resource_not_found(path) from None
        except OSError as exc:
            raise RequestError.internal_error({"path": path, "details": str(exc)}) from None
        lines = text.splitlines(keepends=True)
        start = max(line - 1, 0) if line is not None else 0  # line 从 1 开始
        stop = None if limit is None else start + max(limit, 0)
        return "".join(lines[start:stop])

    def _write(self, path: str, content: str) -> None:
        target = self._resolve(path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise RequestError.internal_error({"path": path, "details": str(exc)}) from None


@dataclass
class AgentProcess:
    """spawn 产出的句柄：ACP 连接、子进程、记录型客户端，以及子进程 stderr 的各行。"""

    connection: ClientSideConnection
    process: asyncio.subprocess.Process
    client: RecordingClient
    stderr: list[str] = field(default_factory=list)

    @property
    def updates(self) -> list[SessionNotification]:
        return self.client.updates

    @property
    def permissions(self) -> list[PermissionCall]:
        return self.client.permissions

    @property
    def fs_calls(self) -> list[FsCall]:
        return self.client.fs_calls

    async def initialize(self) -> InitializeResponse:
        """按服务层的握手参数初始化：有 fs_root 时声明 fs 读写能力，不提供终端。"""
        fs = self.client.fs_root is not None
        return await self.connection.initialize(
            protocol_version=acp.PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(
                fs=FileSystemCapabilities(read_text_file=fs, write_text_file=fs), terminal=False
            ),
            client_info=Implementation(name="snw-testkit", version=_kit_version()),
        )

    async def new_session(self, cwd: str | Path) -> NewSessionResponse:
        return await self.connection.new_session(cwd=str(cwd), mcp_servers=[])

    async def prompt(self, session_id: str, text: str) -> PromptResponse:
        return await self.connection.prompt(
            session_id=session_id, prompt=[TextContentBlock(text=text)]
        )

    async def cancel(self, session_id: str) -> None:
        """发送 session/cancel，再把该会话还没回复的审批请求回复为 cancelled。

        这是 ACP 对客户端的要求，服务层的取消流程也是这样做的。
        """
        await self.connection.cancel(session_id=session_id)
        self.client.cancel_pending(session_id)

    def updates_for(self, session_id: str) -> list[Any]:
        """某个会话收到的 update 内容，按到达顺序。"""
        return [n.update for n in self.updates if n.session_id == session_id]

    def message_text(self, session_id: str) -> str:
        """把某个会话所有 agent_message_chunk 的文本按顺序拼起来。"""
        return "".join(
            u.content.text
            for u in self.updates_for(session_id)
            if isinstance(u, AgentMessageChunk) and isinstance(u.content, TextContentBlock)
        )

    async def wait_until(self, predicate: Callable[[], bool], seconds: float = 10.0) -> None:
        """等到 predicate() 为真，最多等 seconds 秒。

        每收到一条 update、审批请求或 fs 调用都会重新检查。
        """
        async with asyncio.timeout(seconds):
            while not predicate():
                self.client.changed.clear()
                await self.client.changed.wait()


@asynccontextmanager
async def spawn(
    command: str | Path,
    *args: str,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    on_permission: PermissionHandler | None = None,
    fs_root: str | Path | None = None,
) -> AsyncGenerator[AgentProcess]:
    """启动 agent 子进程并建立 ACP 连接（基于 acp.spawn_agent_process）。

    - env 追加在 SDK 的最小环境（HOME、PATH 等）之上；
    - fs_root 默认等于 cwd，两者都没给时客户端不提供 fs；
    - on_permission 默认对所有审批回复 cancelled；
    - 退出时关闭 stdin，等子进程结束，超时再 terminate、kill；之后 process.returncode 可用。
    """
    root = fs_root if fs_root is not None else cwd
    client = RecordingClient(
        on_permission=on_permission, fs_root=None if root is None else Path(root)
    )
    stderr: list[str] = []
    drain: asyncio.Task[None] | None = None
    try:
        async with acp.spawn_agent_process(
            cast(acp.Client, client), str(command), *args, env=env, cwd=cwd
        ) as (conn, process):
            if process.stderr is not None:
                drain = asyncio.create_task(_drain(process.stderr, stderr))
            yield AgentProcess(connection=conn, process=process, client=client, stderr=stderr)
    finally:
        if drain is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(drain, timeout=5)


async def _drain(stream: asyncio.StreamReader, lines: list[str]) -> None:
    async for raw in stream:
        lines.append(raw.decode("utf-8", "replace").rstrip("\n"))


def _kit_version() -> str:
    try:
        return version("snw-agent-kit")
    except PackageNotFoundError:
        return "0.0.0"
