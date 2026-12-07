import asyncio
import hashlib
import json
import re
from contextvars import ContextVar

from acp import schema

from apps.workspace.redaction import redact_text


PREVIEW_BYTES = 16 * 1024


def text_permission_scope(content):
    # Codex 的部分版本仅在 ACP 文本块内描述网络开关、读写路径。
    for block in content or []:
        item = block.get("content") if isinstance(block, dict) else None
        if isinstance(item, dict) and item.get("type") == "text" and re.search(
            r"(?is)\b(network|read|write|file[_ -]?system)\b.{0,160}(?:\b(true|false|enabled|disabled|on|off)\b|[/\\])",
            str(item.get("text", "")),
        ):
            return True
    return False


class AdapterClient:
    def __init__(self, control):
        self.control = control
        self.session = None
        self.last_progress = None
        self.failure_hint = None
        self.calls = {}
        self.responding = {}
        self.request = ContextVar("acp_permission_request", default=None)

    def observe(self, event):
        msg = event.message
        if event.direction == "outgoing":
            if "result" in msg and (key := self.responding.pop(msg.get("id"), None)):
                # SDK 在向子进程的管道写入并 drain 成功后才发出此事件。
                self.control.returned(key)
            return
        # SDK 在读循环内同步通知 observer，再创建继承此上下文的请求协程。
        self.request.set(msg if msg.get("method") == "session/request_permission" else None)
        params = msg.get("params") or {}
        if msg.get("method") != "session/update" or params.get("sessionId") != self.session:
            return
        update = params.get("update", {})
        if update.get("sessionUpdate") in ("tool_call", "tool_call_update"):
            key = update.get("toolCallId")
            call = {**(self.calls.get(key) or {}), **update}
            self.calls[key] = call if len(json.dumps(call)) <= PREVIEW_BYTES * 6 else {"incomplete": True}
            if len(self.calls) > 32:
                del self.calls[next(iter(self.calls))]

    async def auth_status_update(self, state, **kwargs):
        if state == "unauthenticated":
            self.failure_hint = "适配器需要登录"

    async def session_update(self, session_id, update, **kwargs):
        if session_id != self.session:
            return
        kind = update.session_update
        if kind in ("tool_call", "tool_call_update"):
            message = "工具操作 · " + str(getattr(update, "kind", None) or "tool") + " · " + str(getattr(update, "status", None) or "pending")
        elif kind == "plan":
            message = "执行计划\n" + "\n".join(f"{e.status} · {e.content[:160]}" for e in update.entries[:8])
        elif kind == "agent_message_chunk":
            message = "执行器正在回复"
            chunk = getattr(update.content, "text", "").lower()
            if "model is not supported" in chunk or "model is not available" in chunk:
                self.failure_hint = "所选模型对当前适配器账号不可用"
            elif "not logged in" in chunk or "authentication failed" in chunk:
                self.failure_hint = "适配器登录失效"
        else:
            return
        if self.last_progress != message:
            self.control.progress(message)
            self.last_progress = message

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        raw = self.request.get()
        if session_id != self.session or not raw:
            return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome="cancelled"))
        params = raw["params"]
        tool_id = tool_call.tool_call_id
        call = {**self.calls.get(tool_id, {}), **params["toolCall"]}
        # 使用线上原始 JSON，避免 SDK 忽略未知字段后让两端看到不同的授权范围。
        full = json.dumps({**params, "toolCall": call}, ensure_ascii=False, indent=2, allow_nan=False)
        preview, hidden = redact_text(full)
        raw_ids = [o.get("optionId") for o in params.get("options", []) if isinstance(o, dict)]
        complete = (not hidden and len(full.encode()) <= PREVIEW_BYTES and not call.get("incomplete")
                    and all(isinstance(i, str) for i in raw_ids) and len(set(raw_ids)) == len(raw_ids)
                    and any(call.get(k) for k in ("rawInput", "locations", "content")))
        if call.get("name") == "request_permissions" or call.get("title") == "Additional sandbox permissions":
            details = call.get("rawInput")
            complete = complete and bool(isinstance(details, dict) and details.get("permissions")
                                         or text_permission_scope(call.get("content")))
        choices = []
        for o in options:
            if o.kind == "reject_once" or (complete and o.kind == "allow_once"):
                if len(o.option_id) <= 128 and len(o.name) <= 160 and not redact_text(o.option_id + " " + o.name)[1]:
                    choices.append({"optionId": o.option_id, "name": o.name, "kind": o.kind})
        if not complete or len(choices) > 32 or len({o["optionId"] for o in choices}) != len(choices):
            preview = "权限种类和目标无法完整安全地展示，此请求只能拒绝。"
            choices = [o for o in choices if o["kind"] == "reject_once"][:1]
        key = self.control.ask(preview, choices, adapter_id=raw["id"], tool_id=tool_id,
                               fingerprint=hashlib.sha256(full.encode()).hexdigest())
        if not choices:
            self.control.deny_unavailable(key)
        while (answer := self.control.take_answer(key)) is None:
            await asyncio.sleep(0.25)
        option = answer["answer"]
        self.responding[raw["id"]] = key
        outcome = (schema.AllowedOutcome(outcome="selected", option_id=option) if option is not None
                   else schema.DeniedOutcome(outcome="cancelled"))
        return schema.RequestPermissionResponse(outcome=outcome)
