"""Canonical runs path helpers.

Task/runtime execution directories remain category based:
``runs/<project>/<owner>/<category>/<YYYY-MM-DD>/<run-id>``.

Skill output audit journals are skill based:
``runs/<project|global>/<skill>/{meta.json,events.jsonl}``.

Mutable runtime state and local storage use the explicit ``current`` partition.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from apps.workspace.paths import WB_ROOT, display_path as _display_path


ROOT = WB_ROOT
GLOBAL_PROJECT = "global"
CURRENT = "current"
MAX_DEPTH = 7


def runs_root(project_id: str | None, owner: str) -> Path:
    return ROOT / "runs" / _segment(project_id or GLOBAL_PROJECT) / _segment(owner)


def skill_journal_root(project_id: str | None, skill: str) -> Path:
    return runs_root(project_id, skill)


def skill_journal_date_dir(project_id: str | None, skill: str, *, date: str | None = None) -> Path:
    return ensure_max_depth(skill_journal_root(project_id, skill))


def skill_journal_current_dir(project_id: str | None, skill: str) -> Path:
    return ensure_max_depth(skill_journal_root(project_id, skill))


def category_root(project_id: str | None, owner: str, category: str) -> Path:
    return runs_root(project_id, owner) / _segment(category)


def dated_root(project_id: str | None, owner: str, category: str, *, date: str | None = None) -> Path:
    return category_root(project_id, owner, category) / (date or today())


def run_dir(
    project_id: str | None,
    owner: str,
    category: str,
    run_id: str,
    *,
    date: str | None = None,
) -> Path:
    return ensure_max_depth(dated_root(project_id, owner, category, date=date or date_from_run_id(run_id)) / _segment(run_id))


def current_state_dir(project_id: str | None, owner: str) -> Path:
    return ensure_max_depth(runs_root(project_id, owner) / "state" / CURRENT)


def current_storage_dir(project_id: str | None, owner: str) -> Path:
    return ensure_max_depth(runs_root(project_id, owner) / "storage" / CURRENT)


def dated_file(project_id: str | None, owner: str, category: str, filename: str, *, date: str | None = None) -> Path:
    return ensure_max_depth(dated_root(project_id, owner, category, date=date) / _segment(filename))


def state_file(project_id: str | None, owner: str, filename: str) -> Path:
    return ensure_max_depth(current_state_dir(project_id, owner) / _segment(filename))


def storage_file(project_id: str | None, owner: str, filename: str) -> Path:
    return ensure_max_depth(current_storage_dir(project_id, owner) / _segment(filename))


def ensure_max_depth(path: Path) -> Path:
    try:
        rel = path.resolve(strict=False).relative_to(ROOT)
    except ValueError:
        return path
    if not rel.parts or rel.parts[0] != "runs":
        return path
    if len(rel.parts) > MAX_DEPTH:
        raise ValueError(f"runs path depth exceeds {MAX_DEPTH}: {display_path(path)}")
    return path


def display_path(path: Path) -> str:
    return _display_path(path)


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def date_from_run_id(run_id: str, *, fallback: str | None = None) -> str:
    text = str(run_id)
    match = re.search(r"(20\d{2})(\d{2})(\d{2})", text)
    if match:
        return "-".join(match.groups())
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})", text)
    if match:
        return "-".join(match.groups())
    return fallback or today()


def _segment(value: str) -> str:
    text = str(value).strip()
    if not text or text in {".", ".."}:
        raise ValueError("runs path segment must be non-empty")
    if "/" in text or "\\" in text:
        raise ValueError(f"runs path segment must not contain separators: {value!r}")
    return text
