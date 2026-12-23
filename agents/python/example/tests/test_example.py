"""用 kit 的 testkit 启动安装好的 snw-example-agent 命令，逐个场景检查。"""

import asyncio
import sys
import time
from pathlib import Path

import pytest
from acp import RequestError
from acp.schema import (
    AgentMessageChunk,
    PermissionOptionKind,
    ToolCallProgress,
    ToolCallStart,
    Usage,
)
from snw_agent_kit import testkit
from snw_example_agent.agent import EDIT_CONTENT, EDIT_FILE, scenario_of, split_chunks

AGENT = Path(sys.executable).with_name("snw-example-agent")


@pytest.fixture
def command() -> Path:
    if not AGENT.exists():
        pytest.fail(f"{AGENT} 不存在，先在 agents/python 运行 uv sync --all-packages --locked")
    return AGENT


def statuses(agent: testkit.AgentProcess, session_id: str) -> list[str | None]:
    return [
        u.status
        for u in agent.updates_for(session_id)
        if isinstance(u, ToolCallStart | ToolCallProgress)
    ]


def test_scenario_of() -> None:
    assert scenario_of("scenario:slow\nrest") == "slow"
    assert scenario_of("  scenario: edit-in  ") == "edit-in"
    assert scenario_of("hello") == "echo"
    assert scenario_of("") == "echo"


def test_split_chunks() -> None:
    assert split_chunks("") == []
    assert split_chunks("hi") == ["h", "i"]
    text = "hello sn workbench"
    chunks = split_chunks(text)
    assert 1 < len(chunks) <= 4
    assert "".join(chunks) == text


async def test_initialize_and_new_session(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        init = await agent.initialize()
        session = await agent.new_session(tmp_path)
    assert init.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "protocolVersion": 1,
        "agentCapabilities": {
            "loadSession": False,
            "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False},
            "mcpCapabilities": {"http": False, "sse": False, "acp": False},
            "sessionCapabilities": {"close": {}},
            "auth": {},
        },
        "authMethods": [],
        "agentInfo": {
            "name": "snw-example-agent",
            "title": "sn-workbench example agent",
            "version": "0.1.0",
        },
    }
    assert session.session_id
    assert session.modes is None
    assert [
        o.model_dump(mode="json", by_alias=True, exclude_none=True)
        for o in session.config_options or []
    ] == [
        {
            "id": "model",
            "name": "Model",
            "category": "model",
            "type": "select",
            "currentValue": "example-small",
            "options": [{"value": "example-small", "name": "example-small"}],
        }
    ]


async def test_set_config_option(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        conn = agent.connection
        result = await conn.set_config_option(
            config_id="model", session_id=session_id, value="example-small"
        )
        assert [o.id for o in result.config_options] == ["model"]
        for config_id, value in [("model", "example-large"), ("effort", "high"), ("model", True)]:
            with pytest.raises(RequestError) as err:
                await conn.set_config_option(
                    config_id=config_id, session_id=session_id, value=value
                )
            assert err.value.code == -32602


async def test_load_resume_and_modes_are_not_supported(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        conn = agent.connection
        calls = [
            lambda: conn.load_session(cwd=str(tmp_path), session_id=session_id),
            lambda: conn.resume_session(cwd=str(tmp_path), session_id=session_id),
            lambda: conn.set_session_mode(session_id=session_id, mode_id="plan"),
        ]
        for call in calls:
            with pytest.raises(RequestError) as err:
                await call()
            assert err.value.code == -32601


@pytest.mark.parametrize(
    ("text", "tokens"),
    [("hello from the sn workbench tests", 6), ("scenario:echo\nsecond line", 3)],
)
async def test_echo(command: Path, tmp_path: Path, text: str, tokens: int) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, text)
    chunks = [u for u in agent.updates_for(session_id) if isinstance(u, AgentMessageChunk)]
    assert result.stop_reason == "end_turn"
    assert len(chunks) > 1
    assert agent.message_text(session_id) == text
    assert result.usage == Usage(input_tokens=tokens, output_tokens=tokens, total_tokens=2 * tokens)
    assert agent.permissions == [] and agent.fs_calls == []


@pytest.mark.parametrize("kind", ["allow_once", "allow_always"])
async def test_edit_in_allowed(command: Path, tmp_path: Path, kind: PermissionOptionKind) -> None:
    target = tmp_path / EDIT_FILE
    async with testkit.spawn(command, cwd=tmp_path, on_permission=testkit.pick(kind)) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, "scenario:edit-in")
    assert result.stop_reason == "end_turn"
    assert target.read_text() == EDIT_CONTENT
    [permission] = agent.permissions
    tool_call = permission.request.tool_call
    assert tool_call.kind == "edit"
    assert [loc.path for loc in tool_call.locations or []] == [str(target)]
    assert Path((tool_call.locations or [])[0].path).is_absolute()
    assert [(o.option_id, o.kind) for o in permission.request.options] == [
        ("allow-once", "allow_once"),
        ("allow-always", "allow_always"),
        ("reject-once", "reject_once"),
        ("reject-always", "reject_always"),
    ]
    assert permission.option_id == kind.replace("_", "-")
    assert [(c.method, c.path, c.content, c.error) for c in agent.fs_calls] == [
        ("write", str(target), EDIT_CONTENT, None)
    ]
    assert statuses(agent, session_id) == ["pending", "in_progress", "completed"]
    assert agent.message_text(session_id) == f"wrote {target}"


@pytest.mark.parametrize("kind", ["reject_once", "reject_always"])
async def test_edit_in_rejected(command: Path, tmp_path: Path, kind: PermissionOptionKind) -> None:
    async with testkit.spawn(command, cwd=tmp_path, on_permission=testkit.pick(kind)) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, "scenario:edit-in")
    assert result.stop_reason == "end_turn"
    assert "rejected" in agent.message_text(session_id)
    assert not (tmp_path / EDIT_FILE).exists()
    assert agent.fs_calls == []
    assert [p.option_id for p in agent.permissions] == [kind.replace("_", "-")]
    assert statuses(agent, session_id) == ["pending", "failed"]


async def test_edit_in_write_refused_by_client(command: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    allow = testkit.pick("allow_once")
    # fs 根目录不含会话工作区，客户端拒绝写入；agent 报告失败并正常结束这一轮。
    async with testkit.spawn(command, cwd=tmp_path, on_permission=allow, fs_root=other) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, "scenario:edit-in")
    assert result.stop_reason == "end_turn"
    assert agent.message_text(session_id).startswith("write failed")
    assert not (tmp_path / EDIT_FILE).exists()
    assert statuses(agent, session_id) == ["pending", "in_progress", "failed"]


async def test_edit_in_needs_client_fs_write(command: Path, tmp_path: Path) -> None:
    # 不给 cwd 和 fs_root：客户端不声明 fs 能力，agent 不申请审批，只说明原因。
    async with testkit.spawn(command, on_permission=testkit.pick("allow_once")) as agent:
        init = await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, "scenario:edit-in")
    assert init.protocol_version == 1
    assert result.stop_reason == "end_turn"
    assert "fs/write_text_file" in agent.message_text(session_id)
    assert agent.permissions == [] and agent.fs_calls == []


async def test_edit_in_permission_answered_cancelled(command: Path, tmp_path: Path) -> None:
    # 客户端对审批回复 cancelled（没有对应选项时服务层也这样回复）：这一轮以 cancelled 结束。
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        result = await agent.prompt(session_id, "scenario:edit-in")
    assert result.stop_reason == "cancelled"
    assert [(p.answered, p.option_id) for p in agent.permissions] == [(True, None)]
    assert not (tmp_path / EDIT_FILE).exists()
    assert statuses(agent, session_id) == ["pending", "failed"]


async def test_edit_in_cancelled_while_awaiting_permission(command: Path, tmp_path: Path) -> None:
    never = asyncio.Event()

    async def wait_forever(request: object) -> str | None:
        await never.wait()
        return "allow_once"

    async with testkit.spawn(command, cwd=tmp_path, on_permission=wait_forever) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        turn = asyncio.create_task(agent.prompt(session_id, "scenario:edit-in"))
        await agent.wait_until(lambda: len(agent.permissions) == 1)
        await agent.cancel(session_id)
        result = await asyncio.wait_for(turn, 5)
    assert result.stop_reason == "cancelled"
    assert [(p.answered, p.option_id) for p in agent.permissions] == [(True, None)]
    assert not (tmp_path / EDIT_FILE).exists()
    assert agent.fs_calls == []
    assert statuses(agent, session_id) == ["pending", "failed"]


async def test_slow_cancel(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        turn = asyncio.create_task(agent.prompt(session_id, "scenario:slow"))
        await agent.wait_until(lambda: agent.message_text(session_id) != "")
        with pytest.raises(RequestError) as err:
            await agent.prompt(session_id, "hello")
        assert err.value.code == -32600
        started = time.monotonic()
        await agent.cancel(session_id)
        result = await asyncio.wait_for(turn, 5)
        elapsed = time.monotonic() - started
        followup = await agent.prompt(session_id, "after cancel")
    assert result.stop_reason == "cancelled"
    assert elapsed < 1.0
    assert agent.message_text(session_id).startswith("slow 1/60\n")
    assert followup.stop_reason == "end_turn"


async def test_unknown_scenario_and_session(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        with pytest.raises(RequestError) as err:
            await agent.prompt(session_id, "scenario:nope")
        assert err.value.code == -32602
        assert err.value.data == {"scenario": "nope", "available": ["echo", "edit-in", "slow"]}
        with pytest.raises(RequestError) as err:
            await agent.prompt("missing", "hello")
        assert err.value.code == -32602
        with pytest.raises(RequestError) as err:
            await agent.new_session("relative/dir")
        assert err.value.code == -32602


async def test_close_session_cancels_running_turn(command: Path, tmp_path: Path) -> None:
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        turn = asyncio.create_task(agent.prompt(session_id, "scenario:slow"))
        await agent.wait_until(lambda: agent.message_text(session_id) != "")
        await agent.connection.close_session(session_id=session_id)
        result = await asyncio.wait_for(turn, 5)
        with pytest.raises(RequestError):
            await agent.prompt(session_id, "hello")
        with pytest.raises(RequestError):
            await agent.connection.close_session(session_id=session_id)
    assert result.stop_reason == "cancelled"


async def test_exits_when_stdin_closes_mid_turn(command: Path, tmp_path: Path) -> None:
    started = time.monotonic()
    async with testkit.spawn(command, cwd=tmp_path) as agent:
        await agent.initialize()
        session_id = (await agent.new_session(tmp_path)).session_id
        turn = asyncio.create_task(agent.prompt(session_id, "scenario:slow"))
        await agent.wait_until(lambda: agent.message_text(session_id) != "")
    with pytest.raises(ConnectionError):
        await turn
    assert agent.process.returncode == 0, agent.stderr
    assert time.monotonic() - started < 10
