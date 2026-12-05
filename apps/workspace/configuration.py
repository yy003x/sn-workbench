from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from apps.workspace.paths import WB_ROOT, agent_python_cmd, display_path
from apps.workspace.config_layers import ConfigLayerError, load_document


CATALOG_PATH = WB_ROOT / "apps" / "workspace" / "conf" / "environment.yaml"
ROOT_DOTENV_PATH = WB_ROOT / ".env"
ROOT_DOTENV_EXAMPLE_PATH = WB_ROOT / ".env.example"

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BOOL_VALUES = {"1", "0", "true", "false", "yes", "no", "on", "off"}
_DIRECT_SECRET_KEYS = {
    "access_key",
    "access_token",
    "api_key",
    "app_secret",
    "authorization",
    "client_secret",
    "cookie",
    "password",
    "private_key",
    "refresh_token",
    "secret",
    "tenant_access_token",
    "token",
    "user_access_token",
    "webhook_url",
}
_DIRECT_IDENTIFIER_KEYS = {
    "app_id",
    "bot_app_id",
    "calendar_id",
    "chat_id",
    "node_token",
    "open_id",
    "root_token",
    "space_id",
    "wiki_node",
}
_PLACEHOLDER_PREFIXES = ("<", "${", "REPLACE_", "EXAMPLE_")


@dataclass(frozen=True)
class DotenvEntry:
    name: str
    raw_value: str
    line_number: int


def _issue(level: str, path: str, message: str) -> dict[str, str]:
    return {"level": level, "path": path, "message": message}


def parse_dotenv(path: Path) -> tuple[dict[str, DotenvEntry], list[dict[str, str]]]:
    entries: dict[str, DotenvEntry] = {}
    issues: list[dict[str, str]] = []
    if not path.is_file():
        return entries, issues
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        name, separator, raw_value = line.partition("=")
        name = name.strip()
        if separator != "=" or not _ENV_NAME_RE.fullmatch(name):
            issues.append(_issue("error", f"{display_path(path)}:{line_number}", "invalid dotenv assignment"))
            continue
        if name in entries:
            issues.append(_issue("error", f"{display_path(path)}:{line_number}", f"duplicate env key: {name}"))
            continue
        entries[name] = DotenvEntry(name=name, raw_value=raw_value.strip(), line_number=line_number)
    return entries, issues


def load_environment_catalog(path: Path | None = None) -> dict[str, Any]:
    path = path or CATALOG_PATH
    payload = load_document(path)
    if not isinstance(payload, dict):
        raise ValueError("environment catalog root must be an object")
    return payload


def catalog_variables(payload: dict[str, Any]) -> list[dict[str, Any]]:
    variables: list[dict[str, Any]] = []
    for group in payload.get("groups", []):
        if not isinstance(group, dict):
            continue
        for item in group.get("variables", []):
            if isinstance(item, dict):
                variables.append(item)
    return variables


def _validate_catalog(payload: dict[str, Any]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if payload.get("schema_version") != 1:
        issues.append(_issue("error", display_path(CATALOG_PATH), "schema_version must be 1"))
    groups = payload.get("groups")
    if not isinstance(groups, list) or not groups:
        return [*issues, _issue("error", display_path(CATALOG_PATH), "groups must be a non-empty array")]
    group_ids: set[str] = set()
    names: set[str] = set()
    for group_index, group in enumerate(groups):
        path = f"{display_path(CATALOG_PATH)}:groups[{group_index}]"
        if not isinstance(group, dict):
            issues.append(_issue("error", path, "group must be an object"))
            continue
        group_id = str(group.get("id") or "").strip()
        if not group_id or group_id in group_ids:
            issues.append(_issue("error", path, "group id must be non-empty and unique"))
        group_ids.add(group_id)
        if not str(group.get("title") or "").strip():
            issues.append(_issue("error", path, "group title is required"))
        variables = group.get("variables")
        if not isinstance(variables, list) or not variables:
            issues.append(_issue("error", path, "group variables must be a non-empty array"))
            continue
        for variable_index, variable in enumerate(variables):
            variable_path = f"{path}.variables[{variable_index}]"
            if not isinstance(variable, dict):
                issues.append(_issue("error", variable_path, "variable must be an object"))
                continue
            name = str(variable.get("name") or "").strip()
            if not _ENV_NAME_RE.fullmatch(name) or name in names:
                issues.append(_issue("error", variable_path, "variable name must be valid and unique"))
            names.add(name)
            if variable.get("type") not in {"boolean", "csv", "enum", "integer", "number", "secret", "string"}:
                issues.append(_issue("error", variable_path, "unsupported variable type"))
            if not str(variable.get("description") or "").strip():
                issues.append(_issue("error", variable_path, "Chinese description is required"))
            if not isinstance(variable.get("sensitive"), bool):
                issues.append(_issue("error", variable_path, "sensitive must be boolean"))
    return issues


def _unquote(raw_value: str) -> str:
    value = raw_value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _validate_typed_value(variable: dict[str, Any], entry: DotenvEntry, *, path: Path) -> list[dict[str, str]]:
    value = _unquote(entry.raw_value)
    if not value:
        return []
    kind = variable.get("type")
    location = f"{display_path(path)}:{entry.line_number}"
    try:
        if kind == "integer":
            int(value)
        elif kind == "number":
            float(value)
        elif kind == "boolean" and value.lower() not in _BOOL_VALUES:
            raise ValueError
        elif kind == "enum" and value not in variable.get("allowed", []):
            raise ValueError
    except (TypeError, ValueError):
        return [_issue("error", location, f"invalid {kind} value for {entry.name}")]
    return []


def _validate_dotenv_contract(payload: dict[str, Any]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    variables = catalog_variables(payload)
    expected = [str(item.get("name") or "") for item in variables]
    expected_set = set(expected)
    example, example_issues = parse_dotenv(ROOT_DOTENV_EXAMPLE_PATH)
    local, local_issues = parse_dotenv(ROOT_DOTENV_PATH)
    issues.extend(example_issues)
    issues.extend(local_issues)

    example_names = list(example)
    if example_names != expected:
        missing = [name for name in expected if name not in example]
        extra = [name for name in example if name not in expected_set]
        if missing:
            issues.append(_issue("error", display_path(ROOT_DOTENV_EXAMPLE_PATH), f"missing catalog keys: {missing}"))
        if extra:
            issues.append(_issue("error", display_path(ROOT_DOTENV_EXAMPLE_PATH), f"unknown keys: {extra}"))
        if not missing and not extra:
            issues.append(_issue("error", display_path(ROOT_DOTENV_EXAMPLE_PATH), "env keys do not follow catalog order"))

    variable_map = {str(item.get("name") or ""): item for item in variables}
    for name, entry in example.items():
        variable = variable_map.get(name)
        if variable:
            issues.extend(_validate_typed_value(variable, entry, path=ROOT_DOTENV_EXAMPLE_PATH))
    for name, entry in local.items():
        variable = variable_map.get(name)
        if variable:
            issues.extend(_validate_typed_value(variable, entry, path=ROOT_DOTENV_PATH))
        else:
            issues.append(_issue("warning", f"{display_path(ROOT_DOTENV_PATH)}:{entry.line_number}", f"unregistered env key: {name}"))
    return issues


def _tracked_json_files() -> list[Path]:
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.json"],
        cwd=WB_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git ls-files failed")
    paths = [WB_ROOT / line for line in proc.stdout.splitlines() if line.strip()]
    return [path for path in paths if path.is_file()]


def _tracked_yaml_files() -> list[Path]:
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.yaml", "*.yml"],
        cwd=WB_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "git ls-files failed")
    paths = [WB_ROOT / line for line in proc.stdout.splitlines() if line.strip()]
    return [path for path in paths if path.is_file()]


def _is_placeholder(value: str) -> bool:
    return not value or value.startswith(_PLACEHOLDER_PREFIXES)


def _walk_tracked_config(value: Any, *, file: Path, path: str = "$") -> Iterable[dict[str, str]]:
    if isinstance(value, dict):
        for key, item in value.items():
            item_path = f"{path}.{key}"
            normalized = key.lower()
            if isinstance(item, str) and item.strip() and not _is_placeholder(item.strip()):
                if normalized in _DIRECT_SECRET_KEYS:
                    yield _issue("error", f"{display_path(file)}:{item_path}", "tracked config contains a direct secret value")
                if normalized in _DIRECT_IDENTIFIER_KEYS:
                    yield _issue("error", f"{display_path(file)}:{item_path}", "tracked config contains a direct external identifier")
                if item.startswith(("ou_", "oc_")):
                    yield _issue("error", f"{display_path(file)}:{item_path}", "tracked config contains a direct Lark identifier")
            yield from _walk_tracked_config(item, file=file, path=item_path)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_tracked_config(item, file=file, path=f"{path}[{index}]")


def _validate_tracked_configs() -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    for path in _tracked_json_files():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            issues.append(_issue("error", display_path(path), f"invalid JSON: {exc}"))
            continue
        issues.extend(_walk_tracked_config(payload, file=path))
    for path in _tracked_yaml_files():
        try:
            payload = load_document(path)
        except ConfigLayerError as exc:
            issues.append(_issue("error", display_path(path), str(exc)))
            continue
        issues.extend(_walk_tracked_config(payload, file=path))
    return issues


def _validate_human_yaml_comment(path: Path) -> dict[str, str] | None:
    """Require the purpose comment that makes tracked YAML discoverable to humans."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return _issue("error", display_path(path), f"cannot read human YAML comment: {exc}")
    first_meaningful = next((line.strip() for line in lines if line.strip()), "")
    if first_meaningful.startswith("# 用途："):
        return None
    return _issue(
        "error",
        display_path(path),
        "human YAML must start with '# 用途：' to explain its configuration purpose",
    )


def _validate_layer_layout(root: Path = WB_ROOT) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    legacy_root = root / "config"
    if legacy_root.exists():
        issues.append(_issue("error", "config", "legacy root config directory is forbidden; use configs"))

    global_root = root / "configs"
    if not global_root.is_dir():
        issues.append(_issue("error", "configs", "global config directory is required"))
    else:
        nested = sorted(path for path in global_root.iterdir() if path.is_dir() and path.name not in {"projects", "local"})
        for path in nested:
            issues.append(_issue("error", display_path(path), "only configs/projects and configs/local directories are allowed"))
        for path in sorted(global_root.glob("*")):
            if not path.is_file():
                continue
            if path.name.startswith("local."):
                issues.append(_issue("error", display_path(path), "global local config is forbidden"))
            if path.suffix == ".toml":
                issues.append(_issue("error", display_path(path), "TOML is not used for Workbench runtime config"))
            if path.name != "README.md" and path.suffix not in {".yaml", ".yml"}:
                issues.append(_issue("error", display_path(path), "human config must use YAML"))

        for path in sorted(global_root.rglob("*.y*ml")):
            if "local" in path.relative_to(global_root).parts:
                continue
            comment_issue = _validate_human_yaml_comment(path)
            if comment_issue:
                issues.append(comment_issue)
            try:
                payload = load_document(path)
            except ConfigLayerError:
                continue
            # ``configs/skills.yaml`` is the single versioned Workbench Skill
            # control plane. Other human YAML remains intentionally unversioned.
            allows_schema_version = path.relative_to(root) == Path("configs/skills.yaml")
            if (
                isinstance(payload, dict)
                and "schema_version" in payload
                and not allows_schema_version
            ):
                issues.append(
                    _issue(
                        "error",
                        display_path(path),
                        "human YAML must not declare schema_version; versioned contracts belong under apps/*/conf",
                    )
                )

    projects_root = global_root / "projects"
    if not projects_root.is_dir():
        issues.append(_issue("error", display_path(projects_root), "project config directory is required"))
    else:
        for path in sorted(projects_root.iterdir()):
            if not path.is_file() or path.suffix not in {".yaml", ".yml"}:
                issues.append(_issue("error", display_path(path), "project config must be a direct YAML file"))

    apps_root = root / "apps"
    for app_dir in sorted(path for path in apps_root.iterdir() if path.is_dir()):
        conf_root = app_dir / "conf"
        if not conf_root.is_dir():
            continue
        manifest_path = app_dir / "app.json"
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        expected = f"apps/{app_dir.name}/conf"
        if manifest.get("config_root") != expected:
            issues.append(_issue("error", display_path(manifest_path), f"config_root must be {expected}"))
    return issues


def doctor() -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    try:
        catalog = load_environment_catalog()
    except (OSError, ConfigLayerError, ValueError) as exc:
        issues.append(_issue("error", display_path(CATALOG_PATH), str(exc)))
        catalog = {}
    if catalog:
        issues.extend(_validate_catalog(catalog))
        issues.extend(_validate_dotenv_contract(catalog))
    issues.extend(_validate_tracked_configs())
    issues.extend(_validate_layer_layout())

    try:
        proc = subprocess.run(
            agent_python_cmd("kb-runtime", "validate-config"),
            cwd=str(WB_ROOT),
            text=True,
            capture_output=True,
            check=False,
            timeout=120,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip() or f"returncode={proc.returncode}"
            issues.append(_issue("error", "configs/knowledge", f"Knowledge config validation failed: {detail}"))
    except Exception as exc:  # pragma: no cover - doctor must report dependency failure
        issues.append(_issue("error", "configs/knowledge", f"Knowledge config validation failed: {exc}"))

    errors = [item for item in issues if item["level"] == "error"]
    warnings = [item for item in issues if item["level"] == "warning"]
    root_env, _ = parse_dotenv(ROOT_DOTENV_PATH)
    return {
        "ok": not errors,
        "catalog": display_path(CATALOG_PATH),
        "root_dotenv": {
            "path": display_path(ROOT_DOTENV_PATH),
            "exists": ROOT_DOTENV_PATH.is_file(),
            "key_count": len(root_env),
        },
        "tracked_json_count": len(_tracked_json_files()),
        "tracked_yaml_count": len(_tracked_yaml_files()),
        "errors": errors,
        "warnings": warnings,
    }


def normalize_root_dotenv(
    *,
    apply: bool = False,
    updates: dict[str, str] | None = None,
    replace_existing: bool = False,
) -> dict[str, Any]:
    catalog = load_environment_catalog()
    variables = catalog_variables(catalog)
    expected_names = [str(item["name"]) for item in variables]
    expected_set = set(expected_names)
    current, issues = parse_dotenv(ROOT_DOTENV_PATH)
    if any(item["level"] == "error" for item in issues):
        return {"ok": False, "applied": False, "errors": issues}

    requested_updates = {str(name): str(value) for name, value in (updates or {}).items()}
    unknown_updates = sorted(set(requested_updates) - expected_set)
    if unknown_updates:
        return {
            "ok": False,
            "applied": False,
            "errors": [_issue("error", display_path(CATALOG_PATH), f"updates contain unknown keys: {unknown_updates}")],
        }
    conflicts: list[str] = []
    effective_raw_values = {name: entry.raw_value for name, entry in current.items()}
    for name, value in requested_updates.items():
        existing = _unquote(effective_raw_values.get(name, ""))
        if existing and existing != value and not replace_existing:
            conflicts.append(name)
            continue
        if value:
            effective_raw_values[name] = value
    if conflicts:
        return {
            "ok": False,
            "applied": False,
            "errors": [_issue("error", display_path(ROOT_DOTENV_PATH), f"preserve-existing conflict for keys: {sorted(conflicts)}")],
        }

    output_lines = [
        "# Workbench 本机显式环境配置。",
        "# 只保存 Secret 和显式覆盖；支持字段与默认值见 .env.example。",
        "# 配置优先级：进程环境变量 > 根 .env > tracked JSON/YAML 默认值。",
    ]
    for group in catalog.get("groups", []):
        if not isinstance(group, dict):
            continue
        configured = [
            item
            for item in group.get("variables", [])
            if isinstance(item, dict)
            and str(item.get("name") or "") in effective_raw_values
        ]
        if not configured:
            continue
        output_lines.extend(
            [
                "",
                "##################",
                f"#   {str(group.get('title') or '').strip()}",
                "##################",
                "",
            ]
        )
        for index, variable in enumerate(configured):
            if index:
                output_lines.append("")
            name = str(variable["name"])
            output_lines.append(f"# {str(variable.get('description') or '').strip()}")
            output_lines.append(f"{name}={effective_raw_values[name]}")

    unknown = [entry for name, entry in current.items() if name not in expected_set]
    if unknown:
        output_lines.extend(["", "##################", "#   未登记兼容配置", "##################", ""])
        output_lines.extend(f"{entry.name}={entry.raw_value}" for entry in unknown)

    content = "\n".join(output_lines).rstrip() + "\n"
    replaced_names = set(requested_updates) if replace_existing else set()
    preserved = all(
        entry.name in replaced_names or f"{entry.name}={entry.raw_value}" in content
        for entry in current.values()
    )
    if not preserved:
        return {
            "ok": False,
            "applied": False,
            "errors": [_issue("error", display_path(ROOT_DOTENV_PATH), "normalization would lose an existing value")],
        }

    changed = not ROOT_DOTENV_PATH.is_file() or ROOT_DOTENV_PATH.read_text(encoding="utf-8") != content
    if apply and changed:
        fd, tmp_name = tempfile.mkstemp(dir=ROOT_DOTENV_PATH.parent, prefix=".env.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, ROOT_DOTENV_PATH)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
    return {
        "ok": True,
        "applied": bool(apply and changed),
        "changed": changed,
        "path": display_path(ROOT_DOTENV_PATH),
        "preserved_key_count": len(current),
        "catalog_key_count": len(expected_names),
        "unknown_key_count": len(unknown),
        "updated_key_count": len(requested_updates),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="检查 Workbench 配置分层、env 目录和敏感字段")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--normalize", action="store_true", help="按环境目录分组整理根 .env 的显式配置")
    parser.add_argument("--apply", action="store_true", help="与 --normalize 一起使用时写入；否则只预览")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.apply and not args.normalize:
        raise SystemExit("--apply requires --normalize")
    payload = normalize_root_dotenv(apply=args.apply) if args.normalize else doctor()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("OK" if payload.get("ok") else "FAIL")
        if args.normalize:
            print(
                f"dotenv={payload.get('path', display_path(ROOT_DOTENV_PATH))} "
                f"changed={payload.get('changed', False)} applied={payload.get('applied', False)}"
            )
        else:
            for issue in [*payload.get("errors", []), *payload.get("warnings", [])]:
                print(f"{issue['level'].upper()}: {issue['path']}: {issue['message']}")
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
