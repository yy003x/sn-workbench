from __future__ import annotations

import os
import re
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

from apps.api.expert_store import ExpertError, active_project, api_path, identifier, put, state_root, text
from apps.api.file_browser import _is_denied
from apps.workspace.atomic_fs import ensure_private_directory


def private_path(path):
    return _is_denied(path) or any(
        Path(p).suffix.casefold() in (".pem", ".key", ".p12", ".pfx")
        or re.fullmatch(r"credentials.*|secrets?(?:\..*)?|id_(?:rsa|dsa|ecdsa|ed25519)(?:\..*)?", p, re.I)
        for p in path.parts)


def workspace_ref(value):
    if not isinstance(value, str) or re.search(r"[\\:\x00-\x1f\x7f]", value) or any(
            p in ("", ".", "..") for p in value.split("/")):
        raise ExpertError("Workspace 路径必须是规范的相对路径")
    path = Path(value)
    if private_path(path) or any(p.casefold() in ("runs", "node_modules") for p in path.parts):
        raise ExpertError("此路径包含私有数据", 403)
    return path


def business_ref(value, task_id, parent=None):
    path = workspace_ref(value)
    first, *rest = path.parts
    if first.casefold() == "tasks":
        if first != "tasks" or len(rest) < 2 or rest[0] not in (task_id, parent):
            raise ExpertError("业务文件不属于允许的 Task", 403)
        local = rest[1].casefold()
        if rest[0] != task_id and local != "business":
            raise ExpertError("来源 Task 仅开放其业务目录", 403)
        if local in {"state.json", "task.json", "control", "process", "repair", "doctor", "doctor-pending.json", "doctor-view.json", "changes"}:
            raise ExpertError("控制记录不能作为业务文件", 403)
        if local == "steps" and not re.match(r"^steps/[^/]+/step-run-\d+/artifacts(?:/|$)", "/".join(rest[1:])):
            raise ExpertError("StepRun 仅开放 artifacts", 403)
    elif first.casefold() in {"expert.yaml", "workflow.yaml"}:
        raise ExpertError("Workspace 定义不能作为业务文件", 403)
    return path


def writable_ref(name, scopes):
    matches = []
    for target, write in scopes:
        candidate, scope = (name, target) if write else (name.casefold(), target.casefold())
        if candidate == scope or candidate.startswith(scope + "/"):
            matches.append((len(target), write))
    if not matches:
        return False
    length = max(n for n, _ in matches)
    return all(w for n, w in matches if n == length)


def shared_business_file(release, logical, write):
    root = Path(release["sourceRoot"])
    ref = logical.as_posix().casefold()
    for resource in release.get("resourceRefs", list(release.get("skills", {}))) + list(release.get("scriptHashes", {})):
        entry = Path(resource)
        if entry.is_absolute():
            continue
        protected = (entry if entry.parent == Path(".") else entry.parent).as_posix().casefold()
        if ref == protected or ref.startswith(protected + "/") or protected.startswith(ref + "/"):
            raise ExpertError("共享业务文件与 Workspace 运行资源重叠", 403)
    target = root / logical
    if target.resolve() != target or not target.is_relative_to(root):
        raise ExpertError("共享业务文件经过符号链接", 403)
    if not target.exists() and not write:
        raise ExpertError("声明的只读业务文件不存在", 404)
    return target


def _apply_business_access(destination, local_root, scopes):
    entries = (destination, *destination.rglob("*")) if destination.is_dir() else (destination,)
    for path in entries:
        if path.resolve() != path:
            raise ExpertError("业务副本包含符号链接", 403)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            directory = stat.S_ISDIR(st.st_mode)
            if not directory and (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1):
                raise ExpertError("业务副本须为独立的普通文件或目录", 403)
            write = writable_ref(path.relative_to(local_root).as_posix(), scopes)
            mode = (0o500 if directory else 0o400) | (0o200 if write else 0)
            if stat.S_IMODE(st.st_mode) != mode:
                os.fchmod(fd, mode)
        finally:
            os.close(fd)


def prepare_business_file(source, local_root, ref, write, task_id, parent=None, *, scopes=None):
    # 读业务目录时先完整生成私有副本。读取中断不会把半个目录留给下次执行。
    destination = local_root / ref
    if destination.resolve() != destination:
        raise ExpertError("业务文件经过符号链接")
    scopes = scopes if scopes is not None else [(ref.as_posix(), write)]
    if destination.exists():
        _apply_business_access(destination, local_root, scopes)
        return destination
    original = Path(source) / ref if source else None
    if original and original.resolve() != original:
        raise ExpertError("业务来源经过符号链接")
    if not original or not original.exists():
        if not write:
            raise ExpertError("声明的只读业务文件不存在", 404)
        ensure_private_directory(destination.parent)
        return destination
    ensure_private_directory(local_root)
    with tempfile.TemporaryDirectory(dir=local_root) as tmp:
        temp = Path(tmp) / "copy"
        if original.is_dir():
            ensure_private_directory(temp, exist_ok=False)
        count = size = 0
        for entry in original.rglob("*") if original.is_dir() else (original,):
            relative = entry.relative_to(source).as_posix()
            business_ref(relative, task_id, parent)
            if entry.is_symlink():
                raise ExpertError("业务来源包含符号链接")
            target = temp / entry.relative_to(original)
            if entry.is_dir():
                ensure_private_directory(target)
                continue
            count += 1
            if count > 4096:
                raise ExpertError("业务目录文件数量超限")
            blob = private_file(source, relative, 64 * 1024 * 1024 - size)
            size += len(blob)
            ensure_private_directory(target.parent)
            with target.open("xb") as out:
                out.write(blob)
            target.chmod(0o600 if write else 0o400)
        ensure_private_directory(destination.parent)
        temp.rename(destination)
    _apply_business_access(destination, local_root, scopes)
    return destination


@contextmanager
def open_private_file(base, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute() or any(p in ("", ".", "..") for p in name.split("/")):
        raise ExpertError("交付物必须是本次 Attempt 内的相对文件")
    directory = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            os.close(directory)
            directory = child
        with os.fdopen(os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory), "rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ExpertError("文件须为普通单链接文件")
            yield handle, st.st_size
    finally:
        os.close(directory)


def private_file(base, name, limit):
    with open_private_file(base, name) as (handle, size):
        if size > limit:
            raise ExpertError("交付物超出大小限制")
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise ExpertError("交付物超出大小限制")
        return data


def put_file(db, name, content):
    key = identifier()
    db.execute("CREATE TABLE IF NOT EXISTS files (id TEXT PRIMARY KEY, name TEXT NOT NULL, content BLOB NOT NULL)")
    db.execute("INSERT INTO files VALUES(?,?,?)", (key, name, content))
    return key


def get_file(db, key):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='files'").fetchone()
    row = db.execute("SELECT name,content FROM files WHERE id=?", (key,)).fetchone() if exists else None
    if not row:
        raise ExpertError("交付文件不存在", 404)
    return row


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def publish_file(db, path, origin):
    roots = [Path(v).resolve() for v in os.environ.get("SN_EXPERT_PUBLISH_ROOTS", "").split(os.pathsep) if v]
    source = Path(text(path, "发布路径", 4096))
    if not source.is_absolute():
        raise ExpertError("发布路径须为绝对路径")
    cached = {}
    size = 0
    def copy(source_path):
        nonlocal size
        path = source_path.resolve(strict=True)
        root = next((r for r in roots if path.is_relative_to(r)), None)
        if root is None or path.is_relative_to(state_root()) or _is_denied(path):
            raise ExpertError("文件不在允许发布的范围内", 403)
        if path not in cached:
            if len(cached) >= 100:
                raise ExpertError("附件数量超限")
            data = private_file(root, str(path.relative_to(root)), 16 * 1024 * 1024)
            size += len(data)
            if size > 64 * 1024 * 1024:
                raise ExpertError("发布文件总大小超限")
            cached[path] = (put_file(db, path.name, data), data)
        return cached[path]
    source_id, data = copy(source)
    html = ""
    if source.suffix.lower() in {".md", ".markdown"}:
        if len(data) > 2 * 1024 * 1024:
            raise ExpertError("Markdown 正文过大")
        renderer = MarkdownIt("commonmark", {"html": False})
        tokens = renderer.parse(data.decode())
        def rewrite(token):
            if token.type in ("link_open", "image"):
                attr = "src" if token.type == "image" else "href"
                url = token.attrGet(attr) or ""
                parts = urlsplit(url)
                if url.startswith("#"):
                    pass
                elif parts.scheme in {"https", "http"} and token.type == "link_open":
                    token.attrSet("rel", "noopener noreferrer")
                elif parts.scheme or parts.netloc or parts.query or not parts.path or "\\" in unquote(parts.path):
                    raise ExpertError("文档内含无法发布的链接或图片")
                else:
                    key, blob = copy(source.resolve().parent / unquote(parts.path))
                    if token.type == "image" and not image_type(blob):
                        raise ExpertError("内嵌图片须为 PNG、JPEG、GIF 或 WebP")
                    token.attrSet(attr, api_path("expert-files/" + key) + ("?image=1" if token.type == "image" else ""))
            for child in token.children or ():
                rewrite(child)
        for token in tokens:
            rewrite(token)
        html = renderer.renderer.render(tokens, renderer.options, {})
    key = identifier()
    put(db, "publication", key, {"id": key, "name": source.name, "html": html, "fileId": source_id})
    project = active_project.get()
    base = urlsplit(origin)
    host = f"[{base.hostname}]" if ":" in base.hostname else base.hostname
    web_origin = f"{base.scheme}://{host}:{int(os.environ.get('AGENT_WORKBENCH_WEB_PORT', '5678'))}"
    return {"id": key, "url": web_origin + "/published?id=" + key + ("&project=" + project if project != "global" else ""),
            "downloadUrl": origin + api_path("expert-files/" + source_id),
            "files": len(cached), "bytes": size}
