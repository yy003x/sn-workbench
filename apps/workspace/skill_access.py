"""集中解析 ``configs/skills.yaml`` 的 skill 控制面与数据目录契约。"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace.config_store import load_config
from apps.workspace.paths import WB_ROOT, display_path


CONFIG = WB_ROOT / "configs" / "skills.yaml"
PLACEHOLDERS = {"<repo>", "<project>"}
PLACEHOLDER_RE = re.compile(r"<[^>]+>")
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")
OPERATION_RE = re.compile(r"^[a-z][a-z0-9-]*$")
DEFAULT_OPERATION = "default"
RUN_JOURNAL_KEY = "run_journal"
STRUCTURE_SCOPES = {"public", "workbench", "project"}
COMMON_KEYS = {
    "contract_mode",
    "entry_stages",
    "enabled",
    "structure",
    "bindings",
    "projects",
    "owner",
    "data",
    "options",
    "taxonomy",
    "visibility",
    "routing",
    "invocation",
    "ownership",
    "scope",
    "permissions",
    "relationships",
}
WORKBENCH_BINDING_KEYS = {"projects", "data"}


class SkillAccessError(ValueError):
    """skill access 配置非法或无法解析。"""


@dataclass(frozen=True)
class AccessOperation:
    name: str
    read_path: dict[str, str]
    write_path: dict[str, str]


@dataclass(frozen=True)
class SkillAccessPolicy:
    skill: str
    owner: str
    projects: tuple[str, ...]
    operations: dict[str, AccessOperation]

    @property
    def manager(self) -> str:
        """兼容旧调用方：owner 就是负责该数据入口的 manager id。"""
        return self.owner

    def operation(self, name: str = DEFAULT_OPERATION) -> AccessOperation:
        try:
            return self.operations[name]
        except KeyError as exc:
            raise SkillAccessError(f"skill {self.skill}: unknown operation: {name}") from exc

    @property
    def reads(self) -> dict[str, str]:
        return self.operation().read_path

    @property
    def writes(self) -> dict[str, str]:
        return self.operation().write_path

    @property
    def scope(self) -> str:
        templates = tuple(self.writes.values())
        has_project = any("<project>" in value for value in templates)
        has_repo = any("<project>" not in value for value in templates)
        if has_project and has_repo:
            return "hybrid"
        return "project" if has_project else "repo"


def _required_string(raw: dict[str, Any], key: str, *, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SkillAccessError(f"{context}: missing {key}")
    return value.strip()


def _path_template(value: Any, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SkillAccessError(f"{context}: path must be a non-empty string")
    template = value.strip()
    if template != "<repo>" and not template.startswith("<repo>/"):
        raise SkillAccessError(f"{context}: path must start with <repo>")
    unknown = sorted(set(PLACEHOLDER_RE.findall(template)) - PLACEHOLDERS)
    if unknown:
        raise SkillAccessError(f"{context}: unknown placeholder(s): {', '.join(unknown)}")
    probe = template.replace("<repo>", "repo").replace("<project>", "project")
    if any(part == ".." for part in Path(probe).parts):
        raise SkillAccessError(f"{context}: path must not contain '..'")
    return template


def _path_map(raw: dict[str, Any], key: str, *, context: str, required: bool) -> dict[str, str]:
    value = raw.get(key)
    if value is None:
        if required:
            raise SkillAccessError(f"{context}: missing {key}")
        return {}
    if not isinstance(value, dict) or not value:
        raise SkillAccessError(f"{context}.{key}: must be a non-empty object")
    out: dict[str, str] = {}
    for name, path in value.items():
        if not isinstance(name, str) or not name.strip():
            raise SkillAccessError(f"{context}.{key}: key must be a non-empty string")
        clean_name = name.strip()
        out[clean_name] = _path_template(path, context=f"{context}.{key}.{clean_name}")
    return out


def _projects(raw: dict[str, Any], *, context: str) -> tuple[str, ...]:
    value = raw.get("projects")
    if value is None:
        return ()
    if not isinstance(value, list) or not value:
        raise SkillAccessError(f"{context}.projects: must be a non-empty list")
    if not all(isinstance(item, str) and item.strip() for item in value):
        raise SkillAccessError(f"{context}.projects: must contain non-empty project ids")
    projects = tuple(item.strip() for item in value)
    if len(set(projects)) != len(projects):
        raise SkillAccessError(f"{context}.projects: must not contain duplicates")
    return projects


def workbench_skill_view(
    raw: dict[str, Any],
    *,
    context: str,
) -> dict[str, Any]:
    """Return the Workbench deployment view of one canonical Skill item.

    Public Skill source remains host-neutral.  Optional project/data bindings
    stay in the Workbench control plane and are merged only for Workbench
    adapters that already consume the legacy top-level shape.
    """

    bindings = raw.get("bindings")
    if bindings is None:
        return dict(raw)
    if not isinstance(bindings, dict):
        raise SkillAccessError(f"{context}.bindings: must be an object")
    unknown_bindings = sorted(set(bindings) - {"workbench"})
    if unknown_bindings:
        raise SkillAccessError(
            f"{context}.bindings: unknown key(s): {', '.join(unknown_bindings)}"
        )
    workbench = bindings.get("workbench")
    if not isinstance(workbench, dict) or not workbench:
        raise SkillAccessError(
            f"{context}.bindings.workbench: must be a non-empty object"
        )
    unknown = sorted(set(workbench) - WORKBENCH_BINDING_KEYS)
    if unknown:
        raise SkillAccessError(
            f"{context}.bindings.workbench: unknown key(s): {', '.join(unknown)}"
        )
    structure = raw.get("structure")
    scope = structure.get("scope") if isinstance(structure, dict) else None
    if scope != "public":
        raise SkillAccessError(
            f"{context}.bindings.workbench is only valid for public Scope"
        )
    duplicates = sorted(set(workbench) & set(raw))
    if duplicates:
        raise SkillAccessError(
            f"{context}.bindings.workbench duplicates top-level field(s): "
            + ", ".join(duplicates)
        )
    view = dict(raw)
    view.update(workbench)
    return view


def configured_skills() -> dict[str, dict[str, Any]]:
    """读取并校验全部 skill item；描述和功能仍由 skill source 持有。"""

    try:
        document = load_config("skills", include_local=False).data
    except Exception as exc:  # noqa: BLE001 - 对外统一配置错误。
        raise SkillAccessError(f"unable to load {display_path(CONFIG)}: {exc}") from exc
    schema_version = document.get("schema_version")
    if schema_version not in {None, 4}:
        raise SkillAccessError(
            f"{display_path(CONFIG)}: schema_version must be 4 when declared"
        )
    payload = document.get("skills")
    if not isinstance(payload, dict) or not payload:
        raise SkillAccessError(f"{display_path(CONFIG)}: skills must be a non-empty object")
    out: dict[str, dict[str, Any]] = {}
    for skill, raw in payload.items():
        if not isinstance(skill, str) or not SKILL_RE.fullmatch(skill):
            raise SkillAccessError(f"invalid skill name: {skill!r}")
        if not isinstance(raw, dict):
            raise SkillAccessError(f"{skill}: must be an object")
        unknown = sorted(set(raw) - COMMON_KEYS)
        if unknown:
            raise SkillAccessError(f"{skill}: unknown key(s): {', '.join(unknown)}")
        if not isinstance(raw.get("enabled"), bool):
            raise SkillAccessError(f"{skill}.enabled: must be boolean")
        structure = raw.get("structure")
        if not isinstance(structure, dict):
            raise SkillAccessError(f"{skill}.structure: must be an object")
        unknown_structure = sorted(
            set(structure) - {"scope", "project", "dependencies"}
        )
        if unknown_structure:
            raise SkillAccessError(
                f"{skill}.structure: unknown key(s): {', '.join(unknown_structure)}"
            )
        structure_scope = structure.get("scope")
        if structure_scope not in STRUCTURE_SCOPES:
            raise SkillAccessError(
                f"{skill}.structure.scope: must be one of "
                f"{', '.join(sorted(STRUCTURE_SCOPES))}"
            )
        dependencies = structure.get("dependencies")
        if not isinstance(dependencies, list) or not all(
            isinstance(item, str) and SKILL_RE.fullmatch(item)
            for item in dependencies
        ):
            raise SkillAccessError(
                f"{skill}.structure.dependencies: must be a Skill name array"
            )
        if len(dependencies) != len(set(dependencies)):
            raise SkillAccessError(
                f"{skill}.structure.dependencies: must not contain duplicates"
            )
        structure_project = structure.get("project")
        if structure_scope == "project":
            if not isinstance(structure_project, str) or not structure_project.strip():
                raise SkillAccessError(
                    f"{skill}.structure.project: required for project scope"
                )
        elif structure_project is not None:
            raise SkillAccessError(
                f"{skill}.structure.project: only valid for project scope"
            )
        deployment = workbench_skill_view(raw, context=skill)
        projects = _projects(deployment, context=skill)
        if structure_scope == "project" and projects != (structure_project,):
            raise SkillAccessError(
                f"{skill}: project Scope requires projects=[{structure_project}]"
            )
        if structure_scope == "public" and raw.get("projects") is not None:
            raise SkillAccessError(f"{skill}: public Scope forbids top-level projects")
        options = raw.get("options")
        if options is not None and not isinstance(options, dict):
            raise SkillAccessError(f"{skill}.options: must be an object")
        data = deployment.get("data")
        if data is not None and not isinstance(data, dict):
            raise SkillAccessError(f"{skill}.data: must be an object")
        if structure_scope == "public" and raw.get("data") is not None:
            raise SkillAccessError(
                f"{skill}: public Scope forbids top-level Workbench data binding"
            )
        for key in (
            "taxonomy",
            "routing",
            "invocation",
            "ownership",
            "scope",
            "permissions",
        ):
            value = raw.get(key)
            if value is not None and not isinstance(value, dict):
                raise SkillAccessError(f"{skill}.{key}: must be an object")
        visibility = raw.get("visibility")
        if visibility is not None and not isinstance(visibility, str):
            raise SkillAccessError(f"{skill}.visibility: must be a string")
        out[skill] = deployment
    return out


def structural_skill_sets() -> tuple[set[str], set[str], set[str]]:
    """Return enabled Public, Workbench, and Project structural sets."""

    groups = {scope: set() for scope in STRUCTURE_SCOPES}
    for skill, raw in configured_skills().items():
        if raw["enabled"] is True:
            groups[str(raw["structure"]["scope"])].add(skill)
    return groups["public"], groups["workbench"], groups["project"]


def _operation(name: str, raw: Any, *, context: str) -> AccessOperation:
    if not OPERATION_RE.fullmatch(name):
        raise SkillAccessError(f"{context}: invalid operation name: {name}")
    if not isinstance(raw, dict):
        raise SkillAccessError(f"{context}.{name}: must be an object")
    unknown = sorted(set(raw) - {"read_path", "write_path"})
    if unknown:
        raise SkillAccessError(f"{context}.{name}: unknown key(s): {', '.join(unknown)}")
    return AccessOperation(
        name=name,
        read_path=_path_map(raw, "read_path", context=f"{context}.{name}", required=False),
        write_path=_path_map(raw, "write_path", context=f"{context}.{name}", required=True),
    )


def policies() -> dict[str, SkillAccessPolicy]:
    out: dict[str, SkillAccessPolicy] = {}
    for skill, raw in configured_skills().items():
        data = raw.get("data")
        if data is None:
            continue
        if not isinstance(data, dict):
            raise SkillAccessError(f"{skill}.data: must be an object")
        context = skill
        unknown_data = sorted(set(data) - {"sources", "input", "process", "output"})
        if unknown_data:
            raise SkillAccessError(
                f"{context}.data: unknown key(s): {', '.join(unknown_data)}"
            )
        sources = data.get("sources")
        if sources is not None and (
            not isinstance(sources, list)
            or not all(isinstance(item, (str, dict)) for item in sources)
        ):
            raise SkillAccessError(f"{context}.data.sources: must be an array")
        read_path = _path_map(
            data,
            "input",
            context=f"{context}.data",
            required=False,
        )
        process_path = _path_map(
            data,
            "process",
            context=f"{context}.data",
            required=True,
        )
        output_path = _path_map(
            data,
            "output",
            context=f"{context}.data",
            required=False,
        )
        overlap = sorted(set(process_path) & set(output_path))
        if overlap:
            raise SkillAccessError(
                f"{context}.data process/output keys overlap: {', '.join(overlap)}"
            )
        operations = {
            DEFAULT_OPERATION: AccessOperation(
                name=DEFAULT_OPERATION,
                read_path=read_path,
                write_path={**process_path, **output_path},
            )
        }
        policy = SkillAccessPolicy(
            skill=skill,
            owner=_required_string(raw, "owner", context=context),
            projects=_projects(raw, context=context),
            operations=operations,
        )
        templates = [
            template
            for operation in operations.values()
            for template in (*operation.read_path.values(), *operation.write_path.values())
        ]
        uses_project = any("<project>" in template for template in templates)
        if uses_project and not policy.projects:
            raise SkillAccessError(f"{context}: project path requires projects")
        if not uses_project and policy.projects:
            raise SkillAccessError(f"{context}: projects is only valid when a path uses <project>")
        for operation in operations.values():
            journal = operation.write_path.get(RUN_JOURNAL_KEY)
            if not journal:
                raise SkillAccessError(f"{context}.{operation.name}: missing write_path.{RUN_JOURNAL_KEY}")
            from apps.workspace.skill_identity import data_namespace
            namespace = data_namespace(skill)
            expected = (
                f"<repo>/runs/<project>/{namespace}"
                if "<project>" in journal
                else f"<repo>/runs/global/{namespace}"
            )
            if journal != expected:
                raise SkillAccessError(
                    f"{context}.{operation.name}.write_path.{RUN_JOURNAL_KEY}: "
                    f"expected {expected}, got {journal}"
                )
        out[skill] = policy
    return out


def policy(skill: str) -> SkillAccessPolicy:
    try:
        return policies()[skill]
    except KeyError as exc:
        raise SkillAccessError(f"skill is not configured in {display_path(CONFIG)}: {skill}") from exc


def policy_or_none(skill: str) -> SkillAccessPolicy | None:
    return policies().get(skill)


def resolve_template(template: str, *, project_id: str | None = None) -> Path:
    value = _path_template(template, context="path")
    if "<project>" in value:
        if not project_id:
            raise SkillAccessError("project_id is required for project path")
        if "/" in project_id or "\\" in project_id or project_id in {".", ".."}:
            raise SkillAccessError(f"invalid project_id: {project_id!r}")
        value = value.replace("<project>", project_id)
    value = value.replace("<repo>", str(WB_ROOT.resolve(strict=False)))
    path = Path(value).resolve(strict=False)
    try:
        path.relative_to(WB_ROOT.resolve(strict=False))
    except ValueError as exc:
        raise SkillAccessError(f"path escapes repository root: {value}") from exc
    return path
