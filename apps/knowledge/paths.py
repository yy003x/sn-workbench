from __future__ import annotations

import os
from pathlib import Path

from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT, display_path, resolve_wb_path


AGENT_ROOT = WB_ROOT
APP_DIR = AGENT_ROOT / "apps" / "knowledge"
CONF_DIR = APP_DIR / "conf"


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    return resolve_wb_path(value)


def _knowledge_root() -> Path:
    value = os.environ.get("KNOWLEDGE_RUNTIME_ROOT", "").strip() or os.environ.get("KNOWLEDGE_RUNTIME_KB_ROOT", "").strip()
    if value:
        return resolve_wb_path(value)
    project_id = active_project_id()
    if project_id:
        return project_scope.get_project(project_id).knowledge_root
    return AGENT_ROOT / "knowledge"


def active_project_id() -> str | None:
    project_id = project_scope.active_project_id()
    if project_id and project_id != "all":
        return project_id
    try:
        resolved = project_scope.resolve_project_detail(require=False)
    except project_scope.ProjectScopeError:
        return None
    if resolved.project_id and resolved.project_id != "all":
        return resolved.project_id
    return None


def active_project() -> project_scope.ProjectScope | None:
    project_id = active_project_id()
    return project_scope.get_project(project_id) if project_id else None


def default_path(key: str) -> Path:
    project = active_project()
    if project is None:
        raise ValueError("project is required for knowledge path resolution")
    if key in {"kb_root", "knowledge_root"}:
        return project.knowledge_root
    if key in {"media_inbox", "media_store"}:
        return project.path(key)
    if key == "runs_root":
        return project.knowledge_runs_root
    if key == "processed_root":
        return project.knowledge_runs_root / "processed"
    if key == "manifests_root":
        return project.knowledge_runs_root / "manifests"
    if key == "log_dir":
        return project.knowledge_runs_root / "logs"
    if key == "tmp_dir":
        return project.knowledge_runs_root / "tmp"
    if key in {"index_root", "index"}:
        return project.knowledge_root / "index"
    if key == "vector_dir":
        return project.knowledge_root / "index" / "vector"
    raise KeyError(f"unknown knowledge path key: {key}")


KB_ROOT = _knowledge_root()


def resolve_agent_path(value: str | Path) -> Path:
    return resolve_wb_path(value)
