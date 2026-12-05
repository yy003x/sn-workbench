"""Project-scoped helpers for the workbench API."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from apps.workspace import project_scope
from apps.workspace.config_store import load_config

PROTOTYPE_ROOT = project_scope.ROOT / "ui" / "docs" / "prototypes"
PROJECT_CONFIG_NAMES = ("AGENTS.md", "CLAUDE.md", ".codex", ".claude", ".grok")
RUNTIME_CONVERSATION_CONFIG = "runtime-conversation"


def web_projects():
    items = dict(project_scope.projects())
    source = Path(os.environ.get("SN_WORKBENCH_PROJECT_SOURCE", project_scope.ROOT.parent / "ai-workbench")).expanduser().resolve()
    for config in sorted((source / "configs" / "projects").glob("*.yaml")):
        if (config.stem in items or config.stem == "sinan" or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", config.stem)
                or config.is_symlink() or not (source / config.stem).is_dir()):
            continue
        items[config.stem] = project_scope.project_from_config(config, source)
    return items


def _display(path: Path) -> str:
    return project_scope.display_path(path)


def _first_project() -> project_scope.ProjectScope:
    items = project_scope.projects()
    if not items:
        raise project_scope.ProjectScopeError("no projects configured")
    return next(iter(items.values()))


def resolve_project(project_id: str | None = None) -> project_scope.ProjectScope:
    explicit = (project_id or "").strip()
    if explicit:
        try:
            return web_projects()[explicit]
        except KeyError as exc:
            raise project_scope.ProjectScopeError("unknown project: " + explicit) from exc
    resolved = project_scope.resolve_project(require=False)
    return project_scope.get_project(resolved) if resolved else _first_project()


def project_info(project: project_scope.ProjectScope) -> dict[str, Any]:
    return {
        "id": project.id,
        "title": project.title,
        "root": _display(project.root),
        "config": _display(project.config_path),
        "documents_root": _display(project.documents_root),
        "outputs_root": _display(project.outputs_root),
        "knowledge_root": _display(project.knowledge_root),
    }


def available_projects() -> list[dict[str, Any]]:
    return [project_info(project) for project in web_projects().values()]


def skill_catalog(scope):
    owner = scope.config_path.parents[2]
    index = owner / "skills" / "index.json"
    if not index.is_file():
        return {}
    entries = json.loads(index.read_text(encoding="utf-8")).get("skills", [])
    root = scope.root / "skills"
    catalog = {}
    for entry in entries:
        source = owner / entry.get("source", "")
        if source.is_relative_to(root) and (scope.id == "global" or entry.get("project") == scope.id):
            catalog[(source / "SKILL.md").relative_to(root).as_posix()] = entry
    return catalog


def _runtime_workspace_config() -> dict[str, Any]:
    payload = load_config(RUNTIME_CONVERSATION_CONFIG).data
    workspace = payload.get("workspace")
    if not isinstance(workspace, dict):
        raise project_scope.ProjectScopeError(
            f"configs/{RUNTIME_CONVERSATION_CONFIG}.yaml: workspace must be an object"
        )
    roots = workspace.get("extra_allowed_roots", [])
    if not isinstance(roots, list) or not all(
        isinstance(item, str) and item.strip() for item in roots
    ):
        raise project_scope.ProjectScopeError(
            f"configs/{RUNTIME_CONVERSATION_CONFIG}.yaml: "
            "workspace.extra_allowed_roots must be a string array"
        )
    return {"extra_allowed_roots": [item.strip() for item in roots]}


def _canonical_directory(value: str | Path, *, field: str) -> Path:
    raw = Path(str(value or "").strip())
    if not str(raw):
        raise project_scope.ProjectScopeError(f"{field} is required")
    if not raw.is_absolute():
        raise project_scope.ProjectScopeError(f"{field} must be an absolute path")
    try:
        resolved = raw.resolve(strict=True)
    except OSError as exc:
        raise project_scope.ProjectScopeError(f"{field} does not exist") from exc
    if not resolved.is_dir():
        raise project_scope.ProjectScopeError(f"{field} must be a directory")
    return resolved


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def workspace_presets() -> list[dict[str, Any]]:
    presets = [
        {
            "id": project.id,
            "title": project.title,
            "workspace_cwd": str(project.root.resolve(strict=False)),
            "project_id": project.id,
            "overlay": "project",
        }
        for project in web_projects().values()
    ]
    presets.append({
        "id": "sinan",
        "title": "独立目录（纯 Runtime）",
        "workspace_cwd": str(project_scope.ROOT.resolve(strict=False)),
        "project_id": "",
        "overlay": "none",
    })
    return presets


def _allowed_workspace_roots() -> tuple[Path, ...]:
    roots = [project_scope.ROOT.resolve(strict=True)]
    roots.extend(p.root for p in web_projects().values() if p.root not in roots)
    for value in _runtime_workspace_config()["extra_allowed_roots"]:
        root = _canonical_directory(value, field="extra_allowed_roots item")
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def resolve_workspace(path: str, *, project_id: str | None = None) -> dict[str, Any]:
    resolved = _canonical_directory(path, field="path")
    project_config_root = (project_scope.ROOT / "configs" / "projects").resolve(
        strict=True
    )
    if _is_within(resolved, project_config_root):
        raise project_scope.ProjectScopeError(
            "configs/projects is configuration metadata, not a Runtime workspace"
        )
    allowed_roots = _allowed_workspace_roots()
    if not any(_is_within(resolved, root) for root in allowed_roots):
        raise project_scope.ProjectScopeError("path is outside allowed workspace roots")

    # global 项目与独立的司南工作区共用根路径。显式预设保留其身份，直接打开根目录进入独立工作区。
    selected = resolve_project(project_id) if project_id and project_id != "sinan" else None
    project = selected if selected and resolved == selected.root.resolve() else None
    if project is None and resolved != project_scope.ROOT.resolve():
        candidates = [p for p in web_projects().values() if resolved.is_relative_to(p.root)]
        project = max(candidates, key=lambda p: len(p.root.parts), default=None)
    if selected and selected != project:
        raise project_scope.ProjectScopeError("workspace path does not belong to the selected project")
    workspace_cwd = (
        project.root.resolve(strict=True)
        if project is not None
        else resolved
    )
    overlay = "project" if project is not None else "none"
    config_files = [
        {
            "name": name,
            "exists": (workspace_cwd / name).exists(),
        }
        for name in PROJECT_CONFIG_NAMES
    ]
    return {
        "workspace_cwd": str(workspace_cwd),
        "workspace_name": project.title if project is not None else workspace_cwd.name,
        "project_id": project.id if project is not None else "",
        "project_title": project.title if project is not None else "",
        "config_path": (
            _display(project.config_path) if project is not None else ""
        ),
        "overlay": overlay,
        "config_status": {"files": config_files},
        "presets": workspace_presets(),
    }


def resolve_workspace_preset(project_id: str | None = None) -> dict[str, Any]:
    explicit = str(project_id or "").strip()
    if explicit in {"", "sinan"}:
        return resolve_workspace(str(project_scope.ROOT))
    selected = resolve_project(explicit)
    return resolve_workspace(str(selected.root), project_id=explicit)


def config_status(project: project_scope.ProjectScope) -> dict[str, Any]:
    files = [
        {
            "name": name,
            "path": _display(project.root / name),
            "exists": (project.root / name).exists(),
        }
        for name in PROJECT_CONFIG_NAMES
    ]
    return {
        "stateless": True,
        "cwd_changed": False,
        "files": files,
    }


def switch_project(project_id: str) -> dict[str, Any]:
    project = resolve_project(project_id)
    return {
        "ok": True,
        "project_id": project.id,
        "project_root": _display(project.root),
        "project": project_info(project),
        "available_projects": available_projects(),
        "config_status": config_status(project),
    }


def state_project_payload(project_id: str | None = None) -> dict[str, Any]:
    project = resolve_project(project_id)
    return {
        "active_project": project_info(project),
        "available_projects": available_projects(),
    }


def design_doc(filename: str) -> dict[str, Any]:
    name = str(filename or "").strip() or "INDEX.md"
    if "/" in name or "\\" in name or name in {".", ".."} or ".." in Path(name).parts:
        raise FileNotFoundError("design doc not found")
    if not name.endswith(".md"):
        name = f"{name}.md"
    path = (PROTOTYPE_ROOT / name).resolve(strict=False)
    root = PROTOTYPE_ROOT.resolve(strict=False)
    if path != root and root not in path.parents:
        raise FileNotFoundError("design doc not found")
    if not path.exists() or not path.is_file():
        raise FileNotFoundError("design doc not found")
    content = path.read_text(encoding="utf-8")
    payload: dict[str, Any] = {
        "path": _display(path),
        "content": content,
    }
    payload.update(_frontmatter(content))
    title = _markdown_title(content)
    if title:
        payload["title"] = title
    return payload


def _frontmatter(content: str) -> dict[str, Any]:
    if not content.startswith("---\n"):
        return {}
    end = content.find("\n---", 4)
    if end < 0:
        return {}
    meta: dict[str, Any] = {}
    for line in content[4:end].splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        normalized = key.strip()
        raw = value.strip()
        if normalized == "phase":
            try:
                meta[normalized] = int(raw)
            except ValueError:
                meta[normalized] = raw
        elif normalized in {"prototype_id", "status"}:
            meta[normalized] = raw
    return meta


def _markdown_title(content: str) -> str:
    match = re.search(r"^#\s+(.+)$", content, flags=re.MULTILINE)
    return match.group(1).strip() if match else ""
