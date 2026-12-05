#!/usr/bin/env python3
"""Validate the repository root layout contract."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from apps.workspace.config_store import load_machine_section
from apps.workspace.paths import WB_ROOT
from typing import Any

ROOT = WB_ROOT
CONTRACT = ROOT / "apps" / "workspace" / "conf" / "workspace.yaml"
ALLOWED_APP_TYPES = frozenset(
    {
        "python-fastapi",
        "python-runtime",
        "python-cli",
        "python-scheduler",
        "config-only",
        "go-cli",
        "vite",
        "vite-react",
    }
)


def main() -> int:
    args = _parse_args()
    errors: list[str] = []
    warnings: list[str] = []
    data = _load_contract(errors)
    if data is None:
        return _report(errors, warnings, strict=args.strict)

    root_files = _paths(data, "root_files", errors)
    root_dirs = _paths(data, "root_directories", errors)
    local_only = set(data.get("local_only_entries", []))
    _check_schema(data, errors)
    _check_root_files_exist(root_files, errors)
    _check_root_inventory(root_files, root_dirs, local_only, errors)
    _check_domain_apps(data, errors, warnings)
    _check_python_layout(data, errors)
    _check_execution_entry(data, errors, warnings)

    return _report(errors, warnings, strict=args.strict)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate source and app layout contracts for this repository.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="treat warnings as failures",
    )
    return parser.parse_args()


def _load_contract(errors: list[str]) -> dict[str, Any] | None:
    if not CONTRACT.is_file():
        errors.append(f"missing contract: {CONTRACT.relative_to(ROOT)}")
        return None
    try:
        loaded = load_machine_section("workspace", "layout")
    except Exception as exc:  # noqa: BLE001 - validator reports parser errors.
        errors.append(f"invalid yaml: {CONTRACT.relative_to(ROOT)}: {exc}")
        return None
    if not isinstance(loaded, dict):
        errors.append("contract must be a YAML object")
        return None
    return loaded


def _paths(data: dict[str, Any], key: str, errors: list[str]) -> set[str]:
    raw_items = data.get(key)
    if not isinstance(raw_items, list):
        errors.append(f"{key} must be a list")
        return set()
    paths: list[str] = []
    for index, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append(f"{key}[{index}] must be an object")
            continue
        path = item.get("path")
        meaning = item.get("meaning")
        if not isinstance(path, str) or not path.strip():
            errors.append(f"{key}[{index}].path is required")
            continue
        if "/" in path.strip("/"):
            errors.append(f"{key}[{index}].path must be a root entry: {path}")
        if not isinstance(meaning, str) or not meaning.strip():
            errors.append(f"{key}[{index}].meaning is required")
        paths.append(path)
    duplicates = sorted({path for path in paths if paths.count(path) > 1})
    for path in duplicates:
        errors.append(f"duplicate {key} entry: {path}")
    return set(paths)


def _check_schema(data: dict[str, Any], errors: list[str]) -> None:
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not isinstance(data.get("domain_apps"), list):
        errors.append("domain_apps must be a list")
    if "project_code_packages" in data and not isinstance(data.get("project_code_packages"), list):
        errors.append("project_code_packages must be a list")
    if not isinstance(data.get("local_only_entries"), list):
        errors.append("local_only_entries must be a list")


def _check_root_files_exist(root_files: set[str], errors: list[str]) -> None:
    for rel_path in sorted(root_files):
        path = ROOT / rel_path
        if not path.is_file():
            errors.append(f"root file missing: {rel_path}")


def _check_root_inventory(
    root_files: set[str],
    root_dirs: set[str],
    local_only: set[str],
    errors: list[str],
) -> None:
    for child in sorted(ROOT.iterdir(), key=lambda item: item.name):
        name = child.name
        if name in local_only:
            continue
        if child.is_dir():
            continue
        elif child.is_file():
            if name not in root_files:
                errors.append(f"root file is not defined: {name}")
        else:
            errors.append(f"root entry type is not allowed: {name}")


def _check_domain_apps(data: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
    seen: set[str] = set()
    for index, app in enumerate(data.get("domain_apps", [])):
        if not isinstance(app, dict):
            errors.append(f"domain_apps[{index}] must be an object")
            continue
        rel_path = app.get("path")
        expected_id = app.get("id")
        if not isinstance(rel_path, str) or not rel_path.strip():
            errors.append(f"domain_apps[{index}].path is required")
            continue
        if rel_path in seen:
            errors.append(f"duplicate domain app: {rel_path}")
        seen.add(rel_path)
        if not isinstance(expected_id, str) or not expected_id.strip():
            errors.append(f"domain_apps[{index}].id is required")
            continue

        app_json = ROOT / rel_path / "app.json"
        readme = ROOT / rel_path / "README.md"
        if not app_json.is_file():
            errors.append(f"domain app app.json missing: {rel_path}/app.json")
            continue
        if not readme.is_file():
            warnings.append(f"domain app README.md missing: {rel_path}/README.md")
        try:
            app_data = json.loads(app_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"domain app app.json invalid: {rel_path}/app.json: {exc}")
            continue
        actual_id = app_data.get("id")
        if actual_id != expected_id:
            errors.append(f"domain app id mismatch: {rel_path}/app.json has {actual_id!r}, expected {expected_id!r}")
        _check_domain_app_type(rel_path, app_data, errors)
        _check_domain_app_wb_name(rel_path, expected_id, app_data, data, errors)
        _check_domain_app_config_root(rel_path, app_data, errors)
        for source_root in app_data.get("source_roots", []):
            _root_relative_path(source_root, errors, f"{rel_path}/app.json source_roots")
        for key in ("config_root", "runs_root", "workspace_root"):
            value = app_data.get(key)
            if value is None:
                continue
            _root_relative_path(value, errors, f"{rel_path}/app.json {key}")
        for workspace_root in app_data.get("workspace_roots", []):
            _root_relative_path(workspace_root, errors, f"{rel_path}/app.json workspace_roots")


def _check_domain_app_config_root(
    rel_path: str,
    app_data: dict[str, Any],
    errors: list[str],
) -> None:
    conf_root = ROOT / rel_path / "conf"
    configured = app_data.get("config_root")
    if conf_root.is_dir():
        expected = f"{rel_path}/conf"
        if configured != expected:
            errors.append(f"domain app config_root must be {expected}: {rel_path}/app.json")
        return
    if configured is not None:
        errors.append(f"domain app config_root does not exist: {rel_path}/app.json: {configured}")


def _check_domain_app_type(
    rel_path: str,
    app_data: dict[str, Any],
    errors: list[str],
) -> None:
    app_type = app_data.get("type")
    if not isinstance(app_type, str) or not app_type.strip():
        errors.append(f"domain app type is required: {rel_path}/app.json")
    elif app_type not in ALLOWED_APP_TYPES:
        allowed = ", ".join(sorted(ALLOWED_APP_TYPES))
        errors.append(
            f"domain app type must be one of [{allowed}]: {rel_path}/app.json has {app_type!r}"
        )
    cmd = app_data.get("cmd")
    if cmd is not None and not isinstance(cmd, dict):
        errors.append(f"domain app cmd must be an object: {rel_path}/app.json")
    if "entrypoints" in app_data:
        errors.append(f"domain app entrypoints is reserved; use cmd: {rel_path}/app.json")


def _check_domain_app_wb_name(
    rel_path: str,
    expected_id: str,
    app_data: dict[str, Any],
    data: dict[str, Any],
    errors: list[str],
) -> None:
    if app_data.get("type") == "config-only":
        return
    parts = Path(rel_path).parts
    if len(parts) != 2 or parts[0] != "apps":
        return
    app_name = parts[1]
    if expected_id != app_name:
        errors.append(f"domain app id must match app directory: {rel_path} declares {expected_id!r}")
    source_roots = app_data.get("source_roots", [])
    if not isinstance(source_roots, list):
        errors.append(f"domain app source_roots must be a list: {rel_path}/app.json")
        return
    app_type = app_data.get("type")
    if app_type == "go-cli":
        expected_sources = {f"{rel_path}/cmd", f"{rel_path}/internal"}
        missing = sorted(expected_sources.difference(source_roots))
        for source in missing:
            errors.append(f"go app source_roots must include {source}: {rel_path}/app.json")
        return
    python_owner = app_data.get("python_owner")
    if python_owner is not None:
        if not isinstance(python_owner, str) or not python_owner.strip():
            errors.append(f"domain app python_owner must be a non-empty string: {rel_path}/app.json")
            return
        owner_parts = Path(python_owner).parts
        is_app_owner = python_owner.startswith("apps/") and len(owner_parts) == 2
        is_project_pkg = (
            owner_parts
            and owner_parts[0] in _project_dir_names()
            and (len(owner_parts) == 2 or (len(owner_parts) == 3 and owner_parts[1] == "apps"))
            and python_owner in _project_code_package_set(data)
        )
        if not (is_app_owner or is_project_pkg):
            errors.append(
                f"domain app python_owner must be apps/<id> or a declared project_code_package: {rel_path}/app.json"
            )
            return
        expected_source = python_owner
    else:
        expected_source = f"apps/{app_name}"
    if expected_source not in source_roots:
        errors.append(f"domain app source_roots must include {expected_source}: {rel_path}/app.json")


def _root_relative_path(value: Any, errors: list[str], context: str) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"domain app path invalid: {context}")
        return None
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        errors.append(f"domain app path must be repo-root relative: {context}: {value}")
        return None
    return ROOT / path


def _declared_app_dirs(data: dict[str, Any]) -> set[str]:
    """Declared domain app roots under apps/ (the app implementation home)."""
    raw = data.get("domain_apps", [])
    if not isinstance(raw, list):
        return set()
    roots: set[str] = set()
    for item in raw:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            path = item["path"].strip().strip("/")
            if path.startswith("apps/"):
                roots.add(path)
    return roots


def _check_python_layout(data: dict[str, Any], errors: list[str]) -> None:
    project_packages = _project_code_packages(data, errors)
    app_dirs = _declared_app_dirs(data)
    skill_workspaces = _project_dir_names() | set(data.get("standalone_skill_workspaces", []))
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if _is_ignored_python_path(rel):
            continue
        if any(rel.startswith(f"{app_dir}/") for app_dir in app_dirs):
            continue
        if _is_allowed_external_python(rel, skill_workspaces):
            continue
        if _is_allowed_project_python(rel, project_packages):
            continue
        errors.append(
            f"python implementation must live under a declared app root, a declared project code package, or an allowed scripts/tests/cmd path: {rel}"
        )


def _is_ignored_python_path(rel: str) -> bool:
    parts = rel.split("/")
    ignored = {
        ".git",
        ".venv",
        ".cache",
        "bin",
        "__pycache__",
        "node_modules",
        "venv",
    }
    return any(part in ignored for part in parts) or rel.startswith("ui/dist/") or rel.startswith("ui/node_modules/")


def _is_allowed_external_python(rel: str, skill_workspaces: set[str] | frozenset[str]) -> bool:
    if rel.startswith("scripts/"):
        return len(Path(rel).parts) == 2
    if rel.startswith(("skills/", "skills/public/", "skills/internal/")) and "/scripts/" in rel:
        return True
    parts = Path(rel).parts
    if len(parts) >= 5 and parts[0] in skill_workspaces and parts[1] == "skills" and parts[3] == "scripts":
        return True
    if "/tests/" in f"/{rel}":
        return True
    if "/cmd/" in f"/{rel}":
        return True
    return False


def _project_dir_names() -> frozenset[str]:
    """Registered project ids from configs/projects/*.yaml (file stem = project id)."""
    project_configs = ROOT / "configs" / "projects"
    if not project_configs.is_dir():
        return frozenset()
    return frozenset(p.stem for p in project_configs.glob("*.yaml"))


def _project_code_packages(data: dict[str, Any], errors: list[str]) -> set[str]:
    """Declared project Python implementation packages (config-driven allowlist).

    两种形态：`<project>/<domain>`（2 段）与 `<project>/apps/<domain>`（3 段，
    项目自含功能域根；`<project>/` 与 `<project>/apps/` 保持 PEP 420 namespace，
    仅 domain 根持有 `__init__.py`）。
    """
    raw = data.get("project_code_packages", [])
    if not isinstance(raw, list):
        errors.append("project_code_packages must be a list")
        return set()
    project_dirs = _project_dir_names()
    packages: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"project_code_packages[{index}] must be an object")
            continue
        rel_path = item.get("path")
        meaning = item.get("meaning")
        if not isinstance(rel_path, str) or not rel_path.strip():
            errors.append(f"project_code_packages[{index}].path is required")
            continue
        rel_path = rel_path.strip().strip("/")
        parts = Path(rel_path).parts
        valid_shape = parts and parts[0] in project_dirs and (
            len(parts) == 2 or (len(parts) == 3 and parts[1] == "apps")
        )
        if not valid_shape:
            errors.append(
                f"project_code_packages[{index}].path must be <project>/<domain> or <project>/apps/<domain> under a registered project: {rel_path}"
            )
            continue
        if not isinstance(meaning, str) or not meaning.strip():
            errors.append(f"project_code_packages[{index}].meaning is required")
        packages.append(rel_path)
    duplicates = sorted({path for path in packages if packages.count(path) > 1})
    for path in duplicates:
        errors.append(f"duplicate project_code_packages entry: {path}")
    return set(packages)


def _project_code_package_set(data: dict[str, Any]) -> set[str]:
    """Declared project_code_packages paths without re-validating (validated in _check_python_layout)."""
    raw = data.get("project_code_packages", [])
    if not isinstance(raw, list):
        return set()
    return {
        item["path"].strip().strip("/")
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }


def _is_allowed_project_python(rel: str, project_packages: set[str]) -> bool:
    """Allow .py under a declared project package.

    2 段包允许项目根 `__init__.py`（旧 project code package 形态）；
    3 段 `<project>/apps/<domain>` 包的项目根与 apps/ 中间层保持 namespace，
    不允许出现 `__init__.py`。
    """
    for pkg in project_packages:
        if rel == f"{pkg}/__init__.py" or rel.startswith(f"{pkg}/"):
            return True
        parts = pkg.split("/")
        if len(parts) == 2 and rel == f"{parts[0]}/__init__.py":
            return True
    return False


def _check_execution_entry(data: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
    """Validate the unified execution entry registration.

    Phase 5 之后唯一执行入口是 canonical（.bin/agent_python）；transitional
    runner 已随调用面清零退役，重新登记即为 error。
    """

    entry = data.get("execution_entry")
    if not isinstance(entry, dict):
        errors.append("execution_entry must be an object")
        return
    canonical = entry.get("canonical")
    registry = entry.get("command_registry")
    transitional = entry.get("transitional_runner")
    for field in ("canonical", "command_registry"):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"execution_entry.{field} is required")
    if isinstance(canonical, str) and canonical.strip():
        _root_relative(canonical, errors, "execution_entry.canonical")
        if not (ROOT / canonical).exists():
            errors.append(f"execution_entry.canonical missing: {canonical}")
    if isinstance(registry, str) and registry.strip():
        _root_relative(registry, errors, "execution_entry.command_registry")
        if not (ROOT / registry).is_file():
            errors.append(f"execution_entry.command_registry missing: {registry}")
    if isinstance(transitional, str) and transitional.strip():
        _root_relative(transitional, errors, "execution_entry.transitional_runner")
        errors.append(
            f"execution_entry.transitional_runner is retired: {transitional}"
        )


def _root_relative(value: str, errors: list[str], context: str) -> None:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        errors.append(f"{context} must be repo-root relative: {value}")


def _report(errors: list[str], warnings: list[str], *, strict: bool) -> int:
    for warning in warnings:
        print(f"root layout warning: {warning}", file=sys.stderr)
    for error in errors:
        print(f"root layout error: {error}", file=sys.stderr)
    if errors:
        return 1
    if strict and warnings:
        print(f"root layout error: strict mode found {len(warnings)} warning(s)", file=sys.stderr)
        return 1
    if warnings:
        print(f"root layout ok ({len(warnings)} warning(s))")
    else:
        print("root layout ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
