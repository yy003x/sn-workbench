"""示例执行器：不支持 load 和 resume，只有一个配置项 model，没有原生模式。

指令第一行写 scenario:<名称> 选择场景，不写时为 echo；名称未知时 prompt 返回 Invalid params：
- echo：把指令全文切成几个片段回显，以 end_turn 结束，并在 PromptResponse.usage 里报告用量；
- edit-in：申请编辑会话工作区（cwd）里的 example.txt。被允许后用 fs/write_text_file 写入；
  被拒绝时在消息里回复 rejected；
- slow：30 秒内每 0.5 秒输出一个片段，收到 session/cancel 后立即以 cancelled 结束。

任何场景在收到 session/cancel（或 session/close）后都尽快以 cancelled 结束。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import PurePath
from typing import Any

from acp import PROTOCOL_VERSION, Client, RequestError
from acp.schema import (
    AgentCapabilities,
    ClientCapabilities,
    CloseSessionResponse,
    Implementation,
    InitializeResponse,
    NewSessionResponse,
    PromptCapabilities,
    PromptResponse,
    SessionCapabilities,
    SessionCloseCapabilities,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SetSessionConfigOptionResponse,
    Usage,
)
from snw_agent_kit import (
    PromptBlock,
    diff_content,
    is_allowed,
    prompt_text,
    request_permission,
    send_text,
    start_tool_call,
    text_content,
    update_tool_call,
)

AGENT_NAME = "snw-example-agent"
MODEL_CONFIG_ID = "model"
MODELS = ("example-small",)
SCENARIOS = ("echo", "edit-in", "slow")
EDIT_FILE = "example.txt"
EDIT_CONTENT = "written by snw-example-agent\n"
ECHO_PARTS = 4
ECHO_DELAY = 0.01
SLOW_SECONDS = 30.0
SLOW_INTERVAL = 0.5

type Scenario = Callable[[str, str, str, asyncio.Event], Awaitable[PromptResponse]]


def scenario_of(prompt: str) -> str:
    """指令第一行写 scenario:<名称> 选择场景，不写时为 echo。"""
    first = prompt.split("\n", 1)[0].strip()
    return first.removeprefix("scenario:").strip() if first.startswith("scenario:") else "echo"


def split_chunks(text: str, parts: int = ECHO_PARTS) -> list[str]:
    """把文本切成最多 parts 段，按顺序拼起来等于原文；空文本没有片段。"""
    if not text:
        return []
    size = -(-len(text) // parts)
    return [text[i : i + size] for i in range(0, len(text), size)]


def count_tokens(text: str) -> int:
    """示例用的用量估算：按空白分词计数。"""
    return len(text.split())


@dataclass
class _Session:
    cwd: str
    model: str = MODELS[0]
    cancel: asyncio.Event | None = None  # 进行中的轮次的取消信号；空闲时为 None


class ExampleAgent:
    """示例执行器。一个进程对应一个 ACP 连接，可以有多个会话，每个会话同一时间只跑一个轮次。"""

    def __init__(self) -> None:
        self._conn: Client | None = None
        self._can_write = False
        self._sessions: dict[str, _Session] = {}
        self._scenarios: dict[str, Scenario] = {
            "echo": self._echo,
            "edit-in": self._edit_in,
            "slow": self._slow,
        }

    def on_connect(self, conn: Client) -> None:
        self._conn = conn

    @property
    def conn(self) -> Client:
        if self._conn is None:
            raise RuntimeError("agent is not connected")
        return self._conn

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: ClientCapabilities | None = None,
        client_info: Implementation | None = None,
        **kwargs: Any,
    ) -> InitializeResponse:
        fs = client_capabilities.fs if client_capabilities is not None else None
        self._can_write = bool(fs is not None and fs.write_text_file)
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(
                load_session=False,
                prompt_capabilities=PromptCapabilities(
                    image=False, audio=False, embedded_context=False
                ),
                session_capabilities=SessionCapabilities(close=SessionCloseCapabilities()),
            ),
            auth_methods=[],
            agent_info=Implementation(
                name=AGENT_NAME, title="sn-workbench example agent", version=_version()
            ),
        )

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse:
        if not PurePath(cwd).is_absolute():
            raise RequestError.invalid_params({"cwd": cwd, "details": "cwd must be absolute"})
        session_id = f"example-{uuid.uuid4().hex}"
        session = _Session(cwd=cwd)
        self._sessions[session_id] = session
        return NewSessionResponse(session_id=session_id, config_options=[_model_option(session)])

    async def set_config_option(
        self, config_id: str, session_id: str, value: str | bool, **kwargs: Any
    ) -> SetSessionConfigOptionResponse:
        session = self._session(session_id)
        if config_id != MODEL_CONFIG_ID:
            raise RequestError.invalid_params(
                {"configId": config_id, "details": "unknown config option"}
            )
        if not isinstance(value, str) or value not in MODELS:
            raise RequestError.invalid_params(
                {"configId": config_id, "value": value, "allowed": list(MODELS)}
            )
        session.model = value
        return SetSessionConfigOptionResponse(config_options=[_model_option(session)])

    async def prompt(
        self, session_id: str, prompt: list[PromptBlock], **kwargs: Any
    ) -> PromptResponse:
        session = self._session(session_id)
        if session.cancel is not None:
            raise RequestError.invalid_request(
                {"sessionId": session_id, "details": "a prompt turn is already running"}
            )
        text = prompt_text(prompt)
        name = scenario_of(text)
        run = self._scenarios.get(name)
        if run is None:
            raise RequestError.invalid_params({"scenario": name, "available": list(SCENARIOS)})
        cancel = session.cancel = asyncio.Event()
        try:
            return await run(session_id, session.cwd, text, cancel)
        finally:
            session.cancel = None

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        session = self._sessions.get(session_id)
        if session is not None and session.cancel is not None:
            session.cancel.set()

    async def close_session(self, session_id: str, **kwargs: Any) -> CloseSessionResponse:
        session = self._sessions.pop(session_id, None)
        if session is None:
            raise _unknown_session(session_id)
        if session.cancel is not None:
            session.cancel.set()
        return CloseSessionResponse()

    def _session(self, session_id: str) -> _Session:
        session = self._sessions.get(session_id)
        if session is None:
            raise _unknown_session(session_id)
        return session

    async def _echo(
        self, session_id: str, cwd: str, text: str, cancel: asyncio.Event
    ) -> PromptResponse:
        for chunk in split_chunks(text):
            if cancel.is_set():
                return PromptResponse(stop_reason="cancelled")
            await send_text(self.conn, session_id, chunk)
            await asyncio.sleep(ECHO_DELAY)
        if cancel.is_set():
            return PromptResponse(stop_reason="cancelled")
        tokens = count_tokens(text)
        usage = Usage(input_tokens=tokens, output_tokens=tokens, total_tokens=2 * tokens)
        return PromptResponse(stop_reason="end_turn", usage=usage)

    async def _edit_in(
        self, session_id: str, cwd: str, text: str, cancel: asyncio.Event
    ) -> PromptResponse:
        path = str(PurePath(cwd) / EDIT_FILE)
        if not self._can_write:
            await send_text(
                self.conn, session_id, f"cannot edit {EDIT_FILE}: client has no fs/write_text_file"
            )
            return PromptResponse(stop_reason="end_turn")
        call_id = f"edit-{uuid.uuid4().hex[:12]}"
        tool_call = await start_tool_call(
            self.conn,
            session_id,
            call_id,
            f"Edit {EDIT_FILE}",
            kind="edit",
            locations=[path],
            content=[diff_content(path, EDIT_CONTENT)],
            raw_input={"path": path, "content": EDIT_CONTENT},
        )
        option = await request_permission(self.conn, session_id, tool_call)
        if option is None or cancel.is_set():
            await update_tool_call(self.conn, session_id, call_id, status="failed")
            return PromptResponse(stop_reason="cancelled")
        if not is_allowed(option):
            note = f"permission rejected ({option.kind}); {EDIT_FILE} was not changed"
            await update_tool_call(
                self.conn, session_id, call_id, status="failed", content=[text_content(note)]
            )
            await send_text(self.conn, session_id, note)
            return PromptResponse(stop_reason="end_turn")
        await update_tool_call(self.conn, session_id, call_id, status="in_progress")
        try:
            await self.conn.write_text_file(session_id=session_id, path=path, content=EDIT_CONTENT)
        except RequestError as exc:
            note = f"write failed: {exc} {exc.data or ''}".rstrip()
            await update_tool_call(
                self.conn, session_id, call_id, status="failed", content=[text_content(note)]
            )
            await send_text(self.conn, session_id, note)
            return PromptResponse(stop_reason="end_turn")
        await update_tool_call(
            self.conn, session_id, call_id, status="completed", raw_output={"path": path}
        )
        await send_text(self.conn, session_id, f"wrote {path}")
        return PromptResponse(stop_reason="end_turn")

    async def _slow(
        self, session_id: str, cwd: str, text: str, cancel: asyncio.Event
    ) -> PromptResponse:
        ticks = round(SLOW_SECONDS / SLOW_INTERVAL)
        for i in range(1, ticks + 1):
            await send_text(self.conn, session_id, f"slow {i}/{ticks}\n")
            if await _cancelled_within(cancel, SLOW_INTERVAL):
                return PromptResponse(stop_reason="cancelled")
        return PromptResponse(stop_reason="end_turn")


def _model_option(session: _Session) -> SessionConfigOptionSelect:
    return SessionConfigOptionSelect(
        id=MODEL_CONFIG_ID,
        name="Model",
        category="model",
        current_value=session.model,
        options=[SessionConfigSelectOption(value=m, name=m) for m in MODELS],
    )


def _unknown_session(session_id: str) -> RequestError:
    return RequestError.invalid_params({"sessionId": session_id, "details": "unknown session"})


async def _cancelled_within(cancel: asyncio.Event, seconds: float) -> bool:
    """等最多 seconds 秒；期间收到取消就返回 True。"""
    try:
        async with asyncio.timeout(seconds):
            await cancel.wait()
    except TimeoutError:
        return False
    return True


def _version() -> str:
    try:
        return version(AGENT_NAME)
    except PackageNotFoundError:
        return "0.0.0"
