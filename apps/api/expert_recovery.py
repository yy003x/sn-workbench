import hashlib

from apps.api.expert_files import get_file
from apps.api.expert_store import ExpertError, digest, find, get, now, put


def verify_committed(db, task, stages):
    by_id = {r["attemptId"]: r for r in task["results"]}
    for stage in stages:
        for step in stage["steps"]:
            for branch in step.get("branches", []):
                if branch["status"] != "succeeded":
                    continue
                match = next((a for a in reversed(branch["attempts"]) if a["status"] == "succeeded"), None)
                row = by_id.get(match["attemptId"]) if match else None
                if not row or (row["runId"], row["stageId"], row["stepId"]) != (task["runId"], stage["stageId"], step["stepId"]):
                    raise ExpertError("已完成分支缺少绑定本次 Run 的结果", 409, "RESULT_INVALID")
                request = get(db, "attempt-request", match["attemptId"])
                result = get(db, "attempt-result", match["attemptId"])
                if match.get("sourceRunId"):
                    valid = result["attemptId"] == match["attemptId"] and result["requestSha256"] == match["requestSha256"]
                    if match.get("acceptedSha256"):
                        valid = valid and digest(result) == match["acceptedSha256"] and digest(request) == match["inputSha256"]
                else:
                    valid = result == row and digest(request) == match["requestSha256"] == row["requestSha256"]
                if not valid:
                    raise ExpertError("已接纳回执与原请求不一致", 409, "RESULT_INVALID")
                for file in row.get("files", []):
                    _, blob = get_file(db, file["fileId"])
                    if hashlib.sha256(blob).hexdigest() != file["sha256"]:
                        raise ExpertError("上游产物与已接纳的摘要不一致", 409, "RESULT_INVALID")


def commit_candidate(db, task, stage, step, branch, candidate):
    attempt = branch["attempts"][-1]
    aid = attempt["attemptId"]
    request = get(db, "attempt-request", aid)
    binding = {"taskId": task["taskId"], "runId": task["runId"], "stageId": stage["stageId"], "stepId": step["stepId"],
               "stepRunId": branch["stepRunId"], "attemptId": aid}
    if (any(request.get(k) != v or candidate.get(k) != v for k, v in binding.items()) or
            candidate["requestSha256"] != digest(request) or candidate["requestSha256"] != attempt["requestSha256"]
            or not attempt.get("sessionId") or candidate["sessionId"] != attempt["sessionId"]):
        raise ExpertError("候选结果与已派发 Attempt 不一致", 409, "RESULT_INVALID")
    for artifact in candidate["files"]:
        _, data = get_file(db, artifact["fileId"])
        if hashlib.sha256(data).hexdigest() != artifact["sha256"]:
            raise ExpertError("候选结果的交付物摘要不一致", 409, "RESULT_INVALID")
    previous = find(db, "attempt-result", aid)
    if previous and previous != candidate:
        raise ExpertError("已接纳的结果不可替换", 409)
    put(db, "attempt-result", aid, candidate)
    if not any(r["attemptId"] == aid for r in task["results"]):
        task["results"].append(candidate)
    attempt.update(status="succeeded", completedAt=candidate["receivedAt"])
    branch["status"] = "succeeded"
    if all(b["status"] == "succeeded" for b in step["branches"]):
        step["status"] = "succeeded"
    if all(s["status"] == "succeeded" for s in stage["steps"]):
        stage["status"] = "succeeded"


def reconcile(db, task):
    verify_committed(db, task, task["stages"])
    recovered, uncertain = [], []
    for stage in task["stages"]:
        for step in stage["steps"]:
            for branch in step.get("branches", [step]):
                if branch["status"] == "succeeded" or not branch["attempts"]:
                    continue
                a = branch["attempts"][-1]
                candidate = find(db, "candidate", a["attemptId"])
                if candidate is not None:
                    commit_candidate(db, task, stage, step, branch, candidate)
                    recovered.append(a["attemptId"])
                else:
                    aid = a["attemptId"]
                    command = find(db, "business-command", aid)
                    result = find(db, "attempt-result", aid) if command else None
                    known_failure = (command and command.get("status") == "completed" and result
                                     and result.get("status") == "failed" and result.get("attemptId") == aid
                                     and result.get("requestSha256") == command.get("requestSha256") == a.get("requestSha256"))
                    if a["status"] == "running" or aid in task.get("uncertain", []) or (command and not known_failure):
                        uncertain.append(aid)
    if uncertain:
        task["status"] = "failed"
        task["uncertain"] = uncertain
        task["reason"] = "Attempt 未取得可接纳的终态回执，请核对业务副作用后决定是否显式重跑。"
    else:
        task.pop("uncertain", None)
        if all(s["status"] == "succeeded" for s in task["stages"]):
            task["status"] = "succeeded"
            task.pop("reason", None)
        elif task["status"] in ("starting", "running", "stopping"):
            task["status"] = "stopped"
    task["updatedAt"] = now()
    put(db, "task", task.get("key", task["taskId"]), task)
    return {"taskId": task["taskId"], "runId": task["runId"], "status": task["status"], "recoveredAttempts": recovered,
            "unconfirmedAttempts": uncertain, "executionRecovered": not uncertain}
