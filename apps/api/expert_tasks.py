from __future__ import annotations

import os
import asyncio
import json
import subprocess
import threading
import uuid
from datetime import datetime, timedelta, timezone

from apps.api.expert_store import ExpertError, admit_new_task, base_state_root, digest, encode, fields, find, get, identifier, now, put, records, state_root, text, transaction
from apps.api import expert_commands as commands
from apps.api import expert_models as models
from apps.api.expert_recovery import reconcile, verify_committed
from apps.api.expert_runners import runner_env
from apps.workspace.paths import WB_ROOT, agent_python_cmd


OPERATIONS = {
    "health": ("查询 Workspace 健康状态", []), "info": ("查询工作区能力", []),
    "invoke": ("执行 Workspace 声明的业务脚本", ["operation"]),
    "repair": ("根据已保存的 Attempt 回执恢复状态", ["taskId"]),
    "action": ("按冻结的参数创建关联操作任务", ["sourceTaskId", "action", "parameters"]),
    "help": ("读取专家说明和接口", []), "list": ("查询任务", []),
    "status": ("查询本次执行和步骤", ["taskId"]), "result": ("查询已接纳的公开结果", ["taskId"]),
    "start": ("启动新的任务", ["input"]), "stop": ("请求停止当前执行", ["taskId"]),
    "continue": ("接续未完成的步骤", ["taskId"]), "restart": ("从头或指定阶段重新执行", ["taskId"]),
}
READ = {"help", "list", "status", "result", "health", "info"}
ACTIVE = {"starting", "running", "stopping"}


def catalog():
    return {"apis": [{"name": op, "description": desc, "required": required, "readOnly": op in READ}
                     for op, (desc, required) in OPERATIONS.items()],
            "fields": {"page": {"default": 1}, "pageSize": {"default": 20}, "input": {"default": ""}}}


def service(db, release):
    saved = find(db, "service", release["id"]) or {}
    return {"name": release["id"], "running": saved.get("enabled", True), "root": release.get("sourceRoot") or str(state_root() / "tasks"),
            "description": release["design"]["title"]}


def services(db):
    return [service(db, release) for release in records(db, "release")]


def manage(db, name, op):
    release = get(db, "release", name)
    if op in ("start", "stop", "restart"):
        put(db, "service", name, {"enabled": op != "stop", "at": now()})
    elif op == "logs":
        return {"logs": [{"taskId": t["taskId"], **event} for t in records(db, "task")
                         if t["workspace"] == name for event in t["events"][-8:]][:100]}
    elif op != "status":
        raise ExpertError("未知 Workspace 服务操作", 404)
    return service(db, release)


def task_for(db, workspace, task_id):
    task_id = text(task_id, "Task ID", 128)
    task = find(db, "task", workspace + "/" + task_id) or get(db, "task", task_id)
    if task["workspace"] != workspace:
        raise ExpertError("Task 不属于此 Workspace", 404)
    return task


def group_alive(pid):
    if not pid:
        return False
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def actions(task):
    can_resume = task["status"] in {"failed", "stopped"} or task["status"] in ACTIVE and not group_alive(task.get("pid"))
    can_resume = can_resume and not group_alive(task.get("pid"))
    return {"stop": {"allowed": task["status"] in {"starting", "running"} and group_alive(task.get("pid"))},
            "continue": {"allowed": can_resume and not task.get("uncertain")}, "restart": {"allowed": task.get("purpose", "run") == "run" and
              task["status"] in ("failed", "succeeded") and not group_alive(task.get("pid"))}}


def summary(task):
    status = task["status"]
    observed = "degraded" if status in ACTIVE and not group_alive(task.get("pid")) else status
    return {k: task[k] for k in ("taskId", "runId", "createdAt", "updatedAt", "workspace")} | {
        "status": observed, "taskInput": task["input"], "controlState": status,
        **({"sessionId": task["taskId"]} if task.get("transport") == "acp" else {})}


def pagination(values, args):
    page, size = args.get("page", 1), args.get("pageSize", 20)
    if type(page) is not int or type(size) is not int or page < 1 or not 1 <= size <= 100:
        raise ExpertError("无效分页参数")
    return values[(page - 1) * size:page * size], {
        "page": page, "pageSize": size, "total": len(values), "totalPages": max(1, (len(values) + size - 1) // size)}


def event(task, message):
    task["updatedAt"] = now()
    task["events"].append({"at": task["updatedAt"], "message": message, "runId": task["runId"]})


def new_stages(release):
    return [{"stageId": stage["id"], "runner": stage["runner"], "status": "pending",
             "steps": [{"stepId": step["id"], "status": "pending", "attempts": []} for step in stage["steps"]]}
            for stage in release["design"]["stages"]]


def launch(db, task):
    if task.get("transport") == "acp":
        from apps.api.expert_acp_runner import check_stages
        check_stages(get(db, "task-definition", task["key"]))
    task["status"] = "starting"
    task["writerEpoch"] = task.get("writerEpoch", 0) + 1
    task["owner"] = identifier()
    event(task, "已受理本次执行")
    # 子进程须先取得 SQLite 写事务并匹配 owner；父事务未提交不能开始执行。
    cmd = agent_python_cmd("-m", "apps.api.expert_worker", task.get("key", task["taskId"]), task["owner"])
    env = runner_env(db)
    env["SN_EXPERT_DATA_DIR"] = str(state_root())
    if task.get("transport") == "acp":
        env["SN_EXPERT_ACP_PRIVATE_ROOT"] = str(base_state_root())
    try:
        child = subprocess.Popen(cmd, cwd=WB_ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise ExpertError("无法启动 Python Task 宿主", 503) from exc
    threading.Thread(target=child.wait, daemon=True).start()
    task["pid"] = child.pid
    put(db, "task", task.get("key", task["taskId"]), task)
    return summary(task)


def workspace_op(db, name, op, args, *, auto_enable=False):
    if op in ("start", "restart", "action", "invoke"):
        admit_new_task()
    release = get(db, "release", name)
    if op not in OPERATIONS:
        raise ExpertError("此 Workspace 未声明该操作", 404)
    if op == "health":
        fields(args, set())
        return {"ok": True, **service(db, release)}
    if op in ("help", "info"):
        fields(args, set())
        expert = release.get("expert", {})
        return {**catalog(), "expert": {"name": name, "description": release["design"]["title"],
                "actions": [{"name": n, **a} for n, a in expert.get("actions", {}).items()],
                "invocations": [{"name": n, **{k: v for k, v in a.items() if k not in ("script", "runtime")}}
                                for n, a in expert.get("invocations", {}).items()],
                "inputUsage": "提交本次流程使用的任务输入。"}, "capabilities": {"taskListFilterQuery": True, "taskControl": True,
                "independentTaskProcesses": True, "stepTimeline": True, "publicResults": True}}
    if op == "list":
        fields(args, {"page", "pageSize", "statusFilter", "queryId"})
        selected = args.get("statusFilter")
        values = [summary(t) for t in records(db, "task") if t["workspace"] == name]
        if selected:
            values = [t for t in values if t["status"] == selected]
        values.sort(key=lambda t: t["updatedAt"], reverse=True)
        rows, pages = pagination(values, args)
        if selected:
            key = digest([name, selected, [(t["taskId"], t["updatedAt"]) for t in values]])
            if args.get("queryId", key) != key:
                raise ExpertError("任务清单已更新，请刷新后重新筛选", 409)
            pages.update(queryId=key, complete=True)
        return {**pages, "tasks": rows}
    if op == "invoke":
        raise ExpertError("业务调用请通过 Workspace 调用入口提交")
    if op == "action":
        fields(args, {"sourceTaskId", "action", "parameters"})
        source = task_for(db, name, args.get("sourceTaskId"))
        selected = text(args.get("action"), "业务操作", 64)
        if source["status"] not in ("succeeded", "failed") or group_alive(source.get("pid")):
            raise ExpertError("来源 Task 尚未完整收尾", 409)
        declaration = release.get("expert", {}).get("actions", {}).get(selected)
        if not declaration:
            raise ExpertError("Workspace 未声明该操作")
        if any(t["workspace"] == name and t.get("parentTaskId") == source["taskId"] and
               (t["status"] in ACTIVE or group_alive(t.get("pid"))) for t in records(db, "task")):
            raise ExpertError("来源 Task 已有关联操作正在执行", 409)
        task_input = {"sourceTaskId": source["taskId"], "action": selected,
                      "parameters": commands.parameters(declaration["parameters"], args.get("parameters"))}
    elif op == "start":
        fields(args, {"input", "parameters"})
        text(args.get("input"), "任务输入")
        task_input = args["input"]
    else:
        allowed = {"status": set(), "result": {"page", "pageSize"}, "repair": {"parameters"}, "stop": {"expectedRunId"}, "continue": {"expectedRunId", "parameters"},
                   "restart": {"stage", "expectedRunId"}}
        fields(args, {"taskId"} | allowed[op])
        task = task_for(db, name, args.get("taskId"))
        if "expectedRunId" in args and args["expectedRunId"] != task["runId"]:
            raise ExpertError("Task 已进入新的 Run", 409)
        if op == "repair":
            if "parameters" in args:
                frozen = get(db, "task-definition", task.get("key", task["taskId"]))
                commands.parameters(frozen.get("expert", {}).get("commands", {}).get("continue", {}).get("parameters", {}), args["parameters"])
            if group_alive(task.get("pid")):
                raise ExpertError("当前宿主尚未释放执行权", 409)
            return reconcile(db, task)
        if op == "status":
            view = summary(task)
            reason = ("原宿主进程已退出，可核对已保存的 Attempt 并恢复。" if view["status"] == "degraded" else task.get("reason"))
            stages = [{**s, "steps": [{**step, "attemptCount": sum(len(b["attempts"]) for b in step.get("branches", [step]))}
                                      for step in s["steps"]]} for s in task["stages"]]
            return {"task": {**view, "actions": actions(task), "stageRuns": stages, "reason": reason,
                             "issues": [{"reason": reason}] if reason else []},
                    "timeline": task["events"], "source": "saved-state"}
        if op == "result":
            public = [{k: r[k] for k in ("stageId", "stepId", "summary", "artifacts")} for r in task["results"] if r.get("public", True)]
            rows, pages = pagination(public, args)
            return {**pages, "taskId": task["taskId"], "runId": task["runId"], "status": task["status"],
                    "availability": "available" if public else "not-declared", "complete": task["status"] == "succeeded", "results": rows}
    if op != "stop" and not service(db, release)["running"]:
        if auto_enable:
            manage(db, name, "start")
        else:
            raise ExpertError("Workspace 已暂停受理，请先启动服务", 409)
    if op in ("start", "action", "continue", "restart"):
        occupied = sum(t["taskId"] != args.get("taskId") and t["workspace"] == name and
                       (t["status"] in ACTIVE or group_alive(t.get("pid"))) for t in records(db, "task"))
        if occupied >= 4:
            raise ExpertError("Workspace 已达到 4 个并发任务上限", 429, "HTTP_CAPACITY")
    if op in ("start", "action"):
        task_id, values, definition = None, {}, release
        if op == "start":
            task_id, task_input, values = commands.start_input(db, release, task_input, args.get("parameters"))
        else:
            definition = {**release["actions"][selected], "scriptHashes": release["scriptHashes"]}
        task = {"taskId": task_id or identifier("task-"), "runId": str(uuid.uuid4()), "workspace": name, "input": task_input,
                "workLayout": "run", "parentRunId": source["runId"] if op == "action" else None,
                "rawInput": args.get("input"), "commandInput": {"command": "start", "parameters": values},
                "purpose": "action" if op == "action" else "run", "parentTaskId": args.get("sourceTaskId"),
                "createdAt": now(), "events": [], "results": [], "stages": new_stages(definition)}
        task["key"] = name + "/" + task["taskId"]
        if find(db, "task", task["key"]):
            raise ExpertError("Task ID 已存在", 409)
        put(db, "task-definition", task["key"], definition)
        return launch(db, task)
    if not actions(task)[op]["allowed"]:
        raise ExpertError("当前任务状态或宿主身份不允许此操作", 409)
    if op == "stop":
        task["status"] = "stopping"
        event(task, "已登记停止请求")
        put(db, "task", task.get("key", task["taskId"]), task)
        return summary(task)
    if op == "restart":
        start = 0
        partial = "stage" in args
        if partial:
            start = next((i for i, s in enumerate(task["stages"]) if s["stageId"] == args["stage"]), -1)
            if start < 0 or any(s["status"] != "succeeded" for s in task["stages"][:start]):
                raise ExpertError("目标阶段无效或上游尚未成功提交", 409)
            verify_committed(db, task, task["stages"][:start])
        put(db, "past-run", task["runId"] + ("/" + str(task["writerEpoch"]) if partial else ""), task)
        if not partial:
            task["runId"] = str(uuid.uuid4())
            task["workLayout"] = "run"
            task.pop("sourceRoot", None)
        snapshot = find(db, "task-definition", task.get("key", task["taskId"])) or release
        task["stages"] = task["stages"][:start] + new_stages(snapshot)[start:]
        prefix = {s["stageId"] for s in task["stages"][:start]}
        task["results"] = [result for result in task["results"] if result["stageId"] in prefix]
        task["events"] = []
        task.pop("uncertain", None)
    elif op == "continue":
        stopping = task["status"] == "stopping"
        receipt = reconcile(db, task)
        if receipt["unconfirmedAttempts"] or task["status"] == "succeeded" or stopping:
            return receipt
        frozen = find(db, "task-definition", task.get("key", task["taskId"])) or release
        values = commands.parameters(frozen.get("expert", {}).get("commands", {}).get("continue", {}).get("parameters", {}), args.get("parameters", {}))
        task["commandInput"] = {"command": "continue", "parameters": values}
    task.pop("reason", None)
    task["launchEvent"] = "continued" if op == "continue" else "started"
    return launch(db, task)


async def repair_workspace(name, args):
    with transaction(write=True) as db:
        task = task_for(db, name, args.get("taskId"))
        before = task["status"]
        receipt = workspace_op(db, name, "repair", args)
        if receipt["unconfirmedAttempts"] or receipt["status"] == "succeeded" or before == "stopping":
            return receipt
        resume = {"taskId": task["taskId"], "expectedRunId": task["runId"]}
        if "parameters" in args:
            resume["parameters"] = args["parameters"]
        if receipt["status"] == "stopped":
            return {**receipt, "resumed": workspace_op(db, name, "continue", resume)}
        if receipt["status"] != "failed":
            return receipt
        config = models.connection(db)
        if not config["model"] or not config["endpoint"]:
            return {**receipt, "requiresReview": True, "reason": "请在工作台配置诊断模型，或人工核对失败原因。"}
        key = digest([name, task["taskId"], task["runId"], task["writerEpoch"], task.get("reason"), args.get("parameters")])
        previous = find(db, "diagnosis", key) or {}
        if previous.get("reply"):
            return previous["reply"]
        if previous.get("pid"):
            try:
                os.kill(previous["pid"], 0)
            except ProcessLookupError:
                pass
            else:
                raise ExpertError("本次失败已有诊断正在进行", 409)
        stamp = identifier()
        put(db, "diagnosis", key, {"stamp": stamp, "pid": os.getpid(), "at": now()})
        facts = {"reason": task.get("reason"), "stages": [{"stage": stage["stageId"], "status": stage["status"],
                 "steps": [{"id": s["stepId"], "status": s["status"]} for s in stage["steps"]]} for stage in task["stages"]]}
    try:
        prompt = ("你是只读的故障诊断员。只使用所给状态，不执行工具。仅对有明确证据的暂时性错误建议 retry。"
                  "源码、数据、授权或归因不明均选 manual。只返回 JSON，其中 decision 为 retry 或 manual，reason 为简短的中文依据。")
        answer = await models.turn(config, prompt, [{"role": "user", "text": encode(facts)}], [])
        assessment = fields(json.loads(answer["text"]), {"decision", "reason"})
        reason = text(assessment.get("reason"), "诊断依据", 2000)
        if assessment.get("decision") not in ("retry", "manual"):
            raise ExpertError("诊断模型未提供可验证的决定")
    except (Exception, asyncio.CancelledError) as exc:
        with transaction(write=True) as db:
            if get(db, "diagnosis", key)["stamp"] == stamp:
                put(db, "diagnosis", key, {"stamp": stamp, "at": now(), "status": "interrupted"})
        if isinstance(exc, asyncio.CancelledError):
            raise
        return {**receipt, "requiresReview": True, "reason": "诊断未取得有效回执，任务保留当前状态。"}
    with transaction(write=True) as db:
        current = task_for(db, name, args["taskId"])
        if get(db, "diagnosis", key)["stamp"] != stamp:
            raise ExpertError("诊断期间 Task 已变化，请重新读取", 409)
        if any(task.get(k) != current.get(k) for k in ("owner", "runId", "writerEpoch", "status", "uncertain")):
            put(db, "diagnosis", key, {"stamp": stamp, "status": "superseded"})
            return {"taskId": current["taskId"], "runId": current["runId"], "status": current["status"], "requiresReview": True,
                    "reason": "诊断期间 Task 已变化，请重新读取。"}
        reply = {**receipt, "requiresReview": assessment["decision"] == "manual", "reason": reason}
        if assessment["decision"] == "retry" and not current.get("uncertain"):
            try:
                reply["resumed"] = workspace_op(db, name, "continue", resume)
            except ExpertError as exc:
                put(db, "diagnosis", key, {"stamp": stamp, "status": "refused"})
                return {**reply, "requiresReview": True, "reason": str(exc)}
        put(db, "diagnosis", key, {"stamp": stamp, "at": now(), "reply": reply})
        return reply


def prepare(db, args):
    fields(args, {"workspace", "taskId", "op", "input", "source", "parameters"})
    name = args.get("workspace")
    version = get(db, "release", name)
    op = args.get("op")
    card = {"workspace": name, "serviceName": name, "op": op, "taskId": args.get("taskId"), "ticket": identifier(),
            "operationId": identifier(), "basis": {"source": args.get("source", "button")}}
    if op == "start" and card["taskId"] is None:
        text(args.get("input"), "任务输入")
        card["input"] = args["input"]
    elif op in ("stop", "continue"):
        t = task_for(db, name, card["taskId"])
        if not actions(t)[op]["allowed"]:
            raise ExpertError("当前状态不允许此操作", 409)
        card["basis"].update(runId=t["runId"], status=t["status"], checkedAt=now(), owner=t["owner"])
    else:
        raise ExpertError("确认卡操作或目标无效")
    if "parameters" in args:
        if op not in ("start", "continue"):
            raise ExpertError("此操作不接受业务参数")
        definition = get(db, "task-definition", t.get("key", t["taskId"])) if op == "continue" else version
        declarations = definition.get("expert", {}).get("commands", {}).get(op, {}).get("parameters", {})
        card["parameters"] = commands.parameters(declarations, args["parameters"])
    put(db, "ticket", card["ticket"], {"card": card, "version": digest(version),
                                      "expires": (datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()})
    return {**card, "basis": {k: v for k, v in card["basis"].items() if k != "owner"}}


def confirm(db, args, *, dismiss=False):
    fields(args, {"ticket", "workspace", "taskId"})
    record = get(db, "ticket", args.get("ticket"))
    c = record["card"]
    if args.get("workspace") != c["workspace"] or args.get("taskId") != c["taskId"]:
        raise ExpertError("确认目标不匹配", 409)
    if record.get("reply"):
        return record["reply"]
    db.execute("SAVEPOINT submit_card")
    try:
        if dismiss or record["expires"] < datetime.now(timezone.utc).timestamp():
            raise ExpertError("确认卡已取消或过期", 409)
        if record["version"] != digest(get(db, "release", c["workspace"])):
            raise ExpertError("Workspace 定义已变化，请重新准备", 409)
        data = {"input": c["input"]} if c["op"] == "start" else {"taskId": c["taskId"]}
        if "parameters" in c:
            data["parameters"] = c["parameters"]
        if c["taskId"]:
            t = task_for(db, c["workspace"], c["taskId"])
            if any(t[k] != c["basis"][k] for k in ("runId", "status", "owner")):
                raise ExpertError("任务状态已发生变化，请重新准备", 409)
        receipt = workspace_op(db, c["workspace"], c["op"], data, auto_enable=True)
        reply = {"operationId": c["operationId"], "status": 201 if c["op"] == "start" else 202,
                 "outcome": "accepted", "receipt": receipt, "recorded": True}
    except ExpertError as exc:
        db.execute("ROLLBACK TO submit_card")
        reply = {"operationId": c["operationId"], "status": exc.status, "outcome": "refused",
                 "receipt": {"error": {"code": exc.code, "message": str(exc)}}, "recorded": True}
    finally:
        db.execute("RELEASE submit_card")
    put(db, "ticket", c["ticket"], {**record, "reply": reply})
    return reply
