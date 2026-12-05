"""Workspace path registry and creation API."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace import fact_owner, project_scope, runs_layout
from apps.workspace.config_store import load_machine_section
from apps.workspace.paths import WB_ROOT, display_path, resolve_wb_path


WORKSPACE_CONFIG = WB_ROOT / "apps" / "workspace" / "conf" / "workspace.yaml"
PATHS_CONFIG = WORKSPACE_CONFIG
LINT_CONFIG = WORKSPACE_CONFIG
DIRECT_CREATE_PATTERN = re.compile(r"(?:\.\s*mkdir\s*\(|(?:os\.)?makedirs\s*\()")


class WorkspacePathError(ValueError):
    """Workspace path config or resolution failed."""


@dataclass(frozen=True)
class WorkspacePath:
    owner: str
    bucket: str
    scope: str
    path: Path
    project_id: str | None
    project_source: str | None
    ensured: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "bucket": self.bucket,
            "scope": self.scope,
            "project_id": self.project_id,
            "project_source": self.project_source,
            "path": display_path(self.path),
            "ensured": self.ensured,
        }


def path_config() -> dict[str, Any]:
    payload = load_machine_section("workspace", "paths")
    if payload.get("schema_version") != 1:
        raise WorkspacePathError(f"{display_path(PATHS_CONFIG)}: schema_version must be 1")
    return payload


def lint_config() -> dict[str, Any]:
    payload = load_machine_section("workspace", "lint")
    if payload.get("schema_version") != 1:
        raise WorkspacePathError(f"{display_path(LINT_CONFIG)}: schema_version must be 1")
    return payload


def _object_section(payload: dict[str, Any], key: str) -> dict[str, Any]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise WorkspacePathError(f"{display_path(PATHS_CONFIG)}: {key} must be an object")
    return value


def _string_list(payload: dict[str, Any], key: str, *, config_path: Path) -> list[str]:
    value = payload.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise WorkspacePathError(f"{display_path(config_path)}: {key} must be a string list")
    return [item.strip() for item in value]


def _safe_segment(value: str, *, context: str) -> str:
    text = str(value).strip()
    if not text or text in {".", ".."}:
        raise WorkspacePathError(f"{context}: segment must be non-empty")
    if "/" in text or "\\" in text:
        raise WorkspacePathError(f"{context}: segment must not contain separators: {value!r}")
    return text


def _safe_relative(value: str | Path, *, context: str) -> Path:
    raw = Path(os.path.expandvars(str(value))).expanduser()
    if raw.is_absolute():
        raise WorkspacePathError(f"{context}: path must be relative")
    if any(part == ".." for part in raw.parts):
        raise WorkspacePathError(f"{context}: path must not contain '..'")
    return raw


def _repo_path(value: str, *, context: str) -> Path:
    path = (WB_ROOT / _safe_relative(value, context=context)).resolve(strict=False)
    try:
        path.relative_to(WB_ROOT.resolve(strict=False))
    except ValueError as exc:
        raise WorkspacePathError(f"{context}: path escapes workspace root") from exc
    return path


def _resolve_project(owner: str, explicit_project: str | None, *, require: bool) -> project_scope.ProjectResolution:
    raw = (explicit_project or "").strip()
    if raw:
        return project_scope.select_project_resolution(
            [project_scope.project_resolution_candidate("explicit", raw, trusted=True)],
            require=require,
        )
    try:
        return fact_owner.resolve_manager_project_detail(owner, require=require)
    except fact_owner.FactOwnerError:
        candidates = project_scope.project_context_candidates()
        return project_scope.select_project_resolution(candidates, require=require)


def _resolve_bucket_base(
    owner: str,
    bucket_name: str,
    bucket: dict[str, Any],
    *,
    project_id: str | None,
    require_project: bool,
) -> tuple[Path, str, str | None, str | None]:
    scope = bucket.get("scope")
    if scope == "repo":
        value = bucket.get("path")
        if not isinstance(value, str) or not value.strip():
            raise WorkspacePathError(f"bucket {bucket_name}: repo bucket requires path")
        return _repo_path(value, context=f"bucket {bucket_name}.path"), scope, None, None

    if scope == "project":
        key = bucket.get("project_path_key")
        if not isinstance(key, str) or key not in project_scope.PROJECT_PATH_KEYS:
            raise WorkspacePathError(f"bucket {bucket_name}: invalid project_path_key: {key!r}")
        resolution = _resolve_project(owner, project_id, require=require_project)
        if not resolution.project_id:
            raise WorkspacePathError(f"project is required for workspace bucket {bucket_name}; pass --project")
        project = project_scope.get_project(resolution.project_id)
        return project.path(key), scope, resolution.project_id, resolution.source

    raise WorkspacePathError(f"bucket {bucket_name}: scope must be repo or project")


def resolve_workspace_dir(
    owner: str,
    *,
    bucket: str | None = None,
    project_id: str | None = None,
    leaf: str | Path | None = None,
    ensure: bool = False,
) -> WorkspacePath:
    """Resolve a managed workspace directory.

    Business code should call this function or ``ensure_workspace_dir`` instead
    of reading ``apps/workspace/conf/*.json`` directly.
    """
    clean_owner = _safe_segment(owner, context="owner")
    payload = path_config()
    buckets = _object_section(payload, "buckets")
    defaults = _object_section(payload, "owner_defaults")
    owner_default = defaults.get(clean_owner, {})
    if owner_default is None:
        owner_default = {}
    if not isinstance(owner_default, dict):
        raise WorkspacePathError(f"owner_defaults.{clean_owner} must be an object")
    bucket_name = (bucket or owner_default.get("bucket") or "").strip()
    if not bucket_name:
        raise WorkspacePathError(f"workspace bucket is required for owner {clean_owner}")
    bucket_rule = buckets.get(bucket_name)
    if not isinstance(bucket_rule, dict):
        raise WorkspacePathError(f"unknown workspace bucket: {bucket_name}")

    base, scope, resolved_project_id, project_source = _resolve_bucket_base(
        clean_owner,
        bucket_name,
        bucket_rule,
        project_id=project_id,
        require_project=bool(owner_default.get("project_required") or bucket_rule.get("scope") == "project"),
    )
    path = base
    if bucket_rule.get("owner_segment", False):
        from apps.workspace.skill_identity import data_namespace
        path = path / data_namespace(clean_owner)
    if leaf not in (None, ""):
        path = path / _safe_relative(leaf, context="leaf")
    if "max_depth" in bucket_rule:
        path = runs_layout.ensure_max_depth(path)
    if ensure:
        path.mkdir(parents=True, exist_ok=True)
    return WorkspacePath(
        owner=clean_owner,
        bucket=bucket_name,
        scope=scope,
        path=path,
        project_id=resolved_project_id,
        project_source=project_source,
        ensured=ensure,
    )


def ensure_workspace_dir(
    owner: str,
    *,
    bucket: str | None = None,
    project_id: str | None = None,
    leaf: str | Path | None = None,
) -> Path:
    return resolve_workspace_dir(owner, bucket=bucket, project_id=project_id, leaf=leaf, ensure=True).path


def _iter_python_files(roots: list[str]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        base = resolve_wb_path(root)
        if not base.exists():
            continue
        for path in base.rglob("*.py"):
            rel = path.relative_to(WB_ROOT)
            if any(part in {"__pycache__", ".venv", "node_modules"} for part in rel.parts):
                continue
            if "tests" in rel.parts:
                continue
            out.append(path)
    return sorted(out)


def _direct_create_counts() -> dict[str, int]:
    config = lint_config()
    roots = _string_list(config, "scan_roots", config_path=LINT_CONFIG)
    files: dict[str, int] = {}
    for path in _iter_python_files(roots):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="utf-8", errors="ignore")
        count = len(DIRECT_CREATE_PATTERN.findall(text))
        if count:
            files[display_path(path)] = count
    return files


def lint_payload() -> dict[str, Any]:
    config = lint_config()
    allowed_rows = config.get("unlimited_direct_create_files", [])
    if not isinstance(allowed_rows, list):
        raise WorkspacePathError(f"{display_path(LINT_CONFIG)}: unlimited_direct_create_files must be a list")
    allowed: set[str] = set()
    for index, row in enumerate(allowed_rows):
        if not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"].strip():
            raise WorkspacePathError(f"{display_path(LINT_CONFIG)}: unlimited_direct_create_files[{index}].path is required")
        allowed.add(row["path"].strip())
    limited = set(_string_list(config, "limited_direct_create_files", config_path=LINT_CONFIG))
    limit_raw = config.get("direct_create_limits", {})
    if not isinstance(limit_raw, dict):
        raise WorkspacePathError(f"{display_path(LINT_CONFIG)}: direct_create_limits must be an object")
    limits: dict[str, int] = {}
    for path, count in limit_raw.items():
        if not isinstance(path, str) or not path.strip() or not isinstance(count, int) or count < 0:
            raise WorkspacePathError(f"{display_path(LINT_CONFIG)}: direct_create_limits must map path to non-negative integer")
        limits[path.strip()] = count
    direct_counts = _direct_create_counts()
    direct = set(direct_counts)
    unexpected = sorted(direct - allowed - limited)
    stale_allowed = sorted((allowed | limited) - direct)
    limited_hits = sorted(direct & limited)
    missing_limits = sorted(path for path in limited_hits if path not in limits)
    limit_exceeded = sorted(
        {
            path: {
                "limit": limits[path],
                "actual": direct_counts[path],
            }
            for path in limited_hits
            if path in limits and direct_counts[path] > limits[path]
        }.items()
    )
    below_limit = sorted(
        {
            path: {
                "limit": limits[path],
                "actual": direct_counts[path],
            }
            for path in limited_hits
            if path in limits and direct_counts[path] < limits[path]
        }.items()
    )
    errors = list(unexpected)
    errors.extend(missing_limits)
    errors.extend(f"{path}: limit {detail['limit']}, actual {detail['actual']}" for path, detail in limit_exceeded)
    return {
        "ok": not errors,
        "config": display_path(LINT_CONFIG),
        "direct_create_file_count": len(direct),
        "allowed_count": len(direct & allowed),
        "limited_count": len(limited_hits),
        "unexpected": unexpected,
        "limited": limited_hits,
        "missing_limits": missing_limits,
        "limit_exceeded": [{"path": path, **detail} for path, detail in limit_exceeded],
        "below_limit": [{"path": path, **detail} for path, detail in below_limit],
        "stale_allowlist": stale_allowed,
        "errors": errors,
    }


def doctor_payload() -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        payload = path_config()
        buckets = _object_section(payload, "buckets")
        defaults = _object_section(payload, "owner_defaults")
        if not buckets:
            errors.append("buckets must not be empty")
        for name, bucket in buckets.items():
            if not isinstance(bucket, dict):
                errors.append(f"bucket {name}: must be object")
                continue
            try:
                _resolve_bucket_base("api", str(name), bucket, project_id=project_scope.project_ids()[0], require_project=False)
            except Exception as exc:  # noqa: BLE001 - collect all config issues.
                errors.append(str(exc))
        for owner, rule in defaults.items():
            if not isinstance(rule, dict):
                errors.append(f"owner_defaults.{owner}: must be object")
                continue
            bucket = rule.get("bucket")
            if not isinstance(bucket, str) or bucket not in buckets:
                errors.append(f"owner_defaults.{owner}: unknown bucket {bucket!r}")
                continue
            try:
                sample_project = project_scope.project_ids()[0] if rule.get("project_required") else None
                resolve_workspace_dir(str(owner), project_id=sample_project)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"owner_defaults.{owner}: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(str(exc))

    try:
        lint = lint_payload()
        errors.extend(f"lint: {item}" for item in lint["errors"])
    except Exception as exc:  # noqa: BLE001
        lint = {"ok": False, "errors": [str(exc)]}
        errors.append(f"lint: {exc}")

    return {
        "ok": not errors,
        "config": display_path(PATHS_CONFIG),
        "lint_config": display_path(LINT_CONFIG),
        "errors": errors,
        "warnings": warnings,
        "lint": lint,
    }


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _cmd_doctor(args: argparse.Namespace) -> int:
    payload = doctor_payload()
    if args.json:
        _print_json(payload)
    else:
        print(f"config: {payload['config']}")
        for warning in payload["warnings"]:
            print(f"WARN: {warning}")
        for error in payload["errors"]:
            print(f"ERROR: {error}")
        if payload["ok"]:
            print("ok")
    return 0 if payload["ok"] else 1


def _cmd_resolve(args: argparse.Namespace) -> int:
    try:
        result = resolve_workspace_dir(
            args.owner,
            bucket=args.bucket,
            project_id=args.project,
            leaf=args.leaf,
            ensure=args.ensure,
        )
    except (WorkspacePathError, project_scope.ProjectScopeError, fact_owner.FactOwnerError) as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    payload = {"ok": True, **result.as_dict()}
    if args.json:
        _print_json(payload)
    else:
        print(payload["path"])
    return 0


def _cmd_lint(args: argparse.Namespace) -> int:
    try:
        payload = lint_payload()
    except WorkspacePathError as exc:
        payload = {"ok": False, "errors": [str(exc)]}
    if args.json:
        _print_json(payload)
    else:
        print(f"direct mkdir files: {payload.get('direct_create_file_count', 0)}")
        print(f"limited files: {payload.get('limited_count', 0)}")
        for item in payload.get("unexpected", []):
            print(f"ERROR: {item}")
    return 0 if payload.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve and lint managed workspace paths.")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Validate workspace path config and direct-create lint.")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=_cmd_doctor)

    resolve = sub.add_parser("resolve", help="Resolve a workspace directory.")
    resolve.add_argument("--owner", required=True)
    resolve.add_argument("--bucket")
    resolve.add_argument("--project")
    resolve.add_argument("--leaf")
    resolve.add_argument("--ensure", action="store_true")
    resolve.add_argument("--json", action="store_true")
    resolve.set_defaults(func=_cmd_resolve)

    lint = sub.add_parser("lint", help="Detect direct directory creation outside workspace APIs.")
    lint.add_argument("--json", action="store_true")
    lint.set_defaults(func=_cmd_lint)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
