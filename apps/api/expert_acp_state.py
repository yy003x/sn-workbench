from __future__ import annotations

import json
import sys
import uuid
from itertools import islice

from apps.api.expert_store import ExpertError, api_path, encode, find, get, now, put, text, transaction


def open_events(db):
    db.execute("CREATE TABLE IF NOT EXISTS acp_events (seq INTEGER PRIMARY KEY, session TEXT NOT NULL, message TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS acp_events_session ON acp_events(session,seq)")


def record(db, session, message):
    db.execute("INSERT INTO acp_events(session,message) VALUES(?,?)", (session, text(message, "会话事件", 2048)))


def timeline(db, session, cursor):
    return db.execute("SELECT seq,message FROM acp_events WHERE session=? AND seq>? ORDER BY seq LIMIT 100",
                      (session, cursor)).fetchall()


def live_attempts(task):
    return [attempt for stage in task["stages"] for step in stage["steps"] for branch in step.get("branches", [])
            for attempt in branch["attempts"] if attempt["status"] == "running" and attempt.get("sessionId")]


def current_run(db, session, run_id):
    task = get(db, "task", get(db, "acp-session", session)["key"])
    if task["runId"] != run_id:
        raise ExpertError("任务已切换 Run，请刷新后核对", 409)
    return task


def public_files(task):
    for row in task["results"]:
        links = [f for f in row.get("files", []) if f.get("label") == "result.md" and f.get("fileId")]
        if row.get("public"):
            links.extend(row.get("artifacts", []))
        seen = set()
        for f in links:
            external = f.get("url")
            if external:
                if not isinstance(external, str) or not external.lower().startswith(("http://", "https://")):
                    continue
                url = external
            elif f.get("fileId"):
                url = api_path("expert-files/" + f["fileId"])
            else:
                continue
            if url in seen:
                continue
            seen.add(url)
            yield {"name": f.get("label") or f.get("name") or url, "url": url, "external": bool(external),
                   **{k: row[k] for k in ("attemptId", "stageId", "stepId")}}


def file_page(task, offset):
    if not 0 <= offset <= sys.maxsize - 31:
        raise ExpertError("无效交付游标")
    page = list(islice(public_files(task), offset, offset + 31))
    return {"files": page[:30], "nextFile": offset + 30 if len(page) > 30 else None}


def save_permission(db, session, aid, item):
    # 表独立于活跃 Attempt，旧数据库在首次有决定时自动建立。
    db.execute("""CREATE TABLE IF NOT EXISTS acp_permissions
        (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, session TEXT NOT NULL, receipt TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS acp_permission_session ON acp_permissions(session,seq)")
    db.execute("""INSERT INTO acp_permissions(id,session,receipt) VALUES(?,?,?)
        ON CONFLICT(id) DO UPDATE SET receipt=excluded.receipt""",
        (item["id"], session, encode({**item, "attemptId": aid})))


def permission_page(db, session, before=None, request_id=None):
    get(db, "acp-session", session)
    if before is not None and not 0 <= before <= 2**63 - 1:
        raise ExpertError("无效权限回执游标")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='acp_permissions'").fetchone():
        return {"receipts": [], "before": None}
    rows = db.execute("""SELECT seq,receipt FROM acp_permissions WHERE session=? AND (? IS NULL OR seq<?)
                         AND (? IS NULL OR id=?) ORDER BY seq DESC LIMIT 11""",
                      (session, before, before, request_id, request_id)).fetchall()
    return {"receipts": [json.loads(r) for _, r in rows[:10]], "before": rows[9][0] if len(rows) > 10 else None}


def permission_options(item):
    # 升级前的活跃请求仅有截断的预览，不能用它批准原始权限。
    if item.get("requestSha256"):
        return item["options"]
    return [o for o in item["options"] if o["kind"] == "reject_once"]


def session_view(db, session):
    from apps.api.expert_tasks import summary
    root = get(db, "acp-session", session)
    task = find(db, "task", root["key"])
    if not task:
        return {"sessionId": session, "status": "ready", "steps": [], "decisions": [], "attempts": [],
                "files": [], "nextFile": None, "cwd": root["cwd"]}
    status = summary(task)["status"]
    steps, attempts = [], []
    for stage in task["stages"]:
        for step in stage["steps"]:
            identity = {"stageId": stage["stageId"], "stepId": step["stepId"], "runner": stage["runner"]}
            models = []
            for branch in step.get("branches", []):
                for a in branch["attempts"]:
                    model = a.get("model")
                    if model and model not in models:
                        models.append(model)
                    if status == "running" and a["status"] == "running" and a.get("sessionId"):
                        state = get(db, "acp-control", a["attemptId"])
                        pending = [{**p, "options": permission_options(p)} for p in state.get("permissions", {}).values()]
                        attempts.append({**identity, "attemptId": a["attemptId"], "model": model, "open": state["open"],
                                         "permissions": pending, "steering": state["steering"]})
            steps.append({**identity, "status": step["status"], "models": models})
    return {"sessionId": session, "runId": task["runId"], "goal": task["input"], "status": status, "reason": task.get("reason"),
            "unconfirmedAttempts": task.get("uncertain", []), "steps": steps, "decisions": task.get("decisions", []),
            "attempts": attempts, **file_page(task, 0), "resultCount": len(task["results"]), "cwd": root["cwd"]}


def control_target(db, session, attempt):
    root = get(db, "acp-session", session)
    task = get(db, "task", root["key"])
    active = [a for a in live_attempts(task) if not attempt or a["attemptId"] == attempt]
    if task["status"] != "running" or len(active) != 1:
        raise ExpertError("当前没有唯一可干预的 Attempt，请刷新并选择目标", 409)
    aid = active[0]["attemptId"]
    state = get(db, "acp-control", aid)
    if not state["open"]:
        raise ExpertError("此 Attempt 已结束接收输入", 409)
    return aid, state


def queue_attempt(db, session, aid, state, message):
    if len(state["messages"]) >= 32:
        raise ExpertError("此 Attempt 的补充输入已达上限", 429)
    item = {"id": str(uuid.uuid4()), "text": text(message, "补充要求", 2000), "status": "queued"}
    state["messages"].append(item)
    put(db, "acp-control", aid, state)
    record(db, session, "补充要求已排队 · " + aid)
    return {"messageId": item["id"], "status": "queued"}


def enqueue(db, session, target, message, run_id):
    task = current_run(db, session, run_id)
    if target:
        aid, state = control_target(db, session, target)
        return queue_attempt(db, session, aid, state, message)
    root = get(db, "acp-session", session)
    if task["status"] not in {"starting", "running"}:
        raise ExpertError("此任务当前不能接收补充要求", 409)
    decisions = task.setdefault("decisions", [])
    if len(decisions) >= 32:
        raise ExpertError("任务补充要求已达上限", 429)
    version = len(decisions) + 1
    decision = {"version": version, "text": text(message, "任务补充要求", 2000)}
    active = live_attempts(task)
    for a in active:
        aid = a["attemptId"]
        state = get(db, "acp-control", aid)
        if not state["open"]:
            raise ExpertError("有 Attempt 正在提交结果，刷新后可核对执行状态", 409)
        queue_attempt(db, session, aid, state, decision["text"])
    # 已冻结请求、尚在与适配器握手的 Attempt 在绑定时接收这些新决定。
    if not active and all(s["status"] == "succeeded" for s in task["stages"]):
        raise ExpertError("本次执行已经完成", 409)
    decisions.append(decision)
    put(db, "task", root["key"], task)
    record(db, session, f"已登记任务补充要求 v{version}，后续步骤将继承")
    return {"version": version, "status": "queued"}


def permission_answer(db, session, aid, key, option):
    _, state = control_target(db, session, aid)
    pending = state.get("permissions", {}).get(key)
    if not pending or "answer" in pending:
        raise ExpertError("审批已经处理或失效", 409)
    if option is not None and option not in {o["optionId"] for o in permission_options(pending)}:
        raise ExpertError("审批选择无效")
    pending.update(answer=option, status="decided", decidedAt=now())
    save_permission(db, session, aid, pending)
    put(db, "acp-control", aid, state)
    record(db, session, f"权限决定已登记 · {key} · {option or '取消'} · {aid}")
    return {"id": key, "answer": option, "status": "decided"}


class AttemptControl:
    def __init__(self, request):
        self.aid = request["attemptId"]
        self.session = request["taskId"]
        self.run_id = request.get("runId")
        self.version = request.get("decisionVersion", 0)

    def progress(self, message):
        with transaction(write=True) as db:
            record(db, self.session, message)

    def bind(self, db, steering, decisions):
        state = put(db, "acp-control", self.aid, {"open": True, "messages": [], "steering": steering})
        for decision in decisions[self.version:]:
            queue_attempt(db, self.session, self.aid, state, decision["text"])
        record(db, self.session, "适配器已建立执行会话 · " + self.aid)

    def next_input(self, *, live):
        # 网络派发前先取走消息。宿主退出后留待核对，避免重复派发。
        with transaction(write=True) as db:
            state = get(db, "acp-control", self.aid)
            for msg in state["messages"]:
                if msg["status"] == "queued" or not live and msg["status"] == "next_turn":
                    msg["status"] = "sending"
                    put(db, "acp-control", self.aid, state)
                    return msg
            if not live:
                state["open"] = False
                put(db, "acp-control", self.aid, state)
        return None

    def delivered(self, key, outcome):
        with transaction(write=True) as db:
            state = get(db, "acp-control", self.aid)
            next(m for m in state["messages"] if m["id"] == key)["status"] = outcome
            put(db, "acp-control", self.aid, state)
            label = {"injected": "已插入当前回合", "next_turn": "等待当前回合结束", "turned": "适配器已完成补充要求所在回合"}
            record(db, self.session, label[outcome] + " · " + self.aid)

    def ask(self, title, options, *, adapter_id=None, tool_id=None, fingerprint=None):
        with transaction(write=True) as db:
            state = get(db, "acp-control", self.aid)
            requests = state.setdefault("permissions", {})
            if len(requests) >= 32:
                raise ExpertError("本次执行的待答权限请求已达上限", 429)
            key = str(uuid.uuid4())
            requests[key] = {"id": key, "runId": self.run_id, "adapterRequestId": adapter_id, "toolCallId": tool_id,
                             "title": title, "options": options, "status": "pending", "requestSha256": fingerprint}
            save_permission(db, self.session, self.aid, requests[key])
            put(db, "acp-control", self.aid, state)
            record(db, self.session, f"等待权限决定 · {key} · {self.aid}")
            return key

    def take_answer(self, key):
        with transaction() as db:
            pending = get(db, "acp-control", self.aid).get("permissions", {}).get(key)
        if not pending or "answer" not in pending:
            return None
        with transaction(write=True) as db:
            state = get(db, "acp-control", self.aid)
            pending = state["permissions"].get(key)
            if not pending or "answer" not in pending or pending.get("status") == "returning":
                return None
            pending.update(status="returning", claimedAt=now())
            save_permission(db, self.session, self.aid, pending)
            put(db, "acp-control", self.aid, state)
        return pending

    def deny_unavailable(self, key):
        with transaction(write=True) as db:
            permission_answer(db, self.session, self.aid, key, None)

    def returned(self, key):
        with transaction(write=True) as db:
            state = get(db, "acp-control", self.aid)
            item = state["permissions"].get(key)
            if not item or item.get("status") != "returning":
                raise ExpertError("权限答复与已领取的决定不符", 409)
            item.update(status="returned", returnedAt=now())
            save_permission(db, self.session, self.aid, item)
            del state["permissions"][key]
            put(db, "acp-control", self.aid, state)
            record(db, self.session, f"权限答复已写入适配器连接 · {key} · {self.aid}")
