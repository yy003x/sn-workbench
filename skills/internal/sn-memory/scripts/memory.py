#!/usr/bin/env python3
"""Manage compact promoted memory and redacted session indexes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{2,159}$")
DIGEST_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
FORBIDDEN_KEYS = {"transcript", "messages", "raw_text", "tool_logs", "provider_log"}
SENSITIVE_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"(?i)(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*\S+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)


class MemoryError(ValueError):
    pass


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _nonempty(value: object, field: str, *, maximum: int = 4000) -> str:
    text = str(value or "").strip()
    if not text:
        raise MemoryError(f"{field} must be non-empty")
    if len(text) > maximum:
        raise MemoryError(f"{field} exceeds {maximum} characters")
    return text


def _strings(value: object, field: str, *, maximum: int = 100) -> list[str]:
    if not isinstance(value, list):
        raise MemoryError(f"{field} must be a list")
    result = [_nonempty(item, field, maximum=1000) for item in value]
    if len(result) > maximum or len(result) != len(set(result)):
        raise MemoryError(f"{field} is too large or contains duplicates")
    return result


def _reject_raw_or_sensitive(value: object, *, path: str = "request") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in FORBIDDEN_KEYS:
                raise MemoryError(f"{path}.{key} is forbidden")
            _reject_raw_or_sensitive(item, path=f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _reject_raw_or_sensitive(item, path=f"{path}[{index}]")
        return
    if isinstance(value, str) and any(pattern.search(value) for pattern in SENSITIVE_PATTERNS):
        raise MemoryError(f"{path} contains sensitive text")


def _memory_entry(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MemoryError("entry must be an object")
    required = {"entry_id", "kind", "title", "summary", "scope", "evidence_refs", "source_digest"}
    optional = {"archive_ref", "currentness"}
    if not required.issubset(value) or set(value) - required - optional:
        raise MemoryError("memory entry fields do not match the v1 contract")
    entry_id = _nonempty(value.get("entry_id"), "entry.entry_id", maximum=160)
    if not ID_RE.fullmatch(entry_id):
        raise MemoryError("entry.entry_id is invalid")
    kind = _nonempty(value.get("kind"), "entry.kind")
    if kind not in {"preference", "method", "constraint", "decision"}:
        raise MemoryError("entry.kind is invalid")
    digest = _nonempty(value.get("source_digest"), "entry.source_digest")
    if not DIGEST_RE.fullmatch(digest):
        raise MemoryError("entry.source_digest must be sha256")
    result = {
        "entry_id": entry_id,
        "kind": kind,
        "title": _nonempty(value.get("title"), "entry.title", maximum=300),
        "summary": _nonempty(value.get("summary"), "entry.summary"),
        "scope": value.get("scope"),
        "evidence_refs": _strings(value.get("evidence_refs"), "entry.evidence_refs"),
        "source_digest": digest,
        "currentness": str(value.get("currentness") or "current"),
    }
    if not isinstance(result["scope"], dict):
        raise MemoryError("entry.scope must be an object")
    if result["currentness"] not in {"current", "superseded", "expired"}:
        raise MemoryError("entry.currentness is invalid")
    archive_ref = str(value.get("archive_ref") or "").strip()
    if archive_ref:
        result["archive_ref"] = archive_ref
    return result


def _session_entry(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MemoryError("session entry must be an object")
    required = {
        "entry_id", "cycle_id", "task_id", "project_ids", "topic", "summary",
        "skill_ids", "artifact_refs", "source_ref", "source_digest", "finalized_at",
    }
    optional = {
        "archive_ref", "source_status", "redacted",
        "contains_raw_transcript", "tool_names",
    }
    if not required.issubset(value) or set(value) - required - optional:
        raise MemoryError("session entry fields do not match the v1 contract")
    entry_id = _nonempty(value.get("entry_id"), "entry.entry_id", maximum=160)
    if not ID_RE.fullmatch(entry_id):
        raise MemoryError("session entry_id is invalid")
    digest = _nonempty(value.get("source_digest"), "entry.source_digest")
    if not DIGEST_RE.fullmatch(digest):
        raise MemoryError("session source_digest must be sha256")
    result = {
        "entry_id": entry_id,
        "cycle_id": _nonempty(value.get("cycle_id"), "entry.cycle_id", maximum=100),
        "task_id": _nonempty(value.get("task_id"), "entry.task_id", maximum=160),
        "project_ids": _strings(value.get("project_ids"), "entry.project_ids", maximum=20),
        "topic": _nonempty(value.get("topic"), "entry.topic", maximum=500),
        "summary": _nonempty(value.get("summary"), "entry.summary"),
        "skill_ids": _strings(value.get("skill_ids"), "entry.skill_ids", maximum=100),
        "artifact_refs": _strings(value.get("artifact_refs"), "entry.artifact_refs", maximum=200),
        "source_ref": _nonempty(value.get("source_ref"), "entry.source_ref", maximum=1000),
        "source_digest": digest,
        "finalized_at": _nonempty(value.get("finalized_at"), "entry.finalized_at", maximum=100),
    }
    archive_ref = str(value.get("archive_ref") or "").strip()
    if archive_ref:
        result["archive_ref"] = archive_ref
    if "source_status" in value:
        result["source_status"] = _nonempty(
            value.get("source_status"), "entry.source_status", maximum=100
        )
    if "redacted" in value:
        if value.get("redacted") is not True:
            raise MemoryError("session redacted must be true")
        result["redacted"] = True
    if "contains_raw_transcript" in value:
        if value.get("contains_raw_transcript") is not False:
            raise MemoryError("session index must not contain raw transcripts")
        result["contains_raw_transcript"] = False
    if "tool_names" in value:
        result["tool_names"] = _strings(
            value.get("tool_names"), "entry.tool_names", maximum=100
        )
    return result


def validate_request(payload: object) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise MemoryError("request must be an object")
    _reject_raw_or_sensitive(payload)
    if payload.get("schema_version") != "wb-memory-request/v1":
        raise MemoryError("unsupported request schema_version")
    operation = payload.get("operation")
    if operation == "upsert_memory":
        if set(payload) != {"schema_version", "operation", "entry"}:
            raise MemoryError("upsert_memory request fields are invalid")
        return {"schema_version": payload["schema_version"], "operation": operation, "entry": _memory_entry(payload["entry"])}
    if operation == "sync_session_index":
        if set(payload) != {"schema_version", "operation", "entries"}:
            raise MemoryError("sync_session_index request fields are invalid")
        entries = payload.get("entries")
        if not isinstance(entries, list) or len(entries) > 5000:
            raise MemoryError("entries must be a list with at most 5000 items")
        normalized = [_session_entry(item) for item in entries]
        ids = [item["entry_id"] for item in normalized]
        if len(ids) != len(set(ids)):
            raise MemoryError("session entry ids must be unique")
        return {"schema_version": payload["schema_version"], "operation": operation, "entries": normalized}
    raise MemoryError("operation must be upsert_memory or sync_session_index")


def _safe_root(value: str | Path) -> Path:
    raw = Path(value).expanduser()
    if not raw.is_absolute():
        raise MemoryError("root must be an explicit absolute path")
    root = raw.resolve(strict=False)
    if root == Path(root.anchor) or root == Path.home().resolve(strict=False):
        raise MemoryError("root must not be filesystem root or the user home itself")
    cursor = root
    while cursor != cursor.parent:
        if cursor.is_symlink():
            raise MemoryError("root must not traverse a symlink")
        cursor = cursor.parent
    return root


def _before(path: Path) -> tuple[bytes | None, str | None]:
    if not path.exists():
        return None, None
    if path.is_symlink() or not path.is_file():
        raise MemoryError("target must be a regular file or absent")
    data = path.read_bytes()
    return data, _sha_bytes(data)


def _render_memory(before: bytes | None, entry: dict[str, Any]) -> bytes:
    current = before.decode("utf-8") if before is not None else "# Workbench 偏好记忆\n"
    marker_start = f"<!-- sn-memory:{entry['entry_id']}:start -->"
    marker_end = f"<!-- sn-memory:{entry['entry_id']}:end -->"
    refs = "\n".join(f"- `{item}`" for item in entry["evidence_refs"])
    block = (
        f"{marker_start}\n## {entry['title']}\n\n{entry['summary']}\n\n"
        f"- 类型：`{entry['kind']}`\n- 当前性：`{entry['currentness']}`\n"
        f"- 来源摘要：`{entry['source_digest']}`\n- 证据：\n{refs}\n{marker_end}"
    )
    pattern = re.compile(re.escape(marker_start) + r".*?" + re.escape(marker_end), re.DOTALL)
    if pattern.search(current):
        rendered = pattern.sub(block, current).rstrip() + "\n"
    else:
        rendered = current.rstrip() + "\n\n" + block + "\n"
    return rendered.encode("utf-8")


def _render_index(before: bytes | None, entries: list[dict[str, Any]]) -> bytes:
    if before is None:
        existing: dict[str, Any] = {"schema_version": "wb-memory-session-index/v1", "entries": []}
    else:
        try:
            existing = json.loads(before.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MemoryError(f"existing session index is invalid: {exc}") from exc
        if not isinstance(existing, dict) or existing.get("schema_version") != "wb-memory-session-index/v1":
            raise MemoryError("existing session index has unsupported schema")
    rows = existing.get("entries")
    if not isinstance(rows, list):
        raise MemoryError("existing session index entries must be a list")
    merged = {
        str(item.get("entry_id")): _session_entry(item)
        for item in rows
        if isinstance(item, dict)
    }
    for entry in entries:
        merged[entry["entry_id"]] = entry
    payload = {
        "schema_version": "wb-memory-session-index/v1",
        "entries": sorted(merged.values(), key=lambda item: (item["finalized_at"], item["entry_id"])),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"


def build_preview(root_value: str | Path, payload: object) -> tuple[dict[str, Any], bytes, Path]:
    root = _safe_root(root_value)
    request = validate_request(payload)
    target_rel = "preferences.md" if request["operation"] == "upsert_memory" else "index/session-history.json"
    target = (root / target_rel).resolve(strict=False)
    if target != root / target_rel or root not in target.parents:
        raise MemoryError("target escapes memory root")
    before, before_sha = _before(target)
    after = _render_memory(before, request["entry"]) if request["operation"] == "upsert_memory" else _render_index(before, request["entries"])
    after_sha = _sha_bytes(after)
    preview_sha = _sha_bytes(_canonical_bytes({"request": request, "root": str(root), "target": target_rel, "before_sha256": before_sha, "after_sha256": after_sha}))
    receipt = {
        "schema_version": "wb-memory-receipt/v1",
        "status": "preview",
        "operation": request["operation"],
        "target": target_rel,
        "preview_sha256": preview_sha,
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "changed": before != after,
        "readback": False,
        "errors": [],
    }
    return receipt, after, target


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def apply(root: str | Path, payload: object, *, expected_preview_sha256: str, allow_write: bool) -> dict[str, Any]:
    if not allow_write:
        raise MemoryError("apply requires --allow-write")
    preview, content, target = build_preview(root, payload)
    if expected_preview_sha256 != preview["preview_sha256"]:
        raise MemoryError("preview hash does not match current request and target state")
    if preview["changed"]:
        _atomic_write(target, content)
    readback = target.is_file() and _sha_bytes(target.read_bytes()) == preview["after_sha256"]
    if not readback:
        raise MemoryError("memory write readback mismatch")
    return {**preview, "status": "success", "readback": True}


def status(root_value: str | Path) -> dict[str, Any]:
    root = _safe_root(root_value)
    preferences = root / "preferences.md"
    index = root / "index" / "session-history.json"
    entries = 0
    errors: list[str] = []
    if index.is_file():
        try:
            payload = json.loads(index.read_text(encoding="utf-8"))
            if payload.get("schema_version") != "wb-memory-session-index/v1" or not isinstance(payload.get("entries"), list):
                raise MemoryError("session index contract mismatch")
            entries = len(payload["entries"])
        except (OSError, json.JSONDecodeError, MemoryError) as exc:
            errors.append(str(exc))
    return {
        "schema_version": "wb-memory-status/v1",
        "ok": not errors,
        "root": str(root),
        "preferences": preferences.is_file(),
        "session_index": index.is_file(),
        "session_entries": entries,
        "errors": errors,
    }


def search(root_value: str | Path, query: str) -> dict[str, Any]:
    root = _safe_root(root_value)
    needle = _nonempty(query, "query", maximum=300).casefold()
    matches: list[dict[str, Any]] = []
    index = root / "index" / "session-history.json"
    if index.is_file():
        payload = json.loads(index.read_text(encoding="utf-8"))
        for item in payload.get("entries") or []:
            if isinstance(item, dict) and needle in json.dumps(item, ensure_ascii=False).casefold():
                matches.append(item)
    return {"schema_version": "wb-memory-search/v1", "query": query, "matches": matches}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    status_cmd = sub.add_parser("status")
    status_cmd.add_argument("--json", action="store_true")
    search_cmd = sub.add_parser("search")
    search_cmd.add_argument("--query", required=True)
    search_cmd.add_argument("--json", action="store_true")
    preview_cmd = sub.add_parser("preview")
    preview_cmd.add_argument("--request", required=True)
    preview_cmd.add_argument("--json", action="store_true")
    apply_cmd = sub.add_parser("apply")
    apply_cmd.add_argument("--request", required=True)
    apply_cmd.add_argument("--expected-preview-sha256", required=True)
    apply_cmd.add_argument("--allow-write", action="store_true")
    apply_cmd.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import resolve_entry
    resolve_entry("sn-memory", args.command)
    try:
        if args.command == "status":
            result = status(args.root)
        elif args.command == "search":
            result = search(args.root, args.query)
        else:
            request = json.loads(Path(args.request).read_text(encoding="utf-8"))
            if args.command == "preview":
                result = build_preview(args.root, request)[0]
            else:
                result = apply(args.root, request, expected_preview_sha256=args.expected_preview_sha256, allow_write=args.allow_write)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok", True) and result.get("status") not in {"blocked", "failed"} else 1
    except (OSError, json.JSONDecodeError, MemoryError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
