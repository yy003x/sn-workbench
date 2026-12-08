#!/usr/bin/env python3
"""Canonical Workbench Skill structure, Scope, and dependency model.

``configs/skills.yaml`` is the only human-maintained registry.  Source and
projection paths are derived from ``structure.scope``; callers must never
discover Skill source from a projection directory.
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import os
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

import yaml

from apps.workspace.paths import WB_ROOT
from apps.workspace.config_store import ConfigStoreError, load_skill_registry


ROOT = WB_ROOT
CONFIG_PATH = ROOT / "configs" / "skills.yaml"
PUBLIC_ROOT = ROOT / "skills" / "public"
WORKBENCH_ROOT = ROOT / "skills" / "internal"
PROJECT_CONFIG_ROOT = ROOT / "configs" / "projects"
STRUCTURE_SCOPES = frozenset({"public", "workbench", "project"})
CONTRACT_MODES = frozenset({"basic", "stage", "local"})
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]*$")
RESERVED_SOURCE_GROUPS = frozenset({"public", "internal"})
ENVIRONMENT_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.S)


class SkillScopeError(ValueError):
    """The Skill structure registry or one of its source units is invalid."""


@dataclass(frozen=True)
class SkillIdentity:
    name: str
    scope: str
    source: Path
    projection: Path
    dependencies: tuple[str, ...]
    enabled: bool
    project: str | None = None
    workbench_binding: Mapping[str, Any] | None = None
    contract_mode: str = "local"
    host_retired: bool = False

    def source_display(self, *, root: Path = ROOT) -> str:
        try:
            return self.source.relative_to(root).as_posix()
        except ValueError:
            return str(self.source)

    def projection_display(
        self,
        *,
        root: Path = ROOT,
        home: Path | None = None,
    ) -> str:
        # Projection is itself the identity we need to display.  Resolving it
        # would follow the managed symlink and incorrectly report the Source.
        home = (home or _home()).absolute()
        target = self.projection.absolute()
        if self.scope == "public" and not target.is_relative_to(root.absolute()):
            try:
                return "~/" + target.relative_to(home).as_posix()
            except ValueError:
                return str(target)
        try:
            return target.relative_to(root.absolute()).as_posix()
        except ValueError:
            return str(target)


@dataclass(frozen=True)
class ScopeFinding:
    code: str
    message: str
    skill: str | None = None

    def as_dict(self) -> dict[str, str]:
        result = {"code": self.code, "message": self.message}
        if self.skill:
            result["skill"] = self.skill
        return result


def _home() -> Path:
    raw = str(os.environ.get("HOME") or "").strip()
    return Path(raw).expanduser() if raw else Path.home()


def load_payload(path: Path = CONFIG_PATH) -> dict[str, Any]:
    try:
        payload = load_skill_registry(path).data
    except (OSError, ConfigStoreError) as exc:
        raise SkillScopeError(f"invalid Skill registry {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SkillScopeError(f"Skill registry must be an object: {path}")
    return payload


def projection_home_environments_from_payload(
    payload: Mapping[str, Any],
) -> tuple[str, ...]:
    """Read the one configured array of Public Host HOME variable names."""

    control_plane = payload.get("control_plane")
    if not isinstance(control_plane, dict):
        raise SkillScopeError("control_plane must be an object")
    projections = control_plane.get("projections")
    if not isinstance(projections, dict):
        raise SkillScopeError("control_plane.projections must be an object")
    unknown_projection_fields = sorted(set(projections) - {"home_envs", "retired_skills"})
    if unknown_projection_fields:
        raise SkillScopeError(
            "control_plane.projections has unknown key(s): "
            + ", ".join(unknown_projection_fields)
        )
    raw_environments = projections.get("home_envs")
    if not isinstance(raw_environments, list) or not all(
        isinstance(item, str) and ENVIRONMENT_RE.fullmatch(item)
        for item in raw_environments
    ):
        raise SkillScopeError(
            "control_plane.projections.home_envs must be an environment variable name array"
        )
    if len(raw_environments) != len(set(raw_environments)):
        raise SkillScopeError(
            "control_plane.projections.home_envs must not contain duplicates"
        )
    return tuple(raw_environments)


def load_projection_home_environments(path: Path = CONFIG_PATH) -> tuple[str, ...]:
    return projection_home_environments_from_payload(load_payload(path))


def retired_host_skills(payload: Mapping[str, Any]) -> set[str]:
    names = payload.get("control_plane", {}).get("projections", {}).get("retired_skills", [])
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise SkillScopeError("projections.retired_skills must be an array of registered Skill names")
    retired = set(names)
    if len(retired) != len(names) or not retired.issubset(payload.get("skills", {})):
        raise SkillScopeError("projections.retired_skills contains duplicate or unregistered Skill names")
    return retired


def configured_project_ids(project_config_root: Path = PROJECT_CONFIG_ROOT) -> set[str]:
    if not project_config_root.is_dir():
        raise SkillScopeError(f"project registry directory not found: {project_config_root}")
    result = {path.stem for path in project_config_root.glob("*.yaml") if path.is_file()}
    invalid = sorted(project for project in result if not PROJECT_RE.fullmatch(project) or project in RESERVED_SOURCE_GROUPS)
    if invalid:
        raise SkillScopeError("invalid project id(s): " + ", ".join(invalid))
    return result


def source_for(
    name: str,
    scope: str,
    *,
    project: str | None = None,
    root: Path = ROOT,
) -> Path:
    if scope == "public":
        return root / "skills" / "public" / name
    if scope == "workbench":
        return root / "skills" / "internal" / name
    if scope == "project" and project:
        return root / project / "skills" / name
    raise SkillScopeError(f"cannot resolve source for {name}: scope={scope!r}, project={project!r}")


def projection_for(
    name: str,
    scope: str,
    *,
    project: str | None = None,
    root: Path = ROOT,
    home: Path | None = None,
    local_public: bool | None = None,
) -> Path:
    if scope == "public":
        if local_public is None:
            config = root / "configs" / "skills.yaml"
            projections = load_payload(config).get("control_plane", {}).get("projections", {}) if config.is_file() else {}
            local_public = projections.get("home_envs") == []
        if not local_public:
            return (home or _home()) / ".agents" / "skills" / name
    if scope in {"public", "workbench"}:
        return root / ".agents" / "skills" / name
    if scope == "project" and project:
        return root / project / ".agents" / "skills" / name
    raise SkillScopeError(
        f"cannot resolve projection for {name}: scope={scope!r}, project={project!r}"
    )


def _structure(name: str, raw: Mapping[str, Any]) -> tuple[str, str | None, tuple[str, ...]]:
    value = raw.get("structure")
    if not isinstance(value, dict):
        raise SkillScopeError(f"skills.{name}.structure must be an object")
    unknown = sorted(set(value) - {"scope", "project", "dependencies"})
    if unknown:
        raise SkillScopeError(
            f"skills.{name}.structure has unknown key(s): {', '.join(unknown)}"
        )
    scope = value.get("scope")
    if scope not in STRUCTURE_SCOPES:
        raise SkillScopeError(
            f"skills.{name}.structure.scope must be one of: "
            + ", ".join(sorted(STRUCTURE_SCOPES))
        )
    project_value = value.get("project")
    project = project_value.strip() if isinstance(project_value, str) else None
    if scope == "project":
        if not project or not PROJECT_RE.fullmatch(project) or project in RESERVED_SOURCE_GROUPS:
            raise SkillScopeError(
                f"skills.{name}.structure.project is required for project scope"
            )
    elif project_value is not None:
        raise SkillScopeError(
            f"skills.{name}.structure.project is only valid for project scope"
        )
    dependencies_value = value.get("dependencies")
    if not isinstance(dependencies_value, list) or not all(
        isinstance(item, str) and SKILL_RE.fullmatch(item)
        for item in dependencies_value
    ):
        raise SkillScopeError(
            f"skills.{name}.structure.dependencies must be a Skill name array"
        )
    dependencies = tuple(dependencies_value)
    if len(set(dependencies)) != len(dependencies):
        raise SkillScopeError(
            f"skills.{name}.structure.dependencies must not contain duplicates"
        )
    if name in dependencies:
        raise SkillScopeError(f"skills.{name} cannot depend on itself")
    return str(scope), project, dependencies


def _workbench_binding(
    name: str,
    raw: Mapping[str, Any],
    *,
    scope: str,
    project_ids: set[str],
) -> dict[str, Any] | None:
    """Validate the optional Workbench adapter binding for one Public Skill.

    The binding lives in the Workbench registry, outside the portable Source.
    It deliberately has a narrow schema so moving a Skill to Public cannot
    smuggle arbitrary Workbench runtime configuration into its correctness
    contract.
    """

    value = raw.get("bindings")
    if value is None:
        return None
    if scope != "public":
        raise SkillScopeError(
            f"skills.{name}.bindings is only valid for public scope"
        )
    if not isinstance(value, dict) or set(value) != {"workbench"}:
        raise SkillScopeError(
            f"skills.{name}.bindings must contain only workbench"
        )
    binding = value.get("workbench")
    if not isinstance(binding, dict) or not binding:
        raise SkillScopeError(
            f"skills.{name}.bindings.workbench must be a non-empty object"
        )
    unknown = sorted(set(binding) - {"projects", "data"})
    if unknown:
        raise SkillScopeError(
            f"skills.{name}.bindings.workbench has unknown key(s): "
            + ", ".join(unknown)
        )
    for field in binding:
        if field in raw:
            raise SkillScopeError(
                f"skills.{name}.{field} conflicts with bindings.workbench.{field}"
            )
    projects = binding.get("projects")
    if projects is not None:
        if (
            not isinstance(projects, list)
            or not projects
            or not all(
                isinstance(item, str) and PROJECT_RE.fullmatch(item)
                for item in projects
            )
            or len(projects) != len(set(projects))
        ):
            raise SkillScopeError(
                f"skills.{name}.bindings.workbench.projects must be a non-empty "
                "unique project id array"
            )
        unknown_projects = sorted(set(projects) - project_ids)
        if unknown_projects:
            raise SkillScopeError(
                f"skills.{name}.bindings.workbench.projects contains unregistered "
                "project(s): " + ", ".join(unknown_projects)
            )
    data = binding.get("data")
    if data is not None and not isinstance(data, dict):
        raise SkillScopeError(
            f"skills.{name}.bindings.workbench.data must be an object"
        )
    return copy.deepcopy(binding)


def identities_from_payload(
    payload: Mapping[str, Any],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    project_ids: set[str] | None = None,
) -> dict[str, SkillIdentity]:
    raw_skills = payload.get("skills")
    if not isinstance(raw_skills, dict) or not raw_skills:
        raise SkillScopeError("skills must be a non-empty object")
    known_projects = project_ids
    if known_projects is None:
        config_root = root / "configs" / "projects"
        known_projects = configured_project_ids(config_root)
    settings = payload.get("control_plane", {}).get("projections", {})
    local_public = settings.get("home_envs") == []
    retired = retired_host_skills(payload)
    result: dict[str, SkillIdentity] = {}
    for name, raw_value in raw_skills.items():
        if not isinstance(name, str) or not SKILL_RE.fullmatch(name):
            raise SkillScopeError(f"invalid Skill name: {name!r}")
        if not isinstance(raw_value, dict):
            raise SkillScopeError(f"skills.{name} must be an object")
        scope, project, dependencies = _structure(name, raw_value)
        contract_mode = raw_value.get("contract_mode", "local" if scope == "project" else "basic" if scope == "public" else "stage")
        if contract_mode not in CONTRACT_MODES:
            raise SkillScopeError(f"skills.{name}.contract_mode must be basic, stage or local")
        expected_mode = {"public": "basic", "workbench": "stage"}.get(scope)
        if expected_mode and contract_mode != expected_mode:
            raise SkillScopeError(f"skills.{name}: {scope} requires contract_mode={expected_mode}")
        if name.startswith("sn-") and scope != "workbench":
            raise SkillScopeError(f"skills.{name}: sn-* requires workbench scope")
        if name.startswith("wb-") and scope != "public":
            raise SkillScopeError(f"skills.{name}: wb-* requires public scope")
        if scope == "workbench" and not name.startswith("sn-"):
            raise SkillScopeError(f"skills.{name}: workbench scope requires sn-* identity")
        if project and project not in known_projects:
            raise SkillScopeError(
                f"skills.{name}.structure.project is not registered: {project}"
            )
        workbench_binding = _workbench_binding(
            name,
            raw_value,
            scope=scope,
            project_ids=known_projects,
        )
        projects = raw_value.get("projects")
        if scope == "project":
            if not isinstance(projects, list) or projects != [project]:
                raise SkillScopeError(
                    f"skills.{name}.projects must equal [{project}] for project scope"
                )
        elif scope == "public":
            if projects is not None:
                raise SkillScopeError(
                    f"skills.{name}.projects is forbidden for public scope"
                )
            if raw_value.get("data") is not None:
                raise SkillScopeError(
                    f"skills.{name}.data is forbidden for public scope"
                )
        enabled = raw_value.get("enabled")
        if not isinstance(enabled, bool):
            raise SkillScopeError(f"skills.{name}.enabled must be boolean")
        result[name] = SkillIdentity(
            name=name,
            scope=scope,
            project=project,
            source=source_for(name, scope, project=project, root=root),
            projection=projection_for(
                name,
                scope,
                project=project,
                root=root,
                home=home,
                local_public=local_public,
            ),
            dependencies=dependencies,
            enabled=enabled,
            host_retired=name in retired,
            workbench_binding=workbench_binding,
            contract_mode=contract_mode,
        )
    return result


def load_identities(
    path: Path = CONFIG_PATH,
    *,
    root: Path = ROOT,
    home: Path | None = None,
) -> dict[str, SkillIdentity]:
    return identities_from_payload(load_payload(path), root=root, home=home)


def dependency_findings(
    identities: Mapping[str, SkillIdentity],
) -> list[ScopeFinding]:
    findings: list[ScopeFinding] = []
    for identity in identities.values():
        for dependency_name in identity.dependencies:
            dependency = identities.get(dependency_name)
            if dependency is None:
                findings.append(
                    ScopeFinding(
                        "dependency-unknown",
                        f"dependency is not registered: {dependency_name}",
                        identity.name,
                    )
                )
                continue
            allowed = False
            if identity.scope == "public":
                allowed = dependency.scope == "public"
            elif identity.scope == "workbench":
                allowed = dependency.scope in {"public", "workbench"}
            elif identity.scope == "project":
                allowed = dependency.scope in {"public", "workbench"} or (
                    dependency.scope == "project"
                    and dependency.project == identity.project
                )
            if not allowed:
                target = dependency.scope
                if dependency.project:
                    target += f":{dependency.project}"
                findings.append(
                    ScopeFinding(
                        "dependency-scope-violation",
                        f"{identity.scope} dependency cannot target {target}: {dependency_name}",
                        identity.name,
                    )
                )
    return findings


def _frontmatter_name(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None
    try:
        value = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("name"), str):
        return None
    return value["name"].strip()


def _source_candidates(root: Path, project_ids: Iterable[str]) -> set[Path]:
    result: set[Path] = set()
    for base in (root / "skills" / "public", root / "skills" / "internal"):
        if not base.is_dir():
            continue
        result.update(
            child
            for child in base.iterdir()
            if child.is_dir() and not child.name.startswith(".") and (child / "SKILL.md").is_file()
        )
    for project in project_ids:
        base = root / project / "skills"
        if not base.is_dir():
            continue
        result.update(
            child
            for child in base.iterdir()
            if child.is_dir() and not child.name.startswith(".") and (child / "SKILL.md").is_file()
        )
    return result


def source_findings(
    identities: Mapping[str, SkillIdentity],
    *,
    root: Path = ROOT,
    project_ids: set[str] | None = None,
) -> list[ScopeFinding]:
    projects = project_ids or configured_project_ids(root / "configs" / "projects")
    findings: list[ScopeFinding] = []
    expected_sources: dict[Path, str] = {}
    for identity in identities.values():
        source = identity.source
        if source in expected_sources:
            findings.append(
                ScopeFinding(
                    "source-duplicate",
                    f"source is also owned by {expected_sources[source]}: {source}",
                    identity.name,
                )
            )
            continue
        expected_sources[source] = identity.name
        skill_file = source / "SKILL.md"
        if not skill_file.is_file():
            findings.append(
                ScopeFinding("source-missing", f"Skill source is missing: {source}", identity.name)
            )
            continue
        declared = _frontmatter_name(skill_file)
        if identity.contract_mode == "stage" and not (source / "stages.yaml").is_file():
            findings.append(ScopeFinding("stage-contract-missing", "stage contract is required", identity.name))
        if declared != identity.name or source.name != identity.name:
            findings.append(
                ScopeFinding(
                    "metadata-mismatch",
                    f"SKILL.md name {declared!r} does not match directory/registry",
                    identity.name,
                )
            )
        interface_path = source / "agents" / "openai.yaml"
        if interface_path.exists():
            try:
                metadata = yaml.safe_load(interface_path.read_text(encoding="utf-8"))
                display_name = metadata["interface"]["display_name"]
            except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError):
                display_name = None
            if display_name != identity.name:
                findings.append(ScopeFinding(
                    "display-name-mismatch",
                    "agents/openai.yaml interface.display_name must match the directory/registry name",
                    identity.name,
                ))

    for source in sorted(_source_candidates(root, projects)):
        if source not in expected_sources:
            findings.append(
                ScopeFinding(
                    "source-unregistered",
                    f"Skill source is not registered: {source.relative_to(root)}",
                    source.name,
                )
            )

    # Platform Source lives below skills/; Project Source belongs to its project.
    skills_root = root / "skills"
    if skills_root.is_dir():
        for child in sorted(skills_root.iterdir()):
            if child.is_dir() and (child / "SKILL.md").is_file():
                findings.append(
                    ScopeFinding(
                        "source-directory-scope-mismatch",
                        f"root Skill source is forbidden under skills/: {child.relative_to(root)}",
                        child.name,
                    )
                )
    for retired in (root / "public", root / "workbench", *(root / "skills" / project for project in projects)):
        if retired.is_dir() and any(retired.glob("*/SKILL.md")):
            findings.append(ScopeFinding(
                "source-directory-scope-mismatch",
                f"retired Skill Source root is forbidden: {retired.name}/",
            ))
    return findings


_PUBLIC_TEXT_SUFFIXES = frozenset(
    {".md", ".py", ".sh", ".bash", ".yaml", ".yml", ".json", ".toml", ".js", ".ts"}
)
_PRIVATE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:skills/internal/|skills/[a-z][a-z0-9-]*/|[a-z][a-z0-9-]*/skills/|apps/|configs/|rules/)"
)
_PRIVATE_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+(?:apps|workbench|skills)(?:\.|\s|$)",
    re.MULTILINE,
)
_MARKDOWN_LINK_RE = re.compile(r"\]\((?!https?://|mailto:|#)([^)]+)\)")
_MARKDOWN_CODE_RE = re.compile(r"`+([^`]+)`+", re.S)
_RELATIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])(\.\./[^\s\"'`)\]}]+)")


def _portable_dependency_text(path: Path, text: str) -> str:
    """Return text that can express an executable/path dependency.

    Prose may legitimately explain that a Public Skill cannot depend on a
    private Scope.  For Markdown, only links and code spans/fences are treated
    as dependency-bearing.  Scripts and machine-readable files are checked in
    full.
    """

    if path.suffix.lower() != ".md":
        return text
    fragments = [match.group(1) for match in _MARKDOWN_LINK_RE.finditer(text)]
    fragments.extend(match.group(1) for match in _MARKDOWN_CODE_RE.finditer(text))
    return "\n".join(fragments)


def public_portability_findings(identity: SkillIdentity) -> list[ScopeFinding]:
    if identity.scope != "public" or not identity.source.is_dir():
        return []
    findings: list[ScopeFinding] = []
    source = identity.source.resolve(strict=False)
    for path in sorted(identity.source.rglob("*")):
        if any(part in {".git", "__pycache__", ".cache"} for part in path.parts):
            continue
        if path.is_symlink():
            target = path.resolve(strict=False)
            try:
                target.relative_to(source)
            except ValueError:
                findings.append(
                    ScopeFinding(
                        "public-external-symlink",
                        f"public Skill symlink escapes its source unit: {path}",
                        identity.name,
                    )
                )
            continue
        if not path.is_file() or path.suffix.lower() not in _PUBLIC_TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        rel = path.relative_to(identity.source)
        dependency_text = _portable_dependency_text(path, text)
        if str(ROOT.resolve(strict=False)) in dependency_text or "WB_ROOT" in dependency_text:
            findings.append(
                ScopeFinding(
                    "public-workbench-root-dependency",
                    f"public Skill references the Workbench repository root: {rel}",
                    identity.name,
                )
            )
        if _PRIVATE_IMPORT_RE.search(dependency_text):
            findings.append(
                ScopeFinding(
                    "public-private-module-dependency",
                    f"public Skill imports a Workbench/Project module: {rel}",
                    identity.name,
                )
            )
        if _PRIVATE_PATH_RE.search(dependency_text):
            findings.append(
                ScopeFinding(
                    "public-private-path-dependency",
                    f"public Skill references a private repository path: {rel}",
                    identity.name,
                )
            )
        for match in _RELATIVE_PATH_RE.finditer(dependency_text):
            raw = match.group(1).split("#", 1)[0]
            target = (path.parent / raw).resolve(strict=False)
            try:
                target.relative_to(source)
            except ValueError:
                findings.append(
                    ScopeFinding(
                        "public-relative-path-escape",
                        f"public Skill path escapes its source unit: {rel} -> {raw}",
                        identity.name,
                    )
                )
        for match in _MARKDOWN_LINK_RE.finditer(text):
            raw = match.group(1).split("#", 1)[0].strip()
            if not raw or raw.startswith(("/", "~")):
                continue
            target = (path.parent / raw).resolve(strict=False)
            try:
                target.relative_to(source)
            except ValueError:
                findings.append(
                    ScopeFinding(
                        "public-relative-path-escape",
                        f"public Skill link escapes its source unit: {rel} -> {raw}",
                        identity.name,
                    )
                )
    return findings


def validate_identities(
    identities: Mapping[str, SkillIdentity],
    *,
    root: Path = ROOT,
    check_sources: bool = True,
) -> list[ScopeFinding]:
    findings = dependency_findings(identities)
    if check_sources:
        findings.extend(source_findings(identities, root=root))
        for identity in identities.values():
            findings.extend(public_portability_findings(identity))
    return findings


def assert_valid(
    identities: Mapping[str, SkillIdentity],
    *,
    root: Path = ROOT,
    check_sources: bool = True,
) -> None:
    findings = validate_identities(identities, root=root, check_sources=check_sources)
    if findings:
        first = findings[0]
        prefix = f"{first.skill}: " if first.skill else ""
        raise SkillScopeError(prefix + first.message)
