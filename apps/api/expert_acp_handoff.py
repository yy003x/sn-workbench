from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from apps.api.expert_files import private_file
from apps.api.expert_store import ExpertError, encode, fields
from apps.workspace.atomic_fs import ensure_private_directory


PROMPT_BYTES = 8192
RESULT_BYTES = 1024 * 1024


def prepare(directory, request, release, stage, spec, upstream, decisions=()):
    # 输入快照在 Attempt 的写目录之外。清单生成只取文件身份和路径。
    root = directory.parent / "inputs" / request["attemptId"]
    ensure_private_directory(root, exist_ok=False)
    rows = []

    def reference(label, path):
        rows.append(encode({"name": label, "path": str(path)}))

    def snapshot(name, content, label=None):
        if not content:
            return
        path = root / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o400)
        reference(label or name, path)

    goal = request["input"]
    snapshot("goal.md", goal if isinstance(goal, str) else encode(goal))
    if decisions:
        snapshot("decisions.md", "\n\n".join(f"v{item['version']} {item['text']}" for item in decisions))
    for name, value in (("instruction.md", request["instruction"]), ("delivery.md", request["output"]),
                        ("identity.md", release.get("identity")), ("role.md", stage.get("role"))):
        snapshot(name, value)
    for i, rule in enumerate(release.get("rules", [])):
        snapshot(f"rule-{i + 1}.md", rule)
    for i, key in enumerate(dict.fromkeys([spec["skill"], *spec.get("context", [])])):
        snapshot(f"skill-{i + 1}.md", release["skills"][key], key)
    snapshot("step.json", encode({k: v for k, v in (
        ("stageId", request.get("stageId")), ("stepId", request.get("stepId", spec.get("id"))),
        ("operation", request["business"].get("operation"))) if v is not None}))
    if request["business"]["parameters"]:
        snapshot("parameters.json", encode(request["business"]["parameters"]))
    if request["batch"]:
        snapshot("batch.json", encode(request["batch"]))
    if cwd := request.get("materialDirectory") or release.get("acpWorkingDirectory") or release.get("sourceRoot"):
        reference("任务资料目录", cwd)
    for label, path in request["business"]["files"].items():
        if label != "root":
            reference(label, path)
    for result in upstream:
        for file in result.get("files", result.get("artifacts", [])):
            if "fileId" in file:
                name = file["label"]
                path = Path(request.get("upstreamDirectory", directory.parent / "upstream")) / file["fileId"] / Path(name).name
                rows.append(encode({"name": name, "path": str(path), "sha256": file["sha256"],
                                    "stage": result["stageId"], "step": result["stepId"],
                                    "attempt": result["attemptId"]}))
    head = ("在本次工作目录完成任务。先读取清单中 goal.md、已有 decisions.md 和本步说明，再按需读取 Skill 和上游文件。"
            "材料很长时分段读取。将唯一完成交接写入当前目录的 result.md，正文给出可独立阅读的结果。"
            "附件在 YAML front matter 的 artifacts 中列出相对路径。需分支时可声明 batches。"
            "完成前核实交付文件，再结束回合。\n")
    if spec.get("completion"):
        head += ("本步骤的终态脚本由宿主执行。将所选脚本相对路径以 {\"script\":\"路径\"} 写入 command.json，"
                 "等宿主生成 command-result.json 后读取，将实际 callId 写入 result.md 的 YAML front matter。\n")
        snapshot("scripts.json", encode(list(request["businessScripts"])))
    head += (f"Attempt {request['attemptId']}\n完整的文件清单见当前目录 request.md，"
             "每行是一条路径记录；可按行号分页读取。\n")
    manifest = "# 执行请求\n\n" + head + "\n## 文件清单\n\n" + "\n".join(rows) + "\n"
    target = directory / "request.md"
    target.write_text(manifest, encoding="utf-8")
    target.chmod(0o400)
    prompt = head
    for row in rows:
        if len((prompt + row + "\n").encode()) > PROMPT_BYTES:
            break
        prompt += row + "\n"
    return prompt, hashlib.sha256(manifest.encode()).hexdigest()


def delivery(directory):
    try:
        blob = private_file(directory, "result.md", RESULT_BYTES)
    except FileNotFoundError as exc:
        raise ExpertError("执行器结束了回合，但没有交付 result.md", 502) from exc
    try:
        body = blob.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ExpertError("result.md 须为 UTF-8 文本", 502) from exc
    meta = {}
    if body.startswith("---\n"):
        header, end, body = body[4:].partition("\n---\n")
        if not end or len(header.encode()) > 65536:
            raise ExpertError("result.md 的 YAML 头无效或过长", 502)
        try:
            # 别名可能将很短的 YAML 扩展成无限引用或过大的接纳数据。
            if any(isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for token in yaml.scan(header)):
                raise ExpertError("result.md 的 YAML 头不支持锚点或别名", 502)
            meta = yaml.safe_load(header) or {}
            fields(meta, {"status", "summary", "data", "batches", "artifacts", "callId", "handoff", "notice", "public"})
            json.dumps(meta, allow_nan=False)
        except (yaml.YAMLError, TypeError, ValueError, RecursionError) as exc:
            raise ExpertError("result.md 的 YAML 头须为可序列化的字段", 502) from exc
    if not body.strip():
        raise ExpertError("result.md 缺少交付正文", 502)
    return blob, meta, body.strip()
