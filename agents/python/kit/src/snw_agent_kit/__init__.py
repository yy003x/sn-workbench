"""sn-workbench 执行层的 Python 公共库。

- run_stdio：在 stdin/stdout 上运行一个 ACP agent，直到对端关闭 stdin；
- 辅助函数：消息和思考片段、工具调用的开始和更新、plan、审批请求，与 TypeScript kit 一一对应；
- testkit：启动 agent 子进程并用会记录的客户端驱动它；
  测试时用 `from snw_agent_kit import testkit` 导入。

ACP 升级时，Python 这一侧只改本包。
"""

from acp import PROTOCOL_VERSION as ACP_PROTOCOL_VERSION

from .helpers import (
    ALLOW_KINDS,
    PromptBlock,
    ToolCallContent,
    diff_content,
    is_allowed,
    permission_options,
    plan_entry,
    prompt_text,
    request_permission,
    send_plan,
    send_text,
    send_thought,
    start_tool_call,
    text_content,
    update_tool_call,
)
from .stdio import AgentLike, run_stdio

__all__ = [
    "ACP_PROTOCOL_VERSION",
    "ALLOW_KINDS",
    "AgentLike",
    "PromptBlock",
    "ToolCallContent",
    "diff_content",
    "is_allowed",
    "permission_options",
    "plan_entry",
    "prompt_text",
    "request_permission",
    "run_stdio",
    "send_plan",
    "send_text",
    "send_thought",
    "start_tool_call",
    "text_content",
    "update_tool_call",
]
