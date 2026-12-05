"""从 skill access 契约解析数据 owner，并加载固定 manager 元数据。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace import project_scope, skill_access, write_policy
from apps.workspace.config_store import load_machine_config
from apps.workspace.paths import WB_ROOT


ROOT = WB_ROOT
CONFIG = ROOT / "apps" / "workspace" / "conf" / "managers.yaml"


class FactOwnerError(ValueError):
    """manager 数据或 skill owner 配置非法。"""


@dataclass(frozen=True)
class ManagerRule:
    id: str
    python_owner: str
    entrypoint: str
    default_project_id: str | None
    readback_command: str


@dataclass(frozen=True)
class OwnerRule:
    id: str
    scope: str
    owner_id: str
    manager_id: str
    manager: ManagerRule
    allowed_producers: tuple[str, ...]
    projects: tuple[str, ...]
    targets: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class ResolvedOwner:
    rule: OwnerRule
    path: Path
    target: dict[str, str]
    project_id: str | None = None


def _display(path: Path) -> str:
    return project_scope.display_path(path)


def _required_str(raw: dict[str, Any], key: str, *, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise FactOwnerError(f"{context}: missing {key}")
    return value.strip()


def registry_payload() -> dict[str, Any]:
    try:
        payload = load_machine_config("managers").data
    except Exception as exc:  # noqa: BLE001 - 统一 manager 配置错误。
        raise FactOwnerError(f"invalid manager registry {_display(CONFIG)}: {exc}") from exc
    if payload.get("schema_version") != 1:
        raise FactOwnerError(f"{_display(CONFIG)}: schema_version must be 1")
    return payload


def _optional_project_id(raw: dict[str, Any], key: str, *, context: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise FactOwnerError(f"{context}: {key} must be a non-empty string")
    project_id = value.strip()
    try:
        project_scope.get_project(project_id)
    except project_scope.ProjectScopeError as exc:
        raise FactOwnerError(f"{context}: unknown {key}: {project_id}") from exc
    return project_id


def manager_rules() -> dict[str, ManagerRule]:
    raw_managers = registry_payload().get("managers")
    if not isinstance(raw_managers, dict) or not raw_managers:
        raise FactOwnerError(f"{_display(CONFIG)}: managers must be a non-empty object")
    out: dict[str, ManagerRule] = {}
    for manager_id, raw in raw_managers.items():
        if not isinstance(manager_id, str) or not manager_id.strip():
            raise FactOwnerError("manager id must be a non-empty string")
        if not isinstance(raw, dict):
            raise FactOwnerError(f"manager {manager_id}: must be an object")
        clean_id = manager_id.strip()
        out[clean_id] = ManagerRule(
            id=clean_id,
            python_owner=_required_str(raw, "python_owner", context=f"manager {clean_id}"),
            entrypoint=_required_str(raw, "entrypoint", context=f"manager {clean_id}"),
            default_project_id=_optional_project_id(
                raw,
                "default_project_id",
                context=f"manager {clean_id}",
            ),
            readback_command=_required_str(
                raw,
                "readback_command",
                context=f"manager {clean_id}",
            ),
        )
    return out


def manager_default_project_id(manager_id: str) -> str | None:
    managers = manager_rules()
    try:
        return managers[manager_id].default_project_id
    except KeyError as exc:
        raise FactOwnerError(f"unknown manager_id: {manager_id}") from exc


def resolve_manager_project(
    manager_id: str,
    explicit: str | None = None,
    *,
    allow_all: bool = False,
    require: bool = False,
    input_paths: list[str | Path] | None = None,
    use_cwd: bool = True,
    use_default: bool = True,
    producer_project: str | None = None,
    use_process_env: bool = True,
    use_dotenv: bool = True,
) -> str | None:
    return resolve_manager_project_detail(
        manager_id,
        explicit,
        allow_all=allow_all,
        require=require,
        input_paths=input_paths,
        use_cwd=use_cwd,
        use_default=use_default,
        producer_project=producer_project,
        use_process_env=use_process_env,
        use_dotenv=use_dotenv,
    ).project_id


def resolve_manager_project_detail(
    manager_id: str,
    explicit: str | None = None,
    *,
    allow_all: bool = False,
    require: bool = False,
    input_paths: list[str | Path] | None = None,
    use_cwd: bool = True,
    use_default: bool = True,
    producer_project: str | None = None,
    use_process_env: bool = True,
    use_dotenv: bool = True,
) -> project_scope.ProjectResolution:
    """按显式参数、manager 默认值和进程上下文解析 project id。"""
    raw = (explicit or "").strip()
    candidates: list[project_scope.ProjectResolutionCandidate | None] = []
    if raw:
        candidates.append(
            project_scope.project_resolution_candidate("explicit", raw, trusted=True)
        )
    elif project_scope.active_project_source() == "explicit":
        candidates.append(
            project_scope.project_resolution_candidate(
                "active.explicit",
                project_scope.active_project_id(),
                trusted=True,
            )
        )
    elif use_default:
        candidates.append(
            project_scope.project_resolution_candidate(
                "manager.default_project_id",
                manager_default_project_id(manager_id),
                trusted=True,
                detail=manager_id,
            )
        )
    if not raw:
        candidates.append(
            project_scope.path_project_candidate(
                input_paths=input_paths,
                use_cwd=use_cwd,
            )
        )
        candidates.extend(
            project_scope.project_context_candidates(
                producer_project=producer_project,
                use_process_env=use_process_env,
                use_dotenv=use_dotenv,
            )
        )
    message = (
        f"project is required for manager {manager_id}; use --project one of: "
        f"{', '.join(project_scope.project_ids())}"
    )
    return project_scope.select_project_resolution(
        candidates,
        allow_all=allow_all,
        require=require,
        require_message=message,
    )


def _rule_id(owner: str, template: str, used: set[str]) -> str:
    suffix = template.replace("<repo>", "repo").replace("<project>", "project")
    suffix = re.sub(r"[^a-z0-9]+", "-", suffix.lower()).strip("-")
    base = f"{owner}-{suffix}"[:96].rstrip("-")
    candidate = base
    number = 2
    while candidate in used:
        candidate = f"{base}-{number}"
        number += 1
    used.add(candidate)
    return candidate


def owner_rules() -> list[OwnerRule]:
    """由 skill 的 owner + write_path 动态生成，不再维护重复 owner 路径树。"""
    managers = manager_rules()
    try:
        policies = skill_access.policies()
    except skill_access.SkillAccessError as exc:
        raise FactOwnerError(str(exc)) from exc

    grouped: dict[tuple[str, str], dict[str, set[str]]] = {}
    for policy in policies.values():
        if policy.owner not in managers:
            raise FactOwnerError(
                f"skill {policy.skill}: owner is not registered in {_display(CONFIG)}: "
                f"{policy.owner}"
            )
        for operation in policy.operations.values():
            for template in operation.write_path.values():
                key = (policy.owner, template)
                row = grouped.setdefault(
                    key,
                    {"producers": set(), "projects": set()},
                )
                row["producers"].add(policy.skill)
                row["projects"].update(policy.projects)

    used_ids: set[str] = set()
    out: list[OwnerRule] = []
    for (owner, template), row in grouped.items():
        scope = "project" if "<project>" in template else "repo"
        out.append(
            OwnerRule(
                id=_rule_id(owner, template, used_ids),
                scope=scope,
                owner_id=owner,
                manager_id=owner,
                manager=managers[owner],
                allowed_producers=tuple(sorted(row["producers"])),
                projects=tuple(sorted(row["projects"])),
                targets=({"path": template},),
            )
        )
    return out


def expanded_owners(project_id: str | None = None) -> list[ResolvedOwner]:
    if project_id:
        project_scope.get_project(project_id)
    out: list[ResolvedOwner] = []
    for rule in owner_rules():
        template = rule.targets[0]["path"]
        if rule.scope == "repo":
            try:
                path = skill_access.resolve_template(template)
            except skill_access.SkillAccessError as exc:
                raise FactOwnerError(str(exc)) from exc
            out.append(ResolvedOwner(rule=rule, path=path, target=rule.targets[0]))
            continue
        selected = (project_id,) if project_id else rule.projects
        for selected_project in selected:
            if selected_project not in rule.projects:
                continue
            try:
                path = skill_access.resolve_template(
                    template,
                    project_id=selected_project,
                )
            except skill_access.SkillAccessError as exc:
                raise FactOwnerError(str(exc)) from exc
            out.append(
                ResolvedOwner(
                    rule=rule,
                    path=path,
                    target=rule.targets[0],
                    project_id=selected_project,
                )
            )
    return out


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _format_manager_command(command: str, owner: ResolvedOwner) -> str:
    value = command
    if owner.project_id is None:
        value = value.replace(" --project {project_id}", "")
        value = value.replace("--project {project_id} ", "")
        value = value.replace("--project {project_id}", "")
    return value.format(project_id=owner.project_id or "", path=_display(owner.path))


def _target_row(owner: ResolvedOwner) -> dict[str, Any]:
    rule = owner.rule
    manager = rule.manager
    return {
        "rule_id": rule.id,
        "owner_id": rule.owner_id,
        "scope": rule.scope,
        "project_id": owner.project_id,
        "path": _display(owner.path),
        "path_template": owner.target["path"],
        "manager_id": rule.manager_id,
        "python_owner": manager.python_owner,
        "default_project_id": manager.default_project_id,
        "manager_entrypoint": _format_manager_command(manager.entrypoint, owner),
        "writer_manager": _format_manager_command(manager.entrypoint, owner),
        "readback_command": _format_manager_command(manager.readback_command, owner),
        "allowed_producers": list(rule.allowed_producers),
    }


def resolve_owner(path: str | Path, project_id: str | None = None) -> dict[str, Any]:
    target = project_scope.agent_path(path)
    matches = [
        item for item in expanded_owners(project_id) if _is_under(target, item.path)
    ]
    if not matches:
        return {
            "ok": False,
            "path": _display(target),
            "error": "no configured skill owner matched path",
        }
    matches.sort(
        key=lambda item: (len(item.path.resolve(strict=False).parts), item.rule.id),
        reverse=True,
    )
    return {
        "ok": True,
        "path": _display(target),
        "matched": _target_row(matches[0]),
        "candidate_count": len(matches),
        "candidates": [_target_row(item) for item in matches[:10]],
    }


def check_skill_scope(skill: str) -> dict[str, Any]:
    errors: list[str] = []
    rows: dict[str, Any] = {}
    try:
        policy = write_policy.skill_policy(skill)
    except write_policy.WritePolicyError as exc:
        return {
            "ok": False,
            "skill": skill,
            "projects": {},
            "errors": [str(exc)],
        }

    sample_projects: list[str | None]
    if policy.scope == "repo":
        sample_projects = [None]
    elif policy.scope == "hybrid":
        sample_projects = [None, *policy.projects]
    else:
        sample_projects = list(policy.projects)
    for selected_project in sample_projects:
        label = selected_project or "repo"
        try:
            writes = write_policy.resolve_writes(
                skill,
                project_id=selected_project,
            )
        except write_policy.WritePolicyError as exc:
            errors.append(f"{skill}/{label}: {exc}")
            continue
        target_rows: dict[str, Any] = {}
        for target_name, path in sorted(writes.items()):
            resolved = resolve_owner(path, selected_project)
            matched = resolved.get("matched")
            if not matched:
                errors.append(f"{skill}/{label}/{target_name}: no owner for {_display(path)}")
            elif matched["owner_id"] != policy.owner:
                errors.append(
                    f"{skill}/{label}/{target_name}: {_display(path)} owned by "
                    f"{matched['owner_id']}, expected {policy.owner}"
                )
            elif skill not in matched["allowed_producers"]:
                errors.append(
                    f"{skill}/{label}/{target_name}: producer not registered for "
                    f"{_display(path)}"
                )
            target_rows[target_name] = resolved
        rows[label] = target_rows
    return {
        "ok": not errors,
        "skill": skill,
        "projects": rows,
        "errors": errors,
    }


def doctor_payload() -> dict[str, Any]:
    errors: list[str] = []
    try:
        project_payload = project_scope.doctor_payload()
        errors.extend(
            f"project-scope: {error}"
            for error in project_payload.get("errors", [])
        )
        managers = manager_rules()
        rules = owner_rules()
        expanded = expanded_owners()
    except Exception as exc:  # noqa: BLE001 - doctor 汇总配置错误。
        return {
            "ok": False,
            "registry": _display(CONFIG),
            "skill_access": _display(skill_access.CONFIG),
            "errors": [str(exc)],
        }

    access_payload = write_policy.doctor_payload(
        manager_ids=set(managers),
        project_ids=project_scope.project_ids(),
    )
    errors.extend(
        f"skill-access: {error}" for error in access_payload.get("errors", [])
    )
    for skill in sorted(skill_access.policies()):
        errors.extend(check_skill_scope(skill)["errors"])

    manager_rows: list[dict[str, Any]] = []
    for manager in sorted(managers.values(), key=lambda item: item.id):
        try:
            resolution = resolve_manager_project_detail(manager.id).as_dict()
        except (FactOwnerError, project_scope.ProjectScopeError) as exc:
            resolution = {
                "project_id": None,
                "source": None,
                "trusted": False,
                "error": str(exc),
            }
            errors.append(f"manager {manager.id} project resolution failed: {exc}")
        manager_rows.append(
            {
                "id": manager.id,
                "python_owner": manager.python_owner,
                "entrypoint": manager.entrypoint,
                "default_project_id": manager.default_project_id,
                "project_resolution": resolution,
                "readback_command": manager.readback_command,
            }
        )

    return {
        "ok": not errors,
        "registry": _display(CONFIG),
        "skill_access": _display(skill_access.CONFIG),
        "schema_version": registry_payload().get("schema_version"),
        "manager_count": len(managers),
        "owner_count": len(rules),
        "expanded_target_count": len(expanded),
        "project_scope_ok": bool(project_payload.get("ok")),
        "skill_access_ok": bool(access_payload.get("ok")),
        "access": access_payload,
        "managers": manager_rows,
        "owners": [_target_row(item) for item in expanded],
        "errors": errors,
    }


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _cmd_doctor(args: argparse.Namespace) -> int:
    payload = doctor_payload()
    if args.json:
        _print_json(payload)
    else:
        print(f"registry: {payload['registry']}")
        print(f"managers: {payload.get('manager_count', 0)}")
        print(f"owners: {payload.get('owner_count', 0)}")
        print(f"targets: {payload.get('expanded_target_count', 0)}")
        for error in payload.get("errors", []):
            print(f"ERROR: {error}")
    return 0 if payload.get("ok") else 1


def _cmd_list(args: argparse.Namespace) -> int:
    try:
        project_id = None if args.project == "all" else args.project
        rows = [_target_row(item) for item in expanded_owners(project_id)]
    except (FactOwnerError, project_scope.ProjectScopeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json({"ok": True, "project_id": args.project, "owners": rows})
    else:
        for row in rows:
            scope = row["project_id"] or "repo"
            print(
                f"{scope:>8} {row['path']:<48} "
                f"{row['owner_id']} via {row['writer_manager']}"
            )
    return 0


def _cmd_resolve(args: argparse.Namespace) -> int:
    try:
        payload = resolve_owner(
            args.path,
            None if args.project == "all" else args.project,
        )
    except (FactOwnerError, project_scope.ProjectScopeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        _print_json(payload)
    elif payload.get("ok"):
        matched = payload["matched"]
        print(f"{payload['path']} -> {matched['owner_id']} via {matched['writer_manager']}")
    else:
        print(f"FAIL: {payload['error']}", file=sys.stderr)
    return 0 if payload.get("ok") else 1


def _cmd_check_scope(args: argparse.Namespace) -> int:
    payload = check_skill_scope(args.skill)
    if args.json:
        _print_json(payload)
    else:
        print(f"skill: {args.skill}")
        for error in payload["errors"]:
            print(f"ERROR: {error}")
        if payload["ok"]:
            print("ok")
    return 0 if payload["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect skill data owners and manager metadata."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=_cmd_doctor)

    list_cmd = sub.add_parser("list")
    list_cmd.add_argument("--project", default="all")
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.set_defaults(func=_cmd_list)

    resolve = sub.add_parser("resolve")
    resolve.add_argument("--project", default="all")
    resolve.add_argument("--path", required=True)
    resolve.add_argument("--json", action="store_true")
    resolve.set_defaults(func=_cmd_resolve)

    check_scope = sub.add_parser("check-scope")
    check_scope.add_argument("--skill", required=True)
    check_scope.add_argument("--json", action="store_true")
    check_scope.set_defaults(func=_cmd_check_scope)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
