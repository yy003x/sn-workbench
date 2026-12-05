from __future__ import annotations

from apps.api.expert_store import (
    ExpertError, add_item, design, digest, fields, find, get, identifier, now, publish, put,
    records, remove, set_draft, text,
)


def history(values):
    if not isinstance(values, list) or len(values) > 120:
        raise ExpertError("对话历史格式无效")
    for row in values:
        fields(row, {"role", "content", "at"})
        if row.get("role") not in ("user", "assistant"):
            raise ExpertError("历史消息角色无效")
        text(row.get("content"), "历史消息")
    return [{"role": row["role"], "content": row["content"]} for row in values]


def save(db, args):
    body = design(args.get("design"))
    old = get(db, "draft", args["id"]) if args.get("id") else None
    if old and args.get("expectedRevision") != old["revision"]:
        raise ExpertError("已保存草稿被修改，请重新打开", 409, "SAVED_DRAFT_CONFLICT")
    record = {"id": old["id"] if old else identifier("draft-"), "revision": old["revision"] + 1 if old else 1,
              "design": body, "title": body["title"], "baseline": design(args["baseline"]) if args.get("baseline") else None,
              "release": args.get("release"), "history": history(args.get("history", old["history"] if old else [])),
              "savedAt": now()}
    if record["release"] is not None:
        text(record["release"], "版本 ID", 80)
    return put(db, "draft", record["id"], record)


def saved_value(db, key):
    row = get(db, "draft", key)
    return {"design": row["design"], "baseline": row["baseline"], "release": row["release"],
            "savedId": row["id"], "savedRevision": row["revision"]}, row["history"]


def release_value(db, key):
    body = get(db, "release", key)["design"]
    return {"design": body, "baseline": body, "release": key, "savedId": None}


def designer_op(db, op, args):
    if op == "load":
        return {"draft": get(db, "release", args.get("release"))["design"]}
    if op == "drafts":
        return {"drafts": [{k: row[k] for k in ("id", "title", "savedAt", "release", "revision")} |
                           {"stages": len(row["design"]["stages"]), "messages": len(row["history"])}
                           for row in sorted(records(db, "draft"), key=lambda d: d["savedAt"], reverse=True)]}
    if op == "draft-load":
        return get(db, "draft", args.get("id"))
    if op == "draft-save":
        return save(db, args)
    if op == "draft-delete":
        remove(db, "draft", args.get("id"))
        return {"deleted": True}
    if op == "draft-import":
        items = args.get("items")
        if not isinstance(items, list) or len(items) > 24:
            raise ExpertError("导入列表无效")
        results = []
        for item in items:
            try:
                fields(item, {"draft", "baseline", "publishedRelease", "history"})
                key = digest(item)
                existing = find(db, "import", key)
                if existing and find(db, "draft", existing["id"]):
                    results.append(existing)
                    continue
                row = save(db, {"design": item["draft"], "baseline": item.get("baseline"),
                                "release": item.get("publishedRelease"), "history": item.get("history", [])})
                results.append(put(db, "import", key, {"id": row["id"]}))
            except (ExpertError, KeyError) as exc:
                results.append({"error": str(exc)})
        return {"results": results}
    raise ExpertError("未知草稿操作", 404)


def session_view(session):
    return {k: session[k] for k in ("id", "title", "profile", "workspace", "selectedTaskId", "createdAt",
                                    "updatedAt", "state", "rev", "pendingCallId")} | {"running": session["state"] == "running"}


def new_session(db, args):
    fields(args, {"profile", "workspace", "taskId", "from"})
    profile = args.get("profile", "orchestrator")
    if profile not in ("orchestrator", "solver"):
        raise ExpertError("未知会话类型")
    if args.get("workspace") is not None:
        text(args["workspace"], "Workspace", 64)
    if args.get("taskId") and not args.get("workspace"):
        raise ExpertError("Task 需要所属 Workspace")
    timestamp = now()
    session = {"id": identifier(), "title": "新会话", "profile": profile, "workspace": args.get("workspace"),
               "selectedTaskId": args.get("taskId"), "createdAt": timestamp, "updatedAt": timestamp, "state": "idle",
               "rev": 0, "pendingCallId": None, "items": [], "transcript": [], "artifacts": {}, "queue": []}
    if "from" in args:
        source = fields(args["from"], {"savedId", "release"})
        if len(source) != 1 or profile != "orchestrator" or args.get("taskId"):
            raise ExpertError("草稿来源无效")
        value, messages = saved_value(db, source["savedId"]) if "savedId" in source else (release_value(db, source["release"]), [])
        set_draft(session, value, None)
        append_history(session, messages)
    put(db, "session", session["id"], session)
    return session_view(session)


def append_history(session, values):
    for row in history(values):
        add_item(session, row["role"], text=row["content"])
        session["transcript"].append({"role": row["role"], "text": row["content"]})


def session_op(db, op, args):
    if op == "create":
        return new_session(db, args)
    if op == "sessions":
        return {"sessions": [session_view(s) for s in sorted(records(db, "session"), key=lambda x: x["updatedAt"], reverse=True)]}
    s = get(db, "session", args.get("id"))
    if op == "session":
        since = args.get("since", 0)
        if type(since) is not int or since < 0:
            raise ExpertError("无效的会话游标")
        return {"session": session_view(s), "items": [i for i in s["items"] if i["rev"] > since], "artifacts": s["artifacts"]}
    if s["state"] in ("running", "waiting"):
        raise ExpertError("会话正在执行或等待决定", 409)
    revision = args.get("revision")
    value = s["artifacts"].get("draft", {}).get("value", {})
    result = {"accepted": True}
    if op == "configure":
        if "profile" in args:
            if args["profile"] not in ("orchestrator", "solver") or (s["items"] and s["profile"] != args["profile"]):
                raise ExpertError("已开始的会话须另建会话切换角色")
            s["profile"] = args["profile"]
        if "workspace" in args and args["workspace"] != s["workspace"]:
            s["workspace"] = text(args["workspace"], "Workspace", 64) if args["workspace"] else None
            s["selectedTaskId"] = None
    elif op == "delete":
        remove(db, "session", s["id"])
        return {"deleted": True}
    elif op == "history":
        append_history(s, args.get("entries"))
    elif op == "artifact" and args.get("name") == "draft":
        result = set_draft(s, args.get("value"), revision)
    elif op == "draft-edit":
        if args.get("design") is None:
            raise ExpertError("请提供完整的设计正文")
        set_draft(s, {**value, "design": args.get("design"), "baseline": value.get("baseline") or value.get("design")}, revision)
    elif op == "draft-open":
        data, messages = saved_value(db, args.get("savedId"))
        set_draft(s, data, None)
        append_history(s, messages)
    elif op == "draft-release":
        set_draft(s, release_value(db, args.get("release")), revision)
    elif op == "draft-save":
        if type(revision) is not int or ("copy" in args and type(args["copy"]) is not bool):
            raise ExpertError("草稿保存参数无效")
        if not value or not value.get("design"):
            raise ExpertError("会话没有可保存草稿")
        old = None if args.get("copy") or not value.get("savedId") else find(db, "draft", value["savedId"])
        saved = save(db, {**value, "id": old["id"] if old else None, "expectedRevision": value.get("savedRevision")})
        set_draft(s, {**value, "savedId": saved["id"], "savedRevision": saved["revision"]}, revision)
        result = {k: saved[k] for k in ("id", "revision", "title", "savedAt")}
    elif op == "publish":
        result = publish(db, s, revision)
    else:
        raise ExpertError("未知会话操作", 404)
    s["updatedAt"] = now()
    put(db, "session", s["id"], s)
    return result
