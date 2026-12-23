"""会话更新和审批请求的辅助函数。

与 TypeScript kit 一一对应：send_text ↔ sendText、send_thought ↔ sendThought、
start_tool_call ↔ startToolCall、update_tool_call ↔ updateToolCall、send_plan ↔ sendPlan、
request_permission ↔ requestPermission。

发送类函数的前两个参数都是 on_connect 收到的连接（acp.Client）和会话 ID。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from acp import Client, RequestError
from acp.schema import (
    AgentMessageChunk,
    AgentPlanUpdate,
    AgentThoughtChunk,
    AllowedOutcome,
    AudioContentBlock,
    ContentToolCallContent,
    EmbeddedResourceContentBlock,
    FileEditToolCallContent,
    ImageContentBlock,
    PermissionOption,
    PermissionOptionKind,
    PlanEntry,
    PlanEntryPriority,
    PlanEntryStatus,
    ResourceContentBlock,
    TerminalToolCallContent,
    TextContentBlock,
    ToolCallContentSession,
    ToolCallLocation,
    ToolCallProgress,
    ToolCallStart,
    ToolCallStatus,
    ToolCallUpdate,
    ToolKind,
)

type PromptBlock = (
    TextContentBlock
    | ImageContentBlock
    | AudioContentBlock
    | ResourceContentBlock
    | EmbeddedResourceContentBlock
)
"""session/prompt 里的一个内容块。"""

type ToolCallContent = (
    ContentToolCallContent
    | FileEditToolCallContent
    | TerminalToolCallContent
    | ToolCallContentSession
)
"""工具调用里的一段内容。"""

ALLOW_KINDS: frozenset[PermissionOptionKind] = frozenset({"allow_once", "allow_always"})


def prompt_text(prompt: Iterable[PromptBlock]) -> str:
    """把 prompt 里的文本块用换行拼起来；图片、音频、资源等非文本块忽略。"""
    return "\n".join(block.text for block in prompt if isinstance(block, TextContentBlock))


async def send_text(conn: Client, session_id: str, text: str) -> None:
    """发送一个消息片段（agent_message_chunk）。"""
    update = AgentMessageChunk(content=TextContentBlock(text=text))
    await conn.session_update(session_id=session_id, update=update)


async def send_thought(conn: Client, session_id: str, text: str) -> None:
    """发送一个思考片段（agent_thought_chunk）。"""
    update = AgentThoughtChunk(content=TextContentBlock(text=text))
    await conn.session_update(session_id=session_id, update=update)


def text_content(text: str) -> ContentToolCallContent:
    """工具调用里的一段文本。"""
    return ContentToolCallContent(content=TextContentBlock(text=text))


def diff_content(path: str, new_text: str, old_text: str | None = None) -> FileEditToolCallContent:
    """工具调用里的一处文件改动；path 为绝对路径，old_text 为 None 表示新文件。"""
    return FileEditToolCallContent(path=path, new_text=new_text, old_text=old_text)


async def start_tool_call(
    conn: Client,
    session_id: str,
    tool_call_id: str,
    title: str,
    *,
    kind: ToolKind = "other",
    status: ToolCallStatus = "pending",
    locations: Sequence[str] = (),
    content: Sequence[ToolCallContent] = (),
    raw_input: Any = None,
) -> ToolCallUpdate:
    """发送 tool_call，并返回描述同一个工具调用的 ToolCallUpdate，可直接交给 request_permission。

    locations 是受影响文件的绝对路径。服务层按审批请求里的 kind 和 locations 做权限决定，
    所以返回值带上了全部字段。
    """
    where = [ToolCallLocation(path=path) for path in locations] or None
    body = list(content) or None
    await conn.session_update(
        session_id=session_id,
        update=ToolCallStart(
            tool_call_id=tool_call_id,
            title=title,
            kind=kind,
            status=status,
            locations=where,
            content=body,
            raw_input=raw_input,
        ),
    )
    return ToolCallUpdate(
        tool_call_id=tool_call_id,
        title=title,
        kind=kind,
        status=status,
        locations=where,
        content=body,
        raw_input=raw_input,
    )


async def update_tool_call(
    conn: Client,
    session_id: str,
    tool_call_id: str,
    *,
    status: ToolCallStatus | None = None,
    title: str | None = None,
    kind: ToolKind | None = None,
    locations: Sequence[str] | None = None,
    content: Sequence[ToolCallContent] | None = None,
    raw_output: Any = None,
) -> None:
    """发送 tool_call_update。只带传入的字段，没传的字段保持不变。"""
    await conn.session_update(
        session_id=session_id,
        update=ToolCallProgress(
            tool_call_id=tool_call_id,
            status=status,
            title=title,
            kind=kind,
            locations=None if locations is None else [ToolCallLocation(path=p) for p in locations],
            content=None if content is None else list(content),
            raw_output=raw_output,
        ),
    )


def plan_entry(
    content: str,
    *,
    status: PlanEntryStatus = "pending",
    priority: PlanEntryPriority = "medium",
) -> PlanEntry:
    """plan 里的一条。"""
    return PlanEntry(content=content, status=status, priority=priority)


async def send_plan(conn: Client, session_id: str, entries: Iterable[PlanEntry]) -> None:
    """发送完整的 plan。客户端每次都整体替换，所以要带上全部条目。"""
    await conn.session_update(session_id=session_id, update=AgentPlanUpdate(entries=list(entries)))


def permission_options() -> list[PermissionOption]:
    """四个标准审批选项，与 TypeScript kit 的 DEFAULT_PERMISSION_OPTIONS 相同。

    kind 依次为 allow_once、allow_always、reject_once、reject_always，
    option_id 是 kind 的连字符写法（allow-once 等）。服务层按 kind 选择选项。
    """
    return [
        PermissionOption(option_id="allow-once", name="Allow once", kind="allow_once"),
        PermissionOption(option_id="allow-always", name="Always allow", kind="allow_always"),
        PermissionOption(option_id="reject-once", name="Reject", kind="reject_once"),
        PermissionOption(option_id="reject-always", name="Always reject", kind="reject_always"),
    ]


async def request_permission(
    conn: Client,
    session_id: str,
    tool_call: ToolCallUpdate,
    options: Sequence[PermissionOption] | None = None,
) -> PermissionOption | None:
    """发起 session/request_permission，返回客户端选中的选项。

    options 默认是 permission_options() 的四个选项。客户端回复 cancelled 时返回 None：
    这表示这一轮正在被取消，调用方应尽快以 stopReason cancelled 结束。
    """
    offered = list(options) if options is not None else permission_options()
    response = await conn.request_permission(
        session_id=session_id, tool_call=tool_call, options=offered
    )
    outcome = response.outcome
    if not isinstance(outcome, AllowedOutcome):
        return None
    for option in offered:
        if option.option_id == outcome.option_id:
            return option
    raise RequestError.invalid_params(
        {"optionId": outcome.option_id, "details": "selected option was not offered"}
    )


def is_allowed(option: PermissionOption | None) -> bool:
    """选中的选项是否表示允许（allow_once 或 allow_always）。"""
    return option is not None and option.kind in ALLOW_KINDS
