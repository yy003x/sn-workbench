from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import acp
from acp import schema
from apps.api.expert_acp_permissions import AdapterClient
from apps.api.expert_acp_profile import claude_token, environment, native_catalog
from apps.api.expert_acp_sandbox import protected_paths, runtime_paths, sandbox, sandbox_programs
from apps.api.expert_store import ExpertError, state_root
from apps.workspace.paths import WB_ROOT


ADAPTERS = {"codex": "codex-acp", "claude": "claude-agent-acp", "pi": "pi-acp"}


def executable(name):
    binary = ADAPTERS.get(name)
    if not binary:
        raise ExpertError("未知 ACP 执行器")
    local = WB_ROOT / ".venv" / "acp-adapters" / "node_modules" / ".bin" / binary
    return str(local) if os.access(local, os.X_OK) else shutil.which(binary)


def check_stage(name, settings):
    if settings.get("extensions") or (name != "pi" and settings.get("provider")):
        raise ExpertError("此 ACP 适配器不能落实 Stage 的扩展或 provider，请使用原 Workspace 入口", 409)
    if name == "claude" and settings.get("requiresImages"):
        raise ExpertError("Claude ACP 未提供可核对的模型图片能力，请使用原 Workspace 入口", 409)
    adapter = executable(name)
    if not adapter or (name in ("pi", "codex") and not shutil.which(name)):
        raise ExpertError(f"未安装此流程需要的 {name} 或 {ADAPTERS[name]} 适配器", 503)
    if name in ("pi", "claude") and not settings.get("workspaceTools"):
        expected = ("pi-acp", "0.0.35") if name == "pi" else ("@agentclientprotocol/claude-agent-acp", "0.115.0")
        manifest = next((p / "package.json" for p in Path(adapter).resolve().parents if (p / "package.json").is_file()), None)
        package = json.loads(manifest.read_text()) if manifest else {}
        if (package.get("name"), package.get("version")) != expected:
            raise ExpertError("此适配器不能核实 Stage 的文件工具白名单，请使用原 Workspace 入口", 409)


def check_stages(definition):
    sandbox_programs()
    for stage in definition["design"]["stages"]:
        check_stage(stage["runner"], stage.get("settings", {}))


def selected_model(options):
    return next((str(option.current_value) for option in options if option.category == "model" or option.id == "model"), None)


def option_values(option):
    return [v.value for group in option.options for v in getattr(group, "options", [group])]


class AcpRunner:
    def __init__(self, name, settings):
        self.name, self.settings = name, settings

    async def configure(self, agent, session, pi_model):
        options = session.config_options or []
        target_model = None
        for key, category in (("model", "model"), ("thinking", "thought_level")):
            value = self.settings.get(key)
            if key == "model" and pi_model:
                value = pi_model["provider"] + "/" + pi_model["id"]
            if not value:
                continue
            option = next((o for o in options if o.category == category or o.id == category), None)
            if not option:
                raise ExpertError(f"适配器未声明 {key} 配置能力", 409)
            if key == "model" and pi_model and value not in option_values(option):
                raise ExpertError("Pi 适配器未公布本次选定的完整模型 ID", 409)
            if key == "model":
                target_model = value
            if self.name == "codex" and key == "thinking" and value == "off":
                value = "none"
            if option.current_value != value:
                changed = await agent.set_config_option(config_id=option.id, session_id=session.session_id, value=value)
                options = changed.config_options
                if not any(o.id == option.id and o.current_value == value for o in options):
                    raise ExpertError(f"适配器未确认 {key} 设置", 409)
        effective = selected_model(options)
        if target_model and target_model != effective:
            raise ExpertError("适配器的最终模型与 Stage 设置不一致", 409)
        return effective

    async def run(self, prompt, binding, *, directory, writable, readonly, control, material, upstream):
        check_stage(self.name, self.settings)
        binary = str(Path(executable(self.name)).resolve())
        client = AdapterClient(control)
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp).resolve()
            inputs = directory.parent / "inputs" / directory.name
            try:
                async with asyncio.timeout(45):
                    env, sealed, credentials, origin, pi_model = await environment(self.name, private, self.settings)
                node = shutil.which("node")
                deps = runtime_paths([binary, node, shutil.which(self.name)])
                if node:
                    env["PATH"] = str(Path(node).resolve().parent) + os.pathsep + os.defpath
                prefix = sandbox(directory, [*writable, private, *credentials], [*readonly, *sealed, directory / "request.md"],
                    material=material, inputs=inputs, upstream=upstream, runtime=deps,
                    private_root=os.environ.get("SN_EXPERT_ACP_PRIVATE_ROOT") or state_root(),
                    hidden=protected_paths() | {origin}, keychain=self.name == "claude" and not claude_token(env))
                async with acp.spawn_agent_process(client, *prefix, binary, cwd=directory, env=env, observers=[client.observe],
                        transport_kwargs={"stderr": asyncio.subprocess.DEVNULL, "limit": 4 * 1024 * 1024}) as (agent, _):
                    async with asyncio.timeout(45):
                        hello = await agent.initialize(protocol_version=1, client_capabilities=schema.ClientCapabilities())
                        if hello.protocol_version != 1:
                            raise ExpertError("适配器没有协商到 ACP v1", 409)
                        if self.settings.get("requiresImages") and not getattr(hello.agent_capabilities.prompt_capabilities, "image", False):
                            raise ExpertError("此适配器未声明步骤需要的图片能力", 409)
                        meta = {}
                        if self.name == "claude":
                            tools = ["Read", "Write", "Edit", "Glob", "Grep"] + (["Bash"] if self.settings.get("workspaceTools") else [])
                            options = {"tools": tools, "settingSources": [], "persistSession": False}
                            if not claude_token(env):
                                # 登录存储仅供原生 CLI 刷新；直接文件工具和命令的沙箱均屏蔽此目录。
                                private_paths = [str(origin), str(Path.home() / "Library/Keychains")]
                                policy = {"permissions": {"deny": [f"{tool}(/{path}/**)" for path in private_paths
                                                                 for tool in ("Read", "Edit")]}}
                                if "Bash" in tools:
                                    policy["sandbox"] = {"enabled": True, "failIfUnavailable": True,
                                        "allowUnsandboxedCommands": False, "autoAllowBashIfSandboxed": False,
                                        "filesystem": {"denyRead": private_paths, "denyWrite": private_paths},
                                        "network": {"allowMachLookup": [], "allowAllUnixSockets": False}}
                                options["settings"] = policy
                            meta = {"claudeCode": {"options": options}}
                        session = await agent.new_session(cwd=str(directory), mcp_servers=[], **meta)
                        client.session = sid = session.session_id
                        model = await self.configure(agent, session, pi_model)
                        if self.settings.get("requiresImages"):
                            if pi_model:
                                if model != pi_model["provider"] + "/" + pi_model["id"] or "image" not in pi_model.get("input", []):
                                    raise ExpertError("所选 Pi 模型未声明图片输入能力", 409)
                            elif self.name == "codex":
                                async with native_catalog("codex", [*prefix, env["CODEX_PATH"], "app-server", "--listen", "stdio://"],
                                                          directory, env) as catalog:
                                    await catalog.require_image_model(model)
                        steering = (hello.field_meta or {}).get("steering", {}).get("supported") is True
                        binding(sid, model, steering)
                    await self.turns(agent, sid, prompt, steering, control)
                    if client.failure_hint and not (directory / "result.md").exists():
                        raise ExpertError(client.failure_hint, 502)
            except acp.RequestError as exc:
                message = str(exc).lower()
                reason = "需要完成适配器登录或配置模型凭据" if any(w in message for w in ("auth", "login", "api key", "credential")) else f"请求失败，协议错误码 {exc.code}"
                raise ExpertError(f"{ADAPTERS[self.name]} {reason}", 502) from exc
            except (OSError, ConnectionError, EOFError) as exc:
                raise ExpertError(f"{ADAPTERS[self.name]} 连接中断（{type(exc).__name__}）", 502) from exc

    async def turns(self, agent, session, prompt, steering, control):
        following = None
        while True:
            blocks = [schema.TextContentBlock(type="text", text=prompt)]
            turn = asyncio.create_task(agent.prompt(session_id=session, prompt=blocks))
            try:
                while not turn.done():
                    await asyncio.wait({turn}, timeout=0.3)
                    if steering and not turn.done() and (msg := control.next_input(live=True)):
                        answer = await agent.ext_method("session/steering", {"sessionId": session,
                            "prompt": [{"type": "text", "text": msg["text"]}], "_meta": {"steering": {"idleBehavior": "promptRequired"}}})
                        if answer.get("outcome") not in ("injected", "promptRequired"):
                            raise ExpertError("适配器未确认补充输入的送达状态", 502)
                        control.delivered(msg["id"], "injected" if answer["outcome"] == "injected" else "next_turn")
                response = await turn
                if response.stop_reason == "cancelled":
                    raise asyncio.CancelledError
                if response.stop_reason != "end_turn":
                    raise ExpertError("ACP 回合结束原因：" + response.stop_reason, 409)
                if following:
                    control.delivered(following, "turned")
            finally:
                if not turn.done():
                    with suppress(Exception):
                        async with asyncio.timeout(2):
                            await agent.cancel(session_id=session)
                            await asyncio.shield(turn)
                    turn.cancel()
                    await asyncio.gather(turn, return_exceptions=True)
            msg = control.next_input(live=False)
            if not msg:
                return ""
            prompt = msg["text"]
            following = msg["id"]


@asynccontextmanager
async def acp_stage_runner(name, workspace, settings=None):
    yield AcpRunner(name, settings or {})
