"""kit 端到端测试用的最小 agent，由 test_kit.py 用当前解释器启动。

每个 prompt 的文本是工作区里的一个相对路径。agent 依次发出思考片段、plan、read 类工具调用，
申请审批；被允许后经客户端的 fs/read_text_file 读取该文件的第 2 行，用消息片段发回。
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Any

from acp import PROTOCOL_VERSION, Client
from acp.schema import AgentCapabilities, InitializeResponse, NewSessionResponse, PromptResponse
from snw_agent_kit import (
    PromptBlock,
    is_allowed,
    plan_entry,
    prompt_text,
    request_permission,
    run_stdio,
    send_plan,
    send_text,
    send_thought,
    start_tool_call,
    text_content,
    update_tool_call,
)


class KitAgent:
    def __init__(self) -> None:
        self._conn: Client | None = None
        self._cwd: dict[str, str] = {}

    def on_connect(self, conn: Client) -> None:
        self._conn = conn

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(load_session=False),
        )

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse:
        session_id = f"kit-{len(self._cwd) + 1}"
        self._cwd[session_id] = cwd
        return NewSessionResponse(session_id=session_id)

    async def prompt(
        self, session_id: str, prompt: list[PromptBlock], **kwargs: Any
    ) -> PromptResponse:
        conn = self._conn
        if conn is None:
            raise RuntimeError("agent is not connected")
        path = str(PurePath(self._cwd[session_id]) / prompt_text(prompt))
        await send_thought(conn, session_id, "planning")
        await send_plan(conn, session_id, [plan_entry("read the file", status="in_progress")])
        tool_call = await start_tool_call(
            conn, session_id, "read-1", "Read file", kind="read", locations=[path]
        )
        option = await request_permission(conn, session_id, tool_call)
        if not is_allowed(option):
            await update_tool_call(conn, session_id, "read-1", status="failed")
            await send_text(conn, session_id, "denied")
            return PromptResponse(stop_reason="end_turn")
        response = await conn.read_text_file(session_id=session_id, path=path, line=2, limit=1)
        await update_tool_call(
            conn,
            session_id,
            "read-1",
            status="completed",
            content=[text_content(response.content)],
        )
        await send_text(conn, session_id, response.content)
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        return None


if __name__ == "__main__":
    run_stdio(KitAgent())
