from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from apps.api.expert_store import ExpertError, base_state_root, digest, encode, fields, find, put, saved_model, text
from apps.workspace.atomic_fs import ensure_private_directory


PATHS = {"openai-chat": "/chat/completions", "openai-responses": "/responses", "anthropic": "/messages"}
VARS = {"baseUrl": "BASE_URL", "apiKey": "API_KEY", "protocol": "PROTOCOL", "model": "MODEL",
        "modelCandidates": "MODEL_CANDIDATES", "customEndpoint": "CUSTOM_ENDPOINT", "maxOutputTokens": "MAX_OUTPUT_TOKENS"}
KEY_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
MIGRATED_KEY = "SN_EXPERT_MODEL_API_KEY"


def _private_env():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config.expanduser().resolve() / "sn-workbench" / digest(str(base_state_root()))[:16] / ".env"


def _private_key():
    try:
        fd = os.open(_private_env(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return ""
    with os.fdopen(fd, encoding="utf-8") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ExpertError("工作台模型 .env 需要归当前用户所有且仅本人可读", 409)
        return dotenv_values(stream=stream, interpolate=False).get(MIGRATED_KEY) or ""


def migrate_key(db):
    saved = find(db, "config", "model") or {}
    old = saved.get("apiKey")
    if not old or KEY_REF.fullmatch(old):
        return
    path = _private_env()
    ensure_private_directory(path.parent)
    # 先原子保存凭据，然后替换数据库记录；两步之间退出也可安全续做。
    escaped = old.replace("\\", "\\\\").replace("'", "\\'")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as tmp:
        tmp.write(f"{MIGRATED_KEY}='{escaped}'\n")
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            if _private_key() != old:
                raise ExpertError("旧模型凭据与工作台私有 .env 冲突，请核对后重试", 409)
    db.execute("PRAGMA secure_delete=ON")
    put(db, "config", "model", saved | {"apiKey": "${" + MIGRATED_KEY + "}"})


def _model_id(value):
    value = text(value, "模型 ID", 256)
    if re.search(r"""[\s,，"'#$\\]""", value):
        raise ExpertError("模型 ID 包含无效字符")
    return value


def connection(db):
    return _connection(saved_model(db))


def _connection(saved):
    values = {}
    sources = {}
    for key, suffix in VARS.items():
        env = os.environ.get("PI_EXPERT_LLM_" + suffix)
        values[key] = env if env is not None else saved.get(key)
        sources[key] = "env" if env is not None else "file" if key in saved else None
    protocol = values["protocol"] or "openai-chat"
    if protocol not in PATHS:
        raise ExpertError("不支持的模型协议")
    base = values["baseUrl"] or ""
    if base:
        parts = urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise ExpertError("模型请求地址无效")
    custom = str(values["customEndpoint"] or "false").lower() == "true"
    candidates = [_model_id(x) for x in (values["modelCandidates"] or "").split(",") if x]
    model = values["model"] or None
    if model and model not in candidates:
        candidates.append(_model_id(model))
    limit = values["maxOutputTokens"]
    if limit and (not str(limit).isdecimal() or not 1 <= int(limit) <= 1048576):
        raise ExpertError("最大输出 token 数无效")
    key = values["apiKey"] or ""
    reference = KEY_REF.fullmatch(key)
    if reference:
        key = os.environ.get(reference[1])
        if key is None and reference[1] == MIGRATED_KEY:
            key = _private_key()
    elif sources["apiKey"] != "env" and key:
        raise ExpertError("旧模型凭据等待迁移到工作台私有 .env", 409)
    return {**values, "apiKey": key or "", "keyReference": reference[1] if reference else None,
            "baseUrl": base, "protocol": protocol, "customEndpoint": custom,
            "endpoint": (base if custom else base.rstrip("/") + PATHS[protocol]) if base else None,
            "modelCandidates": candidates, "model": model, "maxOutputTokens": int(limit) if limit else None,
            "sources": sources}


def public(config):
    return {k: v for k, v in config.items() if k != "apiKey"} | {
        "protocolPaths": PATHS, "keyConfigured": bool(config["apiKey"]),
        "envFile": str(_private_env()) if config["keyReference"] == MIGRATED_KEY else "工作台进程环境或仓库 .env",
        "error": "未找到引用的模型密钥环境变量" if config["keyReference"] and not config["apiKey"] else None}


def configure(db, operation, args):
    saved = find(db, "config", "model") or {}
    settings = _connection(saved)
    changes = {}
    edit = None
    if operation == "settings":
        fields(args, set(VARS) | {"addModel", "editModel"})
        for k in VARS.keys() & args.keys():
            if not isinstance(args[k], str):
                raise ExpertError("模型设置项须为文本")
            changes[k] = args[k].strip()
        if not changes.get("apiKey"):
            changes.pop("apiKey", None)
        elif not KEY_REF.fullmatch(changes["apiKey"]):
            raise ExpertError("模型密钥请在环境或 .env 中设置，这里填写环境变量引用")
        if "baseUrl" in changes and changes["baseUrl"] != settings["baseUrl"] and settings["apiKey"] and not changes.get("apiKey"):
            raise ExpertError("更改请求地址时请重新填写密钥环境变量引用")
        if "addModel" in args:
            edit = {"action": "add", "id": args["addModel"]}
        elif "editModel" in args:
            edit = fields(args["editModel"], {"id", "newId"}) | {"action": "rename"}
    elif args:
        edit = fields(args, {"action", "id", "newId"})
    if edit:
        models = list(settings["modelCandidates"])
        action, old = edit.get("action"), _model_id(edit.get("id"))
        if action == "add" and old not in models:
            models.append(old)
            if not settings["model"]:
                changes["model"] = old
        elif action == "delete" and old in models:
            models.remove(old)
            if old == settings["model"]:
                changes["model"] = ""
        elif action == "rename" and old in models:
            new = _model_id(edit.get("newId"))
            if old != new and new in models:
                raise ExpertError("模型 ID 已存在")
            models[models.index(old)] = new
            if old == changes.get("model", settings["model"]):
                changes["model"] = new
        else:
            raise ExpertError("模型列表已更改或操作无效")
        changes["modelCandidates"] = ",".join(models)
    if changes:
        if any(settings["sources"].get(k) == "env" for k in changes):
            raise ExpertError("环境变量固定的模型配置不可修改", 409)
        if "protocol" in changes and changes["protocol"] not in PATHS:
            raise ExpertError("未知协议")
        if "customEndpoint" in changes and changes["customEndpoint"] not in ("true", "false"):
            raise ExpertError("端点类型无效")
        saved = put(db, "config", "model", saved | changes)
        settings = _connection(saved)
    if operation == "models":
        return {"readOnly": settings["sources"]["modelCandidates"] == "env", "models": [
            {"id": m, "active": m == settings["model"], "locked": settings["sources"]["modelCandidates"] == "env" or
             (m == settings["model"] and settings["sources"]["model"] == "env")} for m in settings["modelCandidates"]]}
    return public(settings)


async def stream_body(protocol, lines, preview):
    content, calls, blocks, arguments = "", {}, {}, {}
    finish = None
    body = None
    total = 0
    parts = []
    last_preview = 0
    async for line in lines:
        total += len(line)
        if total > 16 * 1024 * 1024:
            raise ExpertError("模型流式回复超过上限", 502)
        if line.startswith("data:"):
            parts.append(line.removeprefix("data:").lstrip())
        if line or not parts:
            continue
        raw = "\n".join(parts)
        parts.clear()
        if raw == "[DONE]":
            break
        item = json.loads(raw)
        kind = item.get("type")
        if item.get("error") or kind in ("error", "response.failed", "response.incomplete"):
            raise ExpertError("模型服务返回流式错误", 502)
        delta_text = ""
        if protocol == "openai-responses":
            if kind == "response.output_text.delta":
                delta_text = item["delta"]
            elif kind == "response.completed":
                body = item["response"]
        elif protocol == "openai-chat":
            for choice in item.get("choices", []):
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                delta_text = delta.get("content") or ""
                for call in delta.get("tool_calls", []):
                    current = calls.setdefault(call["index"], {"id": "", "function": {"name": "", "arguments": ""}})
                    if call.get("id"):
                        current["id"] = call["id"]
                    for key in ("name", "arguments"):
                        current["function"][key] += (call.get("function") or {}).get(key) or ""
                finish = choice.get("finish_reason") or finish
        elif kind == "content_block_start":
            blocks[item["index"]] = dict(item["content_block"])
            delta_text = blocks[item["index"]].get("text", "")
        elif kind == "content_block_delta":
            index, delta = item["index"], item["delta"]
            block = blocks[index]
            if delta["type"] == "input_json_delta":
                arguments[index] = arguments.get(index, "") + delta["partial_json"]
            for field in ("text", "thinking", "signature"):
                if field in delta:
                    block[field] = block.get(field, "") + delta[field]
            delta_text = delta.get("text", "")
        elif kind == "message_delta":
            finish = item["delta"].get("stop_reason") or finish
        elif kind == "message_stop":
            for index, argument in arguments.items():
                blocks[index]["input"] = json.loads(argument)
            body = {"stop_reason": finish, "content": [blocks[i] for i in sorted(blocks)]}
        if delta_text:
            content += delta_text
            if preview and time.monotonic() - last_preview >= 0.25:
                preview(content)
                last_preview = time.monotonic()
    if protocol == "openai-chat" and finish:
        return {"choices": [{"finish_reason": finish, "message": {"content": content, "tool_calls": [calls[i] for i in sorted(calls)]}}]}
    if body is None:
        raise ExpertError("模型流中断，未收到本轮终态", 502)
    return body


async def turn(config, system, transcript, specs, preview=None):
    if not config["model"] or not config["endpoint"]:
        raise ExpertError("请先在模型设置中配置工作台模型和请求地址")
    if config["keyReference"] and not config["apiKey"]:
        raise ExpertError("未找到模型密钥，请检查所引用的环境变量", 409)
    protocol = config["protocol"]
    headers = {"Accept": "text/event-stream, application/json"}
    messages = []
    payload = {"model": config["model"], "stream": True}
    if protocol == "openai-chat":
        messages.append({"role": "system", "content": system})
        for entry in transcript:
            if entry["role"] == "assistant" and entry.get("calls"):
                messages.append({"role": "assistant", "content": entry["text"] or None, "tool_calls": [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": encode(c["args"])}} for c in entry["calls"]]})
            elif entry["role"] == "tool":
                messages.append({"role": "tool", "tool_call_id": entry["id"], "content": entry["text"]})
            else:
                messages.append({"role": entry["role"], "content": entry["text"]})
        payload.update(messages=messages, tools=[{"type": "function", "function": s} for s in specs])
        if config["maxOutputTokens"]:
            payload["max_completion_tokens"] = config["maxOutputTokens"]
    elif protocol == "openai-responses":
        for entry in transcript:
            if entry.get("output"):
                messages.extend(entry["output"])
            elif entry["role"] == "tool":
                messages.append({"type": "function_call_output", "call_id": entry["id"], "output": entry["text"]})
            else:
                messages.append({"role": entry["role"], "content": entry["text"]})
        payload.update(instructions=system, input=messages, tools=[{"type": "function", **s} for s in specs])
        if config["maxOutputTokens"]:
            payload["max_output_tokens"] = config["maxOutputTokens"]
    else:
        for entry in transcript:
            if entry["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": entry["id"], "content": entry["text"]}
                if messages and messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
                    messages[-1]["content"].append(block)
                else:
                    messages.append({"role": "user", "content": [block]})
            elif entry["role"] == "assistant" and entry.get("blocks"):
                messages.append({"role": "assistant", "content": entry["blocks"]})
            else:
                messages.append({"role": entry["role"], "content": entry["text"]})
        payload.update(system=system, messages=messages, max_tokens=config["maxOutputTokens"] or 8192,
                       tools=[{"name": s["name"], "description": s["description"], "input_schema": s["parameters"]} for s in specs])
        headers["anthropic-version"] = "2023-06-01"
    if config["apiKey"]:
        if protocol == "anthropic":
            headers["x-api-key"] = config["apiKey"]
        else:
            headers["Authorization"] = "Bearer " + config["apiKey"]
    if not specs:
        payload.pop("tools", None)
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=180) as client:
        async with client.stream("POST", config["endpoint"], headers=headers, json=payload) as response:
            if not response.is_success:
                raise ExpertError(f"模型服务返回 HTTP {response.status_code}", 502)
            if "text/event-stream" in response.headers.get("content-type", ""):
                body = await stream_body(protocol, response.aiter_lines(), preview)
            else:
                body = json.loads(await response.aread())
    result = {"role": "assistant", "text": "", "calls": []}
    if protocol == "openai-chat":
        choice = body["choices"][0]
        if choice.get("finish_reason") not in ("stop", "tool_calls"):
            raise ExpertError("模型未完整结束本轮，未执行工具", 502)
        msg = choice["message"]
        result["text"] = msg.get("content") or ""
        for c in msg.get("tool_calls") or []:
            result["calls"].append({"id": c["id"], "name": c["function"]["name"], "args": json.loads(c["function"]["arguments"])})
    elif protocol == "openai-responses":
        if body.get("status") != "completed":
            raise ExpertError("Responses 请求未完整结束", 502)
        result["output"] = [v for v in body["output"] if v["type"] in ("message", "reasoning", "function_call")]
        for part in result["output"]:
            if part["type"] == "function_call":
                result["calls"].append({"id": part["call_id"], "name": part["name"], "args": json.loads(part["arguments"])})
            elif part["type"] == "message":
                result["text"] += "".join(c.get("text", "") for c in part["content"] if c["type"] == "output_text")
    else:
        if body.get("stop_reason") not in ("end_turn", "tool_use", "stop_sequence"):
            raise ExpertError("Anthropic 请求未完整结束", 502)
        result["blocks"] = body["content"]
        for part in body["content"]:
            if part["type"] == "tool_use":
                result["calls"].append({"id": part["id"], "name": part["name"], "args": part["input"]})
            elif part["type"] == "text":
                result["text"] += part["text"]
    ids = set()
    for call in result["calls"]:
        if not isinstance(call["id"], str) or call["id"] in ids or not isinstance(call["args"], dict):
            raise ExpertError("工具调用参数或身份无效", 502)
        ids.add(call["id"])
    return result
