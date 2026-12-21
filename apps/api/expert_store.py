from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from apps.api.workbench_support import API_STATE_DIR
from apps.workspace.atomic_fs import ensure_private_directory


class ExpertError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "INVALID_REQUEST"):
        super().__init__(message)
        self.status = status
        self.code = code


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def identifier(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def text(value, label: str, limit: int = 16000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ExpertError(f"{label}须为 1–{limit} 字符的文本")
    return value.strip()


def fields(value, keys: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) - keys:
        raise ExpertError("输入包含未知字段或格式无效")
    return value


def slug(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value) or len(value) > 64 or value in {"constructor", "prototype"}:
        raise ExpertError("名称只接受小写字母、数字和短横线")
    return value


active_project = ContextVar("expert_project", default="global")


def base_state_root(env=None) -> Path:
    configured = (os.environ if env is None else env).get("SN_EXPERT_DATA_DIR")
    if not configured:
        return API_STATE_DIR / "experts"
    path = Path(configured).expanduser().absolute()
    # macOS 在受系统保护的根目录提供这两个固定别名。保留下层路径，逐级检查项目边界。
    if sys.platform == "darwin" and path.parts[1:2] in (("var",), ("tmp",)):
        return Path("/private", *path.parts[1:])
    return path


def state_root() -> Path:
    project = active_project.get()
    return base_state_root() if project == "global" else base_state_root() / "projects" / project


def api_path(path):
    project = active_project.get()
    return "/api/" + ("" if project == "global" else "p/" + project + "/") + path


def runtime_mode(env=None):
    mode = (os.environ if env is None else env).get("SN_WORKBENCH_RUNTIME_MODE", "active")
    if mode not in {"active", "drain", "read-only"}:
        raise ExpertError("旧工作台运行模式无效", 503)
    return mode


def admit_new_task():
    if runtime_mode() != "active":
        raise ExpertError("旧工作台已停止受理新任务，请从偃师中心发起", 409, "INTAKE_CLOSED")


def run_directory(task):
    base = state_root() / "tasks" / (task.get("key") or task["taskId"])
    # 历史 Run 沿用其原工作目录，新 Run 在创建时明确选择独立位置。
    return base / "runs" / digest(task["runId"]) if task.get("workLayout") == "run" else base


def existing_directory(path):
    if not path.is_absolute() or ".." in path.parts:
        raise ExpertError("历史目录路径无效", 403)
    for directory in (*reversed(path.parents), path):
        try:
            mode = directory.lstat().st_mode
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(mode):
            raise ExpertError("历史目录必须逐级为真实目录", 403)
    return True


def existing_database(root):
    path = root / "workbench.sqlite3"
    if not existing_directory(root):
        return None
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            info = (root / (path.name + suffix)).lstat()
        except FileNotFoundError:
            if not suffix:
                return None
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ExpertError("历史数据库及日志必须为普通单链接文件", 403)
    return path


@contextmanager
def transaction(*, write: bool = False, root=None, existing_only=False):
    root = state_root() if root is None else root
    path = root / "workbench.sqlite3"
    readonly = existing_only or runtime_mode() == "read-only"
    if readonly:
        if write:
            raise ExpertError("旧工作台处于只读模式", 409, "READ_ONLY")
        if existing_database(root) is None:
            raise ExpertError("没有可读的历史记录", 404, "HISTORY_NOT_FOUND")
        db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10, isolation_level=None)
    else:
        ensure_private_directory(root)
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        if not readonly:
            db.execute("CREATE TABLE IF NOT EXISTS records (kind TEXT, id TEXT, value TEXT NOT NULL, PRIMARY KEY(kind,id))")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def find(db, kind: str, key: str):
    if not isinstance(key, str):
        raise ExpertError("缺少对象 ID")
    row = db.execute("SELECT value FROM records WHERE kind=? AND id=?", (kind, key)).fetchone()
    return json.loads(row[0]) if row else None


def get(db, kind: str, key: str):
    value = find(db, kind, key)
    if value is None:
        raise ExpertError(f"{kind} 记录不存在", 404, "NOT_FOUND")
    return value


def saved_model(db):
    if active_project.get() == "global":
        return find(db, "config", "model") or {}
    try:
        with transaction(root=base_state_root()) as shared:
            return find(shared, "config", "model") or {}
    except ExpertError as exc:
        if exc.code == "HISTORY_NOT_FOUND":
            return {}
        raise


def put(db, kind: str, key: str, value):
    db.execute("INSERT INTO records VALUES(?,?,?) ON CONFLICT(kind,id) DO UPDATE SET value=excluded.value",
               (kind, key, encode(value)))
    return value


def remove(db, kind: str, key: str):
    if db.execute("DELETE FROM records WHERE kind=? AND id=?", (kind, key)).rowcount != 1:
        raise ExpertError(f"{kind} 记录不存在", 404, "NOT_FOUND")


def records(db, kind: str):
    return [json.loads(row[0]) for row in db.execute("SELECT value FROM records WHERE kind=? ORDER BY rowid DESC", (kind,))]


def skills() -> dict[str, str]:
    result = {"general": "按步骤说明和声明的交付物完成业务任务。"}
    if active_project.get() != "global":
        from apps.api.expert_projects import domain_skills, project
        for name, content in domain_skills(project()).items():
            if name != "general":
                result[slug(name)] = content
    directory = state_root() / "catalog"
    if directory.is_dir():
        for path in sorted(directory.glob("*.md")):
            name = slug(path.stem)
            if name in result or path.is_symlink() or not path.is_file() or path.stat().st_size > 128000:
                raise ExpertError(f"Skill 目录项无效：{path.name}")
            result[name] = text(path.read_text(), "Skill", 32000)
    return result


def design(value, available=None) -> dict:
    fields(value, {"title", "stages"})
    title = text(value.get("title"), "流程名", 160)
    stages = value.get("stages")
    if not isinstance(stages, list) or not 1 <= len(stages) <= 16:
        raise ExpertError("流程需要 1–16 个阶段")
    stage_ids, step_ids = set(), set()
    available = skills() if available is None else available
    for stage in stages:
        fields(stage, {"id", "name", "runner", "steps"})
        key = slug(stage.get("id"))
        if key in stage_ids or stage.get("runner") not in ("pi", "codex", "claude"):
            raise ExpertError("Stage 标识重复或 runner 无效")
        stage_ids.add(key)
        if "name" in stage:
            text(stage["name"], "阶段名", 80)
        if not isinstance(stage.get("steps"), list) or not 1 <= len(stage["steps"]) <= 16:
            raise ExpertError("每个阶段需要 1–16 个步骤")
        for step in stage["steps"]:
            fields(step, {"id", "skill", "instruction", "output"})
            step_id = slug(step.get("id"))
            if step_id in step_ids or slug(step.get("skill")) not in available:
                raise ExpertError("Step 标识重复或 Skill 未登记")
            step_ids.add(step_id)
            text(step.get("instruction"), "步骤说明", 3000)
            text(step.get("output"), "交付物", 1000)
            if "${" in step["instruction"] + step["output"]:
                raise ExpertError("步骤说明不支持表达式")
    return {"title": title, "stages": stages}


def draft_value(value):
    fields(value, {"design", "baseline", "release", "savedId", "savedRevision"})
    result = {k: design(value[k]) if value.get(k) is not None else None for k in ("design", "baseline")}
    for k in ("release", "savedId"):
        result[k] = text(value[k], k, 80) if value.get(k) is not None else None
    if "savedRevision" in value:
        if type(value["savedRevision"]) is not int or value["savedRevision"] < 1 or not result["savedId"]:
            raise ExpertError("无效的已保存草稿版本")
        result["savedRevision"] = value["savedRevision"]
    return result


def add_item(session, kind: str, **values):
    session["rev"] += 1
    session["updatedAt"] = now()
    item = {"id": identifier(), "rev": session["rev"], "at": session["updatedAt"], "kind": kind, **values}
    session["items"].append(item)
    return item


def set_draft(session, value, revision, by="user"):
    if session["profile"] != "orchestrator":
        raise ExpertError("此会话没有流程编辑权限", 403)
    old = session["artifacts"].get("draft")
    current = old["revision"] if old else None
    if revision != current or isinstance(revision, bool):
        raise ExpertError("草稿已更新，请重新读取", 409, "ARTIFACT_CONFLICT")
    result = {"revision": (current or 0) + 1, "value": draft_value(value), "updatedAt": now(), "by": by}
    session["artifacts"]["draft"] = result
    add_item(session, "artifact", name="draft", revision=result["revision"], by=by, summary="已更新流程草稿")
    return result


def publish(db, session, revision, by="user"):
    artifact = session["artifacts"].get("draft")
    if not artifact or not artifact["value"]["design"] or type(revision) is not int or revision != artifact["revision"]:
        raise ExpertError("请重新审阅要发布的草稿", 409, "ARTIFACT_CONFLICT")
    value = artifact["value"]
    release_id = identifier("design-")
    available = skills()
    body = design(value["design"], available)
    selected = {step["skill"] for stage in body["stages"] for step in stage["steps"]}
    put(db, "release", release_id, {"id": release_id, "design": body, "skills": {k: available[k] for k in selected}, "at": now()})
    set_draft(session, {**value, "baseline": body, "release": release_id}, revision, by)
    return {"release": release_id}
