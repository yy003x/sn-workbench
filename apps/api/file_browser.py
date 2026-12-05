#!/usr/bin/env python3
"""Safe file listing and preview helpers for the local workbench."""
from __future__ import annotations

import base64
import mimetypes
import os
from pathlib import Path
from apps.api import projects
from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT

ROOT = WB_ROOT

BASE_ALLOW_ROOTS = {
    "design",
    "documents",
    "rules",
    "skills",
    "memory",
    "workspace",
    "outputs",
    "runs",
    "apps",
    "config",
    "docs",
    "scripts",
    "ui",
    "wb",
}

DENY_PARTS = {
    ".env",
    ".netrc",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
}

DENY_SUFFIXES = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".crt",
    ".cer",
    ".cookie",
}

TEXT_SUFFIXES = {
    ".md",
    ".txt",
    ".json",
    ".jsonl",
    ".toml",
    ".yaml",
    ".yml",
    ".py",
    ".sh",
    ".html",
    ".css",
    ".js",
    ".log",
}

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


class FileAccessError(ValueError):
    pass


def _is_denied(path: Path) -> bool:
    if path.is_absolute():
        from apps.api.expert_store import base_state_root
        if path.is_relative_to(base_state_root()):
            return True
    lowered = [p.lower() for p in path.parts]
    name = path.name.lower()
    if name in DENY_PARTS or path.suffix.lower() in DENY_SUFFIXES:
        return True
    return any(part.startswith(".") or part in {"token", "tokens", "secret", "secrets", "cookie", "cookies", "credentials", "auth.json"} for part in lowered if part not in {".", ".."})


def safe_path(rel_path: str | None) -> Path:
    rel = (rel_path or "").strip().lstrip("/")
    if not rel:
        raise FileAccessError("path is required")
    top = rel.split("/", 1)[0]
    if top not in _allow_roots():
        raise FileAccessError(f"path root is not allowed: {top}")
    path = (ROOT / rel).resolve()
    if ROOT not in path.parents and path != ROOT:
        raise FileAccessError("path escapes project root")
    if _is_denied(path):
        raise FileAccessError("sensitive path is denied")
    return path


def safe_project_path(rel_path: str | None, project: str) -> Path:
    raw = (rel_path or "").strip()
    if not raw:
        raise FileAccessError("path is required")
    scope = projects.resolve_project(project)
    roots = set(path.resolve() for path in scope.paths.values())
    if scope.root.resolve() != ROOT.resolve():
        roots.add(scope.root.resolve())
    raw_path = Path(raw).expanduser()
    if raw_path.is_absolute():
        path = raw_path.resolve(strict=False)
    else:
        repo_candidate = (ROOT / raw_path).resolve(strict=False)
        if any(repo_candidate == root or root in repo_candidate.parents for root in roots):
            path = repo_candidate
        else:
            parts = raw_path.parts
            if not parts or (parts[0] in projects.web_projects() and parts[0] != scope.id):
                raise FileAccessError("path is outside requested project")
            if parts[0] in {"outputs", "runs"}:
                if len(parts) > 1 and parts[1] in projects.web_projects():
                    raise FileAccessError("path is outside requested project")
                path = (scope.path(parts[0]) / Path(*parts[1:])).resolve(strict=False)
            else:
                path = (scope.root / raw_path).resolve(strict=False)
    if not any(path == root or root in path.parents for root in roots):
        raise FileAccessError("path is outside requested project")
    if _is_denied(path):
        raise FileAccessError("sensitive path is denied")
    return path


def safe_workspace_path(rel_path: str, workspace_cwd: str, project: str | None = None) -> Path:
    from apps.api import projects
    workspace = projects.resolve_workspace(workspace_cwd, project_id=project)
    if str(project or "") != workspace["project_id"]:
        raise FileAccessError("project does not match workspace")
    if project:
        return safe_project_path(rel_path, project)
    root = Path(workspace["workspace_cwd"])
    raw = Path(rel_path)
    path = (raw if raw.is_absolute() else root / raw).resolve(strict=False)
    if path != root and root not in path.parents:
        raise FileAccessError("path escapes workspace")
    for scope in projects.web_projects().values():
        boundaries = list(scope.paths.values())
        if scope.root != ROOT:
            boundaries.append(scope.root)
        if any(path.is_relative_to(boundary) for boundary in boundaries):
            raise FileAccessError("project assets require their explicit workspace")
    if _is_denied(path):
        raise FileAccessError("sensitive path is denied")
    # The repository root keeps the existing file-owner top-level allowlist.
    if root == ROOT.resolve() and path != root and path.relative_to(root).parts[0] not in _allow_roots():
        raise FileAccessError("path root is not allowed")
    return path


def _safe(rel_path: str, project: str | None, workspace_cwd: str | None) -> Path:
    if workspace_cwd:
        return safe_workspace_path(rel_path, workspace_cwd, project)
    return safe_project_path(rel_path, project) if project else safe_path(rel_path)


def rel(path: Path) -> str:
    resolved = path.resolve()
    return str(resolved.relative_to(ROOT)) if resolved.is_relative_to(ROOT) else str(resolved)


def _allow_roots() -> set[str]:
    roots = set(BASE_ALLOW_ROOTS)
    try:
        roots.update(project.root.relative_to(ROOT).parts[0] for project in project_scope.projects().values() if project.root != ROOT)
    except Exception:  # noqa: BLE001
        pass
    return roots


def _entry(path: Path) -> dict:
    st = path.stat()
    return {
        "name": path.name,
        "path": rel(path),
        "kind": "dir" if path.is_dir() else "file",
        "size": st.st_size if path.is_file() else None,
        "mtime": st.st_mtime,
    }


def list_dir(
    rel_path: str = "outputs",
    limit: int = 300,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    path = _safe(rel_path, project, workspace_cwd)
    if not path.exists():
        return {"path": rel_path, "exists": False, "entries": []}
    if not path.is_dir():
        return {"path": rel(path), "exists": True, "entries": [_entry(path)]}
    entries = []
    for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if _is_denied(child):
            continue
        try:
            _safe(str(child), project, workspace_cwd) if workspace_cwd or project else safe_path(rel(child))
            entries.append(_entry(child))
        except (FileAccessError, OSError):
            continue
        if len(entries) >= limit:
            break
    return {"path": rel(path), "exists": True, "entries": entries}


def list_outputs(limit: int = 400, project: str | None = None, workspace_cwd: str | None = None) -> dict:
    if project:
        scope = projects.resolve_project(project)
        outputs = scope.outputs_root
    else:
        outputs = Path(workspace_cwd or ROOT) / "outputs"
    _safe(str(outputs), project, workspace_cwd) if workspace_cwd or project else safe_path("outputs")
    entries = []
    for dirpath, dirnames, filenames in os.walk(outputs):
        current = Path(dirpath)
        dirnames[:] = [d for d in dirnames if not _is_denied(current / d)]
        for filename in sorted(filenames):
            path = current / filename
            if _is_denied(path):
                continue
            try:
                _safe(str(path), project, workspace_cwd) if workspace_cwd or project else safe_path(rel(path))
                entries.append(_entry(path))
            except (FileAccessError, OSError):
                continue
            if len(entries) >= limit:
                return {"root": rel(outputs), "entries": entries}
    entries.sort(key=lambda item: item["mtime"], reverse=True)
    return {"root": rel(outputs), "entries": entries[:limit]}


def read_file(
    rel_path: str,
    max_bytes: int = 240_000,
    *,
    project: str | None = None,
    workspace_cwd: str | None = None,
) -> dict:
    path = _safe(rel_path, project, workspace_cwd)
    if not path.exists():
        raise FileAccessError("path does not exist")
    if path.is_dir():
        return list_dir(rel(path), project=project, workspace_cwd=workspace_cwd)
    suffix = path.suffix.lower()
    mime, _ = mimetypes.guess_type(path.name)
    size = path.stat().st_size
    if suffix in IMAGE_SUFFIXES:
        if size > 8 * 1024 * 1024:
            raise FileAccessError("image exceeds preview limit")
        data = path.read_bytes()
        return {
            "path": rel(path),
            "kind": "image",
            "mime": mime or "application/octet-stream",
            "size": size,
            "data_url": f"data:{mime or 'application/octet-stream'};base64,{base64.b64encode(data).decode()}",
        }
    if suffix in TEXT_SUFFIXES or size <= max_bytes:
        with path.open("rb") as stream:
            data = stream.read(max_bytes)
        return {
            "path": rel(path),
            "kind": "text",
            "mime": mime or "text/plain",
            "size": size,
            "truncated": size > max_bytes,
            "text": data.decode("utf-8", errors="replace"),
        }
    return {
        "path": rel(path),
        "kind": "binary",
        "mime": mime or "application/octet-stream",
        "size": size,
        "message": "binary preview is not supported",
    }
