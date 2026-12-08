#!/usr/bin/env python3
"""Validate global Skill registration and render routing compatibility.

Business Stage contracts live in their authoritative Public, Workbench, or
Project Skill Source.
This global control plane owns structural Scope identity, dependencies,
routing, and the inventory of optional execution extensions.  Source and
Host projection paths are derived by sn-create-skill governance.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import yaml

from apps.agent.routing_normalization import normalize_phrase
from apps.agent import portable_stages, skill_scope
from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.skill_access import workbench_skill_view
from apps.workspace.config_store import ConfigStoreError, load_skill_registry


DEFAULT_CONFIG = WB_ROOT / "configs" / "skills.yaml"
SCHEMA_PATH = (
    WB_ROOT / "apps" / "agent" / "conf" / "schemas" / "skills-control-plane.schema.json"
)
GENERATED_HEADER = "# GENERATED FROM configs/skills.yaml; DO NOT EDIT.\n"
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")

CATEGORIES = {"public", "internal_service", "internal_adapter", "scoped_service", "legacy"}
VISIBILITIES = {"public", "developer", "hidden", "legacy"}
SEMANTIC_MODES = {"global", "gated", "scoped", "never"}
ROUTE_KINDS = {"business", "operator", "migration"}
EXPLICIT_MODES = {"allow", "gated", "operator", "legacy", "deny"}
OWNERSHIP_MODES = {"global", "scoped", "never"}
SCOPE_KINDS = {"global", "host", "project", "internal", "legacy"}
GENERATED_PATHS = {
    "routing": WB_ROOT / "apps" / "agent" / "conf" / "skill-routing.yaml",
}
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
    generated_count: int

    def as_dict(self) -> dict[str, int]:
        return {
            "public_count": self.public_count,
            "workbench_count": self.workbench_count,
            "project_count": self.project_count,
            "invalid_count": self.invalid_count,
            "stage_count": self.stage_count,
            "generated_count": self.generated_count,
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
    if category == "public" and skill != "sn-chat":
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
    if skill == "sn-chat" and (semantic != "never" or canonical != "never"):
        raise SkillControlPlaneError(
            "sn-chat must remain an entry router, not a canonical owner"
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


def _validate_routes(routing: dict[str, Any], skills: dict[str, Any]) -> None:
    route_kinds = _mapping(routing.get("route_kinds"), "control_plane.routing.route_kinds")
    routes = routing.get("routes")
    if not isinstance(routes, list):
        raise SkillControlPlaneError("control_plane.routing.routes must be an array")
    route_ids: set[str] = set()
    phrases: dict[str, str] = {}
    for index, route_value in enumerate(routes):
        route = _mapping(route_value, f"control_plane.routing.routes[{index}]")
        route_id = _string(route.get("id"), f"control_plane.routing.routes[{index}].id")
        if route_id in route_ids:
            raise SkillControlPlaneError(f"duplicate route id: {route_id}")
        route_ids.add(route_id)
        kind = _enum(
            route.get("kind", route_kinds.get(route_id)),
            ROUTE_KINDS,
            f"control_plane.routing.routes.{route_id}.kind",
        )
        target = _mapping(route.get("target"), f"control_plane.routing.routes.{route_id}.target")
        skill = _string(target.get("skill"), f"control_plane.routing.routes.{route_id}.target.skill")
        if skill == "wb-design":
            raise SkillControlPlaneError("wb-design live route remains")
        if skill not in skills:
            raise SkillControlPlaneError(f"route {route_id} references missing Skill: {skill}")
        if skills[skill]["structure"]["scope"] == "project":
            policy = _project_routing_policy(skill, skills[skill])
            if policy["explicit_user"] == "deny":
                raise SkillControlPlaneError(f"route {route_id}: hidden project owner cannot be a user target")
        if skill.startswith(("wb-", "sn-")):
            category = skills[skill]["taxonomy"]["category"]
            canonical = skills[skill]["ownership"]["canonical"]
            if kind == "operator" and canonical != "never" and skill != "sn-cli-ops":
                raise SkillControlPlaneError(
                    f"route {route_id}: operator target must not be canonical owner"
                )
            if category == "internal_adapter":
                raise SkillControlPlaneError(f"route {route_id}: adapter cannot be a target")
            if kind == "business" and category in {"internal_service", "legacy"}:
                raise SkillControlPlaneError(
                    f"route {route_id}: {category} cannot use business route"
                )
            if kind == "operator" and category not in {
                "internal_service",
                "scoped_service",
            }:
                raise SkillControlPlaneError(
                    f"route {route_id}: operator target category is invalid"
                )
            if kind == "migration" and category != "legacy":
                raise SkillControlPlaneError(
                    f"route {route_id}: migration route requires legacy target"
                )
            if category == "legacy" and kind != "migration":
                raise SkillControlPlaneError(f"route {route_id}: legacy target requires migration kind")
        exact = route.get("exact_phrases")
        if not isinstance(exact, list) or not exact:
            raise SkillControlPlaneError(f"route {route_id}: exact_phrases must be non-empty")
        for phrase_value in exact:
            phrase = _string(phrase_value, f"route {route_id}.exact_phrases")
            normalized = normalize_phrase(phrase)
            if normalized in phrases:
                raise SkillControlPlaneError(
                    f"duplicate exact phrase in {phrases[normalized]} and {route_id}: {phrase}"
                )
            phrases[normalized] = route_id
    if set(route_kinds) != route_ids:
        raise SkillControlPlaneError(
            "control_plane.routing.route_kinds must exactly match route ids"
        )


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
    _validate_routes(_mapping(control.get("routing"), "control_plane.routing"), skills)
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


def compatibility_view(path: Path = DEFAULT_CONFIG) -> dict[str, dict[str, Any]]:
    payload = load_control_plane(path)
    result: dict[str, dict[str, Any]] = {}
    for skill, raw in payload["skills"].items():
        if skill.startswith(("wb-", "sn-")):
            deployment = workbench_skill_view(raw, context=f"skills.{skill}")
            result[skill] = {
                "status": "native_v4",
                **copy.deepcopy(deployment),
            }
        else:
            result[skill] = {
                "status": "compat",
                "source_schema": "project",
                "enabled": raw.get("enabled"),
                "structure": copy.deepcopy(raw.get("structure")),
                "projects": copy.deepcopy(raw.get("projects", [])),
                "owner": raw.get("owner"),
            }
    return result


def _routing_compatibility_view(payload: Mapping[str, Any]) -> dict[str, Any]:
    document = copy.deepcopy(payload["control_plane"]["routing"])
    route_kinds = document.pop("route_kinds", {})
    retired = skill_scope.retired_host_skills(payload)
    document["retired_skills"] = sorted(retired)
    document["routes"] = [route for route in document["routes"] if route["target"]["skill"] not in retired]
    for field in ("automatic_skills", "explicit_only_skills", "semantic_only_skills"):
        document[field] = [name for name in document.get(field, []) if name not in retired]
    families = []
    for family in document["intent_families"]:
        members = [name for name in family["skills"] if name not in retired]
        if members:
            family["skills"] = members
            if family["entry_skill"] in retired:
                family["entry_skill"] = members[0]
            families.append(family)
    document["intent_families"] = families
    if document.get("fallback_skill") in retired:
        document["fallback_skill"] = None
        document["semantic_routing"]["enabled"] = False
    for route in document.get("routes", []):
        if "kind" not in route:
            route["kind"] = route_kinds[route["id"]]
    document["skill_policies"] = {
        skill: {
            "category": deployment["taxonomy"]["category"],
            "visibility": deployment["visibility"],
            "semantic": deployment["routing"]["semantic"],
            "object_gate": copy.deepcopy(deployment["routing"].get("object_gate")),
            "explicit_user": deployment["invocation"]["explicit_user"],
            "canonical": deployment["ownership"]["canonical"],
            "scope": deployment["scope"]["kind"],
            "projects": copy.deepcopy(deployment.get("projects", [])),
        }
        for skill, raw in payload["skills"].items()
        for deployment in [workbench_skill_view(raw, context=f"skills.{skill}")]
        if skill.startswith(("wb-", "sn-"))
    }
    document.setdefault("schema_version", 1)
    document["skill_policies"].update({
        skill: _project_routing_policy(skill, raw)
        for skill, raw in payload["skills"].items()
        if raw["structure"]["scope"] == "project"
    })
    return document


def routing_compatibility_view(path: Path = DEFAULT_CONFIG) -> dict[str, Any]:
    """Return the legacy router view directly from the v2 control plane."""

    return _routing_compatibility_view(load_control_plane(path))


def _render_routing(payload: Mapping[str, Any]) -> str:
    document = _routing_compatibility_view(payload)
    # Keep the legacy reader payload stable: route kind is v2 metadata consumed
    # by the M2 router and harmless to the current parser.
    return GENERATED_HEADER + yaml.safe_dump(document, allow_unicode=True, sort_keys=False)


def rendered_artifacts(payload: Mapping[str, Any]) -> dict[Path, str]:
    return {
        GENERATED_PATHS["routing"]: _render_routing(payload),
    }


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def write_generated(payload: Mapping[str, Any]) -> tuple[Path, ...]:
    artifacts = rendered_artifacts(payload)
    for path, content in artifacts.items():
        _atomic_write(path, content)
    return tuple(artifacts)


def check_generated(payload: Mapping[str, Any]) -> list[str]:
    issues: list[str] = []
    artifacts = rendered_artifacts(payload)
    for path, expected in artifacts.items():
        try:
            actual = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            issues.append(f"missing generated artifact: {display_path(path)}")
            continue
        if actual != expected:
            issues.append(f"generated artifact diverged: {display_path(path)}")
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
        generated_count=len(rendered_artifacts(payload)),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workbench Skill control-plane doctor")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("validate")
    subparsers.add_parser("doctor")
    subparsers.add_parser("generate")
    subparsers.add_parser("check-generated")
    args = parser.parse_args(argv)
    try:
        payload = load_control_plane(Path(args.config).resolve())
        if args.command == "generate":
            written = write_generated(payload)
            print(json.dumps({"written": [display_path(path) for path in written]}, ensure_ascii=False, indent=2))
            return 0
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
