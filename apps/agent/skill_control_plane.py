#!/usr/bin/env python3
"""Validate global Skill registration.

Business Stage contracts live in their authoritative Public, Workbench, or
Project Skill Source.
This global control plane owns structural Scope identity, dependencies and
the inventory of optional execution extensions.  Source and Host projection
paths are derived by sn-create-skill governance.  Host turns are never routed
to a Skill, so the control plane carries no routing table.
"""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from apps.agent import portable_stages, skill_scope
from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.skill_access import workbench_skill_view
from apps.workspace.config_store import ConfigStoreError, load_skill_registry


DEFAULT_CONFIG = WB_ROOT / "configs" / "skills.yaml"
SCHEMA_PATH = (
    WB_ROOT / "apps" / "agent" / "conf" / "schemas" / "skills-control-plane.schema.json"
)
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")

CATEGORIES = {"public", "internal_service", "internal_adapter", "scoped_service", "legacy"}
VISIBILITIES = {"public", "developer", "hidden", "legacy"}
SEMANTIC_MODES = {"global", "gated", "scoped", "never"}
EXPLICIT_MODES = {"allow", "gated", "operator", "legacy", "deny"}
OWNERSHIP_MODES = {"global", "scoped", "never"}
SCOPE_KINDS = {"global", "host", "project", "internal", "legacy"}
RETIRED_ROUTING_ARTIFACTS = (
    WB_ROOT / "apps" / "agent" / "conf" / "skill-routing.yaml",
    WB_ROOT / "apps" / "agent" / "conf" / "skill-routing-cases.json",
    WB_ROOT / "apps" / "agent" / "skill_router.py",
    WB_ROOT / "skills" / "internal" / "sn-chat",
)
RETIRED_EXECUTION_ARTIFACTS = (
    WB_ROOT / "configs" / "skills-execution.yaml",
    WB_ROOT / "apps" / "agent" / "conf" / "schemas" / "skill-execution.schema.json",
    WB_ROOT / "skills" / "internal" / "sn-subagent" / "config" / "stages.json",
)
RETIRED_DISCOVERY_ARTIFACTS = (
    WB_ROOT / "apps" / "agent" / "conf" / "skill-runtime.yaml",
    WB_ROOT / "apps" / "agent" / "skill_projection.py",
)
RETIRED_GLOBAL_SKILL_CONFIGS = (WB_ROOT / "configs" / "wb-design.yaml",)
RETIRED_WB_DESIGN_LIVE_PATHS = (
    WB_ROOT / "skills" / "internal" / "wb-design",
    WB_ROOT / "apps" / "agent" / "design_controller.py",
    WB_ROOT / "apps" / "agent" / "design_manager.py",
    WB_ROOT / "apps" / "agent" / "conf" / "schemas" / "wb-design-workflow.schema.json",
)
WB_DESIGN_REGISTRIES = (
    WB_ROOT / "apps" / "agent" / "app.json",
    WB_ROOT / "apps" / "workspace" / "conf" / "agent-commands.yaml",
    WB_ROOT / "apps" / "workspace" / "conf" / "managers.yaml",
    WB_ROOT / "apps" / "workspace" / "conf" / "workspace.yaml",
)


class SkillControlPlaneError(ValueError):
    """The v4 Skill registration control plane is invalid or divergent."""


@dataclass(frozen=True)
class ControlPlaneReport:
    public_count: int
    workbench_count: int
    project_count: int
    invalid_count: int
    stage_count: int

    def as_dict(self) -> dict[str, int]:
        return {
            "public_count": self.public_count,
            "workbench_count": self.workbench_count,
            "project_count": self.project_count,
            "invalid_count": self.invalid_count,
            "stage_count": self.stage_count,
        }


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SkillControlPlaneError(f"{field} must be an object")
    return value


def _string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SkillControlPlaneError(f"{field} must be a non-empty string")
    return value.strip()


def _enum(value: object, allowed: set[str], field: str) -> str:
    item = _string(value, field)
    if item not in allowed:
        raise SkillControlPlaneError(
            f"{field} must be one of {', '.join(sorted(allowed))}"
        )
    return item


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as exc:
        raise SkillControlPlaneError(f"config not found: {display_path(path)}") from exc
    except yaml.YAMLError as exc:
        raise SkillControlPlaneError(f"invalid YAML {display_path(path)}: {exc}") from exc
    return _mapping(payload, display_path(path))


def _validate_schema_contract(path: Path = SCHEMA_PATH) -> None:
    """Keep the checked-in JSON Schema aligned with the executable validator.

    The runtime intentionally has no third-party JSON Schema dependency.  The
    Python validator enforces cross-field invariants; this check prevents its
    legal enums and root contract from drifting away from the portable schema.
    """

    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise SkillControlPlaneError(
            f"invalid control-plane schema {display_path(path)}: {exc}"
        ) from exc
    if not isinstance(schema, dict) or schema.get("title") != "Workbench Skill control plane v4":
        raise SkillControlPlaneError("control-plane schema title is invalid")
    expected = {
        "skill_scope": set(skill_scope.STRUCTURE_SCOPES),
        "category": CATEGORIES,
        "visibility": VISIBILITIES,
        "semantic": SEMANTIC_MODES,
        "explicit_user": EXPLICIT_MODES,
        "canonical": OWNERSHIP_MODES,
        "routing_scope": SCOPE_KINDS,
    }
    try:
        actual = schema["x-workbench-enums"]
    except KeyError as exc:
        raise SkillControlPlaneError("control-plane schema lacks x-workbench-enums") from exc
    for name, values in expected.items():
        if set(actual.get(name, [])) != values:
            raise SkillControlPlaneError(
                f"control-plane schema enum drift: {name}"
            )


def _validate_structure(skill: str, raw: dict[str, Any]) -> None:
    structure = _mapping(raw.get("structure"), f"skills.{skill}.structure")
    unknown = sorted(set(structure) - {"scope", "project", "dependencies"})
    if unknown:
        raise SkillControlPlaneError(
            f"skills.{skill}.structure has unknown keys: {', '.join(unknown)}"
        )
    scope = _enum(
        structure.get("scope"),
        set(skill_scope.STRUCTURE_SCOPES),
        f"skills.{skill}.structure.scope",
    )
    dependencies = structure.get("dependencies")
    if not isinstance(dependencies, list) or not all(
        isinstance(item, str) and SKILL_RE.fullmatch(item) for item in dependencies
    ):
        raise SkillControlPlaneError(
            f"skills.{skill}.structure.dependencies must be a Skill name array"
        )
    if len(dependencies) != len(set(dependencies)) or skill in dependencies:
        raise SkillControlPlaneError(
            f"skills.{skill}.structure.dependencies contains duplicates or self"
        )
    project = structure.get("project")
    if scope == "project":
        if not isinstance(project, str) or not project.strip():
            raise SkillControlPlaneError(
                f"skills.{skill}.structure.project is required for project Scope"
            )
        if raw.get("projects") != [project]:
            raise SkillControlPlaneError(
                f"skills.{skill}.projects must equal [{project}] for project Scope"
            )
    elif project is not None:
        raise SkillControlPlaneError(
            f"skills.{skill}.structure.project is only valid for project Scope"
        )


def _validate_native_skill(skill: str, raw: dict[str, Any]) -> None:
    if not isinstance(raw.get("enabled"), bool):
        raise SkillControlPlaneError(f"skills.{skill}.enabled must be boolean")
    taxonomy = _mapping(raw.get("taxonomy"), f"skills.{skill}.taxonomy")
    category = _enum(
        taxonomy.get("category"), CATEGORIES, f"skills.{skill}.taxonomy.category"
    )
    visibility = _enum(raw.get("visibility"), VISIBILITIES, f"skills.{skill}.visibility")
    routing = _mapping(raw.get("routing"), f"skills.{skill}.routing")
    semantic = _enum(
        routing.get("semantic"), SEMANTIC_MODES, f"skills.{skill}.routing.semantic"
    )
    invocation = _mapping(raw.get("invocation"), f"skills.{skill}.invocation")
    explicit = _enum(
        invocation.get("explicit_user"),
        EXPLICIT_MODES,
        f"skills.{skill}.invocation.explicit_user",
    )
    ownership = _mapping(raw.get("ownership"), f"skills.{skill}.ownership")
    canonical = _enum(
        ownership.get("canonical"),
        OWNERSHIP_MODES,
        f"skills.{skill}.ownership.canonical",
    )
    scope = _mapping(raw.get("scope"), f"skills.{skill}.scope")
    scope_kind = _enum(scope.get("kind"), SCOPE_KINDS, f"skills.{skill}.scope.kind")
    permissions = _mapping(raw.get("permissions"), f"skills.{skill}.permissions")
    operations = permissions.get("operations")
    if not isinstance(operations, list) or not operations or not all(
        isinstance(item, str) and item.strip() for item in operations
    ):
        raise SkillControlPlaneError(
            f"skills.{skill}.permissions.operations must be a non-empty string array"
        )

    if category == "internal_adapter":
        expected = ("hidden", "never", "deny", "never", "internal")
        actual = (visibility, semantic, explicit, canonical, scope_kind)
        if actual != expected:
            raise SkillControlPlaneError(
                f"{skill}: internal_adapter requires visibility=hidden, semantic=never, "
                "explicit=deny, canonical=never, scope=internal"
            )
    if category == "internal_service" and (semantic != "never" or canonical != "never"):
        raise SkillControlPlaneError(
            f"{skill}: internal_service cannot enter semantic ownership"
        )
    if category == "public":
        if (visibility, semantic, explicit, canonical, scope_kind) != (
            "public",
            "global",
            "allow",
            "global",
            "global",
        ):
            raise SkillControlPlaneError(
                f"{skill}: public business owner fields are inconsistent"
            )
    if category == "scoped_service":
        if semantic not in {"gated", "scoped"} or canonical != "scoped":
            raise SkillControlPlaneError(
                f"{skill}: scoped_service requires gated/scoped semantic and scoped ownership"
            )
        if scope_kind not in {"host", "project"}:
            raise SkillControlPlaneError(
                f"{skill}: scoped_service requires host or project scope"
            )
    if semantic == "gated" and not isinstance(routing.get("object_gate"), dict):
        raise SkillControlPlaneError(f"{skill}: gated semantic requires routing.object_gate")
    if semantic == "gated":
        gate = _mapping(routing.get("object_gate"), f"skills.{skill}.routing.object_gate")
        objects = gate.get("objects")
        if gate.get("type") != "host_runtime_object" or not isinstance(objects, list) or not objects:
            raise SkillControlPlaneError(
                f"{skill}: gated semantic requires a non-empty host_runtime_object gate"
            )
    if semantic == "scoped" and scope_kind != "project":
        raise SkillControlPlaneError(f"{skill}: scoped semantic requires project scope")
    if scope_kind == "project":
        projects = raw.get("projects")
        if not isinstance(projects, list) or not projects or len(projects) != len(set(projects)):
            raise SkillControlPlaneError(f"{skill}: project scope requires unique projects allowlist")
    if category == "legacy" and not (
        visibility == "legacy"
        and semantic == "never"
        and explicit == "legacy"
        and canonical == "never"
        and scope_kind == "legacy"
    ):
        raise SkillControlPlaneError(f"{skill}: legacy fields are inconsistent")


def _project_routing_policy(skill: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Project routing stays optional and does not change its business contract mode."""
    present = {"visibility", "routing", "invocation"} & raw.keys()
    if present and len(present) != 3:
        raise SkillControlPlaneError(f"{skill}: project routing requires visibility, routing and invocation together")
    visibility = _enum(raw.get("visibility", "public"), VISIBILITIES, f"{skill}.visibility")
    routing = _mapping(raw.get("routing", {"semantic": "scoped"}), f"{skill}.routing")
    invocation = _mapping(raw.get("invocation", {"explicit_user": "allow"}), f"{skill}.invocation")
    if set(routing) != {"semantic"} or set(invocation) != {"explicit_user"}:
        raise SkillControlPlaneError(f"{skill}: project routing/invocation has unknown keys")
    semantic = _enum(routing.get("semantic"), {"scoped", "never"}, f"{skill}.routing.semantic")
    explicit = _enum(invocation.get("explicit_user"), {"allow", "deny"}, f"{skill}.invocation.explicit_user")
    if visibility == "hidden" and (semantic != "never" or explicit != "deny"):
        raise SkillControlPlaneError(f"{skill}: hidden project Skill must deny user and semantic routing")
    return {
        "category": "internal_service" if visibility == "hidden" else "scoped_service",
        "visibility": visibility, "semantic": semantic, "object_gate": None,
        "explicit_user": explicit, "canonical": "never" if semantic == "never" else "scoped",
        "scope": "project", "projects": list(raw["projects"]),
    }


def _validate_relationships(skills: dict[str, Any]) -> None:
    for name, raw in skills.items():
        relations = raw.get("relationships", [])
        if not isinstance(relations, list):
            raise SkillControlPlaneError(f"{name}.relationships must be an array")
        seen: set[tuple[str, str]] = set()
        for relation in relations:
            item = _mapping(relation, f"{name}.relationships[]")
            if set(item) - {"kind", "target", "condition", "grant_policy"}:
                raise SkillControlPlaneError(f"{name}: unknown relationship fields")
            kind = _enum(item.get("kind"), {"handoff_to", "consumes_contract", "produces_contract", "related"}, f"{name}.relationships.kind")
            target = _string(item.get("target"), f"{name}.relationships.target")
            if (kind, target) in seen:
                raise SkillControlPlaneError(f"{name}: duplicate relationship {kind} {target}")
            seen.add((kind, target))
            if "condition" in item:
                _string(item["condition"], f"{name}.relationships.condition")
            if kind in {"handoff_to", "related"}:
                if target not in skills or target == name:
                    raise SkillControlPlaneError(f"{name}: unknown or self relationship target {target}")
                source_scope, target_scope = raw["structure"], skills[target]["structure"]
                if source_scope["scope"] == "public" and target_scope["scope"] != "public":
                    raise SkillControlPlaneError(f"{name}: Public relationship cannot require internal owner {target}")
                if target_scope["scope"] == "project" and source_scope.get("project") != target_scope["project"]:
                    raise SkillControlPlaneError(f"{name}: cross-project relationship to {target}")
            if kind == "handoff_to":
                _enum(item.get("grant_policy"), {"inherit_within_scope", "explicit_user"}, f"{name}.relationships.grant_policy")
            elif "grant_policy" in item:
                raise SkillControlPlaneError(f"{name}: only handoff_to declares grant_policy")


def _validate_adapters(control: dict[str, Any], skills: dict[str, Any]) -> None:
    adapters = _mapping(control.get("adapters"), "control_plane.adapters")
    for adapter, raw_value in adapters.items():
        raw = _mapping(raw_value, f"control_plane.adapters.{adapter}")
        skill = skills.get(adapter)
        if not isinstance(skill, dict):
            raise SkillControlPlaneError(f"adapter declaration references missing Skill: {adapter}")
        if skill.get("taxonomy", {}).get("category") != "internal_adapter":
            raise SkillControlPlaneError(f"adapter declaration is not internal_adapter: {adapter}")
        if not isinstance(raw.get("optional"), bool):
            raise SkillControlPlaneError(f"control_plane.adapters.{adapter}.optional must be boolean")
        capabilities = raw.get("capabilities")
        if not isinstance(capabilities, list) or not capabilities or not all(
            isinstance(item, str) and item for item in capabilities
        ):
            raise SkillControlPlaneError(
                f"control_plane.adapters.{adapter}.capabilities must be a non-empty string array"
            )
def load_control_plane(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    _validate_schema_contract()
    try:
        payload = load_skill_registry(path).data
    except (OSError, ConfigStoreError) as exc:
        raise SkillControlPlaneError(str(exc)) from exc
    if payload.get("schema_version") != 4:
        raise SkillControlPlaneError("configs/skills.yaml schema_version must be 4")
    skills = _mapping(payload.get("skills"), "skills")
    control = _mapping(payload.get("control_plane"), "control_plane")
    try:
        skill_scope.projection_home_environments_from_payload(payload)
    except skill_scope.SkillScopeError as exc:
        raise SkillControlPlaneError(str(exc)) from exc
    lifecycle = _mapping(control.get("lifecycle"), "control_plane.lifecycle")
    if lifecycle.get("legacy_new_starts") is not False:
        raise SkillControlPlaneError("control_plane.lifecycle.legacy_new_starts must be false")
    if "wb-design" in skills:
        raise SkillControlPlaneError("wb-design live registration remains")
    for skill, raw_value in skills.items():
        if not isinstance(skill, str) or not SKILL_RE.fullmatch(skill):
            raise SkillControlPlaneError(f"invalid Skill id: {skill!r}")
        raw = _mapping(raw_value, f"skills.{skill}")
        _validate_structure(skill, raw)
        if skill.startswith(("wb-", "sn-")):
            deployment = workbench_skill_view(raw, context=f"skills.{skill}")
            _validate_native_skill(skill, deployment)
            if raw["taxonomy"]["category"] == "legacy":
                raise SkillControlPlaneError(f"live legacy Skill is not allowed: {skill}")
        else:
            _project_routing_policy(skill, raw)
    _validate_relationships(skills)
    _validate_adapters(control, skills)
    if "routing" in control:
        raise SkillControlPlaneError("control_plane.routing is retired; host turns are not routed to Skills")
    try:
        identities = skill_scope.identities_from_payload(payload)
    except skill_scope.SkillScopeError as exc:
        raise SkillControlPlaneError(str(exc)) from exc
    dependency_issues = skill_scope.dependency_findings(identities)
    if dependency_issues:
        raise SkillControlPlaneError(dependency_issues[0].message)
    try:
        stage_catalog = portable_stages.discover()
    except portable_stages.PortableStageError as exc:
        raise SkillControlPlaneError(str(exc)) from exc
    unknown_owners = sorted(set(stage_catalog) - set(skills))
    from apps.agent.stage_entry import StageEntryError, validate_bindings
    try:
        validate_bindings(payload, stage_catalog)
    except StageEntryError as exc:
        raise SkillControlPlaneError(str(exc)) from exc
    if unknown_owners:
        raise SkillControlPlaneError(
            "portable Stage owners are not registered: " + ", ".join(unknown_owners)
        )
    return payload


def check_generated(payload: Mapping[str, Any]) -> list[str]:
    """Report retired artifacts that must not reappear in the live tree."""

    del payload
    issues: list[str] = []
    for retired_path in RETIRED_ROUTING_ARTIFACTS:
        if retired_path.exists():
            issues.append(f"retired Skill routing artifact remains: {display_path(retired_path)}")
    for retired_path in RETIRED_EXECUTION_ARTIFACTS:
        if retired_path.exists():
            issues.append(
                f"retired central execution artifact remains: {display_path(retired_path)}"
            )
    for retired_path in RETIRED_DISCOVERY_ARTIFACTS:
        if retired_path.exists():
            issues.append(
                f"retired discovery/projection artifact remains: {display_path(retired_path)}"
            )
    for retired_path in RETIRED_GLOBAL_SKILL_CONFIGS:
        if retired_path.exists():
            issues.append(f"retired global Skill config remains: {display_path(retired_path)}")
    for retired_path in RETIRED_WB_DESIGN_LIVE_PATHS:
        if retired_path.exists():
            issues.append(f"retired wb-design live path remains: {display_path(retired_path)}")
    for registry_path in WB_DESIGN_REGISTRIES:
        if "wb-design" in registry_path.read_text(encoding="utf-8"):
            issues.append(f"wb-design live registry entry remains: {display_path(registry_path)}")
    return issues


def report(payload: Mapping[str, Any]) -> ControlPlaneReport:
    counts = {
        scope: sum(
            1
            for raw in payload["skills"].values()
            if raw["structure"]["scope"] == scope
        )
        for scope in skill_scope.STRUCTURE_SCOPES
    }
    return ControlPlaneReport(
        public_count=counts["public"],
        workbench_count=counts["workbench"],
        project_count=counts["project"],
        invalid_count=0,
        stage_count=len(portable_stages.stage_ids()),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workbench Skill control-plane doctor")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("validate")
    subparsers.add_parser("doctor")
    subparsers.add_parser("check-generated")
    args = parser.parse_args(argv)
    try:
        payload = load_control_plane(Path(args.config).resolve())
        if args.command == "check-generated":
            issues = check_generated(payload)
            if issues:
                for issue in issues:
                    print(f"ERROR: {issue}")
                return 2
        result = report(payload).as_dict()
        result["status"] = "pass"
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except SkillControlPlaneError as exc:
        print(json.dumps({"status": "fail", "invalid_count": 1, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
