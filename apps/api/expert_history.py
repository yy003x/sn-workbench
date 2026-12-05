from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import rfc8785

from apps.api.expert_files import business_ref, private_file, put_file, writable_ref
from apps.api.expert_store import ExpertError, digest, find, put
from apps.api.expert_tasks import group_alive, new_stages
from apps.api.expert_workspaces import definition, validate


TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
RUN = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
LARGE = 64 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ExpertError(reason, 409, "HISTORY_UNVERIFIED")


def canonical(value):
    # 偃师先按 UTF-8 排序对象字段；ECMAScript 的整数索引在 JSON.stringify 时仍排在首位。
    if isinstance(value, dict):
        def order(key):
            index = int(key) if key.isascii() and key.isdecimal() and len(key) <= 10 else -1
            if str(index) == key and 0 <= index < 4294967295:
                return (0, index)
            return (1, key.encode())
        return b"{" + b",".join(rfc8785.dumps(k) + b":" + canonical(value[k]) for k in sorted(value, key=order)) + b"}"
    if isinstance(value, list):
        return b"[" + b",".join(canonical(v) for v in value) + b"]"
    return rfc8785.dumps(value)


def checksum(value):
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def read(root, ref):
    return json.loads(private_file(root, ref, LARGE))


def optional(root, ref):
    try:
        return read(root, ref)
    except FileNotFoundError:
        return None


def history_root(release, requested):
    workspace = Path(release["sourceRoot"])
    root = Path(requested).expanduser().resolve(strict=True) if requested else workspace
    if root == workspace:
        return root
    require(read(root, "workspace.json").get("workspace") == str(workspace), "历史目录与 Workspace 归属不符")
    # 当前版本的权威 Task 位于 Workspace，原生会话和 manager 登记在外部私有分区。
    return root if (root / "tasks").is_dir() else workspace


def absent_pid(identity):
    if identity is None:
        return
    require(isinstance(identity, dict) and type(identity.get("pid")) is int and identity["pid"] > 0 and
            all(isinstance(identity.get(key), str) and identity[key] for key in ("boot", "host", "start")), "无法核实原进程身份")
    try:
        os.kill(identity["pid"], 0)
    except ProcessLookupError:
        return
    raise ExpertError("原进程仍存在或 PID 已复用，无法证明已交接", 409, "HISTORY_OWNER_BUSY")


def quiescent(workspace, history, task_id, runtime):
    prefix = "tasks/" + task_id + "/"
    lockdirs = [(workspace, ".pi/pi-expert/manager-lock"), (workspace, ".pi/pi-expert/repair-lock"),
                (Path("/tmp").resolve(), "pi-expert-manager-" + hashlib.sha256(str(workspace).encode()).hexdigest()),
                (history, prefix + "control"), (history, prefix + "process/lock")]
    writer_gone = False
    for root, ref in lockdirs:
        require(not os.path.lexists(root / ref / ".writer-gate"), "原 Writer 处于交接中")
        owner = optional(root, ref + "/.writer.json")
        if owner is not None:
            absent_pid(owner)
            if root == history and ref == prefix + "control":
                writer_gone = True
    host = optional(history, prefix + "process/host.json")
    if host is not None:
        require(host.get("taskId") == task_id and host.get("state") in ("starting", "ready", "closed"), "原宿主身份无效")
        absent_pid(host.get("identity"))
        if not (host.get("state") == "closed" and host.get("safeToRelease") and not host.get("requiresSettlement")):
            require(host.get("identity") is not None, "原宿主尚未证明退出")
    require(optional(history, prefix + "process/source.json") is None, "来源任务仍存在执行占用")
    authority = read(history, prefix + "control/authority.json")
    require(authority.get("taskId") == task_id and authority.get("writerEpoch") == runtime["writerEpoch"]
            and (authority.get("active") is False or authority.get("active") is True and writer_gone) and
            isinstance(authority.get("revokedAttemptIds"), list), "原 Writer 未交接或代次无效")
    worker_dir = history / prefix / "process/workers"
    require(not worker_dir.is_symlink(), "无效 Stage Worker 目录")
    seen = set()
    for file in worker_dir.glob("*.json"):
        record = read(history, file.relative_to(history).as_posix())
        require(record.get("taskId") == task_id and isinstance(record.get("descendants"), list)
                and isinstance(record.get("processGroups"), list), "Stage Worker 身份或进程树无效")
        if record.get("state") != "exited" or record.get("processExited") is not True:
            require(record.get("host") and record.get("child") and record["processGroups"], "Stage Worker 缺少可验证的退出证据")
            absent_pid(record["host"])
        seen.add((record["runId"], record["stageId"]))
        absent_pid(record.get("child"))
        retired = record.get("retired") or {}
        for index, child in enumerate(record.get("descendants", [])):
            if index not in retired.get("descendants", []):
                absent_pid(child)
        for index, group in enumerate(record.get("processGroups", [])):
            require(isinstance(group, int) and group > 0 and (index in retired.get("processGroups", []) or not group_alive(group)),
                    "仍有未退出的原执行器进程组")
    if runtime["status"] in ("running", "starting"):
        require(bool(host) or authority.get("active") is False, "活动历史任务缺少原宿主退出回执")
        for stage in runtime["stageRuns"]:
            if any(a["phase"] != "prepared" for step in stage["stepRuns"] for a in step["attempts"]):
                require((runtime["runId"], stage["stageId"]) in seen, "缺少已派发 Stage 的退出证明")
    return set(authority["revokedAttemptIds"])


def evidence(root, proof):
    require(isinstance(proof, dict) and set(proof) == {"path", "bytes", "sha256"}, "历史证据格式无效")
    data = private_file(root, proof["path"], LARGE)
    require(len(data) == proof["bytes"] and hashlib.sha256(data).hexdigest() == proof["sha256"], "已接纳文件与原证据不一致")
    return data


def import_attempt(db, root, workspace, state, stage, run, a, revoked, *, accept):
    aid, taskid, runid = a["attemptId"], state["taskId"], state["runtime"]["runId"]
    directory = f"tasks/{taskid}/steps/{run['stepId']}/step-run-{run['stepRunIndex']:03d}/attempt-{a['ordinal']:03d}"
    require(a["directory"] == directory and isinstance(aid, str) and RUN.fullmatch(aid), "Attempt 目录或身份不一致")
    raw = private_file(root, directory + "/request.json", LARGE)
    require(hashlib.sha256(raw).hexdigest() == a["requestSha256"], "历史 Attempt 请求摘要不一致")
    request = validate("request", json.loads(raw))
    binding = {"attemptId": aid, "stageId": stage["stageId"], "stepId": run["stepId"], "taskId": taskid, "runId": runid}
    require(all(request.get(k) == v for k, v in binding.items()) and request["stepRunId"] == run["stepRunId"] and
            request["stepRunIndex"] == run["stepRunIndex"] and request["batchId"] == run["batchId"] and
            request["attemptOrdinal"] == a["ordinal"] and request["output"]["directory"] == directory and
            request["baseline"] == {"path": f"tasks/{taskid}/state.json", "section": "creation", "digest": checksum(state["creation"])},
            "历史请求未绑定原 Task、Run 或 StepRun")
    if a["phase"] == "prepared" and aid not in revoked:
        origin = read(root, directory + "/session-origin.json")
        require(set(origin) == {"partition", "requestSha256"} and origin.get("requestSha256") == a["requestSha256"],
                "原 Attempt 的未派发证明无效")
        partition = Path(origin["partition"])
        require(partition.is_absolute() and partition.resolve() == partition and
                read(partition, "workspace.json").get("workspace") == str(workspace), "原会话分区归属不符")
        for path in (partition / "native-sessions").glob("*/*/binding.json"):
            bound = read(partition, path.relative_to(partition).as_posix())
            require(not (bound.get("taskId") == taskid and bound.get("attemptId") == aid), "原 Attempt 已有原生会话绑定")
    require(find(db, "attempt-request", aid) is None, "相同 Attempt 已属于其他已登记任务")
    put(db, "attempt-request", aid, request)
    require(not accept or aid not in revoked and a["phase"] == "terminal" and run["status"] == "succeeded", "已撤权或未完成的 Attempt 不能作为成功依据")
    result = None
    if a.get("result") is not None:
        proof = a["resultEvidence"]
        require(proof["path"] == a["resultRef"] == directory + "/result.json", "历史结果引用不一致")
        result = validate("result", json.loads(evidence(root, proof)))
        require(result == a["result"] and all(result.get(k) == v for k, v in binding.items()) and
                result["requestSha256"] == a["requestSha256"] and (not accept or result["status"] == "success"), "历史结果与原提交不一致")
        put(db, "attempt-result", aid, result)
    require(not accept or result is not None, "已提交的 Attempt 缺少结果")
    attempt = {"attemptId": aid, "at": a["preparedAt"], "status": "succeeded" if accept else a["phase"],
               "requestSha256": a["requestSha256"], "sourceRunId": runid}
    if a.get("metrics"):
        attempt["metrics"] = a["metrics"]
    if not accept:
        return attempt, None
    attempt.update(inputSha256=digest(request), acceptedSha256=digest(result))
    files = a["artifactEvidence"]
    require([p["path"] for p in files] == result["artifacts"], "已提交产物清单与证据不一致")
    internal = []
    for proof in files:
        # 不导入未声明文件；私有业务产物仅进入内部证据，公开结果严格取 Result.public。
        ref = business_ref(proof["path"], taskid, state["creation"].get("parentTaskId"))
        allowed = {request["output"]["artifactsDirectory"], *request["business"]["files"].values()}
        scopes = [(g["target"], "manage-work-files" in g["actions"]) for g in request["authorization"]["grants"]
                  if g["target"] in allowed and {"manage-work-files", "read-work-files"}.intersection(g["actions"])]
        require(writable_ref(proof["path"], scopes), "历史产物超出原请求声明的可写范围")
        blob = evidence(root if ref.parts[0] == "tasks" else workspace, proof)
        internal.append({**proof, "fileId": put_file(db, Path(proof["path"]).name, blob)})
    public = result.get("public")
    return attempt, {**binding, "batchId": run["batchId"], "summary": public["summary"] if public else "",
                     "data": result.get("data"), "batches": result.get("batches", []), "files": internal,
                     "notice": result.get("notice"), "handoff": result.get("handoff"),
                     "public": bool(public), "artifacts": public["artifacts"] if public else []}


def migrate(db, release, history, task_id):
    require(TASK.fullmatch(task_id), "历史 Task ID 无效")
    workspace = Path(release["sourceRoot"])
    require(history == history_root(release, history), "历史 Task 目录无效")
    ref = "tasks/" + task_id + "/state.json"
    state = read(history, ref)
    require(set(state) - {"contractsHash", "lifecycle"} == {"taskId", "sequence", "creation", "definition", "runtime", "records", "digest"}
            and state["taskId"] == task_id and type(state["sequence"]) is int and state["sequence"] >= 1 and
            state["digest"] == checksum({k: v for k, v in state.items() if k != "digest"}), "历史 state.json 身份或摘要无效")
    creation, old, runtime = state["creation"], state["definition"], state["runtime"]
    require(creation["ownership"] == {"kind": "task", "id": task_id, "path": "tasks/" + task_id} and
            creation["purpose"] in ("run", "action") and RUN.fullmatch(runtime["runId"]) and
            isinstance(runtime["writerEpoch"], int) and runtime["writerEpoch"] >= 0 and
            creation["initialRunId"] == (runtime["runHistory"] or [{"runId": runtime["runId"]}])[0]["runId"]
            and old["execution"] == {"protocol": "native-worker"}, "历史创建事实或执行协议无效")
    grant = creation["authorization"]
    require(grant.get("mode") == "run" and all(isinstance(grant.get(k), list) for k in ("targets", "actions", "grants")),
            "历史任务缺少原执行授权")
    key = release["id"] + "/" + task_id
    existing = find(db, "task", key)
    if existing:
        require(existing.get("sourceDigest") == state["digest"], "相同 Task 已存在且快照不同")
        return existing
    revoked = quiescent(workspace, history, task_id, runtime)
    spec = definition(workspace, old["expert"], old["workflow"], creation["executionOverrides"])
    require(old["expert"]["name"] == release["expert"]["name"], "冻结专家与已登记 Workspace 身份不一致")
    spec["id"] = release["id"]
    spec.update(scriptHashes=release["scriptHashes"], overrides=creation["executionOverrides"])
    t = {"key": key, "taskId": task_id, "runId": runtime["runId"], "workLayout": "run", "workspace": release["id"], "status": runtime["status"],
         "owner": None, "pid": None, "writerEpoch": runtime["writerEpoch"], "createdAt": creation["createdAt"],
         "updatedAt": runtime["updatedAt"], "input": creation["taskInput"], "rawInput": creation["startInput"],
         "commandInput": runtime.get("commandInput"), "authorization": grant, "purpose": creation["purpose"],
         "parentTaskId": creation.get("parentTaskId"), "sourceDigest": state["digest"], "sourceRoot": str(history),
         "sourceSequence": state["sequence"], "stages": new_stages(spec), "results": [],
         "events": [{"at": e["at"], "runId": e["runId"], "message": e["event"] + " · " + e["result"]} for e in state["records"]]}
    require(len(t["stages"]) == len(runtime["stageRuns"]), "历史 Stage 数量与冻结流程不一致")
    accepted_artifacts = []
    for stage, old_stage in zip(t["stages"], runtime["stageRuns"], strict=True):
        require(stage["stageId"] == old_stage["stageId"], "历史 Stage 顺序无效")
        stage["status"] = old_stage["status"]
        controls = old_stage["stepControls"]
        require([s["stepId"] for s in stage["steps"]] == [s["stepId"] for s in controls], "历史 Step 顺序无效")
        known = {s["stepId"] for s in stage["steps"]}
        require(all(r["stepId"] in known for r in old_stage["stepRuns"]), "历史 StepRun 不属于该 Stage")
        for step, control in zip(stage["steps"], controls, strict=True):
            runs = [r for r in old_stage["stepRuns"] if r["stepId"] == step["stepId"]]
            batches = {b["id"]: b for b in control["batches"]}
            branches = []
            for run in runs:
                b = {"stepRunId": run["stepRunId"], "batch": batches.get(run["batchId"]), "status": run["status"], "attempts": []}
                require(run["batchId"] is None or b["batch"] is not None, "历史 Batch 身份缺失")
                require(run["status"] != "succeeded" or any(a["attemptId"] == run.get("committedAttemptId") for a in run["attempts"]),
                        "成功的 StepRun 缺少已提交 Attempt")
                for a in run["attempts"]:
                    require(a["phase"] in ("prepared", "terminal") or a["attemptId"] in revoked,
                            "存在已派发但缺少终态的 Attempt，须先核对业务结果")
                    committed = a["attemptId"] == run.get("committedAttemptId")
                    attempt, result = import_attempt(db, history, workspace, state, stage, run, a, revoked, accept=committed)
                    b["attempts"].append(attempt)
                    if result:
                        t["results"].append(result)
                        if stage["stageId"] == t["stages"][-1]["stageId"] and step["stepId"] == stage["steps"][-1]["stepId"]:
                            accepted_artifacts.extend(a["result"]["artifacts"])
                branches.append(b)
            if control.get("expanded"):
                step["branches"] = branches
                # 顺序 Batch 可能仅物化了前缀，保留余下的已冻结分支。
                present = {b["batch"]["id"] for b in branches if b["batch"]}
                for batch in control["batches"]:
                    if batch["id"] not in present and not (len(runs) == 1 and runs[0]["batchId"] is None):
                        step["branches"].append({"batch": batch, "status": "pending", "attempts": []})
            if control.get("completionReason") in ("empty-expansion", "all-succeeded"):
                require(all(b["status"] == "succeeded" for b in branches), "历史步骤完成与分支状态不符")
                step["status"] = "succeeded"
            elif branches:
                step["status"] = "pending"
        require(stage["status"] != "succeeded" or all(s["status"] == "succeeded" for s in stage["steps"]), "历史 Stage 未完整提交")
    require(set(runtime["results"]) == (set(accepted_artifacts) if t["status"] == "succeeded" else set()),
            "最终产物清单与已接纳的末步回执不符")
    require(t["status"] in ("succeeded", "stopped", "failed", "starting", "running"), "未知历史任务状态")
    if t["status"] == "succeeded":
        require(all(s["status"] == "succeeded" for s in t["stages"]), "历史成功状态缺少提交证据")
    elif runtime["controlState"] in ("stopping", "stopped", "cancelling"):
        t["status"] = "stopped"
    elif t["status"] in ("starting", "running"):
        t["status"] = "stopped"
        t["reason"] = "原宿主已退出，可用 Python 接续本次 Run"
    if runtime.get("failure"):
        t["reason"] = runtime["failure"].get("reason")
    require(read(history, ref)["digest"] == state["digest"], "导入期间原状态已变化")
    quiescent(workspace, history, task_id, runtime)
    put(db, "source-state", key, state)
    put(db, "task-definition", key, spec)
    return put(db, "task", key, t)
