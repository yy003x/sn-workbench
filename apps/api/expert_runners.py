from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from apps.api.expert_store import ExpertError, encode, identifier, saved_model
from apps.workspace.atomic_fs import ensure_private_directory


def runner_env(db=None):
    # 控制层密钥不随执行器派发。
    saved = saved_model(db) if db is not None else None
    raw = os.environ.get("PI_EXPERT_LLM_API_KEY", (saved or {}).get("apiKey") or "")
    referenced = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", raw)
    return {k: v for k, v in os.environ.items() if not k.startswith(("PI_EXPERT_LLM_", "SN_EXPERT_"))
            and not (referenced and k == referenced[1])}


class NativeProcess:
    def __init__(self, proc):
        self.proc = proc
        self.interrupt_request = None

    async def send(self, data):
        self.proc.stdin.write((encode(data) + "\n").encode())
        await self.proc.stdin.drain()

    async def receive(self):
        line = await self.proc.stdout.readline()
        if not line:
            raise ExpertError("执行器退出，未收到完整终态", 502)
        try:
            msg = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            raise ExpertError("执行器返回无效协议记录", 502) from exc
        if not isinstance(msg, dict):
            raise ExpertError("执行器返回无效协议对象", 502)
        return msg

    async def close(self):
        if self.interrupt_request and self.proc.returncode is None:
            try:
                async with asyncio.timeout(3):
                    await self.send(self.interrupt_request)
                    while True:
                        record = await self.receive()
                        if record.get("type") == "agent_end" or record.get("method") == "turn/completed":
                            break
            except (TimeoutError, ExpertError, OSError):
                pass
        if self.proc.stdin:
            self.proc.stdin.close()
        if self.proc.returncode is None:
            try:
                self.proc.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(self.proc.wait(), 4)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()


class Pi(NativeProcess):
    def __init__(self, proc, settings):
        super().__init__(proc)
        self.settings = settings

    async def command(self, name, **args):
        key = identifier()
        await self.send({"type": name, "id": key, **args})
        while True:
            record = await self.receive()
            if record.get("type") == "response" and record.get("id") == key:
                if record.get("success") is not True:
                    raise ExpertError(f"Pi 拒绝 {name}", 502)
                return record.get("data") or {}

    async def run(self, prompt, binding):
        fresh = await self.command("new_session")
        if fresh.get("cancelled"):
            raise ExpertError("Pi 未创建独立会话", 502)
        state = await self.command("get_state")
        if not state.get("sessionId"):
            raise ExpertError("Pi 未返回会话身份", 502)
        model = state.get("model") or {}
        if ((self.settings.get("model") and model.get("id") != self.settings["model"]) or
                (self.settings.get("provider") and model.get("provider") != self.settings["provider"]) or
                (self.settings.get("thinking") and state.get("thinkingLevel") != self.settings["thinking"]) or
                (self.settings.get("requiresImages") and "image" not in model.get("input", []))):
            raise ExpertError("Pi 有效模型、推理级别或图片能力与 Stage 声明不符", 409)
        binding(state["sessionId"], model.get("id"))
        call = identifier()
        self.interrupt_request = {"type": "abort", "id": identifier()}
        await self.send({"type": "prompt", "id": call, "message": prompt})
        accepted = False
        final = None
        while not accepted or final is None:
            record = await self.receive()
            if record.get("type") == "response" and record.get("id") == call:
                if not record.get("success"):
                    raise ExpertError("Pi 未受理 Prompt", 502)
                accepted = True
            if record.get("type") == "extension_ui_request":
                await self.send({"type": "extension_ui_response", "id": record.get("id"), "cancelled": True})
            if record.get("type") == "agent_end":
                last = next((m for m in reversed(record.get("messages", [])) if m.get("role") == "assistant"), {})
                if last.get("stopReason") in ("aborted", "error", "length") or last.get("errorMessage"):
                    raise ExpertError("Pi 执行失败或回复被截断", 502)
                final = "".join(c.get("text", "") for c in last.get("content", []) if c.get("type") == "text")
        self.interrupt_request = None
        return final


def pi_sandbox(directory, writable, readonly):
    # 沙箱按 Attempt 创建，Bash、扩展及其子进程也受本步的写边界约束。
    paths = {Path(p).resolve(): True for p in (directory, *writable)}
    paths.update({Path(p).resolve(): False for p in readonly})
    ordered = sorted(paths.items(), key=lambda item: len(item[0].parts))
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        rules = ['(version 1)', '(allow default)', '(deny file-write*)', '(allow file-write* (literal "/dev/null"))']
        for path, write in ordered:
            rules.append(f'({"allow" if write else "deny"} file-write* (subpath {json.dumps(str(path), ensure_ascii=False)}))')
        for path in paths:
            if not paths[path]:
                for ancestor in path.parents:
                    if any(allow and ancestor.is_relative_to(root) for root, allow in ordered):
                        rules.append(f'(deny file-write-unlink (literal {json.dumps(str(ancestor), ensure_ascii=False)}))')
        return ["/usr/bin/sandbox-exec", "-p", "\n".join(rules)]
    if sys.platform.startswith("linux") and (bwrap := shutil.which("bwrap")):
        args = [bwrap, "--die-with-parent", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        for path, write in ordered:
            if not path.exists():
                raise ExpertError("Pi 的 Linux 文件沙箱需要已存在的挂载目标：" + str(path), 409)
            args.extend(["--bind" if write else "--ro-bind", str(path), str(path)])
        return [*args, "--"]
    raise ExpertError("Pi 执行需要 macOS sandbox-exec 或 Linux bubblewrap", 503)


class ScopedPi:
    def __init__(self, args, settings):
        self.args = args
        self.settings = settings

    @asynccontextmanager
    async def session(self, directory, writable=(), readonly=()):
        # Pi 读取账号和模型时也要在配置旁建锁，私有配置目录不能进入交付物。
        with tempfile.TemporaryDirectory() as scratch:
            private = Path(scratch).resolve()
            agent_dir = private / "agent"
            ensure_private_directory(agent_dir, exist_ok=False)
            source = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".pi/agent").expanduser()
            for name in ("auth.json", "models.json", "settings.json"):
                if (source / name).is_file():
                    shutil.copyfile(source / name, agent_dir / name)
                    (agent_dir / name).chmod(0o600)
            sandbox = pi_sandbox(directory, [*writable, private], readonly)
            env = runner_env() | {"TMPDIR": str(private), "TMP": str(private), "TEMP": str(private), "XDG_CACHE_HOME": str(private)}
            proc = await asyncio.create_subprocess_exec(*sandbox, *self.args, "--agent-dir", str(agent_dir), cwd=directory, env=env, stdin=-1, stdout=-1,
                                                        stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
            runner = Pi(proc, self.settings)
            try:
                yield runner
            finally:
                await runner.close()

    async def run(self, prompt, binding, *, directory, writable=(), readonly=()):
        async with self.session(directory, writable, readonly) as runner:
            return await runner.run(prompt, binding)


class Codex(NativeProcess):
    def __init__(self, proc, workspace, settings):
        super().__init__(proc)
        self.workspace = workspace
        self.settings = settings
        self.buffer = []

    async def read(self):
        while True:
            msg = await self.receive()
            if "method" not in msg or "id" not in msg:
                return msg
            method = msg["method"]
            # 无人值守执行不能代替用户批准权限升级。
            if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                await self.send({"id": msg["id"], "result": {"decision": "decline"}})
            elif method == "item/permissions/requestApproval":
                await self.send({"id": msg["id"], "result": {"permissions": {}, "scope": "turn"}})
            else:
                await self.send({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported client request"}})

    async def call(self, method, params):
        key = identifier()
        await self.send({"id": key, "method": method, "params": params})
        while True:
            msg = await self.read()
            if msg.get("id") != key:
                if msg.get("method") in ("item/completed", "turn/completed"):
                    self.buffer.append(msg)
                continue
            if "error" in msg or not isinstance(msg.get("result"), dict):
                raise ExpertError(f"Codex 拒绝 {method}", 502)
            return msg["result"]

    async def initialize(self):
        await self.call("initialize", {"clientInfo": {"name": "sn-workbench", "version": "1"}, "capabilities": {"experimentalApi": True}})
        await self.send({"method": "initialized", "params": {}})

    async def require_image_model(self, model):
        cursor, seen = None, set()
        while True:
            page = await self.call("model/list", {"includeHidden": True, **({"cursor": cursor} if cursor else {})})
            if model and any(m.get("model") == model and "image" in m.get("inputModalities", []) for m in page["data"]):
                return
            cursor = page.get("nextCursor")
            if not cursor or cursor in seen or len(seen) >= 128:
                raise ExpertError("Codex 模型目录未证明所选模型支持图片输入", 409)
            seen.add(cursor)

    async def run(self, prompt, binding, writable=(), *, directory=None, readonly=()):
        self.buffer.clear()
        directory = directory or self.workspace
        options = {k: self.settings[s] for s, k in (("model", "model"), ("provider", "modelProvider")) if self.settings.get(s)}
        reply = await self.call("thread/start", {"cwd": str(directory), "sandbox": "workspace-write", "approvalPolicy": "on-request",
                                                  "ephemeral": True, **options})
        thread = reply["thread"]["id"]
        if not thread or Path(reply["cwd"]).resolve() != directory.resolve():
            raise ExpertError("Codex 会话绑定失败", 502)
        if any(reply.get(key) != val for key, val in options.items()):
            raise ExpertError("Codex 有效模型或提供方与 Stage 声明不符", 409)
        if self.settings.get("requiresImages"):
            await self.require_image_model(reply.get("model"))
        binding(thread, reply.get("model"))
        effort = self.settings.get("thinking")
        sandbox = {"sandboxPolicy": {"type": "workspaceWrite", "writableRoots": list(writable), "networkAccess": False}} if writable else {}
        turn = await self.call("turn/start", {"threadId": thread, "input": [{"type": "text", "text": prompt, "text_elements": []}],
                                             **sandbox, **({"effort": "none" if effort == "off" else effort} if effort else {})})
        turn_id = turn["turn"]["id"]
        self.interrupt_request = {"method": "turn/interrupt", "id": identifier(), "params": {"threadId": thread, "turnId": turn_id}}
        answer = ""
        while True:
            msg = self.buffer.pop(0) if self.buffer else await self.read()
            params = msg.get("params") or {}
            if params.get("threadId") != thread:
                continue
            item = params.get("item") or {}
            if msg.get("method") == "item/completed" and params.get("turnId") == turn_id and item.get("type") == "agentMessage":
                answer = item.get("text", "")
            if msg.get("method") == "turn/completed" and params.get("turn", {}).get("id") == turn_id:
                self.interrupt_request = None
                if params["turn"].get("status") != "completed":
                    raise ExpertError("Codex Turn 未成功结束", 502)
                return answer


class Claude:
    def __init__(self, workspace, settings):
        self.workspace = workspace
        self.settings = settings

    async def run(self, prompt, binding, writable=(), *, directory=None, readonly=()):
        try:
            from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, SystemMessage
        except ImportError as exc:
            raise ExpertError("此执行器需要 Python 包 claude-agent-sdk", 503) from exc
        effort = self.settings.get("thinking")
        if effort == "minimal" or self.settings.get("provider") not in (None, "anthropic"):
            raise ExpertError("Claude SDK 不支持所声明的 provider 或 thinking")
        enabled_tools = ["Read", "Write", "Edit", "Glob", "Grep"]
        options = ClaudeAgentOptions(cwd=directory or self.workspace, cli_path=shutil.which("claude"), setting_sources=[], model=self.settings.get("model"),
                                     effort=effort if effort not in (None, "off") else None, thinking={"type": "disabled"} if effort == "off" else None,
                                     tools=enabled_tools + (["Bash"] if self.settings.get("workspaceTools") else []), permission_mode="acceptEdits",
                                     allowed_tools=enabled_tools, add_dirs=[p for p in writable if Path(p).is_dir()], env=runner_env())
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            try:
                async for msg in client.receive_response():
                    if isinstance(msg, SystemMessage) and msg.subtype == "init":
                        binding(msg.data["session_id"], msg.data.get("model"))
                    if isinstance(msg, ResultMessage):
                        if msg.is_error or msg.subtype != "success" or not isinstance(msg.result, str):
                            raise ExpertError("Claude Query 未成功结束", 502)
                        return msg.result
            except asyncio.CancelledError:
                try:
                    async with asyncio.timeout(3):
                        await client.interrupt()
                finally:
                    raise
        raise ExpertError("Claude 未返回终态回执", 502)


@asynccontextmanager
async def stage_runner(name: str, workspace: Path, settings=None):
    settings = settings or {}
    if name == "claude":
        yield Claude(workspace, settings)
        return
    binary = shutil.which(name)
    if name not in ("pi", "codex") or not binary:
        raise ExpertError(f"未安装执行器 {name}", 503)
    tool_names = "read,write,edit,grep,find,ls" + (",bash" if settings.get("workspaceTools") else "")
    args = (["--mode", "rpc", "--no-session", "--no-approve", "--offline", "--no-extensions", "--no-mcp", "--no-context-files", "--no-skills", "--tools", tool_names]
            if name == "pi" else ["app-server", "--listen", "stdio://"])
    if name == "pi":
        if settings.get("extensions"):
            from apps.api.expert_workspaces import extension_files
            current = {k: v for e in settings["extensions"] for k, v in extension_files(Path(e)).items()}
            if current != settings["extensionFiles"]:
                raise ExpertError("已登记的 Pi 扩展发生变化，请重新登记 Workspace", 409)
            for ext in settings["extensions"]:
                args.extend(["--extension", ext])
        for key in ("model", "provider", "thinking"):
            if settings.get(key):
                args.extend(["--" + key, settings[key]])
        yield ScopedPi([binary, *args], settings)
        return
    proc = await asyncio.create_subprocess_exec(binary, *args, cwd=workspace, env=runner_env(), stdin=-1, stdout=-1,
                                                stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
    runner = Codex(proc, workspace, settings)
    try:
        await runner.initialize()
        yield runner
    finally:
        await runner.close()
