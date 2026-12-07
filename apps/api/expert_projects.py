from __future__ import annotations

import codecs
import os
import stat
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from apps.api import projects
from apps.api.expert_files import get_file, open_private_file, private_file, private_path
from apps.api.expert_store import ExpertError, active_project, api_path, design, fields, find, now, put, records, text, transaction
from apps.api.expert_tasks import summary


def project():
    return projects.resolve_project(active_project.get())


def roots(scope):
    return {"knowledge": scope.knowledge_root, "documents": scope.documents_root,
            "skills": scope.root / "skills", "outputs": scope.outputs_root}


def entries(root, group):
    if not root.is_dir() or root.is_symlink():
        return
    for base, dirs, names in os.walk(root, followlinks=False):
        parent = Path(base)
        dirs[:] = sorted(d for d in dirs if d not in {"node_modules", "__pycache__"} and not d.startswith(".")
                         and not private_path(Path(d)) and not (parent / d).is_symlink())
        for name in sorted(names):
            if group == "skills" and name != "SKILL.md":
                continue
            item = parent / name
            ref = item.relative_to(root)
            if private_path(ref):
                continue
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                yield ref, info


def deliveries(db):
    for task in records(db, "task"):
        for result in task["results"]:
            if result.get("public", True):
                for file in result["artifacts"]:
                    if file.get("fileId"):
                        yield {"group": "deliveries", "ref": file["fileId"], "name": file.get("label") or file["fileId"],
                               "updated": task["updatedAt"], "workspace": task["workspace"], "taskId": task["taskId"],
                               **({"sessionId": task["taskId"]} if task.get("transport") == "acp" else {}),
                               "url": api_path("expert-files/" + file["fileId"])}


def asset_rows(db):
    scope = project()
    catalog = projects.skill_catalog(scope)
    for group, root in roots(scope).items():
        for ref, info in entries(root, group):
            title = catalog.get(ref.as_posix(), {}).get("short_description") if group == "skills" else None
            yield {"group": group, "ref": ref.as_posix(), "name": ref.parent.name if group == "skills" else ref.name,
                   "title": title, "bytes": info.st_size, "updated": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(),
                   "url": source_url(group, ref.as_posix())}
    yield from deliveries(db)


def source_url(group, ref):
    return api_path("studio-files/" + group + "/" + quote(ref, safe="/"))


def source_file(group, ref):
    root = roots(project()).get(group)
    if not root or private_path(Path(ref)) or (group == "skills" and Path(ref).name != "SKILL.md"):
        raise ExpertError("该资产不属于所选范围", 403)
    return open_private_file(root, ref)


def read_assets(args):
    with transaction() as db:
        return assets(db, args)


def assets(db, args):
    fields(args, {"group", "search", "page"})
    group, query, page = args.get("group", ""), args.get("search", ""), args.get("page", 1)
    if type(page) is not int or page < 1 or not isinstance(query, str) or len(query) > 512 or not isinstance(group, str):
        raise ExpertError("资产查询无效")
    counts = dict.fromkeys((*roots(project()), "deliveries"), 0)
    if group and group not in counts:
        raise ExpertError("未知资产类型")
    selected = []
    for row in asset_rows(db):
        counts[row["group"]] += 1
        if (not group or row["group"] == group) and query.casefold() in " ".join((row["name"], row["ref"], row.get("title") or "")).casefold():
            selected.append(row)
    selected.sort(key=lambda r: (r["updated"], r["ref"]), reverse=True)
    return {"counts": counts, "total": len(selected), "items": selected[(page-1)*30:page*30]}


def preview(db, args):
    fields(args, {"group", "ref"})
    group, ref = args.get("group"), text(args.get("ref"), "资产引用", 2048)
    if not isinstance(group, str):
        raise ExpertError("请选择资产类别")
    if group == "deliveries":
        row = next((r for r in deliveries(db) if r["ref"] == ref), None)
        if not row:
            raise ExpertError("此项目没有该交付物", 404)
        filename, blob = get_file(db, ref)
        size = len(blob)
        blob = blob[:65536]
    else:
        try:
            with source_file(group, ref) as (stream, size):
                blob = stream.read(65536)
        except OSError as exc:
            raise ExpertError("项目文件不可读取", 404) from exc
        filename = Path(ref).name
        row = {"url": source_url(group, ref)}
    result = {**row, "name": filename, "bytes": size, "truncated": size > len(blob)}
    try:
        content = codecs.getincrementaldecoder("utf-8")().decode(blob, final=not result["truncated"])
    except UnicodeDecodeError:
        content = None
    return {**result, "text": content if b"\0" not in blob else None}


def domain_skills(scope):
    result = {}
    root = scope.root / "skills"
    for ref, info in entries(root, "skills"):
        if len(ref.parts) != 2 or info.st_size > 128000:
            continue
        content = private_file(root, ref.as_posix(), 128000).decode()
        if len(content) <= 32000 and content.strip():
            result[ref.parent.name] = content
    return result


def starter(db):
    key = "document-brief-v1"
    existing = find(db, "release", key)
    if existing and existing.get("template") != "document-brief":
        raise ExpertError("该专家标识已被已有工作区占用", 409)
    if not existing:
        skill = "根据用户提供的文本整理要点，保留原意。区分已知信息和待核实事项。"
        body = design({"title": "资料整理", "stages": [{"id": "review", "name": "整理与交付", "runner": "codex",
             "steps": [{"id": "brief", "skill": "general", "instruction": "依据本次输入整理资料，按用户要求生成可独立阅读的文件。",
                        "output": "一份用户可下载的文本或 Markdown 文件"}]}]}, {"general": skill})
        put(db, "release", key, {"id": key, "template": "document-brief", "design": body, "skills": {"general": skill}, "at": now()})
    return {"release": key}


def task_index(db, args):
    fields(args, {"offset", "workspace"})
    offset = args.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ExpertError("无效的任务游标")
    releases = {r["id"]: r["design"]["title"] for r in records(db, "release")}
    rows = [{**summary(t), "expert": releases.get(t["workspace"], t["workspace"])} for t in records(db, "task")
            if not args.get("workspace") or args["workspace"] == t["workspace"]]
    rows.sort(key=lambda row: row["updatedAt"], reverse=True)
    return {"items": rows[offset:offset+30], "next": offset + 30 if len(rows) > offset + 30 else None}
