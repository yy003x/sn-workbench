import asyncio
import base64
import json
import shlex
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from apps.api.expert_acp_trust import configure_tls
from apps.api.expert_runners import Codex, Pi, runner_env
from apps.api.expert_store import ExpertError, now
from apps.workspace.atomic_fs import ensure_private_directory


PI_FLAGS = ("--offline", "--no-approve", "--no-extensions", "--no-mcp", "--no-context-files", "--no-skills")


def resolve_pi_model(values, model, provider, current):
    ids = set(values)
    if provider:
        ids = {v for v in ids if v.partition("/")[0] == provider}
    if not model:
        if current in ids:
            return current
        matches = ids
    else:
        matches = {v for v in ids if v == model or v.partition("/")[2] == model}
    if len(matches) != 1:
        raise ExpertError("Pi 模型与可用的 provider/modelId 没有唯一匹配", 409)
    return matches.pop()


@asynccontextmanager
async def native_catalog(name, argv, cwd, env):
    proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, env=env, stdin=-1, stdout=-1,
                                                stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024)
    client = Pi(proc, {}) if name == "pi" else Codex(proc, cwd, {})
    try:
        if name == "codex":
            await client.initialize()
        yield client
    finally:
        await client.close()


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        path.chmod(0o600)
        json.dump(value, stream, ensure_ascii=False)


def read_config(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def launch_script(path, argv):
    path.write_text("#!/bin/sh\nexec " + shlex.join(argv) + ' "$@"\n', encoding="utf-8")
    path.chmod(0o500)
    return path


async def pi_profile(binary, profile, origin, settings, env):
    # 宿主只请求原生模型目录和凭据，从不在持有登录身份的进程上派发模型回合。
    async with native_catalog("pi", [binary, "--mode", "rpc", "--no-session", "--no-tools", *PI_FLAGS],
                              profile, runner_env()) as pi:
        state = await pi.command("get_state")
        models = (await pi.command("get_available_models")).get("models", [])
    default = state.get("model") or {}
    catalog = {m["provider"] + "/" + m["id"]: m for m in models}
    selected = resolve_pi_model(catalog, settings.get("model"), settings.get("provider"),
                                str(default.get("provider")) + "/" + str(default.get("id")))
    model = catalog[selected]
    provider = model["provider"]
    providers = read_config(origin / "models.json").get("providers", {})
    if provider in providers:
        write_json(profile / "models.json", {"providers": {provider: providers[provider]}})
    config = {"defaultProvider": provider, "defaultModel": model["id"]}
    if state.get("thinkingLevel"):
        config["defaultThinkingLevel"] = state["thinkingLevel"]
    write_json(profile / "settings.json", config)
    stored = read_config(origin / "auth.json").get(provider, {})
    oauth = stored.get("type") == "oauth"
    command = (["print-bearer-token", "--min-expiry", "1h"] if oauth else ["print-api-key"])
    proc = await asyncio.create_subprocess_exec(binary, "auth", *command, "--provider", provider, "--model", model["id"],
        cwd=profile, env=runner_env(), stdout=-1, stderr=asyncio.subprocess.DEVNULL)
    try:
        token, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode or not token.strip():
        raise ExpertError("Pi 持久凭据存储未签发本次模型所需的凭据，请核对登录", 409)
    if oauth:
        # 部分 provider 会把项目身份包装进 API token，Pi 原生模型仍需要访问令牌的原始格式。
        latest = read_config(origin / "auth.json")[provider]
        credential = {k: latest[k] for k in ("type", "access", "expires", "accountId", "projectId", "enterpriseUrl") if k in latest}
        credential["refresh"] = ""
    else:
        credential = {"type": "api_key", "key": token.decode().strip()}
    write_json(profile / "auth.json", {provider: credential})
    tools = "read,write,edit,grep,find,ls" + (",bash" if settings.get("workspaceTools") else "")
    launcher = launch_script(profile.parent / "pi-launch", [binary, *PI_FLAGS, "--tools", tools])
    env.update(PI_ACP_PI_COMMAND=str(launcher), PI_CODING_AGENT_DIR=str(profile))
    return model, launcher


async def codex_profile(binary, profile, env):
    # getAuthStatus 由持久身份的 App Server 处理登录和刷新，只向 Attempt 交付可用的访问令牌。
    async with native_catalog("codex", [binary, "app-server", "--listen", "stdio://"], profile, runner_env()) as client:
        auth = await client.call("getAuthStatus", {"includeToken": True, "refreshToken": True})
    token, method = auth.get("authToken"), auth.get("authMethod")
    if not method and (key := env.get("CODEX_API_KEY") or env.get("OPENAI_API_KEY")):
        method, token = "apikey", key
    if token and method == "apikey":
        write_json(profile / "auth.json", {"auth_mode": "apikey", "OPENAI_API_KEY": token})
    elif token and method in ("chatgpt", "chatgptAuthTokens"):
        try:
            payload = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
            account = claims["https://api.openai.com/auth"]["chatgpt_account_id"]
        except (IndexError, KeyError, ValueError, TypeError) as exc:
            raise ExpertError("Codex 未提供可绑定账号的访问令牌", 409) from exc
        write_json(profile / "auth.json", {"auth_mode": "chatgptAuthTokens", "last_refresh": now(), "tokens": {
            "id_token": token, "access_token": token, "refresh_token": "", "account_id": account}})
    elif method:
        raise ExpertError("此 Codex 登录方式不能签发独立的 Attempt 凭据", 409)
    launcher = launch_script(profile.parent / "codex-launch", [binary, "-c", 'cli_auth_credentials_store="file"'])
    env.update(CODEX_HOME=str(profile), CODEX_PATH=str(launcher), INITIAL_AGENT_MODE="workspace-write", NO_BROWSER="1")
    return launcher


async def environment(name, scratch, settings):
    host = runner_env()
    # 不继承控制服务、SSH agent、工具注入选项或其它项目的进程凭据。
    keep = {"PATH", "LANG", "USER", "LOGNAME", "TERM", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
            "https_proxy", "http_proxy", "all_proxy"}
    env = {k: v for k, v in host.items() if k in keep or k.startswith("LC_")}
    provider_keys = {"claude": ("ANTHROPIC_", "CLAUDE_CODE_OAUTH_TOKEN"), "codex": ("OPENAI_", "CODEX_API_KEY"), "pi": ()}
    env.update({k: v for k, v in host.items() if k.startswith(provider_keys[name])})
    env.update(HOME=str(scratch), TMPDIR=str(scratch), TMP=str(scratch), TEMP=str(scratch),
               XDG_CACHE_HOME=str(scratch), NODE_DISABLE_COMPILE_CACHE="1")
    ca = await asyncio.to_thread(configure_tls, name, scratch, env)
    profile = scratch / "profile"
    ensure_private_directory(profile, exist_ok=False)
    binary = shutil.which(name)
    sealed, credential_files = [ca] if ca else [], []
    model = None
    if name == "claude":
        # 空值表示 Claude 默认 Keychain 项，显式配置目录则使用该目录派生的项。
        identity = host.get("CLAUDE_SECURESTORAGE_CONFIG_DIR", host.get("CLAUDE_CONFIG_DIR", ""))
        origin = Path(identity or Path.home() / ".claude").expanduser().resolve()
        env.update(CLAUDE_CONFIG_DIR=str(profile), CLAUDE_SECURESTORAGE_CONFIG_DIR=identity,
                   HOME=str(Path.home()), CLAUDE_CODE_TMPDIR=str(scratch), CLAUDE_CODE_DEBUG_LOGS_DIR=str(scratch))
        if binary:
            env["CLAUDE_CODE_EXECUTABLE"] = str(Path(binary).resolve())
        credential = origin / ".credentials.json"
        if not claude_token(env) and credential.is_file():
            credential_files.append(credential)
    else:
        if not binary:
            raise ExpertError(f"未安装 {name} CLI", 503)
        binary = str(Path(binary).resolve())
        key, default = ("CODEX_HOME", ".codex") if name == "codex" else ("PI_CODING_AGENT_DIR", ".pi/agent")
        origin = Path(host.get(key) or Path.home() / default).expanduser().resolve()
        names = ("config.toml", "models_cache.json") if name == "codex" else ()
        for filename in names:
            if (origin / filename).is_file():
                shutil.copyfile(origin / filename, profile / filename)
                (profile / filename).chmod(0o600)
        if name == "pi":
            model, launcher = await pi_profile(binary, profile, origin, settings, env)
            sealed.append(launcher)
        else:
            sealed.append(await codex_profile(binary, profile, env))
    return env, sealed, credential_files, origin, model


def claude_token(env):
    return any(env.get(k) for k in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"))
