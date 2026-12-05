#!/usr/bin/env python3
"""Portable, confined rule-file operations with preview and readback receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
from typing import Any


MAX_BYTES = 2 * 1024 * 1024
SUPPORTED_SUFFIXES = {".md", ".json", ".yaml", ".yml", ".txt"}
SECRET_PATTERNS = (
    re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(rb"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*['\"]?[^\s'\"]{8,}"),
    re.compile(rb"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
)


class RuleError(ValueError):
    pass


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def receipt(
    operation: str,
    status: str,
    root: Path,
    *,
    target: str | None = None,
    preview_sha256: str | None = None,
    content_sha256: str | None = None,
    archive: str | None = None,
    items: list[str] | None = None,
    findings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "operation": operation,
        "status": status,
        "root": str(root),
        "target": target,
        "preview_sha256": preview_sha256,
        "content_sha256": content_sha256,
        "archive": archive,
        "items": items or [],
        "findings": findings or [],
    }


def validate_root(raw: Path) -> Path:
    expanded = raw.expanduser()
    if expanded.is_symlink():
        raise RuleError("root must not be a symlink")
    root = expanded.resolve(strict=True)
    if not root.is_dir():
        raise RuleError("root must be a real directory")
    return root


def resolve_target(root: Path, raw: str, *, must_exist: bool) -> tuple[Path, str]:
    relative = PurePosixPath(raw)
    if not raw or relative.is_absolute() or ".." in relative.parts or "." in relative.parts:
        raise RuleError("target must be a confined relative path")
    if Path(raw).suffix.lower() not in SUPPORTED_SUFFIXES:
        raise RuleError("target extension is not supported")
    candidate = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise RuleError("target parent must not be a symlink")
    if candidate.is_symlink():
        raise RuleError("target must not be a symlink")
    if must_exist and (not candidate.is_file() or candidate.is_symlink()):
        raise RuleError("target is not an existing regular file")
    parent = candidate.parent.resolve(strict=False)
    if not parent.is_relative_to(root):
        raise RuleError("target escapes root")
    return candidate, relative.as_posix()


def read_candidate(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise RuleError("source must be a regular file")
    content = path.resolve(strict=True).read_bytes()
    if len(content) > MAX_BYTES:
        raise RuleError("source exceeds 2 MiB")
    if b"\x00" in content:
        raise RuleError("source contains NUL")
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuleError("source must be UTF-8") from exc
    if any(pattern.search(content) for pattern in SECRET_PATTERNS):
        raise RuleError("source contains a possible secret")
    return content


def preview_hash(
    operation: str,
    root: Path,
    target: str,
    content_sha256: str,
    archive: str | None,
    target_before: str,
) -> str:
    payload = {
        "operation": operation,
        "root": str(root),
        "target": target,
        "content_sha256": content_sha256,
        "archive": archive,
        "target_before": target_before,
    }
    return sha256_bytes(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )


def require_write(args: argparse.Namespace, expected: str) -> bool:
    if not args.allow_write:
        return False
    if not args.expected_preview_sha256:
        raise RuleError("--allow-write requires --expected-preview-sha256")
    if args.expected_preview_sha256 != expected:
        raise RuleError("preview hash mismatch")
    return True


def atomic_write(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
        os.chmod(temporary, mode)
        os.replace(temporary, target)
        directory_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def target_state(target: Path) -> str:
    if target.is_symlink():
        raise RuleError("target must not be a symlink")
    if not target.exists():
        return "absent"
    if not target.is_file():
        raise RuleError("target must be a regular file")
    return "sha256:" + sha256_bytes(target.read_bytes())


def validate_archive_target(archive_root: Path, archived: Path) -> None:
    if not archived.is_relative_to(archive_root):
        raise RuleError("archive target escapes archive root")
    current = archive_root
    relative = archived.relative_to(archive_root)
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise RuleError("archive path must not contain symlinks")


def inventory(root: Path) -> list[str]:
    items: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            continue
        if path.is_file():
            items.append(path.relative_to(root).as_posix())
    return items


def do_read(operation: str, root: Path) -> dict[str, Any]:
    items = inventory(root)
    findings: list[str] = []
    if operation == "check":
        for item in items:
            path = root / item
            if path.suffix.lower() not in SUPPORTED_SUFFIXES:
                findings.append(f"unsupported extension: {item}")
                continue
            try:
                read_candidate(path)
            except RuleError as exc:
                findings.append(f"{item}: {exc}")
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                findings.append(f"symlink is not allowed: {path.relative_to(root).as_posix()}")
    status = "fail" if findings else "pass"
    return receipt(operation, status, root, items=items, findings=findings)


def do_apply(args: argparse.Namespace, root: Path, operation: str = "apply") -> dict[str, Any]:
    target, relative = resolve_target(root, args.target, must_exist=False)
    content = read_candidate(args.source.expanduser())
    digest = sha256_bytes(content)
    before = target_state(target)
    preview = preview_hash(operation, root, relative, digest, None, before)
    if not require_write(args, preview):
        return receipt(operation, "preview", root, target=relative, preview_sha256=preview, content_sha256=digest)
    if target_state(target) != before:
        raise RuleError("target changed after preview")
    if operation == "restore" and target.exists():
        raise RuleError("restore refuses to overwrite an existing target")
    atomic_write(target, content)
    if sha256_bytes(target.read_bytes()) != digest:
        raise RuleError("write readback mismatch")
    return receipt(operation, "completed", root, target=relative, preview_sha256=preview, content_sha256=digest)


def do_remove(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    target, relative = resolve_target(root, args.target, must_exist=True)
    content = read_candidate(target)
    digest = sha256_bytes(content)
    raw_archive_root = args.archive_root.expanduser()
    if raw_archive_root.is_symlink():
        raise RuleError("archive root must not be a symlink")
    archive_root = raw_archive_root.resolve(strict=False)
    if archive_root.exists() and not archive_root.is_dir():
        raise RuleError("archive root must be a real directory")
    archived = archive_root / digest[:16] / relative
    validate_archive_target(archive_root, archived)
    preview = preview_hash(
        "remove",
        root,
        relative,
        digest,
        str(archived),
        "sha256:" + digest,
    )
    if not require_write(args, preview):
        return receipt("remove", "preview", root, target=relative, preview_sha256=preview, content_sha256=digest, archive=str(archived))
    if archived.exists():
        raise RuleError("archive target already exists")
    archived.parent.mkdir(parents=True, exist_ok=True)
    validate_archive_target(archive_root, archived)
    if sha256_bytes(read_candidate(target)) != digest:
        raise RuleError("target changed after preview")
    os.replace(target, archived)
    if target.exists() or sha256_bytes(archived.read_bytes()) != digest:
        raise RuleError("remove readback mismatch")
    return receipt("remove", "completed", root, target=relative, preview_sha256=preview, content_sha256=digest, archive=str(archived))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    subparsers = parser.add_subparsers(dest="operation", required=True)
    for operation in ("status", "check", "list"):
        subparsers.add_parser(operation)
    for operation in ("apply", "restore"):
        command = subparsers.add_parser(operation)
        command.add_argument("--source", type=Path, required=True)
        command.add_argument("--target", required=True)
        command.add_argument("--allow-write", action="store_true")
        command.add_argument("--expected-preview-sha256")
    command = subparsers.add_parser("remove")
    command.add_argument("--target", required=True)
    command.add_argument("--archive-root", type=Path, required=True)
    command.add_argument("--allow-write", action="store_true")
    command.add_argument("--expected-preview-sha256")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import resolve_entry
    resolve_entry("sn-rules", args.operation)
    root = args.root.expanduser().resolve(strict=False)
    try:
        root = validate_root(args.root)
        if args.operation in {"status", "check", "list"}:
            result = do_read(args.operation, root)
        elif args.operation in {"apply", "restore"}:
            result = do_apply(args, root, args.operation)
        else:
            result = do_remove(args, root)
    except (OSError, RuleError) as exc:
        result = receipt(args.operation, "fail", root, findings=[str(exc)])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] != "fail" else 2


if __name__ == "__main__":
    sys.exit(main())
