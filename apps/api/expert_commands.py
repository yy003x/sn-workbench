from __future__ import annotations

import json
import io
import os
import re
import selectors
import shlex
import shutil
import signal
import subprocess
import time
from pathlib import Path

from apps.api.expert_runners import runner_env
from apps.api.expert_store import ExpertError, admit_new_task, digest, encode, fields, find, get, now, put, transaction
from apps.api.expert_workspaces import mapped, resource
from apps.api.file_browser import _is_denied
from apps.workspace.atomic_fs import ensure_private_directory


def call_script(release, runtime, script, body, *, argument=None, seconds=60, limit=65536, cancel=None, env=None):
    root = Path(release["sourceRoot"])
    hashes = release.get("businessScripts", {}) if cancel is not None else release["scriptHashes"]
    if hashes.get(script) != digest(resource(root, script)):
        raise ExpertError("已登记业务脚本发生变化，请重新登记 Workspace", 409)
    executable = str(root / ".venv/bin/python") if runtime == ".venv/bin/python" else shutil.which(runtime)
    if runtime not in ("node", "python3", ".venv/bin/python", "sh", "bash") or not executable:
        raise ExpertError("业务脚本解释器不可用", 503)
    cmd = [executable] + (["-B"] if runtime in ("python3", ".venv/bin/python") else []) + [str(root / script)]
    if argument is not None:
        cmd.append(str(argument))
    if env is None:
        with transaction() as db:
            env = runner_env(db)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        child = subprocess.Popen(cmd, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 env=env, start_new_session=True, bufsize=0)
    except OSError as exc:
        raise ExpertError("业务脚本启动失败", 503) from exc
    end, total, out = time.monotonic() + seconds, 0, bytearray()
    try:
        with selectors.DefaultSelector() as poll:
            for fd in (child.stdout, child.stderr):
                poll.register(fd, selectors.EVENT_READ)
            data = memoryview(encode(body).encode() if argument is None else b"")
            if data:
                os.set_blocking(child.stdin.fileno(), False)
                poll.register(child.stdin, selectors.EVENT_WRITE)
            else:
                child.stdin.close()
            while poll.get_map():
                remaining = end - time.monotonic()
                if remaining <= 0 or (cancel is not None and cancel.is_set()):
                    raise TimeoutError
                for selected, _ in poll.select(min(remaining, 0.2) if cancel is not None else remaining):
                    fd = selected.fileobj
                    if fd is child.stdin:
                        data = data[os.write(fd.fileno(), data):]
                        if not data:
                            poll.unregister(fd)
                            fd.close()
                        continue
                    block = os.read(fd.fileno(), 16384)
                    if not block:
                        poll.unregister(fd)
                        continue
                    total += len(block)
                    if total > limit:
                        raise ValueError("output")
                    if fd is child.stdout:
                        out.extend(block)
        while child.poll() is None:
            remaining = end - time.monotonic()
            if remaining <= 0 or (cancel is not None and cancel.is_set()):
                raise TimeoutError
            try:
                child.wait(timeout=min(remaining, 0.2) if cancel is not None else remaining)
            except subprocess.TimeoutExpired:
                continue
        if child.returncode != 0:
            raise ValueError("exit")
        result = json.loads(out)
        if not isinstance(result, dict):
            raise ValueError("receipt")
        return result
    except (OSError, TimeoutError, ValueError, subprocess.TimeoutExpired) as exc:
        # 只终止本次启动的进程组，不重放已有副作用。
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait()
        raise ExpertError("业务脚本执行结果未获确认，请先核对副作用", 502, "EXECUTION_INDETERMINATE") from exc
    finally:
        for fd in (child.stdin, child.stdout, child.stderr):
            fd.close()


def invoke(release, args):
    admit_new_task()
    fields(args, {"operation", "input"})
    op, data = args.get("operation"), args.get("input", "")
    entry = release.get("expert", {}).get("invocations", {}).get(op) if isinstance(op, str) else None
    if not entry:
        raise ExpertError("Workspace 未声明该调用", 404)
    if not isinstance(data, str) or len(data.encode()) > 16384:
        raise ExpertError("业务调用输入无效")
    result = call_script(release, entry["runtime"], entry["script"], {"operation": op, "input": data},
                         seconds=entry.get("timeoutMs", 60000) / 1000)
    if result.get("ok") is not True or not isinstance(result.get("message"), str):
        raise ExpertError("业务脚本未返回成功回执", 502, "EXECUTION_INDETERMINATE")
    return {"ok": True, "operation": op, "message": result["message"], "result": result.get("data")}


def parameters(declarations, values):
    fields(values, set(declarations))
    checked = {}
    for key, spec in declarations.items():
        if key not in values:
            if "default" in spec:
                checked[key] = spec["default"]
                continue
            if spec.get("required"):
                raise ExpertError("缺少业务参数：" + key)
            continue
        val = values[key]
        group = val if spec.get("multiple") else [val]
        if not isinstance(group, list) or not group:
            raise ExpertError("无效的重复业务参数")
        for v in group:
            kind = spec.get("type", "string")
            if ((kind == "string" and (not isinstance(v, str) or not spec.get("minLength", 0) <= len(v) <= spec.get("maxLength", 16384)))
                    or (kind == "integer" and type(v) is not int) or (kind == "number" and type(v) not in (float, int))
                    or (kind == "object" and not isinstance(v, dict)) or (kind == "array" and not isinstance(v, list))
                    or (kind == "string" and "pattern" in spec and re.search(spec["pattern"], v) is None)
                    or (kind == "boolean" and type(v) is not bool) or ("enum" in spec and v not in spec["enum"])
                    or (kind in ("integer", "number") and not spec.get("minimum", v) <= v <= spec.get("maximum", v))):
                raise ExpertError("业务参数不符合声明：" + key)
        checked[key] = val
    return checked


def start_input(db, release, raw, supplied=None):
    declaration = release.get("expert", {}).get("commands", {}).get("start", {})
    values, goal = {}, raw
    specs = declaration.get("parameters", {})
    if supplied is not None:
        values = parameters(specs, supplied)
    elif specs:
        # 只对显式参数值做 shell 解码；正文里的引号、缩进和换行按原样传递。
        parts, offset, search_from = [], 0, 0
        option = re.compile(r"(?<!\S)--([\w-]+)(?==|\s|$)")
        while match := option.search(raw, search_from):
            key = match[1]
            if key not in specs and raw[:match.start()].strip():
                # 正文中可能是在讨论其它命令的选项。
                search_from = match.end()
                continue
            if key not in specs or key in values:
                raise ExpertError("未知或重复的业务参数")
            start = match.end()
            if raw[start:start + 1] == "=":
                start += 1
            else:
                while start < len(raw) and raw[start].isspace():
                    start += 1
                if option.match(raw, start):
                    raise ExpertError("业务参数缺少值")
            stream = io.StringIO(raw[start:])
            lexer = shlex.shlex(stream, posix=True)
            lexer.whitespace_split, lexer.commenters = True, ""
            try:
                value = lexer.get_token()
            except ValueError as exc:
                raise ExpertError("业务参数的引号未闭合") from exc
            if value is None:
                raise ExpertError("业务参数缺少值")
            values[key] = value
            parts.append(raw[offset:match.start()])
            offset = start + stream.tell()
            search_from = offset
        if parts:
            goal = ("".join(parts) + raw[offset:]).strip()
        values = parameters(specs, values)
    resolver = declaration.get("task_id_resolver")
    if not resolver:
        return None, goal, values
    result = call_script(release, "python3", resolver, {"input": goal}, seconds=10, limit=16384, env=runner_env(db))
    if (set(result) != {"input", "taskId"} or not isinstance(result["input"], str) or not result["input"].strip()
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", result["taskId"])):
        raise ExpertError("Workspace 返回的 Task ID 或输入无效")
    return result["taskId"], result["input"], values


def notify(task_key, owner, kind, directory):
    with transaction(write=True) as db:
        task = get(db, "task", task_key)
        if task["owner"] != owner:
            return
        release = get(db, "task-definition", task_key)
        decl = release.get("expert", {}).get("notifications")
        if not decl or kind not in decl["events"]:
            return
        sequence = len(task["events"])
        key = digest([task_key, task["runId"], task["writerEpoch"], kind, sequence])
        if find(db, "notification", key):
            return
        event = {"eventId": key, "event": kind, "taskId": task["taskId"], "runId": task["runId"], "purpose": task["purpose"],
                 "status": task["status"], "occurredAt": now(), "sequence": sequence, "taskInput": task["input"],
                 "artifacts": [a.get("path", a.get("label", "")) for r in task["results"] for a in r.get("files", [])]}
        put(db, "notification", key, {"event": event, "status": "submitting"})
    try:
        source = {"taskId": task["taskId"], "runId": task["runId"], "taskInput": task["input"], "event": event}
        params = {**mapped(decl.get("parameters", {}), source), "event": event}
        refs = mapped(decl.get("files", {}), {**source, "parameters": params})
        files = {}
        for name, raw in refs.items():
            ref = Path(raw)
            if ref.is_absolute() or ".." in ref.parts or _is_denied(ref):
                raise ExpertError("通知业务路径无效")
            files[name] = str(directory / "work" / ref)
        folder = directory / ".notifications"
        ensure_private_directory(folder)
        path = folder / (key + ".json")
        with path.open("x") as stream:
            stream.write(encode({"operation": decl.get("operation", "notify"), "parameters": params, "files": files}))
        result = call_script(release, decl["runtime"], decl["script"], None, argument=path)
        if result.get("eventId") != key or result.get("status") not in ("sent", "failed", "unknown", "skipped"):
            raise ExpertError("通知回执无效")
        status = result["status"]
    except (ExpertError, OSError, ValueError, TypeError):
        status = "unknown"
    with transaction(write=True) as db:
        put(db, "notification", key, {"event": event, "status": status, "at": now()})
        task = get(db, "task", task_key)
        task.setdefault("notifications", []).append({"eventId": key, "event": kind, "status": status})
        put(db, "task", task_key, task)
