"""平台通用原子文件系统工具。

由 sync_atomic_writer 下沉(原仅 lark-knowledge 用,现 mirror_promotion/curation 等
知识镜像的原子文件操作)。display_name 从 sync_tree_builder
复制,供 mirror_promotion 切断对 sync_* 的依赖。
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path


INVALID_PATH_CHARS = str.maketrans(
    {
        "/": "／",
        "\\": "＼",
        ":": "：",
        "*": "＊",
        "?": "？",
        "\"": "＂",
        "<": "＜",
        ">": "＞",
        "|": "｜",
        "\n": " ",
        "\r": " ",
        "\t": " ",
    }
)


def display_name(name: str) -> str:
    safe = (name or "untitled").translate(INVALID_PATH_CHARS).strip()
    safe = " ".join(safe.split())
    safe = safe.rstrip(".")
    return safe[:120] or "untitled"


def write_text_file(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.tmp"
    tmp_path.write_text(text, encoding=encoding)
    tmp_path.replace(path)


def ensure_private_directory(path: Path, *, exist_ok: bool = True) -> None:
    """在 owner 解析出的绝对路径上逐级创建私有目录，拒绝经过符号链接。"""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("私有目录需要规范的绝对路径")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for index, name in enumerate(path.parts[1:], 1):
            exclusive = not exist_ok and index == len(path.parts) - 1
            if exclusive:
                os.mkdir(name, 0o700, dir_fd=fd)
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    finally:
        os.close(fd)


def ensure_clean_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def publish_temp_tree(temp_root: Path, target_root: Path) -> Path:
    backup_root = target_root.parent / f".{target_root.name}.bak"
    if backup_root.exists():
        shutil.rmtree(backup_root)
    if target_root.exists():
        target_root.rename(backup_root)
    try:
        temp_root.rename(target_root)
    except Exception:
        if backup_root.exists() and not target_root.exists():
            backup_root.rename(target_root)
        raise
    return backup_root


def remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
