import asyncio
import sys
from pathlib import Path
from typing import Any, cast

import acp
import pytest
import snw_agent_kit
from acp import Client, RequestError
from acp.schema import (
    AgentMessageChunk,
    AllowedOutcome,
    DeniedOutcome,
    ImageContentBlock,
    PermissionOption,
    PermissionOptionKind,
    RequestPermissionRequest,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallUpdate,
)
from pydantic import BaseModel
from snw_agent_kit import (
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
    testkit,
    text_content,
    update_tool_call,
)

KIT_AGENT = Path(__file__).with_name("kit_agent.py")


class FakeConn:
    """只记录调用的假连接，用来检查辅助函数发出的内容。"""

    def __init__(self, outcome: AllowedOutcome | DeniedOutcome | None = None) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.asked: list[RequestPermissionRequest] = []
        self.outcome = outcome or DeniedOutcome()

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.sent.append((session_id, update))

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        self.asked.append(
            RequestPermissionRequest(session_id=session_id, tool_call=tool_call, options=options)
        )
        return RequestPermissionResponse(outcome=self.outcome)

    @property
    def client(self) -> Client:
        return cast(Client, self)


def wire(model: BaseModel) -> dict[str, Any]:
    """模型在线上的 JSON 形态。"""
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


def test_protocol_version() -> None:
    assert snw_agent_kit.ACP_PROTOCOL_VERSION == acp.PROTOCOL_VERSION == 1


def test_prompt_text_joins_text_blocks() -> None:
    blocks = [
        TextContentBlock(text="scenario:slow"),
        ImageContentBlock(data="", mime_type="image/png"),
        TextContentBlock(text="rest"),
    ]
    assert prompt_text(blocks) == "scenario:slow\nrest"
    assert prompt_text([]) == ""


async def test_send_text_and_thought() -> None:
    conn = FakeConn()
    await send_text(conn.client, "s1", "hi")
    await send_thought(conn.client, "s1", "hmm")
    assert [(sid, wire(u)) for sid, u in conn.sent] == [
        ("s1", {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi"}}),
        (
            "s1",
            {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "hmm"}},
        ),
    ]


async def test_start_tool_call_returns_permission_ready_update() -> None:
    conn = FakeConn()
    tool_call = await start_tool_call(
        conn.client,
        "s1",
        "t1",
        "Edit a.txt",
        kind="edit",
        locations=["/w/a.txt"],
        content=[diff_content("/w/a.txt", "new\n")],
        raw_input={"path": "/w/a.txt"},
    )
    fields = {
        "toolCallId": "t1",
        "title": "Edit a.txt",
        "kind": "edit",
        "status": "pending",
        "locations": [{"path": "/w/a.txt"}],
        "content": [{"type": "diff", "path": "/w/a.txt", "newText": "new\n"}],
        "rawInput": {"path": "/w/a.txt"},
    }
    [(sid, start)] = conn.sent
    assert sid == "s1"
    assert wire(start) == {"sessionUpdate": "tool_call", **fields}
    assert wire(tool_call) == fields


async def test_update_tool_call_sends_only_given_fields() -> None:
    conn = FakeConn()
    await update_tool_call(conn.client, "s1", "t1", status="completed")
    await update_tool_call(
        conn.client, "s1", "t1", status="failed", content=[text_content("no")], locations=[]
    )
    assert [wire(u) for _, u in conn.sent] == [
        {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "status": "completed"},
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "t1",
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "no"}}],
            "locations": [],
        },
    ]


async def test_send_plan() -> None:
    conn = FakeConn()
    await send_plan(conn.client, "s1", [plan_entry("a", status="completed"), plan_entry("b")])
    [(_, update)] = conn.sent
    assert wire(update) == {
        "sessionUpdate": "plan",
        "entries": [
            {"content": "a", "status": "completed", "priority": "medium"},
            {"content": "b", "status": "pending", "priority": "medium"},
        ],
    }


async def test_request_permission_returns_selected_option() -> None:
    tool_call = ToolCallUpdate(tool_call_id="t1", kind="edit")
    allowed = FakeConn(AllowedOutcome(option_id="allow-always"))
    option = await request_permission(allowed.client, "s1", tool_call)
    assert option is not None and option.kind == "allow_always" and is_allowed(option)
    [asked] = allowed.asked
    assert [(o.option_id, o.kind) for o in asked.options] == [
        ("allow-once", "allow_once"),
        ("allow-always", "allow_always"),
        ("reject-once", "reject_once"),
        ("reject-always", "reject_always"),
    ]

    rejected = FakeConn(AllowedOutcome(option_id="reject-once"))
    option = await request_permission(rejected.client, "s1", tool_call)
    assert option is not None and option.kind == "reject_once" and not is_allowed(option)

    cancelled = FakeConn(DeniedOutcome())
    assert await request_permission(cancelled.client, "s1", tool_call) is None
    assert not is_allowed(None)

    bogus = FakeConn(AllowedOutcome(option_id="nope"))
    with pytest.raises(RequestError) as err:
        await request_permission(bogus.client, "s1", tool_call)
    assert err.value.code == -32602


def test_permission_options_are_fresh_copies() -> None:
    first = permission_options()
    first[0].name = "changed"
    assert permission_options()[0].name == "Allow once"


async def test_testkit_fs_inside_root(tmp_path: Path) -> None:
    client = testkit.RecordingClient(on_permission=None, fs_root=tmp_path)
    target = tmp_path / "sub" / "a.txt"
    await client.write_text_file("s1", str(target), "1\n2\n3\n")
    assert target.read_text() == "1\n2\n3\n"
    assert (await client.read_text_file("s1", str(target), line=2, limit=1)).content == "2\n"
    assert (await client.read_text_file("s1", str(target), line=2)).content == "2\n3\n"
    assert (await client.read_text_file("s1", str(target))).content == "1\n2\n3\n"
    assert [(c.method, c.content, c.error) for c in client.fs_calls] == [
        ("write", "1\n2\n3\n", None),
        ("read", "2\n", None),
        ("read", "2\n3\n", None),
        ("read", "1\n2\n3\n", None),
    ]


async def test_testkit_fs_rejects_paths_outside_root(tmp_path: Path) -> None:
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside)
    client = testkit.RecordingClient(on_permission=None, fs_root=root)
    paths = [
        str(outside / "x.txt"),
        str(root / ".." / "outside" / "x.txt"),
        str(root / "link" / "x.txt"),
        "relative.txt",
    ]
    for path in paths:
        with pytest.raises(RequestError) as err:
            await client.write_text_file("s1", path, "x")
        assert err.value.code == -32602, path
        with pytest.raises(RequestError):
            await client.read_text_file("s1", path)
    assert not (outside / "x.txt").exists()
    assert len(client.fs_calls) == 2 * len(paths)
    assert all(c.error is not None for c in client.fs_calls)


async def test_testkit_fs_missing_file_and_disabled_fs(tmp_path: Path) -> None:
    client = testkit.RecordingClient(on_permission=None, fs_root=tmp_path)
    with pytest.raises(RequestError) as err:
        await client.read_text_file("s1", str(tmp_path / "missing.txt"))
    assert err.value.code == -32002
    disabled = testkit.RecordingClient(on_permission=None, fs_root=None)
    with pytest.raises(RequestError):
        await disabled.write_text_file("s1", str(tmp_path / "a.txt"), "x")
    assert not (tmp_path / "a.txt").exists()


async def test_testkit_permission_answers() -> None:
    tool_call = ToolCallUpdate(tool_call_id="t1", kind="edit")
    options = permission_options()

    picker = testkit.RecordingClient(on_permission=testkit.pick("reject_once"), fs_root=None)
    outcome = (await picker.request_permission("s1", tool_call, options)).outcome
    assert isinstance(outcome, AllowedOutcome) and outcome.option_id == "reject-once"

    async def later(request: RequestPermissionRequest) -> str | None:
        await asyncio.sleep(0)
        return request.options[1].option_id

    deferred = testkit.RecordingClient(on_permission=later, fs_root=None)
    outcome = (await deferred.request_permission("s1", tool_call, options)).outcome
    assert isinstance(outcome, AllowedOutcome) and outcome.option_id == "allow-always"

    default = testkit.RecordingClient(on_permission=None, fs_root=None)
    outcome = (await default.request_permission("s1", tool_call, options)).outcome
    assert isinstance(outcome, DeniedOutcome)
    assert [(p.answered, p.option_id) for p in default.permissions] == [(True, None)]


async def test_testkit_cancel_pending_answers_cancelled() -> None:
    gate = asyncio.Event()

    async def wait_for_gate(request: RequestPermissionRequest) -> str | None:
        await gate.wait()
        return "allow_once"

    client = testkit.RecordingClient(on_permission=wait_for_gate, fs_root=None)
    tool_call = ToolCallUpdate(tool_call_id="t1", kind="edit")
    ask = asyncio.create_task(client.request_permission("s1", tool_call, permission_options()))
    async with asyncio.timeout(5):
        while not client.permissions:
            client.changed.clear()
            await client.changed.wait()
    assert not client.permissions[0].answered
    client.cancel_pending("other-session")
    client.cancel_pending("s1")
    response = await asyncio.wait_for(ask, 5)
    assert isinstance(response.outcome, DeniedOutcome)
    assert (client.permissions[0].answered, client.permissions[0].option_id) == (True, None)


@pytest.mark.parametrize(("kind", "message"), [("allow_once", "two\n"), ("reject_once", "denied")])
async def test_run_stdio_and_helpers_end_to_end(
    tmp_path: Path, kind: PermissionOptionKind, message: str
) -> None:
    notes = tmp_path / "notes.txt"
    notes.write_text("one\ntwo\nthree\n")
    async with testkit.spawn(
        sys.executable, str(KIT_AGENT), cwd=tmp_path, on_permission=testkit.pick(kind)
    ) as agent:
        init = await agent.initialize()
        session = await agent.new_session(tmp_path)
        result = await agent.prompt(session.session_id, "notes.txt")
    assert init.protocol_version == 1
    assert result.stop_reason == "end_turn"
    updates = agent.updates_for(session.session_id)
    assert [u.session_update for u in updates] == [
        "agent_thought_chunk",
        "plan",
        "tool_call",
        "tool_call_update",
        "agent_message_chunk",
    ]
    assert isinstance(updates[-1], AgentMessageChunk)
    assert agent.message_text(session.session_id) == message
    [permission] = agent.permissions
    assert permission.request.tool_call.kind == "read"
    assert [loc.path for loc in permission.request.tool_call.locations or []] == [
        str(tmp_path / "notes.txt")
    ]
    assert permission.option_id == kind.replace("_", "-")
    expected_reads = [("read", str(notes), "two\n")] if kind == "allow_once" else []
    assert [(c.method, c.path, c.content) for c in agent.fs_calls] == expected_reads
    assert agent.process.returncode == 0, agent.stderr


async def test_testkit_fs_restriction_applies_on_the_wire(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "secret.txt").write_text("a\nb\n")
    async with testkit.spawn(
        sys.executable, str(KIT_AGENT), cwd=root, on_permission=testkit.pick("allow_once")
    ) as agent:
        await agent.initialize()
        session = await agent.new_session(root)
        with pytest.raises(RequestError):
            await agent.prompt(session.session_id, "../secret.txt")
    [call] = agent.fs_calls
    assert call.method == "read" and call.error is not None and call.error.code == -32602
