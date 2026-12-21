from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from starlette.websockets import WebSocketDisconnect

from apps.api import expert_commands, expert_tasks, projects
from apps.api.expert_acp_runner import ADAPTERS, executable, check_stages
from apps.api.expert_acp_sandbox import check_material, protected_paths
from apps.api.expert_acp_state import current_run, enqueue, open_events, permission_answer, record, session_view, timeline
from apps.api.expert_recovery import reconcile
from apps.api.expert_store import ExpertError, active_project, admit_new_task, base_state_root, encode, fields, find, get, now, put, records, text, transaction


def options(db):
    root = projects.resolve_project(active_project.get()).root.resolve()
    return {"cwd": str(root), "runners": [{"id": k, "command": v, "installed": bool(executable(k))} for k, v in ADAPTERS.items()],
            "workflows": [{"id": r["id"], "name": r["design"]["title"], "cwd": r.get("sourceRoot") or str(root)}
                          for r in records(db, "release") if expert_tasks.service(db, r)["running"]]}


def create(db, params):
    admit_new_task()
    opts = fields((params.get("_meta") or {}).get("workbench", {}), {"workspace", "runner", "model"})
    directory = Path(text(params.get("cwd"), "cwd", 4096))
    if not directory.is_absolute() or not directory.is_dir():
        raise ExpertError("cwd 须为存在的绝对目录")
    directory = directory.resolve()
    check_material(directory, protected_paths() | {base_state_root()})
    if any(params.get(k) for k in ("mcpServers", "additionalDirectories", "systemPrompt", "configOptions")):
        raise ExpertError("此入口未开放附加服务器、目录或客户端系统配置", 403)
    base = projects.resolve_project(active_project.get()).root.resolve()
    workspace = opts.get("workspace")
    if workspace:
        definition = get(db, "release", text(workspace, "Workspace", 128))
        if not expert_tasks.service(db, definition)["running"]:
            raise ExpertError("此 Workspace 已暂停受理", 409)
        if directory != Path(definition.get("sourceRoot") or base).resolve():
            raise ExpertError("cwd 与已登记的 Workspace 不匹配", 403)
        if opts.get("runner") or opts.get("model"):
            raise ExpertError("已登记流程使用其 Stage 的 runner 和模型")
        if definition.get("expert", {}).get("commands", {}).get("start", {}).get("task_id_resolver"):
            raise ExpertError("此 Workspace 使用业务 Task ID 解析器，尚未迁移其主会话别名", 409)
    else:
        if active_project.get() != "global" and not directory.is_relative_to(base):
            raise ExpertError("目录超出当前项目", 403)
        runner = opts.get("runner", "codex")
        if runner not in ADAPTERS:
            raise ExpertError("请选择已登记的 ACP 执行器")
        settings = {"workspaceTools": True}
        if opts.get("model"):
            settings["model"] = text(opts["model"], "模型", 160)
        workspace = "@acp"
        definition = {"id": workspace, "acpWorkingDirectory": str(directory), "skills": {"general":
            "根据目标自行规划和执行，在需要时报告计划。按需读取指定资料，交付结果写入 Attempt。"},
            "design": {"title": "通用任务", "stages": [{"id": "work", "runner": runner, "settings": settings,
            "steps": [{"id": "deliver", "skill": "general", "instruction": "按用户目标完成任务", "output": "result.md"}]}]}}
    definition = {**definition, "acpWorkingDirectory": str(directory)}
    check_stages(definition)
    sid = str(uuid.uuid4())
    key = workspace + "/" + sid
    open_events(db)
    put(db, "acp-session", sid, {"key": key, "cwd": str(directory), "workspace": workspace})
    put(db, "task-definition", key, definition)
    record(db, sid, "任务主会话已创建")
    return sid


def prompt_text(params):
    blocks = params.get("prompt")
    if not isinstance(blocks, list) or not blocks or any(not isinstance(b, dict) or b.get("type") != "text"
                                                        or not isinstance(b.get("text"), str) for b in blocks):
        raise ExpertError("此会话接受文本输入")
    return text("\n".join(b["text"] for b in blocks), "任务输入")


def start(db, session, prompt):
    admit_new_task()
    root = get(db, "acp-session", session)
    name, key = root["workspace"], root["key"]
    if find(db, "task", key):
        raise ExpertError("任务已经受理。重连请加载会话，执行中的补充要求请使用干预操作", 409)
    release = get(db, "task-definition", key)
    if name != "@acp" and not expert_tasks.service(db, release)["running"]:
        raise ExpertError("此 Workspace 已暂停受理", 409)
    occupied = sum(1 for t in records(db, "task") if t["workspace"] == name
                   and (t["status"] in expert_tasks.ACTIVE or expert_tasks.group_alive(t.get("pid"))))
    if occupied >= 4:
        raise ExpertError("Workspace 已达到 4 个并发任务上限", 429)
    _, goal, values = expert_commands.start_input(db, release, prompt)
    task = {"key": key, "taskId": session, "runId": str(uuid.uuid4()), "workspace": name, "input": goal,
            "rawInput": prompt, "commandInput": {"command": "start", "parameters": values}, "transport": "acp",
            "workLayout": "run", "purpose": "run", "createdAt": now(), "events": [], "results": [],
            "stages": expert_tasks.new_stages(release)}
    record(db, session, "已受理任务，正在启动独立宿主")
    return expert_tasks.launch(db, task)["runId"]


def cancel(db, session, run_id):
    root = get(db, "acp-session", session)
    task = current_run(db, session, run_id)
    if task["status"] in ("starting", "running"):
        task["status"] = "stopping"
        expert_tasks.event(task, "主会话已请求取消")
        record(db, session, "已请求取消，等待执行器结束")
        put(db, "task", root["key"], task)
    return {"runId": run_id, "status": task["status"]}


def reconcile_session(db, session, run_id):
    task = current_run(db, session, run_id)
    if expert_tasks.summary(task)["status"] != "degraded":
        raise ExpertError("只能核对宿主已退出且尚未收尾的 Run", 409)
    receipt = reconcile(db, task)
    record(db, session, f"已核对执行记录，恢复 {len(receipt['recoveredAttempts'])} 个结果，"
                        f"另有 {len(receipt['unconfirmedAttempts'])} 次执行待人工核对")
    return receipt


async def serve(socket):
    await socket.accept()
    lock = asyncio.Lock()
    attached = None
    loaded_run = None
    watcher = None
    initialized = False
    pending_prompt = None
    approvals = {}

    async def send(**message):
        async with lock:
            await socket.send_json({"jsonrpc": "2.0", **message})

    async def replay(session, cursor):
        while True:
            with transaction() as db:
                rows = timeline(db, session, cursor)
            for seq, message in rows:
                await send(method="session/update", params={"sessionId": session, "_meta": {"workbench": {"seq": seq}},
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": message + "\n"}}})
                cursor = seq
            if len(rows) < 100:
                return cursor

    async def publish(session, cursor):
        nonlocal pending_prompt
        previous = None
        while True:
            cursor = await replay(session, cursor)
            with transaction() as db:
                view = session_view(db, session)
            if view != previous:
                # 大型快照由 HTTP 获取。所有 WebSocket 客户端都能先收到有界的状态变更。
                packet = view if len(encode(view).encode()) < 256 * 1024 else {
                    "sessionId": session, "runId": view.get("runId"), "status": view["status"], "fetchSnapshot": True}
                await send(method="_workbench/state", params=packet)
                previous = view
            outstanding = {p["id"] for a in view["attempts"] for p in a["permissions"] if "answer" not in p}
            for key in approvals.keys() - outstanding:
                del approvals[key]
            for a in view["attempts"]:
                for p in a["permissions"]:
                    if "answer" in p or p["id"] in approvals:
                        continue
                    approvals[p["id"]] = a["attemptId"]
                    await send(id=p["id"], method="session/request_permission", params={"sessionId": session,
                        "toolCall": {"toolCallId": p["id"], "title": p["title"]}, "options": p["options"]})
            if pending_prompt is not None and view["status"] not in expert_tasks.ACTIVE | {"ready"}:
                request_id, pending_prompt = pending_prompt, None
                if view["status"] in ("stopped", "succeeded"):
                    await send(id=request_id, result={"stopReason": "cancelled" if view["status"] == "stopped" else "end_turn"})
                else:
                    await send(id=request_id, error={"code": -32000, "message": view["reason"] or "宿主已退出，结果待核对"})
            await asyncio.sleep(0.3)

    try:
        while True:
            frame = await socket.receive()
            if frame["type"] == "websocket.disconnect":
                break
            data = frame.get("text")
            if data is None:
                await socket.close(code=1003)
                break
            if len(data.encode()) > 65536:
                await socket.close(code=1009)
                break
            request_id, method = None, None
            try:
                msg = json.loads(data)
                if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                    raise ExpertError("无效的 JSON-RPC 2.0 消息")
                request_id, method = msg.get("id"), msg.get("method")
                if request_id is not None and type(request_id) not in (str, int):
                    raise ExpertError("请求 ID 无效")
                if method is None and request_id in approvals:
                    aid = approvals[request_id]
                    outcome = msg.get("result", {}).get("outcome", {})
                    choice = outcome.get("optionId")
                    if not (outcome.get("outcome") == "selected" and isinstance(choice, str)
                            or outcome.get("outcome") == "cancelled" and choice is None):
                        raise ExpertError("无效的单次权限答复")
                    with transaction(write=True) as db:
                        receipt = permission_answer(db, attached, aid, request_id, choice)
                    del approvals[request_id]
                    await send(method="_workbench/permission_decision", params=receipt)
                    continue
                if request_id is None and method != "session/cancel":
                    continue
                params = msg.get("params", {})
                if not isinstance(params, dict):
                    raise ExpertError("请求参数须为对象")
                if method == "initialize":
                    if type(params.get("protocolVersion")) is not int or params["protocolVersion"] < 1:
                        raise ExpertError("需要 ACP v1")
                    initialized = True
                    result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True},
                              "agentInfo": {"name": "sn-workbench", "version": "1"}, "authMethods": [],
                              "_meta": {"workbench": {"steer": True, "state": True, "reconcile": True}}}
                elif not initialized:
                    raise ExpertError("请先 initialize")
                elif method in ("session/new", "session/load"):
                    if attached:
                        raise ExpertError("此连接已有主会话", 409)
                    cursor = (params.get("_meta") or {}).get("workbench", {}).get("after", 0)
                    if type(cursor) is not int or cursor < 0:
                        raise ExpertError("无效的事件游标")
                    with transaction(write=method == "session/new") as db:
                        sid = create(db, params) if method == "session/new" else text(params.get("sessionId"), "sessionId", 128)
                        root = get(db, "acp-session", sid)
                        if method == "session/load":
                            cwd = Path(text(params.get("cwd"), "cwd", 4096))
                            if not cwd.is_absolute() or str(cwd.resolve()) != root["cwd"] or params.get("mcpServers"):
                                raise ExpertError("会话目录或能力不匹配", 403)
                            task = find(db, "task", root["key"])
                            loaded_run = task["runId"] if task else None
                            expected = (params.get("_meta") or {}).get("workbench", {}).get("runId", loaded_run)
                            if expected != loaded_run:
                                raise ExpertError("任务已切换 Run，请刷新后核对", 409)
                    attached = sid
                    if method == "session/load":
                        cursor = await replay(sid, cursor)
                    await send(id=request_id, result={"sessionId": sid} if method == "session/new" else {})
                    watcher = asyncio.create_task(publish(sid, cursor))
                    continue
                elif not attached or params.get("sessionId") != attached:
                    raise ExpertError("请先加载此项目的主会话", 403)
                elif method == "session/prompt":
                    with transaction(write=True) as db:
                        loaded_run = start(db, attached, prompt_text(params))
                    await send(method="_workbench/accepted", params={"sessionId": attached, "runId": loaded_run})
                    pending_prompt = request_id
                    continue
                elif method in ("session/cancel", "_workbench/cancel", "_workbench/steer"):
                    expected = params.get("runId", loaded_run)
                    if expected != loaded_run:
                        raise ExpertError("任务已切换 Run，请刷新后核对", 409)
                    with transaction(write=True) as db:
                        if method == "_workbench/steer":
                            result = enqueue(db, attached, params.get("attemptId"), prompt_text(params), expected)
                        else:
                            result = cancel(db, attached, expected)
                    if request_id is None:
                        continue
                elif method == "_workbench/reconcile":
                    with transaction(write=True) as db:
                        result = reconcile_session(db, attached, text(params.get("runId"), "runId", 128))
                else:
                    await send(id=request_id, error={"code": -32601, "message": "未知 ACP 方法"})
                    continue
                await send(id=request_id, result=result)
            except (ExpertError, ValueError, TypeError, AttributeError, RecursionError) as exc:
                if request_id is not None or method is None:
                    await send(id=request_id, error={"code": -32602 if not isinstance(exc, ExpertError) or exc.status == 400 else -32000,
                        "message": str(exc) if isinstance(exc, ExpertError) else "无效的请求内容"})
                elif method == "session/cancel":
                    await send(method="_workbench/control_error", params={"message": str(exc)})
    except WebSocketDisconnect:
        pass
    finally:
        if watcher:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
