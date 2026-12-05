"""Ephemeral skill write transaction journal.

Journal files exist only while a write operation is active and are removed by
``finish``. Persistent change history belongs to Git.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apps.workspace import runs_layout, write_policy
from apps.workspace.paths import WB_ROOT


ROOT = WB_ROOT
SCHEMA_VERSION = 1
DEFAULT_TIMEZONE = "Asia/Shanghai"
EVENT_ACTIONS = {"write", "update", "delete", "review-pass", "review-reject"}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CANONICAL_EVENT_FIELDS = (
    "schema_version",
    "ts",
    "run_id",
    "project_id",
    "skill",
    "manager",
    "action",
    "target",
    "bytes",
    "sha256",
)


class RunJournalError(ValueError):
    """Run journal path or payload is invalid."""


class _UseProjectId:
    pass


_USE_PROJECT_ID = _UseProjectId()


@dataclass(frozen=True)
class RunJournal:
    root: Path
    project_id: str | None
    scope_project_id: str | None
    skill: str
    manager: str
    trigger: str
    run_id: str
    parent_run_id: str | None
    session_id: str | None
    started_at: str
    date: str
    date_dir: Path
    meta_file: Path
    events_file: Path
    current_dir: Path

    def record_event(
        self,
        *,
        action: str,
        target: str | Path,
        bytes: int | None = None,
        sha256_value: str | None = None,
        metadata: dict[str, Any] | None = None,
        ts: str | None = None,
    ) -> dict[str, Any] | None:
        if action not in EVENT_ACTIONS:
            raise RunJournalError(f"unsupported journal action: {action}")
        target_path = _resolve_target(target, root=self.root)
        if _is_journal_path(target_path, self.root):
            return None
        if action in {"write", "update"}:
            directory_target = target_path.is_dir() and bytes is None and sha256_value is None
            if not directory_target:
                if isinstance(bytes, bool) or not isinstance(bytes, int) or bytes < 0:
                    raise RunJournalError(f"journal action {action} requires non-negative integer bytes")
                if not isinstance(sha256_value, str) or not SHA256_RE.fullmatch(sha256_value):
                    raise RunJournalError(f"journal action {action} requires lowercase sha256")
        event = _compact(
            {
                "schema_version": SCHEMA_VERSION,
                "ts": ts or _now_iso(),
                "run_id": self.run_id,
                "project_id": self.project_id,
                "skill": self.skill,
                "manager": self.manager,
                "action": action,
                "target": _relative_target(target_path, self.root),
                "bytes": bytes,
                "sha256": sha256_value,
                "metadata": metadata or {},
            }
        )
        _append_jsonl(self.events_file, event)
        return event

    def record_write(
        self,
        target: str | Path,
        *,
        action: str = "write",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        target_path = _resolve_target(target, root=self.root)
        size, digest = _file_stats(target_path)
        return self.record_event(
            action=action,
            target=target_path,
            bytes=size,
            sha256_value=digest,
            metadata=metadata,
        )

    def finish(self, status: str, *, summary: str | None = None, session_id: str | None = None) -> None:
        update_run(
            self.meta_file,
            self.run_id,
            root=self.root,
            status=status,
            ended_at=_now_iso(),
            summary=summary,
            session_id=session_id or self.session_id,
        )
        if self.date_dir.exists():
            try:
                shutil.rmtree(self.date_dir)
            except OSError:
                # NOTE: keep cleanup best-effort and non-blocking.
                # If a directory cannot be removed (e.g. permission lock),
                # the run is already finalized; we continue without hard-fail.
                pass
        _cleanup_dirs(self.current_dir, root=self.root)

    def link_session(self, session_id: str) -> None:
        update_run(self.meta_file, self.run_id, root=self.root, session_id=session_id, set_latest=False)

    def record_writes(
        self,
        targets: Iterable[str | Path],
        *,
        action: str = "write",
        metadata: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for target in targets:
            event = self.record_write(target, action=action, metadata=metadata)
            if event is not None:
                events.append(event)
        return events


def begin_configured_run(
    *,
    skill: str,
    manager: str | None = None,
    project_id: str | None = None,
    trigger: str = "user",
    parent_run_id: str | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    root: Path = ROOT,
) -> RunJournal:
    policy = write_policy.validate_project_access(skill, project_id=project_id)
    if policy.scope == "project" and not project_id:
        raise RunJournalError(f"project_id is required for project-scope skill: {skill}")
    run_template = policy.writes[write_policy.RUN_JOURNAL_KEY]
    path_project_id = project_id if "<project>" in run_template else None
    return begin_run(
        skill=skill,
        manager=manager or policy.manager,
        project_id=project_id,
        scope_project_id=path_project_id,
        trigger=trigger,
        parent_run_id=parent_run_id,
        session_id=session_id,
        run_id=run_id,
        root=root,
    )


def resume_configured_run(
    *,
    skill: str,
    run_id: str,
    manager: str | None = None,
    project_id: str | None = None,
    root: Path = ROOT,
) -> RunJournal:
    """Reopen one exact active owner journal for a bounded continuation."""

    policy = write_policy.validate_project_access(skill, project_id=project_id)
    if policy.scope == "project" and not project_id:
        raise RunJournalError(f"project_id is required for project-scope skill: {skill}")
    safe_skill = _safe_segment(skill, "skill")
    safe_run_id = _safe_run_id(run_id)
    actual_root = Path(root).resolve(strict=False)
    run_template = policy.writes[write_policy.RUN_JOURNAL_KEY]
    path_project_id = project_id if "<project>" in run_template else None
    journal_root = (
        actual_root
        / "runs"
        / _safe_segment(path_project_id or runs_layout.GLOBAL_PROJECT, "project")
        / safe_skill
    ).resolve(strict=False)
    current_dir = (journal_root / "active" / safe_run_id).resolve(strict=False)
    if current_dir.parent != (journal_root / "active").resolve(strict=False):
        raise RunJournalError("active run path escapes configured journal root")
    meta_file = current_dir / "meta.json"
    data = _read_meta(meta_file)
    rows = data.get("runs")
    row = next(
        (
            item
            for item in rows or []
            if isinstance(item, dict) and item.get("run_id") == safe_run_id
        ),
        None,
    )
    if not isinstance(row, dict):
        raise RunJournalError(f"active run not found: {safe_run_id}")
    if row.get("status") != "active" or row.get("ended_at") is not None:
        raise RunJournalError(f"run is not active: {safe_run_id}")
    expected_manager = _safe_segment(manager or policy.manager, "manager")
    if (
        row.get("skill") != safe_skill
        or row.get("manager") != expected_manager
        or row.get("project_id") != project_id
    ):
        raise RunJournalError(f"active run identity mismatch: {safe_run_id}")
    started_at = str(row.get("started_at") or "")
    if not started_at:
        raise RunJournalError(f"active run has no started_at: {safe_run_id}")
    return RunJournal(
        root=actual_root,
        project_id=project_id,
        scope_project_id=path_project_id,
        skill=safe_skill,
        manager=expected_manager,
        trigger=str(row.get("trigger") or "user"),
        run_id=safe_run_id,
        parent_run_id=(str(row["parent_run_id"]) if row.get("parent_run_id") else None),
        session_id=(str(row["session_id"]) if row.get("session_id") else None),
        started_at=started_at,
        date=str(data.get("date") or started_at[:10]),
        date_dir=current_dir,
        meta_file=meta_file,
        events_file=current_dir / "events.jsonl",
        current_dir=current_dir,
    )


def begin_run(
    *,
    skill: str,
    manager: str,
    project_id: str | None,
    scope_project_id: str | None | object = _USE_PROJECT_ID,
    trigger: str = "user",
    parent_run_id: str | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    root: Path = ROOT,
) -> RunJournal:
    actual_root = Path(root).resolve(strict=False)
    path_project_id = project_id if scope_project_id is _USE_PROJECT_ID else scope_project_id
    started_at = _now_iso()
    date = started_at[:10]
    actual_run_id = _safe_run_id(run_id or _new_run_id(started_at))
    skill_name = _safe_segment(skill, "skill")
    journal_root = actual_root / "runs" / _safe_segment(path_project_id or runs_layout.GLOBAL_PROJECT, "project") / skill_name
    date_dir = journal_root / "active" / actual_run_id
    date_dir.mkdir(parents=True, exist_ok=True)
    current_dir = date_dir
    journal = RunJournal(
        root=actual_root,
        project_id=project_id,
        scope_project_id=path_project_id,
        skill=skill_name,
        manager=_safe_segment(manager, "manager"),
        trigger=(trigger or "user").strip() or "user",
        run_id=actual_run_id,
        parent_run_id=parent_run_id,
        session_id=session_id,
        started_at=started_at,
        date=date,
        date_dir=date_dir,
        meta_file=date_dir / "meta.json",
        events_file=date_dir / "events.jsonl",
        current_dir=current_dir,
    )
    _upsert_started_run(journal)
    return journal


def link_session_to_run(
    *,
    skill: str,
    run_id: str,
    session_id: str,
    project_id: str | None = None,
    root: Path = ROOT,
) -> list[Path]:
    """Attach a session id to matching run rows across a skill journal root."""
    journal_root = write_policy.resolve_run_journal_root(skill, project_id=project_id)
    updated: list[Path] = []
    candidates = sorted(journal_root.glob("active/*/meta.json"))
    for meta_file in candidates:
        if update_run(meta_file, run_id, root=root, session_id=session_id, set_latest=False):
            updated.append(meta_file)
    return updated


def record_configured_write(
    *,
    skill: str,
    target: str | Path,
    project_id: str | None = None,
    manager: str | None = None,
    trigger: str = "direct-write",
    action: str = "write",
    metadata: dict[str, Any] | None = None,
) -> RunJournal:
    journal = begin_configured_run(
        skill=skill,
        manager=manager,
        project_id=project_id,
        trigger=trigger,
    )
    journal.record_write(target, action=action, metadata=metadata)
    journal.finish("success")
    return journal


def record_configured_writes(
    *,
    skill: str,
    targets: Iterable[str | Path],
    project_id: str | None = None,
    manager: str | None = None,
    trigger: str = "direct-write",
    action: str = "write",
    metadata: dict[str, Any] | None = None,
) -> RunJournal:
    journal = begin_configured_run(
        skill=skill,
        manager=manager,
        project_id=project_id,
        trigger=trigger,
    )
    journal.record_writes(targets, action=action, metadata=metadata)
    journal.finish("success")
    return journal


def write_text(
    journal: RunJournal,
    target: str | Path,
    text: str,
    *,
    encoding: str = "utf-8",
    action: str = "write",
    metadata: dict[str, Any] | None = None,
) -> Path:
    path = _resolve_target(target, root=journal.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)
    journal.record_write(path, action=action, metadata=metadata)
    return path


def write_json(
    journal: RunJournal,
    target: str | Path,
    payload: Any,
    *,
    ensure_ascii: bool = False,
    indent: int | None = 2,
    sort_keys: bool = False,
    trailing_newline: bool = True,
    action: str = "write",
    metadata: dict[str, Any] | None = None,
) -> Path:
    text = json.dumps(payload, ensure_ascii=ensure_ascii, indent=indent, sort_keys=sort_keys)
    if trailing_newline:
        text += "\n"
    return write_text(journal, target, text, action=action, metadata=metadata)


def append_jsonl(
    journal: RunJournal,
    target: str | Path,
    rows: Iterable[dict[str, Any]],
    *,
    sort_keys: bool = True,
    metadata: dict[str, Any] | None = None,
) -> Path | None:
    items = list(rows)
    if not items:
        return None
    path = _resolve_target(target, root=journal.root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in items:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=sort_keys) + "\n")
    journal.record_write(path, action="update", metadata=metadata)
    return path


def iter_events(*, root: Path = ROOT) -> Iterable[dict[str, Any]]:
    runs_root = Path(root) / "runs"
    if not runs_root.exists():
        return
    for events_file in sorted(runs_root.glob("**/events.jsonl")):
        for line in events_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                yield payload


def validate_event_targets(*, root: Path = ROOT) -> dict[str, Any]:
    """Validate latest write/delete journal state against the filesystem."""
    actual_root = Path(root).resolve(strict=False)
    latest_by_target: dict[str, dict[str, Any]] = {}
    event_count = 0
    checked_targets = 0
    errors: list[str] = []
    for event_ref, payload in _iter_event_rows(actual_root):
        if payload.get("error") == "invalid json":
            errors.append(f"{event_ref}: invalid json")
            continue
        if _is_canonical_event_ref(event_ref, root=actual_root):
            schema_errors = _canonical_event_errors(payload)
            if schema_errors:
                errors.extend(f"{event_ref}: {error}" for error in schema_errors)
                continue
        action = payload.get("action")
        target = payload.get("target")
        if action not in {"write", "update", "delete"} or not isinstance(target, str) or not target.strip():
            continue
        event_count += 1
        previous = latest_by_target.get(target)
        current_key = _event_sort_key(payload, event_ref)
        if previous is None or current_key >= previous["_sort_key"]:
            latest_by_target[target] = {"_sort_key": current_key, "_event_ref": event_ref, **payload}

    for target, payload in sorted(latest_by_target.items()):
        checked_targets += 1
        target_path = _resolve_target(target, root=actual_root)
        action = payload.get("action")
        event_ref = str(payload.get("_event_ref") or "")
        if action == "delete":
            if target_path.exists():
                errors.append(f"{event_ref}: delete target still exists: {target}")
            continue
        if not target_path.exists():
            errors.append(f"{event_ref}: target missing: {target}")
            continue
        expected_hash = payload.get("sha256")
        if isinstance(expected_hash, str) and expected_hash:
            _, actual_hash = _file_stats(target_path)
            if actual_hash != expected_hash:
                errors.append(f"{event_ref}: sha256 mismatch: {target}")
    return {
        "ok": not errors,
        "event_count": event_count,
        "checked_targets": checked_targets,
        "errors": errors,
    }


def update_run(meta_file: Path, run_id: str, *, root: Path = ROOT, set_latest: bool = True, **updates: Any) -> bool:
    data = _read_meta(meta_file)
    changed = False
    for item in data.get("runs", []):
        if isinstance(item, dict) and item.get("run_id") == run_id:
            for key, value in updates.items():
                if value is not None:
                    item[key] = value
                    changed = True
            item["updated_at"] = _now_iso()
    if changed:
        if set_latest:
            data["latest_run_id"] = run_id
        data["updated_at"] = _now_iso()
        _write_json(meta_file, data)
    return changed


def _upsert_started_run(journal: RunJournal) -> None:
    data = _read_meta(journal.meta_file)
    data.setdefault("schema_version", SCHEMA_VERSION)
    data["scope"] = journal.scope_project_id or runs_layout.GLOBAL_PROJECT
    data["project_id"] = journal.project_id
    data["skill"] = journal.skill
    data["date"] = journal.date
    data["latest_run_id"] = journal.run_id
    data["updated_at"] = journal.started_at
    runs = data.setdefault("runs", [])
    if not isinstance(runs, list):
        runs = []
        data["runs"] = runs
    existing = next((item for item in runs if isinstance(item, dict) and item.get("run_id") == journal.run_id), None)
    item = _compact(
        {
            "run_id": journal.run_id,
            "project_id": journal.project_id,
            "skill": journal.skill,
            "manager": journal.manager,
            "started_at": journal.started_at,
            "ended_at": None,
            "status": "active",
            "trigger": journal.trigger,
            "parent_run_id": journal.parent_run_id,
            "session_id": journal.session_id,
        }
    )
    if existing is None:
        runs.append(item)
    else:
        existing.update(item)
    _write_json(journal.meta_file, data)
    if journal.current_dir != journal.date_dir:
        _write_current_pointer(
            journal.current_dir,
            root=journal.root,
            skill=journal.skill,
            project_id=journal.project_id,
            latest_run_id=journal.run_id,
            latest_meta=journal.meta_file,
            latest_events=journal.events_file,
        )


def _write_current_pointer(
    current_dir: Path,
    *,
    root: Path,
    skill: str,
    project_id: str | None,
    latest_run_id: str,
    latest_meta: Path,
    latest_events: Path,
) -> None:
    current_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        current_dir / "meta.json",
        _compact(
            {
                "schema_version": SCHEMA_VERSION,
                "skill": skill,
                "project_id": project_id,
                "latest_run_id": latest_run_id,
                "latest_meta": _relative_target(latest_meta, root),
                "latest_events": _relative_target(latest_events, root),
                "updated_at": _now_iso(),
            }
        ),
    )


def _read_meta(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": SCHEMA_VERSION, "runs": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RunJournalError(f"invalid run journal meta: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RunJournalError(f"run journal meta must be object: {path}")
    if not isinstance(payload.get("runs", []), list):
        payload["runs"] = []
    return payload


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _file_stats(path: Path) -> tuple[int | None, str | None]:
    if not path.exists() or not path.is_file():
        return None, None
    digest = sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _iter_event_rows(root: Path) -> Iterable[tuple[str, dict[str, Any]]]:
    runs_root = root / "runs"
    if not runs_root.exists():
        return
    for events_file in sorted(runs_root.glob("**/events.jsonl")):
        try:
            lines = events_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for index, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                yield f"{_relative_target(events_file, root)}:{index}", {
                    "action": "invalid",
                    "target": "",
                    "error": "invalid json",
                }
                continue
            if isinstance(payload, dict):
                yield f"{_relative_target(events_file, root)}:{index}", payload


def _event_sort_key(payload: dict[str, Any], event_ref: str) -> tuple[str, str]:
    ts = payload.get("ts")
    return (ts if isinstance(ts, str) else "", event_ref)


def _is_canonical_event_ref(event_ref: str, *, root: Path) -> bool:
    path_value, _, line_value = event_ref.rpartition(":")
    if not line_value.isdigit():
        return False
    parts = Path(path_value).parts
    if not (
        len(parts) == 6
        and parts[0] == "runs"
        and parts[3] == "active"
        and parts[-1] == "events.jsonl"
    ):
        return False
    meta_file = root / Path(path_value).parent / "meta.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return (
        isinstance(meta, dict)
        and meta.get("schema_version") == SCHEMA_VERSION
        and isinstance(meta.get("runs"), list)
    )


def _canonical_event_errors(payload: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    missing = [field for field in CANONICAL_EVENT_FIELDS if field not in payload]
    if missing:
        errors.append(f"missing required field(s): {', '.join(missing)}")
        return errors
    if payload.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    for field in ("ts", "run_id", "skill", "manager", "action", "target"):
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{field} must be a non-empty string")
    action = payload.get("action")
    if action not in EVENT_ACTIONS:
        errors.append(f"unsupported action: {action}")
    project_id = payload.get("project_id")
    if project_id is not None and (not isinstance(project_id, str) or not project_id.strip()):
        errors.append("project_id must be null or a non-empty string")
    bytes_value = payload.get("bytes")
    sha256_value = payload.get("sha256")
    if action in {"write", "update"}:
        aggregate_target = bytes_value is None and sha256_value is None
        if not aggregate_target:
            if isinstance(bytes_value, bool) or not isinstance(bytes_value, int) or bytes_value < 0:
                errors.append(f"action {action} requires non-negative integer bytes")
            if not isinstance(sha256_value, str) or not SHA256_RE.fullmatch(sha256_value):
                errors.append(f"action {action} requires lowercase sha256")
    else:
        if bytes_value is not None and (
            isinstance(bytes_value, bool) or not isinstance(bytes_value, int) or bytes_value < 0
        ):
            errors.append("bytes must be null or a non-negative integer")
        if sha256_value is not None and (
            not isinstance(sha256_value, str) or not SHA256_RE.fullmatch(sha256_value)
        ):
            errors.append("sha256 must be null or lowercase sha256")
    if "metadata" in payload and not isinstance(payload["metadata"], dict):
        errors.append("metadata must be an object")
    return errors


def _resolve_target(value: str | Path, *, root: Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve(strict=False)
    return (root / path).resolve(strict=False)


def _relative_target(path: Path, root: Path) -> str:
    try:
        return path.resolve(strict=False).relative_to(root.resolve(strict=False)).as_posix()
    except ValueError:
        return str(path)


def _is_journal_path(path: Path, root: Path) -> bool:
    try:
        rel = path.resolve(strict=False).relative_to((root / "runs").resolve(strict=False))
    except ValueError:
        return False
    if len(rel.parts) < 3:
        return False
    return rel.parts[-1] in {"meta.json", "events.jsonl", "summary.md"}


def _compact(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if value not in ("", [], {})}


def _cleanup_dirs(current_dir: Path, *, root: Path) -> None:
    for target in [current_dir, current_dir.parent, current_dir.parent.parent]:
        if not target.exists():
            continue
        if target == root:
            continue
        try:
            target.rmdir()
        except OSError:
            continue


def _safe_segment(value: str | None, label: str) -> str:
    text = str(value or "").strip()
    if not text or text in {".", ".."} or "/" in text or "\\" in text:
        raise RunJournalError(f"{label} must be a non-empty path segment")
    return text


def _safe_run_id(value: str) -> str:
    text = _safe_segment(value, "run_id")
    if not text.startswith("run-"):
        raise RunJournalError("run_id must start with run-")
    return text


def _new_run_id(started_at: str) -> str:
    date = started_at[:10].replace("-", "")
    time = started_at[11:19].replace(":", "")
    return f"run-{date}-{time}-{uuid.uuid4().hex[:4]}"


def _timezone() -> ZoneInfo:
    value = os.environ.get("AGENT_TZ") or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return ZoneInfo(DEFAULT_TIMEZONE)


def _now_iso() -> str:
    return datetime.now(_timezone()).isoformat(timespec="seconds")


def _doctor_payload(*, root: Path = ROOT) -> dict[str, Any]:
    return validate_event_targets(root=root)


def _metadata_pairs(values: list[str]) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for value in values:
        key, separator, item_value = value.partition("=")
        if not separator or not key.strip():
            raise RunJournalError(f"metadata must use key=value: {value}")
        metadata[key.strip()] = item_value
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m apps.workspace.run_journal")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="validate latest run journal write/delete targets")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--root", default=str(ROOT))
    record = sub.add_parser("record", help="record one configured write/update/delete event batch")
    record.add_argument("--skill", required=True)
    record.add_argument("--project", "--project-id", dest="project_id")
    record.add_argument("--manager")
    record.add_argument("--trigger", default="direct-write")
    record.add_argument("--action", choices=sorted({"write", "update", "delete"}), default="write")
    record.add_argument("--target", action="append", required=True)
    record.add_argument("--metadata", action="append", default=[])
    record.add_argument("--json", action="store_true")
    record.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)

    if args.command == "doctor":
        payload = _doctor_payload(root=Path(args.root))
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"ok: {str(payload['ok']).lower()}")
            print(f"events: {payload['event_count']}")
            print(f"targets: {payload['checked_targets']}")
            for error in payload["errors"]:
                print(f"- {error}")
        return 0 if payload["ok"] else 1
    if args.command == "record":
        metadata = _metadata_pairs(args.metadata)
        journal = begin_configured_run(
            skill=args.skill,
            manager=args.manager,
            project_id=args.project_id,
            trigger=args.trigger,
            root=Path(args.root),
        )
        try:
            events = journal.record_writes(args.target, action=args.action, metadata=metadata)
        except BaseException:
            journal.finish("failed")
            raise
        journal.finish("success")
        payload = {
            "ok": True,
            "run_id": journal.run_id,
            "events": len(events),
            "targets": [event["target"] for event in events],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"run_id: {journal.run_id}")
            print(f"events: {len(events)}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
