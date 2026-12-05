from __future__ import annotations

import re
from pathlib import Path

from apps.api.expert_drafts import release_value
from apps.api import expert_file_tools as files
from apps.api.expert_store import ExpertError, digest, fields, find, get, now, publish, put, records, set_draft, skills, text
from apps.api.expert_tasks import OPERATIONS, READ, manage, services, summary, task_for, workspace_op


DEFAULT = {"permissions": {"mode": "ask", "allow": [], "ask": [], "deny": []}, "readRoots": []}
RULE = re.compile(r"([a-z][a-z0-9_]{0,63}\*?|\*)(?:\(([^\r\n]{1,512})\))?")
STR = {"type": "string"}
INT = {"type": "integer"}
REV = {"type": ["integer", "null"]}


def settings(db, update=None):
    if update is None:
        return find(db, "config", "agent") or DEFAULT
    fields(update, {"permissions", "readRoots"})
    p = fields(update.get("permissions"), {"mode", "allow", "ask", "deny"})
    if p.get("mode") not in ("ask", "auto", "readonly"):
        raise ExpertError("权限模式无效")
    for group in ("allow", "ask", "deny"):
        rules = p.get(group)
        if not isinstance(rules, list) or len(rules) > 200 or any(not isinstance(r, str) or not RULE.fullmatch(r) for r in rules):
            raise ExpertError("工具权限规则无效")
    roots = update.get("readRoots")
    if not isinstance(roots, list) or len(roots) > 32:
        raise ExpertError("读取目录清单无效")
    resolved = []
    for raw in roots:
        directory = Path(text(raw, "读取根目录", 4096)).expanduser()
        if not directory.is_absolute() or not directory.is_dir():
            raise ExpertError("读取根目录必须是已有的绝对目录")
        resolved.append(str(directory.resolve()))
    return put(db, "config", "agent", {"permissions": p, "readRoots": resolved})


def permission(p, name, target, read_only):
    for group in ("deny", "ask", "allow"):
        for rule in p[group]:
            tool, pattern = RULE.fullmatch(rule).groups()
            if name != tool and not (tool.endswith("*") and name.startswith(tool[:-1])):
                continue
            if pattern is None:
                return group
            expression = re.escape(pattern).replace(r"\*\*", ".*").replace(r"\*", "[^/]*")
            if re.fullmatch(expression, target or ""):
                return group
    return "allow" if read_only or p["mode"] == "auto" else "deny" if p["mode"] == "readonly" else "ask"


def spec(name, description, props=None, required=()):
    return {"name": name, "description": description, "parameters": {"type": "object", "properties": props or {},
            "required": list(required), "additionalProperties": False}}


def tool_specs(profile):
    result = [
        spec("ask_human", "暂停并向用户提一个决定性问题", {"question": STR, "options": {"type": "array", "items": STR}}, ["question"]),
        spec("workspace_list_services", "列出可用专家 Workspace"),
        spec("workspace_start_service", "恢复 Workspace 的任务受理", {"workspace": STR}, ["workspace"]),
        spec("task_find", "按状态查找任务，latest 只取最近一次匹配", {"workspace": STR, "status": STR, "latest": {"type": "boolean"}}, ["workspace"]),
        spec("file_roots", "列出专家允许读取的目录"),
        spec("file_list", "列出允许目录的条目，可展开 1 至 3 层", {"path": STR, "depth": INT}, ["path"]),
        spec("file_search", "逐行检索允许的文件或目录，可启用正则表达式", {"path": STR, "query": STR, "regex": {"type": "boolean"}}, ["path", "query"]),
        spec("file_read", "按字节分页读取允许目录下的 UTF-8 文件", {"path": STR, "offset": INT, "maxBytes": INT}, ["path"]),
        spec("task_files", "读取当前 Task 的 Attempt 请求和结果证据", {"workspace": STR, "taskId": STR, "attemptId": STR}, ["taskId"]),
        spec("task_wait", "观测指定 Task 的当前 Run 直到终态或超时", {"workspace": STR, "taskId": STR, "timeoutSeconds": INT}, ["taskId"]),
        spec("note_save", "将经审核的复盘笔记保存到本机", {"title": STR, "content": STR}, ["title", "content"]),
        spec("note_list", "读取已保存的复盘笔记清单"),
        spec("note_search", "按标题或正文检索复盘笔记", {"query": STR}, ["query"]),
    ]
    for op, (desc, required) in OPERATIONS.items():
        props = {"workspace": STR, **dict.fromkeys(required, STR)}
        if op in ("list", "result"):
            props.update(page=INT, pageSize=INT)
        if op == "restart":
            props["stage"] = STR
        if op in ("action", "repair", "continue", "start"):
            props["parameters"] = {"type": "object"}
        if op == "invoke":
            props["input"] = STR
        result.append(spec("workspace_" + op, desc, props, required))
    if profile == "orchestrator":
        result.extend([
            spec("flow_list", "列出设计器已发布的流程版本"),
            spec("flow_read", "读取已发布的流程", {"release": STR}, ["release"]),
            spec("flow_draft_read", "读取当前草稿、修订号和可用 Skill"),
            spec("flow_draft_load", "载入一个已发布版本到当前草稿", {"release": STR, "revision": REV}, ["release", "revision"]),
            spec("flow_draft_update", '提交完整顺序流程和读取时的 revision。design={title,stages:[{id,name,runner,steps:[{id,skill,instruction,output}]}]}',
                 {"revision": REV, "design": {"type": "object"}}, ["design", "revision"]),
            spec("flow_publish", "发布已审阅的修订版", {"revision": INT}, ["revision"]),
            spec("flow_run", "以一个已发布版本启动新任务", {"release": STR, "input": STR}, ["release", "input"]),
        ])
    return result


def context(db, session, call):
    name, args = call["name"], call["args"]
    specs = {s["name"]: s["parameters"] for s in tool_specs(session["profile"])}
    if name not in specs:
        raise ExpertError("当前角色未声明此工具", 403)
    schema = specs[name]
    fields(args, set(schema["properties"]))
    if any(k not in args for k in schema["required"]):
        raise ExpertError("工具缺少必需参数")
    target = args.get("workspace") or session["workspace"]
    binding = None
    if (name.startswith("workspace_") and name != "workspace_list_services") or name in ("task_wait", "task_files", "task_find"):
        if not target or (session["workspace"] and target != session["workspace"]):
            raise ExpertError("请先绑定相应 Workspace", 409)
        task_id = args.get("sourceTaskId") if name == "workspace_action" else args.get("taskId")
        if task_id is not None:
            t = task_for(db, target, task_id)
            if session["selectedTaskId"] and session["selectedTaskId"] != t["taskId"]:
                raise ExpertError("工具调用与选中的任务不一致", 409)
            binding = (t["runId"], t["status"], t["owner"])
        if name in ("workspace_start", "workspace_action"):
            version = digest(get(db, "release", target))
            binding = (*(binding or ()), version)
        if name == "workspace_invoke":
            release = get(db, "release", target)
            entry = release.get("expert", {}).get("invocations", {}).get(args["operation"])
            if not entry or not isinstance(args.get("input", ""), str):
                raise ExpertError("请提供已登记的 Workspace 调用名称和文本输入")
            binding = (digest(release), args["operation"])
    if name in ("file_read", "file_list", "file_search"):
        _, path = files.locate(args.get("path"), file_roots(db))
        target = str(path)
    elif name in ("flow_run", "flow_draft_load"):
        target = text(args.get("release"), "流程版本", 80)
        if name == "flow_run":
            binding = (digest(get(db, "release", target)),)
    elif name == "flow_publish":
        target = session["id"]
    elif name == "note_save":
        target = text(args.get("title"), "笔记标题", 160)
    read_only = name not in {"flow_run", "flow_publish", "note_save", "workspace_start_service"} and name.removeprefix("workspace_") not in set(OPERATIONS) - READ
    return target, read_only, list(binding) if binding else None


def invoke(db, session, call, target):
    args, name = call["args"], call["name"]
    artifact = session["artifacts"].get("draft")
    value = artifact["value"] if artifact else {"design": None, "baseline": None, "release": None, "savedId": None}
    if name == "workspace_list_services":
        return {"workspaces": services(db)}
    if name == "workspace_start_service":
        return manage(db, target, "start")
    if name == "task_find":
        group = args.get("status")
        allowed = {"running": {"starting", "running", "stopping", "finalizing", "degrading"}, "failed": {"failed"},
                   "succeeded": {"succeeded"}, "stopped": {"stopped"}}
        if group is not None and group not in allowed or type(args.get("latest", False)) is not bool:
            raise ExpertError("任务查找条件无效")
        get(db, "release", target)
        rows = [summary(t) for t in records(db, "task") if t["workspace"] == target]
        matches = sorted((r for r in rows if group is None or r["status"] in allowed[group]), key=lambda r: r["updatedAt"], reverse=True)
        found = matches[:1] if args.get("latest") else matches
        return {"workspace": target, "scanned": len(rows), "complete": True, "unique": found[0]["taskId"] if len(found) == 1 else None,
                "matches": [{k: r[k] for k in ("taskId", "status", "updatedAt")} for r in found[:20]]}
    if name == "flow_list":
        return {"releases": [{"release": r["id"], "title": r["design"]["title"]} for r in records(db, "release") if r.get("kind") != "workspace"]}
    if name == "flow_read":
        return {"design": get(db, "release", args["release"])["design"]}
    if name.startswith("workspace_"):
        return workspace_op(db, target, name.removeprefix("workspace_"), {k: v for k, v in args.items() if k != "workspace"})
    if name == "flow_draft_read":
        return {"revision": artifact["revision"] if artifact else None, "value": value, "skills": list(skills())}
    if name == "flow_draft_update":
        return set_draft(session, {**value, "design": args["design"]}, args["revision"], "agent")
    if name == "flow_draft_load":
        return set_draft(session, release_value(db, target), args["revision"], "agent")
    if name == "flow_publish":
        return publish(db, session, args["revision"], "agent")
    if name == "flow_run":
        return workspace_op(db, target, "start", {"input": args["input"]}, auto_enable=True)
    if name == "file_roots":
        return {"roots": file_roots(db)}
    if name in ("file_read", "file_list", "file_search"):
        root, path = files.locate(target, file_roots(db))
        if name == "file_read":
            return files.read_page(root, path, args)
        rules = settings(db)["permissions"]
        # 对目录的一次授权只覆盖入口，各后代仍须遵守工具和文件读取规则。
        def allowed(child):
            return (not files.protected(child) and permission(rules, name, str(child), True) == "allow"
                    and permission(rules, "file_read", str(child), True) == "allow")
        if path.is_file() and permission(rules, "file_read", str(path), True) != "allow":
            raise ExpertError("当前工具没有读取此文件的权限", 403)
        return files.collection(root, path, name, args, allowed)
    if name == "task_files":
        t = task_for(db, target, args["taskId"])
        attempts = [a["attemptId"] for stage in t["stages"] for step in stage["steps"]
                    for branch in step.get("branches", [step]) for a in branch["attempts"]]
        if "attemptId" not in args:
            return {"attempts": attempts}
        if args["attemptId"] not in attempts:
            raise ExpertError("Attempt 不属于当前 Task", 404)
        return {"request": get(db, "attempt-request", args["attemptId"]), "result": find(db, "attempt-result", args["attemptId"])}
    if name == "note_save":
        return put(db, "note", target, {"title": target, "content": text(args["content"], "笔记正文"), "at": now()})
    if name in ("note_list", "note_search"):
        query = text(args["query"], "搜索文本", 512).casefold() if name == "note_search" else ""
        return {"notes": [r for r in records(db, "note") if query in (r["title"] + r["content"]).casefold()][:50]}
    raise ExpertError("未知工具", 404)


def file_roots(db):
    registered = [r["sourceRoot"] for r in records(db, "release") if r.get("sourceRoot")]
    from apps.api.expert_store import active_project
    if active_project.get() != "global":
        from apps.api.expert_projects import project, roots
        registered.extend(str(path) for path in roots(project()).values() if path.is_dir())
    return list(dict.fromkeys([*registered, *settings(db)["readRoots"]]))
