"""Skill 数据写入路径解析兼容层。

唯一配置源是 ``configs/skills.yaml#skills.<id>.data``。模块名保留为
``write_policy``，避免现有 manager 和脚本入口同时迁移。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from apps.workspace import project_scope, skill_access


CONFIG = skill_access.CONFIG
PLACEHOLDER_RE = skill_access.PLACEHOLDER_RE
RUN_JOURNAL_KEY = skill_access.RUN_JOURNAL_KEY
SkillWritePolicy = skill_access.SkillAccessPolicy


class WritePolicyError(ValueError):
    """skill access 配置非法或目标无法解析。"""


def _display(path: Path) -> str:
    return project_scope.display_path(path)


def _normalize_error(exc: Exception) -> WritePolicyError:
    return WritePolicyError(str(exc))


def registry_payload() -> dict[str, SkillWritePolicy]:
    try:
        return skill_access.policies()
    except skill_access.SkillAccessError as exc:
        raise _normalize_error(exc) from exc


def skill_policies() -> list[SkillWritePolicy]:
    return list(registry_payload().values())


def policies_by_skill() -> dict[str, SkillWritePolicy]:
    return registry_payload()


def skill_policy(skill: str) -> SkillWritePolicy:
    try:
        return skill_access.policy(skill)
    except skill_access.SkillAccessError as exc:
        raise _normalize_error(exc) from exc


def validate_project_access(
    skill: str,
    *,
    project_id: str | None = None,
    operation: str = skill_access.DEFAULT_OPERATION,
) -> SkillWritePolicy:
    policy = skill_policy(skill)
    try:
        selected = policy.operation(operation)
    except skill_access.SkillAccessError as exc:
        raise _normalize_error(exc) from exc

    uses_project = any(
        "<project>" in template
        for template in (*selected.read_path.values(), *selected.write_path.values())
    )
    if project_id:
        try:
            project_scope.get_project(project_id)
        except project_scope.ProjectScopeError as exc:
            raise WritePolicyError(str(exc)) from exc
        if policy.projects and project_id not in policy.projects:
            raise WritePolicyError(
                f"skill {skill} is not allowed for project {project_id}; "
                f"projects={','.join(policy.projects)}"
            )
    elif uses_project and policy.scope == "project":
        raise WritePolicyError(f"project_id is required for project skill: {skill}")
    return policy


def _resolve_paths(
    skill: str,
    *,
    access: str,
    project_id: str | None,
    operation: str,
) -> dict[str, Path]:
    policy = validate_project_access(skill, project_id=project_id, operation=operation)
    selected = policy.operation(operation)
    templates = selected.read_path if access == "read" else selected.write_path
    out: dict[str, Path] = {}
    for key, template in templates.items():
        if "<project>" in template and not project_id:
            continue
        try:
            out[key] = skill_access.resolve_template(template, project_id=project_id)
        except skill_access.SkillAccessError as exc:
            raise _normalize_error(exc) from exc
    return out


def resolve_writes(
    skill: str,
    *,
    project_id: str | None = None,
    operation: str = skill_access.DEFAULT_OPERATION,
) -> dict[str, Path]:
    return _resolve_paths(
        skill,
        access="write",
        project_id=project_id,
        operation=operation,
    )


def resolve_reads(
    skill: str,
    *,
    project_id: str | None = None,
    operation: str = skill_access.DEFAULT_OPERATION,
) -> dict[str, Path]:
    return _resolve_paths(
        skill,
        access="read",
        project_id=project_id,
        operation=operation,
    )


def resolve_run_journal_root(
    skill: str,
    *,
    project_id: str | None = None,
    operation: str = skill_access.DEFAULT_OPERATION,
) -> Path:
    writes = resolve_writes(skill, project_id=project_id, operation=operation)
    try:
        return writes[RUN_JOURNAL_KEY]
    except KeyError as exc:
        raise WritePolicyError(
            f"skill {skill}.{operation}: missing write_path.{RUN_JOURNAL_KEY}"
        ) from exc


def doctor_payload(
    *,
    manager_ids: set[str] | None = None,
    project_ids: list[str] | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        policies = skill_policies()
    except WritePolicyError as exc:
        return {
            "ok": False,
            "config": _display(CONFIG),
            "errors": [str(exc)],
            "warnings": [],
        }

    known_projects = set(project_ids or project_scope.project_ids())
    rows: list[dict[str, Any]] = []
    for policy in policies:
        unknown_projects = sorted(set(policy.projects) - known_projects)
        if unknown_projects:
            errors.append(
                f"{policy.skill}: unknown project(s): {', '.join(unknown_projects)}"
            )
        if manager_ids is not None and policy.owner not in manager_ids:
            errors.append(f"{policy.skill}: unknown owner: {policy.owner}")

        operation_rows: dict[str, Any] = {}
        for operation_name, operation in policy.operations.items():
            sample_projects: list[str | None]
            if policy.scope == "project":
                sample_projects = list(policy.projects)
            elif policy.scope == "hybrid":
                sample_projects = [None, *policy.projects]
            else:
                sample_projects = [None]
            resolved: dict[str, Any] = {}
            for project_id in sample_projects:
                label = project_id or "repo"
                try:
                    reads = resolve_reads(
                        policy.skill,
                        project_id=project_id,
                        operation=operation_name,
                    )
                    writes = resolve_writes(
                        policy.skill,
                        project_id=project_id,
                        operation=operation_name,
                    )
                except WritePolicyError as exc:
                    errors.append(f"{policy.skill}.{operation_name}/{label}: {exc}")
                    continue
                resolved[label] = {
                    "read_path": {
                        key: _display(path) for key, path in sorted(reads.items())
                    },
                    "write_path": {
                        key: _display(path) for key, path in sorted(writes.items())
                    },
                }
            operation_rows[operation_name] = {
                "read_path": dict(sorted(operation.read_path.items())),
                "write_path": dict(sorted(operation.write_path.items())),
                "resolved": resolved,
            }
        rows.append(
            {
                "skill": policy.skill,
                "owner": policy.owner,
                "scope": policy.scope,
                "projects": list(policy.projects),
                "operations": operation_rows,
            }
        )

    return {
        "ok": not errors,
        "config": _display(CONFIG),
        "skill_count": len(policies),
        "skills": rows,
        "errors": errors,
        "warnings": warnings,
    }


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _cmd_doctor(args: argparse.Namespace) -> int:
    payload = doctor_payload()
    if args.json:
        _print_json(payload)
    else:
        print(f"config: {payload['config']}")
        print(f"skills: {payload.get('skill_count', 0)}")
        for warning in payload.get("warnings", []):
            print(f"WARN: {warning}")
        for error in payload.get("errors", []):
            print(f"ERROR: {error}")
        if payload.get("ok"):
            print("ok")
    return 0 if payload.get("ok") else 1


def _cmd_list(args: argparse.Namespace) -> int:
    try:
        rows = [
            {
                "skill": item.skill,
                "owner": item.owner,
                "scope": item.scope,
                "projects": list(item.projects),
                "operations": sorted(item.operations),
            }
            for item in skill_policies()
        ]
        payload = {"ok": True, "skills": rows}
    except WritePolicyError as exc:
        payload = {"ok": False, "error": str(exc)}
    if args.json:
        _print_json(payload)
    else:
        for item in payload.get("skills", []):
            print(f"{item['skill']:<28} {item['scope']:<7} {item['owner']}")
    return 0 if payload.get("ok") else 1


def _cmd_resolve(args: argparse.Namespace) -> int:
    try:
        policy = skill_policy(args.skill)
        project_id = args.project
        if policy.scope == "project" and not project_id:
            project_id = project_scope.resolve_project(require=True)
        reads = resolve_reads(
            args.skill,
            project_id=project_id,
            operation=args.operation,
        )
        writes = resolve_writes(
            args.skill,
            project_id=project_id,
            operation=args.operation,
        )
        payload = {
            "ok": True,
            "skill": policy.skill,
            "operation": args.operation,
            "owner": policy.owner,
            "scope": policy.scope,
            "project_id": project_id,
            "read_path": {
                key: _display(path) for key, path in sorted(reads.items())
            },
            "write_path": {
                key: _display(path) for key, path in sorted(writes.items())
            },
        }
    except (WritePolicyError, project_scope.ProjectScopeError) as exc:
        payload = {"ok": False, "error": str(exc)}
    if args.json:
        _print_json(payload)
    elif payload.get("ok"):
        for key, path in payload["read_path"].items():
            print(f"read_path.{key}: {path}")
        for key, path in payload["write_path"].items():
            print(f"write_path.{key}: {path}")
    else:
        print(f"FAIL: {payload['error']}", file=sys.stderr)
    return 0 if payload.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect configs/skills.yaml skill data policies."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="Validate centralized skill data policies.")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=_cmd_doctor)

    list_cmd = sub.add_parser("list", help="List configured skills.")
    list_cmd.add_argument("--json", action="store_true")
    list_cmd.set_defaults(func=_cmd_list)

    resolve = sub.add_parser("resolve", help="Resolve one skill operation.")
    resolve.add_argument("--skill", required=True)
    resolve.add_argument("--operation", default=skill_access.DEFAULT_OPERATION)
    resolve.add_argument("--project")
    resolve.add_argument("--json", action="store_true")
    resolve.set_defaults(func=_cmd_resolve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
