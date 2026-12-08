#!/usr/bin/env python3
"""Deterministic Workbench fast router for explicit skills and exact aliases."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import sys
from typing import Any

from apps.agent.routing_normalization import normalize_phrase
from apps.agent import skill_control_plane
from apps.workspace.project_scope import infer_project_from_path
from apps.workspace.config_layers import load_document
from apps.workspace.paths import WB_ROOT


DEFAULT_CONFIG = WB_ROOT / "apps" / "agent" / "conf" / "skill-routing.yaml"
DEFAULT_SOURCE_CONFIG = WB_ROOT / "configs" / "skills.yaml"
DEFAULT_INDEX = WB_ROOT / "skills" / "index.json"
EXPLICIT_SKILL_RE = re.compile(r"\$([A-Za-z0-9][A-Za-z0-9._-]*)")
MODEL_STAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9_]*$")
USER_INTENT_FAMILY_IDS = ("ask", "design", "work", "operate", "deliver", "learn")
ROUTE_KINDS = {"business", "operator", "migration"}
SEMANTIC_MODES = {"global", "gated", "scoped", "never"}


class RoutingConfigError(ValueError):
    """Raised when the deterministic routing config is invalid."""


@dataclass(frozen=True)
class ResolvedContext:
    """Request-side context, intentionally distinct from Skill scope policy."""

    kind: str
    project_id: str | None
    cwd: str
    source: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _skill_records(
    index_path: Path,
) -> tuple[dict[str, dict[str, Any]], set[str], set[str]]:
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RoutingConfigError(f"skill index 不存在: {index_path}") from exc
    except json.JSONDecodeError as exc:
        raise RoutingConfigError(f"skill index 不是合法 JSON: {index_path}: {exc}") from exc
    if payload.get("schema_version") != 3:
        raise RoutingConfigError(f"skill index schema_version 必须是 3: {index_path}")
    skills = payload.get("skills")
    if not isinstance(skills, list):
        raise RoutingConfigError(f"skill index 缺少 skills array: {index_path}")
    records: dict[str, dict[str, Any]] = {}
    for item in skills:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise RoutingConfigError(f"skill index 包含无效记录: {index_path}")
        name = item["name"].strip()
        if not name or name in records:
            raise RoutingConfigError(f"skill index 包含空名称或重复名称: {name!r}")
        records[name] = item
    invalid_scopes = sorted(
        name
        for name, item in records.items()
        if item.get("scope") not in {"public", "workbench", "project"}
    )
    if invalid_scopes:
        raise RoutingConfigError(
            "skill index 包含无效结构 Scope: " + ", ".join(invalid_scopes)
        )
    internal_skills = {
        name
        for name, item in records.items()
        if item.get("enabled", True) is True
        and item.get("explicit_user") == "deny"
    }
    root_routable = {
        name
        for name, item in records.items()
        if item.get("enabled", True) is True
        and item.get("scope") in {"public", "workbench"}
        and name not in internal_skills
    }
    return records, root_routable, internal_skills


def load_config(
    config_path: Path = DEFAULT_SOURCE_CONFIG,
    index_path: Path = DEFAULT_INDEX,
    *,
    catalog_path: Path | None = None,
) -> dict[str, Any]:
    try:
        payload = load_document(config_path)
    except FileNotFoundError as exc:
        raise RoutingConfigError(f"路由配置不存在: {config_path}") from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise RoutingConfigError(f"路由配置无法解析: {config_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RoutingConfigError("路由配置必须是 YAML object")
    if payload.get("schema_version") in {2, 3, 4}:
        try:
            payload = skill_control_plane.routing_compatibility_view(config_path)
        except skill_control_plane.SkillControlPlaneError as exc:
            raise RoutingConfigError(f"路由 control plane 无效: {config_path}: {exc}") from exc

    (
        skill_records,
        root_routable_skills,
        internal_skills,
    ) = _skill_records(index_path)
    known_skills = set(skill_records)
    retired = payload.get("retired_skills", [])
    if not isinstance(retired, list) or not all(isinstance(name, str) and name in known_skills for name in retired):
        raise RoutingConfigError("retired_skills 必须是已注册 Skill 名称数组")
    active_skills = known_skills.difference(retired)
    root_routable_skills &= active_skills
    routable_root_skills = root_routable_skills
    raw_policies = payload.get("skill_policies")
    if not isinstance(raw_policies, dict):
        raise RoutingConfigError("skill_policies 必须是 YAML object")
    skill_policies: dict[str, dict[str, Any]] = {}
    for skill, raw_policy in raw_policies.items():
        if skill not in known_skills or not isinstance(raw_policy, dict):
            raise RoutingConfigError(f"skill_policies 包含未知或非法 Skill: {skill}")
        required_policy = {
            "category",
            "visibility",
            "semantic",
            "object_gate",
            "explicit_user",
            "canonical",
            "scope",
            "projects",
        }
        if set(raw_policy) != required_policy:
            raise RoutingConfigError(f"skill_policies.{skill} 字段无效")
        if raw_policy.get("semantic") not in SEMANTIC_MODES:
            raise RoutingConfigError(f"skill_policies.{skill}.semantic 无效")
        skill_policies[skill] = dict(raw_policy)
    missing_wb_policies = sorted(
        skill for skill in known_skills if skill.startswith(("wb-", "sn-")) and skill not in skill_policies
    )
    if missing_wb_policies:
        raise RoutingConfigError(
            "wb-* Skill 缺少 native-v2 policy: " + ", ".join(missing_wb_policies)
        )
    fallback = payload.get("fallback_skill")
    if (fallback is None and not retired) or (
        fallback is not None and (not isinstance(fallback, str) or fallback not in active_skills)
    ):
        raise RoutingConfigError(f"fallback_skill 未注册: {fallback!r}")
    if fallback is not None and fallback not in root_routable_skills:
        raise RoutingConfigError(f"fallback_skill 未进入 root 可路由面: {fallback}")

    intent_families = payload.get("intent_families")
    if not isinstance(intent_families, list) or (not retired and len(intent_families) != len(USER_INTENT_FAMILY_IDS)):
        raise RoutingConfigError("intent_families 必须声明六类用户入口")
    family_by_skill: dict[str, str] = {}
    normalized_families: list[dict[str, Any]] = []
    family_ids: list[str] = []
    for family in intent_families:
        if not isinstance(family, dict) or set(family) != {
            "id",
            "label",
            "entry_skill",
            "skills",
        }:
            raise RoutingConfigError("intent_families item 字段无效")
        family_id = family.get("id")
        label = family.get("label")
        entry_skill = family.get("entry_skill")
        skills = family.get("skills")
        if family_id not in USER_INTENT_FAMILY_IDS or family_id in family_ids:
            raise RoutingConfigError(f"intent family id 无效或重复: {family_id!r}")
        if not isinstance(label, str) or not label.strip():
            raise RoutingConfigError(f"intent family {family_id} 缺少 label")
        if not isinstance(skills, list) or not skills or not all(
            isinstance(item, str) and item for item in skills
        ):
            raise RoutingConfigError(f"intent family {family_id}.skills 必须是非空 string array")
        if len(skills) != len(set(skills)):
            raise RoutingConfigError(f"intent family {family_id}.skills 不得重复")
        if entry_skill not in skills:
            raise RoutingConfigError(f"intent family {family_id}.entry_skill 必须属于 skills")
        unknown = sorted(set(skills) - active_skills)
        if unknown:
            raise RoutingConfigError(
                f"intent family {family_id} 包含未注册 skill: {', '.join(unknown)}"
            )
        duplicate = sorted(set(skills) & family_by_skill.keys())
        if duplicate:
            raise RoutingConfigError(
                "skill 不得同时属于多个 intent family: " + ", ".join(duplicate)
            )
        family_ids.append(family_id)
        for skill in skills:
            family_by_skill[skill] = family_id
        normalized_families.append(
            {
                "id": family_id,
                "label": label.strip(),
                "entry_skill": entry_skill,
                "skills": list(skills),
            }
        )
    if family_ids != [name for name in USER_INTENT_FAMILY_IDS if name in family_ids]:
        raise RoutingConfigError(
            "intent_families 顺序必须是 " + ", ".join(USER_INTENT_FAMILY_IDS)
        )
    automatic_skills = payload.get("automatic_skills", [])
    if not isinstance(automatic_skills, list) or not all(
        isinstance(item, str) and item for item in automatic_skills
    ):
        raise RoutingConfigError("automatic_skills 必须是 string array")
    if len(automatic_skills) != len(set(automatic_skills)):
        raise RoutingConfigError("automatic_skills 不得重复")
    unknown_automatic = sorted(set(automatic_skills) - active_skills)
    if unknown_automatic:
        raise RoutingConfigError(
            "automatic_skills 包含未注册 skill: " + ", ".join(unknown_automatic)
        )
    overlapping_automatic = sorted(set(automatic_skills) & family_by_skill.keys())
    if overlapping_automatic:
        raise RoutingConfigError(
            "automatic skill 不得同时属于用户入口: " + ", ".join(overlapping_automatic)
        )

    explicit_only_skills = payload.get("explicit_only_skills", [])
    if not isinstance(explicit_only_skills, list) or not all(
        isinstance(item, str) and item for item in explicit_only_skills
    ):
        raise RoutingConfigError("explicit_only_skills 必须是 string array")
    if len(explicit_only_skills) != len(set(explicit_only_skills)):
        raise RoutingConfigError("explicit_only_skills 不得重复")
    explicit_only = set(explicit_only_skills)
    unknown_explicit_only = sorted(explicit_only - active_skills)
    if unknown_explicit_only:
        raise RoutingConfigError(
            "explicit_only_skills 包含未注册 skill: "
            + ", ".join(unknown_explicit_only)
        )
    invalid_explicit_only = sorted(
        explicit_only & (internal_skills | {fallback} | set(automatic_skills))
    )
    if invalid_explicit_only:
        raise RoutingConfigError(
            "explicit_only_skills 不得包含 fallback/internal/automatic skill: "
            + ", ".join(invalid_explicit_only)
        )
    unavailable_explicit_only = sorted(explicit_only - routable_root_skills)
    if unavailable_explicit_only:
        raise RoutingConfigError(
            "explicit-only root skill 未进入 root 可路由面: "
            + ", ".join(unavailable_explicit_only)
        )
    family_explicit_overlap = sorted(explicit_only & family_by_skill.keys())
    if family_explicit_overlap:
        raise RoutingConfigError(
            "explicit-only skill 不得属于用户 intent family: "
            + ", ".join(family_explicit_overlap)
        )

    unmapped_public_wb = sorted(
        skill
        for skill in routable_root_skills
        if skill.startswith(("wb-", "sn-"))
        and skill_policies[skill]["semantic"] in {"global", "gated", "scoped"}
        and skill not in family_by_skill
        and skill not in automatic_skills
        and skill not in explicit_only
    )
    if unmapped_public_wb:
        raise RoutingConfigError(
            "用户可见 wb-* skill 未归入六类入口或自动面: "
            + ", ".join(unmapped_public_wb)
        )

    semantic_only_skills = payload.get("semantic_only_skills", [])
    if not isinstance(semantic_only_skills, list) or not all(
        isinstance(item, str) for item in semantic_only_skills
    ):
        raise RoutingConfigError("semantic_only_skills 必须是 string array")
    if len(semantic_only_skills) != len(set(semantic_only_skills)):
        raise RoutingConfigError("semantic_only_skills 不得重复")
    semantic_only = set(semantic_only_skills)
    unknown_semantic = sorted(semantic_only - active_skills)
    if unknown_semantic:
        raise RoutingConfigError(f"semantic-only skill 未注册: {', '.join(unknown_semantic)}")
    invalid_semantic = sorted(
        semantic_only & (internal_skills | {fallback} | explicit_only)
    )
    if invalid_semantic:
        raise RoutingConfigError(
            "semantic_only_skills 不得包含 fallback/internal/explicit-only skill: "
            + ", ".join(invalid_semantic)
        )
    unavailable_semantic = sorted(
        skill
        for skill in semantic_only
        if skill_records[skill].get("enabled", True) is True
        if not skill_records[skill].get("project")
        and skill not in routable_root_skills
    )
    if unavailable_semantic:
        raise RoutingConfigError(
            "semantic-only root skill 未进入 root 可路由面: "
            + ", ".join(unavailable_semantic)
        )

    quality_gate = payload.get("quality_gate")
    if not isinstance(quality_gate, dict):
        raise RoutingConfigError("quality_gate 必须是 JSON object")
    if quality_gate.get("metric") != "top1_owner_accuracy":
        raise RoutingConfigError("quality_gate.metric 必须是 top1_owner_accuracy")
    minimum = quality_gate.get("minimum")
    if not isinstance(minimum, (int, float)) or not 0 < float(minimum) <= 1:
        raise RoutingConfigError("quality_gate.minimum 必须在 (0, 1] 范围内")
    for key in (
        "minimum_accepted_precision",
        "minimum_coverage",
        "minimum_route_contract_accuracy",
    ):
        value = quality_gate.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise RoutingConfigError(f"quality_gate.{key} 必须是 number")
        if not 0 < float(value) <= 1:
            raise RoutingConfigError(f"quality_gate.{key} 必须在 (0, 1] 范围内")
    if not isinstance(quality_gate.get("dataset"), str) or not quality_gate["dataset"]:
        raise RoutingConfigError("quality_gate.dataset 必须是非空路径")
    if not isinstance(quality_gate.get("semantic_predictions_required"), bool):
        raise RoutingConfigError("quality_gate.semantic_predictions_required 必须是 boolean")
    zero_false_positive = quality_gate.get("zero_false_positive_skills")
    if not isinstance(zero_false_positive, list) or not all(
        isinstance(item, str) for item in zero_false_positive
    ):
        raise RoutingConfigError("quality_gate.zero_false_positive_skills 必须是 string array")
    if len(zero_false_positive) != len(set(zero_false_positive)):
        raise RoutingConfigError("quality_gate.zero_false_positive_skills 不得重复")
    invalid_high_risk = sorted(set(zero_false_positive) - known_skills)
    if invalid_high_risk:
        raise RoutingConfigError(
            "quality_gate.zero_false_positive_skills 包含未注册 skill: "
            + ", ".join(invalid_high_risk)
        )

    semantic_routing = payload.get("semantic_routing")
    if not isinstance(semantic_routing, dict):
        raise RoutingConfigError("semantic_routing 必须是 YAML object")
    if not isinstance(semantic_routing.get("enabled"), bool):
        raise RoutingConfigError("semantic_routing.enabled 必须是 boolean")
    stage = semantic_routing.get("stage")
    if (
        not isinstance(stage, str)
        or not MODEL_STAGE_RE.fullmatch(stage)
    ):
        raise RoutingConfigError("semantic_routing.stage 必须是 <host>.<stage_name>")
    for key in (
        "self_accept_threshold",
        "model_accept_threshold",
        "minimum_margin",
    ):
        value = semantic_routing.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise RoutingConfigError(f"semantic_routing.{key} 必须是 number")
        if not 0 < float(value) <= 1:
            raise RoutingConfigError(f"semantic_routing.{key} 必须在 (0, 1] 范围内")
    for key in (
        "max_history_messages",
        "max_message_chars",
        "max_task_records",
        "max_task_age_days",
        "max_context_bytes",
        "model_timeout_seconds",
    ):
        value = semantic_routing.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise RoutingConfigError(f"semantic_routing.{key} 必须是正整数")

    routes = payload.get("routes")
    if not isinstance(routes, list):
        raise RoutingConfigError("routes 必须是 array")
    aliases: dict[str, str] = {}
    route_ids: set[str] = set()
    targeted_skills: set[str] = set()
    for route in routes:
        if not isinstance(route, dict):
            raise RoutingConfigError("route 必须是 JSON object")
        route_id = route.get("id")
        target = route.get("target")
        phrases = route.get("exact_phrases")
        route_kind = route.get("kind")
        if not isinstance(route_id, str) or not route_id or route_id in route_ids:
            raise RoutingConfigError(f"route id 为空或重复: {route_id!r}")
        route_ids.add(route_id)
        if not isinstance(target, dict) or not isinstance(target.get("skill"), str):
            raise RoutingConfigError(f"route {route_id} 缺少 target.skill")
        skill = target["skill"]
        if route_kind not in ROUTE_KINDS:
            raise RoutingConfigError(f"route {route_id} 的 kind 无效: {route_kind!r}")
        if skill not in active_skills:
            raise RoutingConfigError(f"route {route_id} 的 target skill 未注册: {skill}")
        if skill in internal_skills:
            raise RoutingConfigError(f"route {route_id} 不得直接映射内部 skill: {skill}")
        policy = skill_policies.get(skill)
        if policy is not None:
            category = policy["category"]
            if category == "internal_adapter":
                raise RoutingConfigError(f"route {route_id} 不得映射 adapter: {skill}")
            if route_kind == "business" and category in {"internal_service", "legacy"}:
                raise RoutingConfigError(
                    f"route {route_id}: {category} 不能使用 business route"
                )
            if route_kind == "operator" and category not in {
                "internal_service",
                "scoped_service",
            }:
                raise RoutingConfigError(
                    f"route {route_id}: operator target 类型无效: {category}"
                )
            if route_kind == "migration" and category != "legacy":
                raise RoutingConfigError(
                    f"route {route_id}: migration 只能指向 legacy Skill"
                )
        if (
            skill_records[skill].get("enabled", True) is True
            and not skill_records[skill].get("project")
            and skill not in routable_root_skills
        ):
            raise RoutingConfigError(
                f"route {route_id} 的 root target 未进入 root 可路由面: {skill}"
            )
        if skill_records[skill].get("enabled", True) is True:
            if skill in explicit_only:
                raise RoutingConfigError(
                    f"route {route_id} 不得映射 explicit-only skill: {skill}"
                )
            targeted_skills.add(skill)
        if not isinstance(phrases, list) or not phrases:
            raise RoutingConfigError(f"route {route_id} 的 exact_phrases 必须是非空 array")
        for phrase in phrases:
            if not isinstance(phrase, str) or not normalize_phrase(phrase):
                raise RoutingConfigError(f"route {route_id} 包含空短语")
            normalized = normalize_phrase(phrase)
            if normalized in aliases:
                raise RoutingConfigError(
                    f"归一化短语重复: {phrase!r} 同时属于 {aliases[normalized]} 和 {route_id}"
                )
            aliases[normalized] = route_id

    unmapped = sorted(
        skill
        for skill in active_skills
        if skill_records[skill].get("enabled", True) is True
        and skill not in targeted_skills
        and skill not in internal_skills
        and skill not in semantic_only
        and skill not in explicit_only
        and skill != fallback
        and (
            skill not in skill_policies
            or skill_policies[skill]["category"] in {"public", "scoped_service"}
        )
    )
    if unmapped:
        raise RoutingConfigError(f"用户可见 skill 缺少 exact phrase 映射: {', '.join(unmapped)}")

    payload["_known_skills"] = active_skills
    payload["_skill_records"] = skill_records
    payload["_root_routable_skills"] = root_routable_skills
    payload["_internal_skills"] = internal_skills
    payload["_skill_policies"] = skill_policies
    payload["_aliases"] = aliases
    payload["_semantic_routing"] = semantic_routing
    payload["_intent_families"] = normalized_families
    payload["_intent_family_by_skill"] = family_by_skill
    payload["_automatic_skills"] = set(automatic_skills)
    payload["_explicit_only_skills"] = explicit_only
    if catalog_path is not None:
        payload["_catalog_path"] = catalog_path
    return payload


def intent_family_for_skill(config: dict[str, Any], skill: object) -> str | None:
    if not isinstance(skill, str):
        return None
    value = config.get("_intent_family_by_skill", {}).get(skill)
    return str(value) if value else None


def intent_family_catalog(config: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(item) for item in config.get("_intent_families", [])]


def attach_intent_family(
    result: dict[str, Any], config: dict[str, Any]
) -> dict[str, Any]:
    family = intent_family_for_skill(config, result.get("skill"))
    if family is not None:
        result = {**result, "intent_family": family}
    skill = str(result.get("skill") or "")
    if skill.startswith("sn-"):
        from apps.agent.stage_entry import resolve_entry
        operation = str(result.get("mode") or "default") if result.get("decision") == "direct" else "default"
        binding = resolve_entry(skill, operation)
        if binding is not None:
            result = {**result, "stage": binding["stage"]}
    return result


def configured_available_skills(
    config: dict[str, Any],
    *,
    project_id: str | None,
) -> set[str]:
    available = set(config["_root_routable_skills"])
    if project_id:
        available.update(
            name
            for name, record in config["_skill_records"].items()
            if record.get("enabled", True) is True
            and name in config["_known_skills"]
            and record.get("project") == project_id
            and name not in config["_internal_skills"]
        )
    return available


def _host_runtime_object_matches(text: str, policy: dict[str, Any]) -> bool:
    gate = policy.get("object_gate")
    if not isinstance(gate, dict) or gate.get("type") != "host_runtime_object":
        return False
    normalized = normalize_phrase(text).replace("_", "-")
    has_sn_cli = any(value in normalized for value in ("sn-cli", "sn cli", "sncli"))
    has_sn_object = any(
        value in normalized
        for value in (
            "session",
            "会话",
            "run",
            "任务",
            "tmux",
            "runtime",
            "server",
            "服务",
            "profile",
            "agent",
            "result",
            "events",
            "日志",
        )
    )
    has_workbench = any(value in normalized for value in ("workbench", "司南"))
    has_workbench_object = any(
        value in normalized
        for value in ("api", "gui", "server", "服务", "runtime", "进程", "后台", "状态")
    )
    return (has_sn_cli and has_sn_object) or (has_workbench and has_workbench_object)


def resolve_request_context(
    config: dict[str, Any],
    *,
    text: str,
    explicit_project: str | None = None,
    cwd: Path | None = None,
) -> ResolvedContext:
    """Resolve ambient project/host context without turning host scope into a project.

    A registered project remains the ambient context when one is explicit or
    inferred from cwd.  Host-runtime object recognition is independent of that
    ambient context, so ``sn-cli-ops`` can still operate from any directory.
    """

    actual_cwd = (cwd or Path.cwd()).resolve(strict=False)
    project_id = explicit_project or infer_project_from_path(actual_cwd)
    if project_id:
        return ResolvedContext(
            kind="project",
            project_id=project_id,
            cwd=str(actual_cwd),
            source="explicit" if explicit_project else "cwd",
        )
    session_policy = config.get("_skill_policies", {}).get("sn-cli-ops", {})
    if "sn-cli-ops" in config["_known_skills"] and _host_runtime_object_matches(text, session_policy):
        return ResolvedContext(
            kind="host",
            project_id=None,
            cwd=str(actual_cwd),
            source="object_gate",
        )
    return ResolvedContext(
        kind="unscoped",
        project_id=None,
        cwd=str(actual_cwd),
        source="none",
    )


def semantic_eligible_skills(
    config: dict[str, Any],
    available_skills: set[str],
    *,
    text: str,
    project_id: str | None,
    include_entry: bool = True,
) -> set[str]:
    """Filter new semantic candidates before the LLM sees the catalog."""

    eligible: set[str] = set()
    policies: dict[str, dict[str, Any]] = config.get("_skill_policies", {})
    for skill in available_skills & config["_known_skills"]:
        policy = policies.get(skill)
        if policy is None:
            # Project-domain compatibility Skills preserve their existing routing.
            eligible.add(skill)
            continue
        semantic = policy["semantic"]
        if semantic == "global":
            eligible.add(skill)
        elif semantic == "scoped":
            if project_id and project_id in set(policy.get("projects", [])):
                eligible.add(skill)
        elif semantic == "gated" and _host_runtime_object_matches(text, policy):
            eligible.add(skill)
    if include_entry and "sn-chat" in available_skills and "sn-chat" in config["_known_skills"]:
        eligible.add("sn-chat")
    return eligible


def _scope_mismatch_reason(
    skill: str,
    config: dict[str, Any],
    *,
    project_id: str | None,
    available_skills: set[str] | None,
    text: str | None = None,
    explicit: bool = False,
) -> str | None:
    record = config["_skill_records"].get(skill, {})
    if record.get("enabled", True) is not True:
        return f"{skill} 已在 configs/skills.yaml 禁用"
    policy = config.get("_skill_policies", {}).get(skill)
    if isinstance(policy, dict):
        explicit_mode = policy.get("explicit_user")
        if explicit and explicit_mode == "deny":
            return f"{skill} 不允许用户显式调用"
        scope = policy.get("scope")
        if scope == "project":
            allowed = set(policy.get("projects", []))
            if not project_id or project_id not in allowed:
                current = project_id or "未选择"
                return f"{skill} 需要允许的 project scope，当前 project={current}"
        if (
            not explicit
            and policy.get("semantic") == "gated"
            and (text is None or not _host_runtime_object_matches(text, policy))
        ):
            return f"{skill} 未命中明确的 host runtime object gate"
    owned_project = str(record.get("project") or "").strip()
    if owned_project and project_id != owned_project:
        current = project_id or "未选择"
        return f"{skill} 仅属于 project={owned_project}，当前 project={current}"
    if available_skills is not None and skill not in available_skills:
        return f"当前 Agent 加载面缺少 {skill}"
    return None


def _scope_fallback(
    *,
    fallback: str | None,
    candidate_skill: str,
    match_type: str,
    reason: str,
    route_id: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "decision": "chat",
        "skill": fallback,
        "mode": "clarify",
        "match_type": match_type,
        "router_source": "deterministic",
        "candidate_skill": candidate_skill,
        "reason": reason,
    }
    if route_id:
        result["route_id"] = route_id
    return result


def _route_text(
    text: str,
    config: dict[str, Any],
    *,
    project_id: str | None = None,
    available_skills: set[str] | None = None,
) -> dict[str, Any]:
    fallback = config["fallback_skill"]
    known_skills: set[str] = config["_known_skills"]
    dollar_tokens = set(EXPLICIT_SKILL_RE.findall(text))
    # `$HOME`、`$PATH` 等 shell 变量与真实 skill 共用 `$name` 语法。
    # 只有已登记名称才有资格进入显式 skill 路由，未知 token 留给正常语义层处理。
    explicit = sorted(dollar_tokens & known_skills)
    if explicit:
        if len(explicit) == 1:
            candidate = explicit[0]
            if candidate in config["_internal_skills"]:
                return _scope_fallback(
                    fallback=fallback,
                    candidate_skill=candidate,
                    match_type="explicit-skill-internal",
                    reason=f"{candidate} 是内部能力，只接受领域 owner 委托",
                )
            mismatch = _scope_mismatch_reason(
                candidate,
                config,
                project_id=project_id,
                available_skills=available_skills,
                text=text,
                explicit=True,
            )
            if mismatch:
                return _scope_fallback(
                    fallback=fallback,
                    candidate_skill=candidate,
                    match_type="explicit-skill-out-of-scope",
                    reason=mismatch,
                )
            explicit_mode = config.get("_skill_policies", {}).get(candidate, {}).get(
                "explicit_user", "allow"
            )
            return {
                "decision": "direct",
                "skill": candidate,
                "match_type": "explicit-skill",
                "router_source": "explicit",
                "route_kind": (
                    "operator"
                    if explicit_mode == "operator"
                    else "migration"
                    if explicit_mode == "legacy"
                    else "business"
                ),
                "reason": "用户显式点名一个已注册 skill；由目标 skill 执行边界自检",
            }
        return {
            "decision": "chat",
            "skill": fallback,
            "mode": "clarify",
            "match_type": "explicit-skill-ambiguous",
            "router_source": "explicit",
            "reason": "显式 skill 不唯一",
        }

    normalized = normalize_phrase(text)
    route_id = config["_aliases"].get(normalized)
    if route_id is not None:
        route = next(item for item in config["routes"] if item["id"] == route_id)
        candidate = route["target"]["skill"]
        mismatch = _scope_mismatch_reason(
            candidate,
            config,
            project_id=project_id,
            available_skills=available_skills,
            text=text,
        )
        if mismatch:
            return _scope_fallback(
                fallback=fallback,
                candidate_skill=candidate,
                match_type="exact-phrase-out-of-scope",
                reason=mismatch,
                route_id=route_id,
            )
        result = {
            "decision": "direct",
            "match_type": "exact-phrase",
            "router_source": "exact",
            "route_id": route_id,
            "route_kind": route["kind"],
            "reason": "完整输入命中全局唯一短语",
        }
        result.update(route["target"])
        return result

    return {
        "decision": "chat",
        "skill": fallback,
        "mode": "triage",
        "match_type": "fallback",
        "router_source": "deterministic",
        "reason": "未完整命中唯一短语；输入长度不参与直达判断",
    }


def host_route() -> dict[str, Any]:
    return {"decision": "host", "match_type": "host", "router_source": "host"}


def route_text(
    text: str,
    config: dict[str, Any],
    *,
    project_id: str | None = None,
    available_skills: set[str] | None = None,
) -> dict[str, Any]:
    result = _route_text(text, config, project_id=project_id, available_skills=available_skills)
    if result["decision"] == "chat" and config["fallback_skill"] is None:
        if result.get("mode") == "clarify":
            return {**result, "decision": "host", "router_source": "host"}
        return host_route()
    return attach_intent_family(result, config)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workbench deterministic skill router")
    parser.add_argument("--config", default=str(DEFAULT_SOURCE_CONFIG))
    parser.add_argument("--index", default=str(DEFAULT_INDEX))
    parser.add_argument("--text", help="input text; omit to read stdin")
    parser.add_argument("--project", help="active project id; defaults to cwd inference")
    parser.add_argument(
        "--available-skill",
        action="append",
        dest="available_skills",
        help="restrict direct routes to the active Agent skill surface; repeatable",
    )
    parser.add_argument("--check", action="store_true", help="validate config only")
    args = parser.parse_args(argv)
    try:
        config = load_config(Path(args.config).resolve(), Path(args.index).resolve())
        if args.check:
            print(f"PASS: {len(config['_aliases'])} exact phrases, {len(config['routes'])} routes")
            return 0
        text = args.text if args.text is not None else sys.stdin.read()
        resolved_context = resolve_request_context(
            config,
            text=text,
            explicit_project=args.project,
            cwd=Path.cwd(),
        )
        project_id = resolved_context.project_id
        available = (
            set(args.available_skills)
            if args.available_skills
            else configured_available_skills(config, project_id=project_id)
        )
        print(
            json.dumps(
                route_text(
                    text,
                    config,
                    project_id=project_id,
                    available_skills=available,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    except RoutingConfigError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
