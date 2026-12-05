from __future__ import annotations

import codecs
import os
import time
from pathlib import Path

import regex

from apps.api.expert_files import open_private_file, private_file, private_path
from apps.api.expert_store import ExpertError, text


def protected(path):
    if private_path(path) or path.name.casefold().endswith((".token", ".env")) or "node_modules" in path.parts:
        return True
    parts = [p.casefold() for p in path.parts]
    return any(parts[i] == "tasks" and (parts[i + 2] in {"control", "process", "state.json", "task.json"}
               or (parts[i + 2] == "steps" and parts[-1] == "stop.json")) for i in range(len(parts) - 2))


def locate(raw, roots):
    path = Path(text(raw, "读取路径", 4096))
    if not path.is_absolute() or ".." in path.parts:
        raise ExpertError("请使用 file_roots 中的绝对路径")
    matches = [Path(r) for r in roots if path.is_relative_to(r)]
    if not matches or protected(path):
        raise ExpertError("文件超出允许的读取范围", 403)
    if path.resolve(strict=True) != path:
        raise ExpertError("读取路径经过符号链接", 403)
    return max(matches, key=lambda p: len(p.parts)), path


def read_page(root, path, args):
    offset, limit = args.get("offset", 0), args.get("maxBytes", 32768)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 65536:
        raise ExpertError("文件偏移或读取字节数无效")
    with open_private_file(root, path.relative_to(root).as_posix()) as (stream, size):
        if offset > size:
            raise ExpertError("偏移超出文件大小")
        stream.seek(offset)
        block = stream.read(min(size - offset, limit))
    if b"\0" in block:
        raise ExpertError("文件包含二进制内容")
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        content = decoder.decode(block, final=offset + len(block) >= size)
    except UnicodeDecodeError as exc:
        raise ExpertError("文件或起始偏移不是有效的 UTF-8 文本") from exc
    consumed = len(block) - len(decoder.getstate()[0])
    end = offset + consumed
    if not consumed and end < size:
        raise ExpertError("请增大读取字节数以读取完整的 UTF-8 字符")
    return {"path": str(path), "text": content, "size": size, "total": size, "offset": offset, "bytes": consumed,
            "truncated": end < size, **({"nextOffset": end} if end < size else {})}


def walk_files(path, allowed, depth=None):
    if not path.is_dir():
        yield path, False
        return
    for parent, dirs, names, _ in os.fwalk(path, follow_symlinks=False):
        base = Path(parent)
        # 先就地剔除目录，防止更深的文件名和内容进入工具结果。
        dirs[:] = sorted(n for n in dirs if allowed(base / n) and not (base / n).is_symlink())
        for entry in dirs:
            yield base / entry, True
        if depth is not None and len(base.relative_to(path).parts) + 1 >= depth:
            dirs.clear()
        for entry in sorted(names):
            child = base / entry
            if allowed(child) and not child.is_symlink() and child.is_file():
                yield child, False


def collection(root, path, name, args, allowed):
    if name == "file_list":
        depth = args.get("depth", 1)
        if type(depth) is not int or not 1 <= depth <= 3 or not path.is_dir():
            raise ExpertError("请选择目录，展开层数为 1 至 3")
        entries = []
        for entry, directory in walk_files(path, allowed, depth):
            if len(entries) == 400:
                return {"path": str(path), "entries": entries, "truncated": True}
            entries.append({"path": str(entry), "type": "dir" if directory else "file"})
        return {"path": str(path), "entries": entries, "truncated": False}
    query = text(args.get("query"), "搜索文本", 512)
    use_regex = args.get("regex", False)
    if type(use_regex) is not bool:
        raise ExpertError("regex 必须是布尔值")
    try:
        pattern = regex.compile(query) if use_regex else None
    except regex.error as exc:
        raise ExpertError("正则表达式无效") from exc
    deadline = time.monotonic() + 5
    matches = []
    scanned = unreadable = 0
    truncated = False
    for entry, directory in walk_files(path, allowed):
        if scanned >= 5000 or time.monotonic() >= deadline:
            truncated = True
            break
        if directory:
            continue
        try:
            data = private_file(root, entry.relative_to(root).as_posix(), 1024 * 1024)
            scanned += 1
            if b"\0" in data:
                continue
            lines = data.decode("utf-8").splitlines()
        except (OSError, ExpertError, UnicodeDecodeError):
            unreadable += 1
            continue
        for line_no, line in enumerate(lines, 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                truncated = True
                break
            try:
                found = pattern.search(line, timeout=remaining) if pattern is not None else query in line
            except TimeoutError:
                truncated = True
                break
            if found:
                matches.append({"path": str(entry), "line": line_no, "text": line[:300]})
                if len(matches) == 100:
                    truncated = True
                    break
        if truncated:
            break
    return {"path": str(path), "matches": matches, "scannedFiles": scanned, "unreadableFiles": unreadable, "truncated": truncated}
