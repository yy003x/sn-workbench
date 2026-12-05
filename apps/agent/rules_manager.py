"""Manage repository and project-scoped Workbench rule files."""
from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
import json
import os
import re
import sys
import tempfile
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from apps.workspace import fact_owner, project_scope, run_journal
from apps.workspace.paths import WB_ROOT
from apps.workspace.yaml_lite import load_yaml as load_yaml_lite

try:
    import yaml
except ImportError:  # pragma: no cover - validate.sh installs PyYAML.
    yaml = None  # type: ignore[assignment]


ROOT = WB_ROOT
RULE_SUFFIXES = {".md", ".json", ".yaml", ".yml"}
MAX_RULE_BYTES = 2 * 1024 * 1024
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:sk|rk|ghp|glpat)-[A-Za-z0-9_-]{16,}\b", re.IGNORECASE),
)


class RulesManagerError(ValueError):
    """Rule selection, validation, or mutation failed."""


@dataclass(frozen=True)
class RuleRecord:
    id: str
    scope: str
    project_id: str | None
    relative_path: str
    path: str
    format: str
    bytes: int


@dataclass(frozen=True)
class RuleLocation:
    scope: str
    project_id: str | None
    root: Path


def _display(path: Path, *, root: Path = ROOT) -> str:
    try:
        return path.resolve(strict=False).relative_to(root.resolve(strict=False)).as_posix()
    except ValueError:
        return str(path.resolve(strict=False))


def _safe_rule_path(value: str, *, context: str) -> Path:
    raw_value = value.strip()
    raw = Path(raw_value)
    if not raw_value:
        raise RulesManagerError(f"{context}: rule path must be non-empty")
    if raw.is_absolute() or any(part in {"", ".", ".."} for part in raw.parts):
        raise RulesManagerError(f"{context}: rule path must be a safe relative path")
    if raw.suffix.lower() not in RULE_SUFFIXES:
        allowed = ", ".join(sorted(RULE_SUFFIXES))
        raise RulesManagerError(f"{context}: unsupported rule suffix; expected one of {allowed}")
    return raw


def _parse_rule(path: Path, text: str) -> None:
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            raise RulesManagerError(f"{path.name}: invalid JSON: {exc}") from exc
    elif suffix in {".yaml", ".yml"}:
        try:
            if yaml is not None:
                yaml.safe_load(text)
            else:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=path.suffix) as probe:
                    probe.write(text)
                    probe.flush()
                    load_yaml_lite(probe.name)
        except Exception as exc:  # noqa: BLE001 - parsers expose several exception types.
            raise RulesManagerError(f"{path.name}: invalid YAML: {exc}") from exc


def _validate_rule_content(path: Path, raw: bytes) -> list[str]:
    errors: list[str] = []
    if len(raw) > MAX_RULE_BYTES:
        return [f"rule exceeds {MAX_RULE_BYTES} bytes"]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ["rule must be UTF-8 text"]
    if not text.strip():
        errors.append("rule must not be empty")
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            errors.append("rule appears to contain a secret or private key")
            break
    try:
        _parse_rule(path, text)
    except RulesManagerError as exc:
        errors.append(str(exc))
    return errors


class RulesManager:
    """Rule operations with injectable roots for deterministic tests."""

    def __init__(
        self,
        *,
        root: Path = ROOT,
        repo_rules_root: Path | None = None,
        project_rule_roots: dict[str, Path] | None = None,
    ) -> None:
        self.root = Path(root).resolve(strict=False)
        self.repo_rules_root = (repo_rules_root or (self.root / "rules")).resolve(strict=False)
        self._project_rule_roots = (
            {key: Path(value).resolve(strict=False) for key, value in project_rule_roots.items()}
            if project_rule_roots is not None
            else None
        )

    def project_rule_roots(self) -> dict[str, Path]:
        if self._project_rule_roots is not None:
            return dict(self._project_rule_roots)
        return {item.id: item.rules_root for item in project_scope.projects().values()}

    def locations(self, *, scope: str = "all", project_id: str | None = None) -> list[RuleLocation]:
        if scope not in {"all", "repo", "project"}:
            raise RulesManagerError(f"unsupported scope: {scope}")
        if scope == "repo" and project_id:
            raise RulesManagerError("--project cannot be combined with --scope repo")
        rows: list[RuleLocation] = []
        if scope in {"all", "repo"}:
            rows.append(RuleLocation(scope="repo", project_id=None, root=self.repo_rules_root))
        if scope in {"all", "project"}:
            projects = self.project_rule_roots()
            if project_id:
                if project_id not in projects:
                    raise RulesManagerError(f"unknown project: {project_id}")
                projects = {project_id: projects[project_id]}
            rows.extend(
                RuleLocation(scope="project", project_id=key, root=value)
                for key, value in sorted(projects.items())
            )
        return rows

    def _record(self, location: RuleLocation, path: Path) -> RuleRecord:
        relative = path.relative_to(location.root).as_posix()
        prefix = "repo" if location.scope == "repo" else f"project:{location.project_id}"
        return RuleRecord(
            id=f"{prefix}:{relative}",
            scope=location.scope,
            project_id=location.project_id,
            relative_path=relative,
            path=_display(path, root=self.root),
            format=path.suffix.lower().lstrip("."),
            bytes=path.stat().st_size,
        )

    @business_entry("sn-rules", "list")
    def list_rules(self, *, scope: str = "all", project_id: str | None = None) -> list[RuleRecord]:
        records: list[RuleRecord] = []
        for location in self.locations(scope=scope, project_id=project_id):
            if not location.root.exists():
                continue
            for path in sorted(location.root.rglob("*")):
                if path.is_file() and not path.is_symlink() and path.suffix.lower() in RULE_SUFFIXES:
                    records.append(self._record(location, path))
        return records

    @business_entry("sn-rules", "resolve")
    def resolve(
        self,
        value: str,
        *,
        scope: str = "all",
        project_id: str | None = None,
        allow_root: bool = False,
    ) -> tuple[RuleLocation, Path]:
        raw = value.strip()
        if not raw:
            raise RulesManagerError("rule path must be non-empty")
        matches: list[tuple[RuleLocation, Path]] = []
        candidate = Path(raw)
        for location in self.locations(scope=scope, project_id=project_id):
            root = location.root.resolve(strict=False)
            if candidate.is_absolute():
                path = candidate.resolve(strict=False)
            else:
                normalized = raw
                if normalized.startswith("repo:") and location.scope != "repo":
                    continue
                if normalized.startswith("project:"):
                    parts = normalized.split(":", 2)
                    if len(parts) != 3 or location.scope != "project" or parts[1] != location.project_id:
                        continue
                root_aliases = {".", "rules", _display(root, root=self.root)}
                if allow_root and normalized in root_aliases:
                    path = root
                    matches.append((location, path))
                    continue
                prefixes = ["repo:"] if location.scope == "repo" else [f"project:{location.project_id}:"]
                for prefix in prefixes:
                    if normalized.startswith(prefix):
                        normalized = normalized[len(prefix) :]
                        break
                path = (root / normalized).resolve(strict=False)
            try:
                path.relative_to(root)
            except ValueError:
                continue
            if path == root and allow_root:
                matches.append((location, path))
            elif path.is_file() and not path.is_symlink():
                matches.append((location, path))
        unique = {(item[0].scope, item[0].project_id, item[1]): item for item in matches}
        matches = list(unique.values())
        if not matches:
            raise RulesManagerError(f"rule not found: {value}")
        if len(matches) > 1:
            choices = ", ".join(
                f"{item[0].scope}:{item[0].project_id or 'repo'}:{_display(item[1], root=item[0].root)}"
                for item in matches
            )
            raise RulesManagerError(f"rule is ambiguous; select --scope/--project: {choices}")
        return matches[0]

    def check(self, *, scope: str = "all", project_id: str | None = None) -> dict[str, Any]:
        errors: list[str] = []
        warnings: list[str] = []
        locations = self.locations(scope=scope, project_id=project_id)
        for location in locations:
            if not location.root.exists():
                warnings.append(f"missing optional rules directory: {_display(location.root, root=self.root)}")
                continue
            if location.root.is_symlink():
                errors.append(f"rules root must not be a symlink: {_display(location.root, root=self.root)}")
                continue
            for path in sorted(location.root.rglob("*")):
                if path.is_symlink():
                    errors.append(f"rule symlink is not allowed: {_display(path, root=self.root)}")
                    continue
                if not path.is_file():
                    continue
                if path.suffix.lower() not in RULE_SUFFIXES:
                    warnings.append(f"ignored unsupported rule file: {_display(path, root=self.root)}")
                    continue
                for error in _validate_rule_content(path, path.read_bytes()):
                    errors.append(f"{_display(path, root=self.root)}: {error}")
        records = self.list_rules(scope=scope, project_id=project_id)
        return {
            "ok": not errors,
            "scope": scope,
            "project_id": project_id,
            "location_count": len(locations),
            "rule_count": len(records),
            "rules": [asdict(item) for item in records],
            "errors": errors,
            "warnings": warnings,
        }

    def _write_location(self, *, scope: str, project_id: str | None) -> RuleLocation:
        if scope not in {"repo", "project"}:
            raise RulesManagerError("write commands require --scope repo or --scope project")
        locations = self.locations(scope=scope, project_id=project_id)
        if len(locations) != 1:
            raise RulesManagerError("project writes require an explicit --project")
        return locations[0]

    @business_entry("sn-rules", "apply")
    def apply(
        self,
        *,
        source: Path,
        target: str | None,
        scope: str,
        project_id: str | None,
        replace: bool = False,
    ) -> RuleRecord:
        source_path = Path(source).expanduser().resolve(strict=False)
        if not source_path.is_file() or source_path.is_symlink():
            raise RulesManagerError(f"source must be a regular file: {source}")
        relative = _safe_rule_path(target or source_path.name, context="apply")
        location = self._write_location(scope=scope, project_id=project_id)
        destination = (location.root / relative).resolve(strict=False)
        try:
            destination.relative_to(location.root.resolve(strict=False))
        except ValueError as exc:
            raise RulesManagerError("target escapes rules root") from exc
        if destination.exists() and not replace:
            raise RulesManagerError(f"target already exists; pass --replace: {_display(destination, root=self.root)}")
        raw = source_path.read_bytes()
        errors = _validate_rule_content(destination, raw)
        if errors:
            raise RulesManagerError("; ".join(errors))

        journal = run_journal.begin_run(
            skill="sn-rules",
            manager="sn-rules",
            project_id=location.project_id,
            scope_project_id=None,
            trigger="apply",
            root=self.root,
        )
        existed = destination.exists()
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            temp = destination.parent / f".{destination.name}.wb-rules-{uuid.uuid4().hex}.tmp"
            temp.write_bytes(raw)
            os.replace(temp, destination)
            journal.record_write(destination, action="update" if existed else "write")
            journal.finish("success", summary=f"applied {_display(destination, root=self.root)}")
        except Exception:
            journal.finish("failed", summary=f"failed applying {_display(destination, root=self.root)}")
            raise
        return self._record(location, destination)

    @business_entry("sn-rules", "remove")
    def remove(self, *, rule: str, scope: str, project_id: str | None) -> RuleRecord:
        location = self._write_location(scope=scope, project_id=project_id)
        resolved_location, path = self.resolve(rule, scope=scope, project_id=project_id)
        if resolved_location != location:
            raise RulesManagerError("resolved rule does not belong to selected write scope")
        record = self._record(location, path)
        journal = run_journal.begin_run(
            skill="sn-rules",
            manager="sn-rules",
            project_id=location.project_id,
            scope_project_id=None,
            trigger="remove",
            root=self.root,
        )
        try:
            journal.record_event(action="delete", target=path)
            path.unlink()
            journal.finish("success", summary=f"removed {record.path}")
        except Exception:
            journal.finish("failed", summary=f"failed removing {record.path}")
            raise
        return record


def _print(payload: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if isinstance(payload, dict):
        print("OK" if payload.get("ok", True) else "FAILED")
        if "rule_count" in payload:
            print(f"rules: {payload['rule_count']}")
        for item in payload.get("errors", []):
            print(f"ERROR: {item}")
        for item in payload.get("warnings", []):
            print(f"WARN: {item}")
        return
    for item in payload:
        print(f"{item['id']}\t{item['path']}")


def _selection(args: argparse.Namespace) -> tuple[str, str | None]:
    scope = args.scope
    project_id = getattr(args, "project", None)
    if project_id and scope == "all":
        scope = "project"
    return scope, project_id


def _require_write_gate(args: argparse.Namespace, token: str) -> None:
    if not args.allow_write or args.confirm != token:
        raise RulesManagerError(f"write blocked; pass --allow-write --confirm {token}")


def _cmd_status(manager: RulesManager, args: argparse.Namespace) -> int:
    scope, project_id = _selection(args)
    payload = manager.check(scope=scope, project_id=project_id)
    _print(payload, as_json=args.json)
    return 0 if payload["ok"] else 1


def _cmd_list(manager: RulesManager, args: argparse.Namespace) -> int:
    scope, project_id = _selection(args)
    payload = [asdict(item) for item in manager.list_rules(scope=scope, project_id=project_id)]
    _print({"ok": True, "rules": payload, "rule_count": len(payload)} if args.json else payload, as_json=args.json)
    return 0


def _cmd_show(manager: RulesManager, args: argparse.Namespace) -> int:
    scope, project_id = _selection(args)
    location, path = manager.resolve(args.rule, scope=scope, project_id=project_id)
    if args.json:
        record = asdict(manager._record(location, path))
        record["content"] = path.read_text(encoding="utf-8")
        _print({"ok": True, "rule": record}, as_json=True)
    else:
        sys.stdout.write(path.read_text(encoding="utf-8"))
    return 0


def _cmd_resolve(manager: RulesManager, args: argparse.Namespace) -> int:
    scope, project_id = _selection(args)
    value = args.path or args.rule
    location, path = manager.resolve(value, scope=scope, project_id=project_id, allow_root=True)
    payload = {
        "ok": True,
        "scope": location.scope,
        "project_id": location.project_id,
        "path": _display(path, root=manager.root),
        "rules_root": _display(location.root, root=manager.root),
    }
    _print(payload, as_json=args.json)
    return 0


def _cmd_doctor(manager: RulesManager, args: argparse.Namespace) -> int:
    scope, project_id = _selection(args)
    payload = manager.check(scope=scope, project_id=project_id)
    if manager.root == ROOT.resolve(strict=False):
        owner = fact_owner.doctor_payload()
        payload["fact_owner_ok"] = bool(owner.get("ok"))
        if not owner.get("ok"):
            payload["errors"].extend(f"fact-owner: {item}" for item in owner.get("errors", []))
            payload["ok"] = False
    _print(payload, as_json=args.json)
    return 0 if payload["ok"] else 1


def _cmd_apply(manager: RulesManager, args: argparse.Namespace) -> int:
    _require_write_gate(args, "APPLY")
    record = manager.apply(
        source=Path(args.source),
        target=args.target,
        scope=args.scope,
        project_id=args.project,
        replace=args.replace,
    )
    _print({"ok": True, "rule": asdict(record)}, as_json=args.json)
    return 0


def _cmd_remove(manager: RulesManager, args: argparse.Namespace) -> int:
    _require_write_gate(args, "REMOVE")
    record = manager.remove(rule=args.rule, scope=args.scope, project_id=args.project)
    _print({"ok": True, "removed": asdict(record)}, as_json=args.json)
    return 0


def _add_read_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--scope", choices=("all", "repo", "project"), default="all")
    parser.add_argument("--project")
    parser.add_argument("--json", action="store_true")


def _add_write_scope(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--scope", choices=("repo", "project"), required=True)
    parser.add_argument("--project")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--json", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage repository and project Workbench rules.")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("status", "check", "doctor"):
        item = sub.add_parser(name, help=f"{name} rule sources without modifying them.")
        _add_read_scope(item)
        item.set_defaults(handler=_cmd_doctor if name == "doctor" else _cmd_status)

    list_cmd = sub.add_parser("list", help="List canonical rule files.")
    _add_read_scope(list_cmd)
    list_cmd.set_defaults(handler=_cmd_list)

    show = sub.add_parser("show", help="Print one rule file.")
    show.add_argument("rule")
    _add_read_scope(show)
    show.set_defaults(handler=_cmd_show)

    resolve = sub.add_parser("resolve", help="Resolve a rule path and owning scope.")
    resolve.add_argument("rule", nargs="?", default="")
    resolve.add_argument("--path")
    _add_read_scope(resolve)
    resolve.set_defaults(handler=_cmd_resolve)

    apply_cmd = sub.add_parser("apply", help="Validate and atomically install one rule file.")
    apply_cmd.add_argument("--source", required=True)
    apply_cmd.add_argument("--target")
    apply_cmd.add_argument("--replace", action="store_true")
    _add_write_scope(apply_cmd)
    apply_cmd.set_defaults(handler=_cmd_apply)

    remove = sub.add_parser("remove", help="Remove one exact rule file.")
    remove.add_argument("rule")
    _add_write_scope(remove)
    remove.set_defaults(handler=_cmd_remove)
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    actual_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(actual_argv or ["status"])
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-rules", args)
    if args.command == "resolve" and not (args.rule or args.path):
        parser.error("resolve requires RULE or --path")
    try:
        return args.handler(RulesManager(), args)
    except (RulesManagerError, project_scope.ProjectScopeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
