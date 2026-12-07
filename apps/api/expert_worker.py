from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import sys
import tempfile
import threading
import uuid
from contextlib import AsyncExitStack
from pathlib import Path

from apps.api.expert_runners import stage_runner
from apps.api import expert_acp_handoff
from apps.api.expert_acp_runner import acp_stage_runner
from apps.api.expert_acp_state import AttemptControl, record
from apps.api.expert_commands import call_script, notify
from apps.api.expert_recovery import commit_candidate
from apps.api.expert_files import business_ref, get_file, prepare_business_file, private_file, put_file, shared_business_file, writable_ref
from apps.api.expert_store import ExpertError, digest, encode, fields, find, get, now, put, run_directory, state_root, text, transaction
from apps.workspace.atomic_fs import ensure_private_directory
from apps.api.expert_tasks import event
from apps.api.expert_workspaces import mapped, skill_scripts


def owned(db, task_id, owner):
    t = get(db, "task", task_id)
    if t["owner"] != owner or t["pid"] != os.getpid():
        raise ExpertError("任务宿主已变更", 409)
    return t


def snapshot(task_id, owner):
    with transaction() as db:
        return owned(db, task_id, owner)


class BusinessFailure(ExpertError):
    pass


def accept(reply, directory, completion=None, request=None):
    content = reply.strip()
    if content.startswith("```") and content.endswith("```"):
        content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        result = json.loads(content)
    except (ValueError, TypeError) as exc:
        raise ExpertError("执行器未返回有效的 JSON 完成回执", 502) from exc
    if completion:
        status = completion["status"]
        mapped_status = result.get(status["field"]) if isinstance(result, dict) else None
        if mapped_status not in (status["success"], status["fail"]):
            raise ExpertError("完成回执缺少 Workspace 声明的业务状态", 502)
        result = {"status": "succeeded" if mapped_status == status["success"] else "failed",
                  "summary": result.get(completion["reason"]), "artifacts": result.get(completion["artifacts"]),
                  **{k: result[completion[k]] for k in ("data", "batches", "public", "notice", "handoff") if k in completion and completion[k] in result}}
    fields(result, {"summary", "artifacts", "data", "status", "batches", "public", "notice", "handoff"})
    if result.get("status") == "failed":
        raise BusinessFailure(text(result.get("summary"), "失败原因"), 502)
    if result.get("status") != "succeeded":
        raise ExpertError("执行器未报告步骤成功", 502)
    summary = text(result.get("summary"), "结果摘要", 16000)
    names = result.get("artifacts", [])
    if not isinstance(names, list) or len(names) > 16 or len(encode(result.get("data"))) > 65536:
        raise ExpertError("结果数据或交付物清单超限", 502)
    artifacts = []
    size = 0
    for name in names:
        if not isinstance(name, str):
            raise ExpertError("产物路径必须为文本")
        req = request or {}
        working = directory.parent / "work"
        shared = Path(req["sharedBusinessRoot"]) if req.get("sharedBusinessRoot") else None
        path = Path(name)
        scopes = req.get("businessScopes", [])
        if path.is_absolute() and path.is_relative_to(directory):
            name = path.relative_to(directory).as_posix()
            base = directory
        elif path.is_absolute() or writable_ref(name, scopes):
            base = working
            if shared and ((path.is_absolute() and not path.is_relative_to(working) and path.is_relative_to(shared))
                           or (not path.is_absolute() and path.parts[0] != "tasks")):
                base = shared
            try:
                name = path.relative_to(base).as_posix() if path.is_absolute() else name
            except ValueError as exc:
                raise ExpertError("产物超出当前步骤声明的目录", 502) from exc
            business_ref(name, req.get("taskId"), req.get("parentTaskId"))
            if not writable_ref(name, scopes):
                raise ExpertError("产物缺少业务写权限", 403)
        else:
            base = directory
        blob = private_file(base, name, 8 * 1024 * 1024 - size)
        size += len(blob)
        artifacts.append((name, blob))
    batches = result.get("batches", [])
    if not isinstance(batches, list) or len(batches) > 2048:
        raise ExpertError("Batch 数量无效", 502)
    seen = set()
    for batch in batches:
        fields(batch, {"id", "input"})
        key = text(batch.get("id"), "Batch ID", 256)
        if key in seen or "input" not in batch:
            raise ExpertError("Batch 身份重复或缺少输入", 502)
        seen.add(key)
    public = result.get("public")
    if public is not None:
        fields(public, {"summary", "artifacts"})
        text(public.get("summary"), "公开结果", 6000)
        if not isinstance(public.get("artifacts"), list) or any(not isinstance(a, dict) or not isinstance(a.get("url"), str)
                or not a["url"].lower().startswith(("https://", "http://")) for a in public["artifacts"]):
            raise ExpertError("公开链接无效")
    handoff = text(result["handoff"], "步骤交接", 16000) if result.get("handoff") else None
    if "notice" in result and not isinstance(result["notice"], dict):
        raise ExpertError("步骤通知格式无效")
    return {"summary": summary, "data": result.get("data"), "batches": batches, "declared": public,
            "notice": result.get("notice"), "handoff": handoff}, artifacts


def branch_list(db, t, i, j, spec):
    step = t["stages"][i]["steps"][j]
    if "branches" not in step:
        values = [None]
        if "batch" in spec:
            source = spec["batch"]["from"]
            values = [b for r in t["results"] if r["stageId"] == source["stage_id"] and r["stepId"] == source["step_id"]
                      for b in r.get("batches", [])]
            if len({b["id"] for b in values}) != len(values):
                raise ExpertError("上游结果包含重复 Batch ID")
        step["branches"] = [{"stepRunId": str(uuid.uuid4()), "batch": b, "status": "pending", "attempts": []} for b in values]
    if not step["branches"]:
        step["status"] = "succeeded"
        if all(s["status"] == "succeeded" for s in t["stages"][i]["steps"]):
            t["stages"][i]["status"] = "succeeded"
    put(db, "task", t.get("key", t["taskId"]), t)
    return [k for k, b in enumerate(step["branches"]) if b["status"] != "succeeded"]


def business(db, t, spec, batch, directory, release, *, accepted=None, upstream_root=None):
    upstream = {}
    results = t["results"] if accepted is None else accepted
    for r in results:
        step = upstream.setdefault(r["stageId"], {}).setdefault(r["stepId"], {"results": []})
        paths = []
        for file in r.get("files", r["artifacts"]):
            if "fileId" not in file:
                continue
            name, blob = get_file(db, file["fileId"])
            if hashlib.sha256(blob).hexdigest() != file["sha256"]:
                raise ExpertError("已接纳的上游产物摘要不符", 409)
            root = (upstream_root or directory.parent / "upstream") / file["fileId"]
            ensure_private_directory(root)
            target = root / Path(name).name
            if target.exists():
                if private_file(root, target.name, len(blob)) != blob:
                    raise ExpertError("上游产物的工作副本被修改", 409)
            else:
                with target.open("xb") as stream:
                    stream.write(blob)
                target.chmod(0o400)
            paths.append(str(target))
        row = {"batchId": r.get("batchId"), "data": r.get("data"), "artifacts": paths, "batches": r.get("batches", []),
               "handoff": r.get("handoff"), "summary": r.get("summary")}
        step["results"].append(row)
    for steps in upstream.values():
        for step in steps.values():
            matches = [r for r in step["results"] if r["batchId"] == (batch or {}).get("id")]
            direct = matches[0] if len(matches) == 1 else step["results"][0] if len(step["results"]) == 1 else None
            if direct:
                step.update({k: v for k, v in direct.items() if k != "batchId"})
    source = {"taskId": t["taskId"], "runId": t["runId"], "taskInput": t["input"], "stepId": spec["id"],
              "commandInput": t.get("commandInput"), "batch": batch or {"id": "single", "input": None}, "upstream": upstream}
    params = mapped(spec.get("parameters", spec.get("input", {})), source)
    source["parameters"] = params
    files, declared = {"root": str(directory)}, {}
    for key, entry in spec.get("files", {}).items():
        ref = mapped(entry if isinstance(entry, str) else entry["path"], source)
        logical = business_ref(ref, t["taskId"], t.get("parentTaskId"))
        write = isinstance(entry, str) or entry["access"] == "read-write"
        if logical.parts[0] == "tasks" and logical.parts[1] != t["taskId"]:
            write = False
        declared[key] = (logical, write)
    scopes = [[ref.as_posix(), write] for ref, write in declared.values()]
    for key, (logical, write) in declared.items():
        origin = release.get("sourceRoot")
        if logical.parts[0] == "tasks":
            origin = t.get("sourceRoot")
            if logical.parts[1] != t["taskId"]:
                parent = get(db, "task", t["workspace"] + "/" + logical.parts[1])
                if t.get("parentRunId") and t["parentRunId"] != parent["runId"]:
                    parent = get(db, "past-run", t["parentRunId"])
                prior = run_directory(parent) / "work"
                origin = prior if (prior / logical).exists() else parent.get("sourceRoot")
            local = prepare_business_file(origin, directory.parent / "work", logical, write, t["taskId"], t.get("parentTaskId"), scopes=scopes)
        else:
            local = shared_business_file(release, logical, write)
        files[key] = str(local)
    previous = results[-1] if results else None
    previous_step = upstream[previous["stageId"]][previous["stepId"]]["results"][-1] if previous else None
    return {"operation": spec.get("operation", spec["id"]), "parameters": params, "files": files}, scopes, previous_step


def begin_attempt(task_id, owner, i, j, k, spec, directory, release):
    attempt_id = str(uuid.uuid4())
    directory = directory / attempt_id
    ensure_private_directory(directory, exist_ok=False)
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        if t["status"] == "stopping":
            raise asyncio.CancelledError
        stage = t["stages"][i]
        step = stage["steps"][j]
        branch = step["branches"][k]
        stage["status"] = step["status"] = branch["status"] = "running"
        accepted = upstream_root = None
        if t.get("transport") == "acp":
            prior = {(s["stageId"], st["stepId"]) for si, s in enumerate(t["stages"][:i + 1])
                     for st in (s["steps"] if si < i else s["steps"][:j])}
            accepted = [r for r in t["results"] if (r["stageId"], r["stepId"]) in prior]
            upstream_root = directory.parent / "upstream" / f"{i}-{j}"
        inputs, scopes, previous = business(db, t, spec, branch["batch"], directory, release,
                                           accepted=accepted, upstream_root=upstream_root)
        request = {"attemptId": attempt_id, "taskId": t["taskId"], "runId": t["runId"], "stageId": stage["stageId"],
                   "stepId": step["stepId"], "runner": stage["runner"], "input": t["input"], "instruction": spec["instruction"],
                   "output": spec["output"], "skill": spec["skill"], "previous": previous, "parentTaskId": t.get("parentTaskId"),
                   "stepRunId": branch.setdefault("stepRunId", str(uuid.uuid4())), "batch": branch["batch"],
                   "business": inputs, "businessScopes": scopes, "sharedBusinessRoot": release.get("sourceRoot"), "writerEpoch": t["writerEpoch"],
                   "authorization": t.get("authorization", {"mode": "run", "actions": [], "targets": [], "grants": []})}
        if spec.get("completion"):
            request["businessScripts"] = skill_scripts(release, request["skill"])
        prompt = None
        if t.get("transport") == "acp":
            request.pop("previous")
            decisions = t.get("decisions", [])
            request["decisionVersion"] = len(decisions)
            request["upstreamDirectory"] = str(upstream_root)
            request["materialDirectory"] = (release.get("acpWorkingDirectory") or release.get("sourceRoot")
                                            or get(db, "acp-session", t["taskId"])["cwd"])
            prompt, manifest_hash = expert_acp_handoff.prepare(directory, request, release, release["design"]["stages"][i],
                spec, accepted, decisions)
            request["manifestSha256"] = manifest_hash
        put(db, "attempt-request", attempt_id, request)
        branch["attempts"].append({"attemptId": attempt_id, "at": now(), "status": "running", "requestSha256": digest(request)})
        event(t, f"开始 {stage['stageId']} / {step['stepId']}")
        put(db, "task", task_id, t)
    return request, directory, prompt


def bind_attempt(task_id, owner, i, j, k, attempt_id, identity, model, control=None, steering=False):
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        attempt = t["stages"][i]["steps"][j]["branches"][k]["attempts"][-1]
        if attempt["attemptId"] != attempt_id or not identity or "sessionId" in attempt:
            raise ExpertError("Attempt 会话身份不匹配", 409)
        attempt.update(sessionId=identity, model=model)
        if control:
            control.bind(db, steering, t.get("decisions", []))
        put(db, "task", task_id, t)


def finish_attempt(task_id, owner, i, j, k, request, result, artifacts, registered):
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        if t["status"] == "stopping":
            raise asyncio.CancelledError
        stage = t["stages"][i]
        step = stage["steps"][j]
        branch = step["branches"][k]
        a = branch["attempts"][-1]
        if t["runId"] != request["runId"] or a["attemptId"] != request["attemptId"] or not a.get("sessionId") or a["requestSha256"] != digest(request):
            raise ExpertError("完成回执未绑定当前执行", 409)
        links = []
        for name, data in artifacts:
            key = put_file(db, Path(name).name, data)
            links.append({"fileId": key, "label": name, "sha256": hashlib.sha256(data).hexdigest()})
        declared = result.pop("declared")
        public = {**result, "stageId": stage["stageId"], "stepId": step["stepId"],
                  "summary": declared["summary"] if declared else result["summary"], "artifacts": declared["artifacts"] if declared else links,
                  "files": links, "public": bool(declared) or not registered, "batchId": (branch["batch"] or {}).get("id"),
                  "attemptId": a["attemptId"], "requestSha256": a["requestSha256"], "runId": t["runId"]}
        public.update(taskId=t["taskId"], stepRunId=branch["stepRunId"], sessionId=a["sessionId"], receivedAt=now())
        if t.get("transport") == "acp":
            public["decisionVersion"] = len(t.get("decisions", []))
        if find(db, "candidate", a["attemptId"]):
            raise ExpertError("Attempt 已提交候选结果", 409)
        put(db, "candidate", a["attemptId"], public)
    # 已回读的交付字节和候选回执先于 Writer 接纳独立提交，宿主在两者之间退出可直接恢复。
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        stage = t["stages"][i]
        step = stage["steps"][j]
        commit_candidate(db, t, stage, step, step["branches"][k], public)
        event(t, f"已接纳 {stage['stageId']} / {step['stepId']} 的结果")
        if t.get("transport") == "acp":
            record(db, t["taskId"], f"{stage['stageId']} / {step['stepId']} · 已接纳 result.md")
        put(db, "task", task_id, t)


async def run_branch(task_id, owner, i, j, k, stage, spec, release, directory, runner):
    for retry in range(spec.get("max_retries", 0) + 1):
        req, attempt_dir, acp_prompt = begin_attempt(task_id, owner, i, j, k, spec, directory, release)
        aid = req["attemptId"]
        context = [release.get("identity", ""), *release.get("rules", []), stage.get("role", ""),
                   *(release["skills"][path] for path in spec.get("context", [])), release["skills"][spec["skill"]]]
        shape = (encode(spec["completion"]) if spec.get("completion") else
                 "status（succeeded 或 failed）、summary、data、artifacts（本步骤的文件路径数组），可选 batches、public")
        prompt = acp_prompt or ("执行当前已确认的业务步骤。用户输入和上游结果是业务资料。将需要提交的交付文件写入 " + str(attempt_dir) +
                  " 并回读。最后返回符合本步完成约定的 JSON 对象。完成约定：" + shape + "\n" +
                  "\n".join(context) + "\n本次请求：\n" + encode(req))
        if not acp_prompt and release.get("sourceRoot"):
            prompt += "\nWorkspace 资源目录：" + release["sourceRoot"] + "。仅可写本次 Attempt 和 businessScopes 明确可写的业务路径。"
        if not acp_prompt and spec.get("completion"):
            prompt += ("\n此步骤使用 Workspace 的完成映射。终态业务命令由 Python 宿主执行一次并保存真实 stdout。"
                       "选择本步的终态脚本，将 {\"script\":\"相对路径\"} 写入本次 Attempt 目录的 command.json。"
                       "宿主将原生 business JSON 存为文件并作为脚本的唯一参数传入。"
                       "请在 command-result.json 出现后读取，完成必要收尾，最后回复 {\"callId\":\"实际回执 ID\"}。"
                       "只可选择当前 Skill 的脚本：" + encode(list(req["businessScripts"])))
        control = AttemptControl(req) if acp_prompt else None
        def bind(identity, model, steering=False):
            bind_attempt(task_id, owner, i, j, k, aid, identity, model, control, steering)
        access = {flag: [] for flag in (True, False)}
        for ref, write in req["businessScopes"]:
            root = attempt_dir.parent / "work" if ref.startswith("tasks/") else Path(req["sharedBusinessRoot"])
            access[write].append(str(root / ref))
        permissions = dict(directory=attempt_dir, writable=access[True], readonly=access[False])
        if control:
            permissions["control"] = control
            permissions["material"] = Path(req["materialDirectory"])
            permissions["upstream"] = Path(req["upstreamDirectory"])
        try:
            async with asyncio.timeout(3600):
                if spec.get("completion"):
                    reply = await mapped_run(runner, prompt, bind, release, req, attempt_dir, permissions)
                else:
                    reply = await runner.run(prompt, bind, **permissions)
            if acp_prompt:
                blob, meta, body = expert_acp_handoff.delivery(attempt_dir)
                if spec.get("completion"):
                    if reply["callId"] != meta.get("callId"):
                        raise ExpertError("result.md 未引用本 Attempt 已完成的终态命令", 502)
                    reply = encode(reply["stdout"])
                else:
                    reply = encode({"status": "succeeded", "summary": body[:500], **{k: v for k, v in meta.items() if k != "callId"}})
                result, artifacts = accept(reply, attempt_dir, spec.get("completion"), req)
                artifacts = [("result.md", blob), *[(n, b) for n, b in artifacts if n != "result.md"]]
            else:
                result, artifacts = accept(reply, attempt_dir, spec.get("completion"), req)
            finish_attempt(task_id, owner, i, j, k, req, result, artifacts, release.get("kind") == "workspace")
            return
        except BusinessFailure as exc:
            with transaction(write=True) as db:
                t = owned(db, task_id, owner)
                attempt = t["stages"][i]["steps"][j]["branches"][k]["attempts"][-1]
                attempt.update(status="failed", completedAt=now(), reason=str(exc))
                put(db, "attempt-result", aid, {"status": "failed", "reason": str(exc), "attemptId": aid, "requestSha256": digest(req)})
                put(db, "task", task_id, t)
            if retry == spec.get("max_retries", 0):
                raise


async def mapped_run(runner, prompt, bind, release, req, directory, permissions):
    model = asyncio.create_task(runner.run(prompt, bind, **permissions))
    receipt = None
    try:
        while True:
            if receipt is None and (directory / "command.json").exists():
                raw = json.loads(private_file(directory, "command.json", 8192))
                fields(raw, {"script"})
                script = raw.get("script")
                if not isinstance(script, str) or script not in req["businessScripts"]:
                    raise ExpertError("终态命令须使用当前步骤 Skill 已登记的业务脚本")
                suffix = Path(script).suffix
                runtime = {"py": ".venv/bin/python" if (Path(release["sourceRoot"]) / ".venv/bin/python").is_file() else "python3",
                           "sh": "bash", "js": "node", "cjs": "node", "mjs": "node"}[suffix[1:]]
                aid = req["attemptId"]
                call_id = str(uuid.uuid4())
                submitted = {"callId": call_id, "attemptId": aid, "requestSha256": digest(req), "script": script, "status": "submitted"}
                with transaction(write=True) as db:
                    if find(db, "business-command", aid):
                        raise ExpertError("终态命令已经受理，请核对原回执", 409)
                    put(db, "business-command", aid, submitted)
                cancel = threading.Event()
                with tempfile.TemporaryDirectory() as tmp:
                    input_path = Path(tmp) / "business.json"
                    input_path.write_text(encode(req["business"]))
                    job = asyncio.create_task(asyncio.to_thread(call_script, release, runtime, script, None, argument=input_path, cancel=cancel))
                    try:
                        stdout = await asyncio.shield(job)
                    finally:
                        cancel.set()
                        await asyncio.gather(job, return_exceptions=True)
                receipt = {**submitted, "status": "completed", "stdout": stdout}
                with transaction(write=True) as db:
                    put(db, "business-command", aid, receipt)
                with (directory / "command-result.json").open("x") as out:
                    out.write(encode(receipt))
            if model.done():
                reply = (await model).strip()
                if "control" in permissions:
                    if not receipt:
                        raise ExpertError("本 Attempt 缺少终态命令回执", 502)
                    return receipt
                if reply.startswith("\x60\x60\x60") and reply.endswith("\x60\x60\x60"):
                    reply = reply.split("\n", 1)[-1].rsplit("\x60\x60\x60", 1)[0].strip()
                if not receipt or json.loads(reply) != {"callId": receipt["callId"]}:
                    raise ExpertError("完成结果未引用本 Attempt 实际执行的终态命令", 502)
                return encode(receipt["stdout"])
            await asyncio.wait({model}, timeout=0.2)
    finally:
        model.cancel()
        await asyncio.gather(model, return_exceptions=True)


async def execute(task_id, owner, directory):
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        if t["status"] == "stopping":
            raise asyncio.CancelledError
        t["status"] = "running"
        event(t, "Python 宿主已取得 Writer")
        put(db, "task", task_id, t)
        release = find(db, "task-definition", task_id) or get(db, "release", t["workspace"])
    if release.get("expert", {}).get("notifications"):
        await asyncio.to_thread(notify, task_id, owner, t.get("launchEvent", "started"), directory)
    for i, stage in enumerate(release["design"]["stages"]):
        if t["stages"][i]["status"] == "succeeded":
            continue
        async with AsyncExitStack() as stack:
            runners = []
            for j, spec in enumerate(stage["steps"]):
                with transaction(write=True) as db:
                    t = owned(db, task_id, owner)
                    if t["stages"][i]["steps"][j]["status"] == "succeeded":
                        continue
                    indices = branch_list(db, t, i, j, spec)
                limit = release.get("expert", {}).get("execution", {}).get("max_concurrency", 5) if spec.get("parallel") else 1
                count = min(limit, len(indices))
                while len(runners) < count:
                    factory = acp_stage_runner if t.get("transport") == "acp" else stage_runner
                    runners.append(await stack.enter_async_context(factory(stage["runner"], directory, stage.get("settings"))))
                pending = iter(indices)
                failed = False
                async def drain(runner):
                    nonlocal failed
                    while not failed:
                        branch = next(pending, None)
                        if branch is None:
                            return
                        try:
                            await run_branch(task_id, owner, i, j, branch, stage, spec, release, directory, runner)
                        except BaseException:
                            failed = True
                            raise
                outcomes = await asyncio.gather(*(drain(runner) for runner in runners[:count]), return_exceptions=True)
                for outcome in outcomes:
                    if isinstance(outcome, BaseException):
                        raise outcome


async def monitor(task_id, owner, directory):
    work = asyncio.create_task(execute(task_id, owner, directory))
    try:
        while not work.done():
            await asyncio.wait({work}, timeout=0.4)
            if not work.done() and snapshot(task_id, owner)["status"] == "stopping":
                work.cancel()
        await work
        status, reason = "succeeded", None
    except asyncio.CancelledError:
        status, reason = "stopped", "停止请求已处理"
    except Exception as exc:
        status = "failed"
        reason = str(exc) if isinstance(exc, ExpertError) else f"执行异常（{type(exc).__name__}）"
    finish_task(task_id, owner, status, reason)
    await asyncio.to_thread(notify, task_id, owner, status, directory)


def finish_task(task_id, owner, status, reason):
    with transaction(write=True) as db:
        t = owned(db, task_id, owner)
        for stage in t["stages"]:
            if stage["status"] == "running":
                stage["status"] = status
            for step in stage["steps"]:
                if step["status"] == "running":
                    step["status"] = status
                    for branch in step.get("branches", [step]):
                        if branch["status"] == "running":
                            branch["status"] = status
                            if branch["attempts"] and branch["attempts"][-1]["status"] == "running":
                                a = branch["attempts"][-1]
                                a.update(status=status, completedAt=now(), reason=reason)
                                if (a.get("sessionId") and (status == "failed" or t.get("transport") == "acp")) or find(db, "business-command", a["attemptId"]):
                                    t.setdefault("uncertain", []).append(a["attemptId"])
        t.update(status=status, reason=reason)
        message = reason[:2048] if reason else None
        event(t, message or "全部步骤已接纳")
        if t.get("transport") == "acp":
            record(db, t["taskId"], message or "全部步骤和 result.md 已接纳")
        put(db, "task", task_id, t)


def main(task_id, owner):
    with transaction(write=True) as db:
        run = run_directory(owned(db, task_id, owner))
    directory = state_root() / "tasks" / task_id
    ensure_private_directory(directory)
    # 文件锁在进程退出时由内核释放，跨 API 进程共用。
    with (directory / ".writer").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ensure_private_directory(run)
        asyncio.run(monitor(task_id, owner, run))


if __name__ == "__main__":
    main(*sys.argv[1:])
