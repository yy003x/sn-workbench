"""在 stdin/stdout 上运行 ACP agent。"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol, cast

import acp
from acp import Client
from acp.schema import InitializeResponse, NewSessionResponse, PromptResponse

from .helpers import PromptBlock


class AgentLike(Protocol):
    """run_stdio 要求 agent 至少实现的方法。

    其他 ACP 方法（session/close、session/set_config_option、session/load 等）按需实现，
    参数与 acp.Agent 的同名方法一致。SDK 只路由 agent 上真实存在的方法，没有实现的
    回复 Method not found。所以不要继承 acp.Agent：继承会带上返回 None 的空实现，
    让不支持的方法（例如 session/load）看起来成功了。

    SDK 总是按关键字传参，并把请求的 _meta 展开进 kwargs，所以每个方法都要收 **kwargs。
    """

    def on_connect(self, conn: Client) -> None:
        """连接建立时调用一次。conn 用来发 session/update、审批请求和 fs 调用。"""
        ...

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse: ...

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse: ...

    async def prompt(
        self, session_id: str, prompt: list[PromptBlock], **kwargs: Any
    ) -> PromptResponse: ...

    async def cancel(self, session_id: str, **kwargs: Any) -> None: ...


def run_stdio(agent: AgentLike) -> None:
    """在 stdin/stdout 上运行 agent（封装 acp.run_agent），直到对端关闭 stdin 才返回。

    stdout 只用来传 ACP 消息，日志一律写 stderr。stdin 关闭时，还在进行的轮次会被取消，
    然后函数正常返回；Ctrl-C 时以 130 退出。
    """
    try:
        asyncio.run(acp.run_agent(cast(acp.Agent, agent)))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
