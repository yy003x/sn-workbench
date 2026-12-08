#!/usr/bin/env python3
"""Workbench host adapter for the portable sn-chat router."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
import copy
from functools import lru_cache
import json
from pathlib import Path
import re
import runpy
import sys
from typing import Any, Callable

from apps.agent.finalize import redact_text
from apps.agent.skill_router import (
    DEFAULT_CONFIG,
    DEFAULT_INDEX,
    attach_intent_family,
    configured_available_skills,
    host_route,
    load_config,
    normalize_phrase,
    semantic_eligible_skills,
)
from apps.workspace.execution_grant import (
    ExecutionGrantError,
    authorize_execution_intent_owner,
    load_execution_intent,
    register_execution_intent,
)
from apps.workspace.paths import WB_ROOT
from apps.workspace.project_scope import infer_project_from_path
from apps.workspace.route_envelope import execution_grant_ref, normalize_execution_grant


SKILL_ROOT = WB_ROOT / "skills" / "internal" / "sn-chat"
MANAGED_TURN_TASK = "workbench.managed_session_turn"
ROUTE_SCRIPT = SKILL_ROOT / "scripts" / "route.py"
DEFAULT_PROMPT = SKILL_ROOT / "prompts" / "route.md"
DEFAULT_SCHEMA = SKILL_ROOT / "schemas" / "result.schema.json"
DEFAULT_CATALOG = SKILL_ROOT / "catalog" / "skills.json"
DEFAULT_HISTORY_ROOT = WB_ROOT / "history" / "tasks"  # compatibility-only argument
INTERACTION_MODES = {"review-only", "discovery-only", "proposal-only", "execution"}
CONFIRMATION_PHRASES = {
    "好", "好的", "可以", "确认", "按这个来", "按照这个来", "按这个执行", "按照这个执行",
    "按这个来落地", "按照这个来落地", "就这么做", "开始吧", "执行吧", "修复吧",
    "按上面的", "按照上面的", "按上面的方案", "按照上面的方案", "按上面的方案执行",
    "按照上面的方案执行", "同意这个方案",
}
CONTINUATION_PHRASES = {
    "继续", "继续吧", "继续处理", "继续分析", "继续诊断", "继续设计", "继续实现", "继续修复",
    "继续验证", "接着处理", "批准它", "拒绝它", "就这个", "接着分析", "接着做",
}
EXECUTION_SIGNALS = {
    "执行", "修改", "实现", "落地", "修复", "写入", "创建", "删除", "提交", "暂存", "停止",
    "恢复", "发布", "发送", "同步", "运行 workflow", "运行工作流", "按方案做",
}
STRONG_EXECUTION_SIGNALS = {
    *EXECUTION_SIGNALS, "改动", "编码", "开始实现", "实现这个", "实现该", "实现功能",
}
PROPOSAL_SIGNALS = {"建议", "方案", "设计", "评估", "是否合理", "review", "proposal"}
WRITE_OWNER_SKILLS = {"wb-work"}
HIGH_RISK_SIGNALS: dict[str, set[str]] = {
    "wb-git": {"git", "提交", "commit", "暂存", "分支", "合并", "cherry-pick", "rebase"},
    "sn-cli-ops": {"tmux", "profile", "daemon", "sn-cli", "运行日志", "停止任务", "停止当前"},
}


class SemanticRoutingError(ValueError):
    """Raised when the portable route adapter cannot satisfy its contract."""


ModelRunner = Callable[[str, str, int], str]


@lru_cache(maxsize=1)
def _runtime() -> dict[str, Any]:
    if not ROUTE_SCRIPT.is_file():
        raise SemanticRoutingError(f"sn-chat route script missing: {ROUTE_SCRIPT}")
    namespace = runpy.run_path(str(ROUTE_SCRIPT), run_name="wb_chat_portable_route")
    for name in ("load_catalog", "load_config", "parse_model_result", "render_prompt", "route_request"):
        if not callable(namespace.get(name)):
            raise SemanticRoutingError(f"sn-chat route runtime missing callable: {name}")
    return namespace


def _clean_text(value: object, max_chars: int) -> str:
    clean, _ = redact_text(value)
    clean = clean.strip()
    return clean if len(clean) <= max_chars else clean[: max(1, max_chars - 1)] + "…"


def _is_confirmation(text: str) -> bool:
    return normalize_phrase(text) in CONFIRMATION_PHRASES


def _is_continuation(text: str) -> bool:
    return normalize_phrase(text) in CONTINUATION_PHRASES


def _clause_mode(text: str) -> str | None:
    lowered = normalize_phrase(text)
    action_pattern = r"(?:执行|修改|改动|实现|落地|修复|写入|创建|删除|提交|暂存|停止|恢复|发布|发送|同步)"
    negative_action = re.search(rf"(?:不|别|无需|不用|不要|先不|先别|先不要).{{0,10}}{action_pattern}", lowered)
    analysis_only = re.search(r"(?:只|仅).{0,8}(?:看|看看|查看|分析|了解|说明|解释|告诉|列出|检查|预览)", lowered)
    if negative_action or analysis_only or any(phrase in lowered for phrase in ("给建议", "输出建议", "列步骤", "review mode", "审查", "确认下", "只读")):
        return "review-only"
    if any(phrase in lowered for phrase in ("discovery mode", "只看现状", "先调研", "梳理现状")):
        return "discovery-only"
    # 分析类动词的宾语可以本身就是一个写操作。
    analysis = re.search(r"评估|评审|分析|检查|核对|判断|说明|解释|讨论|调研|了解|看看|查看|查询|查一下|搜索|总结|梳理|review", lowered)
    action = re.search(action_pattern, lowered)
    if analysis and (not action or analysis.start() < action.start()):
        if not re.search(r"(?:并|之后|完成后|分析后|检查后)(?:直接|实际)?(?:修复|实施|落地)", lowered):
            return "proposal-only" if analysis.group() in {"评估", "讨论"} else "review-only"
    conditional = any(phrase in lowered for phrase in ("是否需要", "要不要", "是否应该", "值不值得"))
    followup = any(phrase in lowered for phrase in ("并修复", "然后修复", "再修复", "直接修复", "分析后修复"))
    if conditional and not followup:
        return "review-only"
    if "实现方案" in lowered and not any(
        phrase in lowered
        for phrase in ("开始实现", "实现这个", "实现该", "按方案", "按照方案", "落地")
    ):
        return "proposal-only"
    if any(phrase in lowered for phrase in PROPOSAL_SIGNALS) and not any(phrase in lowered for phrase in STRONG_EXECUTION_SIGNALS):
        return "proposal-only"
    if any(phrase in lowered for phrase in ("分析一下", "分析下", "解释一下", "介绍一下", "是什么", "有什么", "停止条件", "发布流程", "同步流程", "提交流程")):
        return "review-only"
    if lowered.startswith(("请列出", "请告诉")):
        return "review-only"
    if re.search(r"几点|什么|怎么|怎样|如何|多久|多少|哪些|哪[个次天里]|谁|为何|了吗|了没|是否|能否|可否|能不能|吗$|么$", lowered):
        return "review-only"
    if text.rstrip().endswith(("?", "？")) and not re.match(r"请(?!问)|麻烦|帮我|替我|按照?|根据|务必|立即|直接", lowered):
        return "review-only"
    if any(phrase in lowered for phrase in EXECUTION_SIGNALS):
        # 动作名也会出现在历史、状态和文档标题中，只有请求执行的子句才能签发授权。
        if re.fullmatch(rf"(?:上次|上一次|最后一次|最近一次|昨天|之前的?)?{action_pattern}的?(?:时间|历史|记录|状态|流程|结果|日志|次数|详情)", lowered):
            return "review-only"
        if re.match(rf"{action_pattern}(?:了|过|的|成功|失败|完成了)", lowered) or re.search(r"的(?:方法|流程|步骤|原因|影响)$", lowered):
            return "review-only"
        directive = r"(?:(?:请|麻烦|帮我|替我|给我|你|立即|现在|直接|实际|开始|完成|然后|随后|并|再|先|继续|务必)\s*)*"
        plan = r"(?:按照?|根据)(?:这个|上述|上面的?|之前的?|现有的?|该|这份)?(?:方案|计划|设计|约定|要求|步骤|意见|建议)?(?:来)?"
        qualifier = rf"(?:{plan}|(?:由|用)\s*\$?[a-z][a-z0-9-]*\s*|在.+?(?:中|里|内|下)\s*)"
        if re.match(rf"{directive}(?:{qualifier}{directive})?(?:{action_pattern}|运行\s*(?:workflow|工作流)|按方案做)", lowered):
            return "execution"
        if re.match(rf"{directive}(?:把|将).+?{action_pattern}(?:为|成|到|给|掉|一下|$)", lowered):
            return "execution"
        return "review-only"
    return None


def _request_clauses(text: str) -> list[str]:
    boundary = r"[，,；;。\n]+|但是|但(?=不|别)|(?=然后|随后|并(?:直接|实际)?(?:修复|实施|落地))|(?=(?:不要|先别|不用|无需|别)(?:再|直接)?(?:修改|提交|暂存|发布|发送|写入|删除))"
    return [part.strip() for part in re.split(boundary, text) if part.strip()]


def _request_modes(text: str):
    clauses = _request_clauses(text)
    commit_forbidden = any(re.fullmatch(r"(?:请)?(?:先)?(?:不|不要|别|不用|禁止)(?:再|自动)?(?:git\s*)?(?:提交|commit)(?:代码|改动)?[！! ]*",
                                        part, re.I) for part in clauses)
    modes = []
    for part in clauses:
        mode = _clause_mode(part)
        if mode == "execution" and commit_forbidden:
            part = re.sub(r"(?:git\s+)?commit|提交", "", part, flags=re.I)
            mode = _clause_mode(part)
        modes.append((part, mode))
    # 评估对象可能是逗号分隔的动作清单，只有新的明确指令才能扩展授权。
    if modes and modes[0][1] in {"proposal-only", "review-only", "discovery-only"} and re.search(
        r"评估|分析|检查|列出|梳理|解释|说明|讨论|查看|审查", clauses[0]
    ):
        for i, (part, mode) in enumerate(modes[1:], 1):
            if mode == "execution" and not re.match(r"^(?:然后|随后|请|再|并|直接|开始|帮我)", part):
                modes[i] = (part, None)
    return modes


def infer_interaction_mode(text: str, previous: str | None = None) -> str | None:
    modes = {mode for _, mode in _request_modes(text)}
    for mode in ("execution", "review-only", "discovery-only", "proposal-only"):
        if mode in modes:
            return mode
    if previous in INTERACTION_MODES and (_is_continuation(text) or _is_confirmation(text)):
        return previous
    return None


def _route_state_from_messages(messages: list[dict[str, Any]], project_id: str | None) -> dict[str, Any]:
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        routing = message.get("routing")
        if not isinstance(routing, dict) or (
            "project_id" in routing and (routing["project_id"] or "global") != (project_id or "global")
        ):
            break
        active = routing.get("active_owner")
        if not isinstance(active, dict):
            skill = str(routing.get("skill") or "")
            active = {"skill": skill} if routing.get("decision") == "direct" and skill and skill != "sn-chat" else None
        pending = routing.get("pending_handoff")
        return {
            "decision": routing.get("decision"),
            "active_owner": active if isinstance(active, dict) else None,
            "pending_handoff": pending if isinstance(pending, dict) else None,
            "interaction_mode": routing.get("interaction_mode") if routing.get("interaction_mode") in INTERACTION_MODES else None,
            "execution_grant": routing.get("execution_grant") if isinstance(routing.get("execution_grant"), dict) else None,
        }
    return {}


def _recent_messages(messages: list[dict[str, Any]], *, maximum: int, max_chars: int) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for message in messages[-maximum:]:
        role = str(message.get("role") or "")
        if role not in {"user", "assistant"}:
            continue
        content = _clean_text(message.get("content"), max_chars)
        if content:
            result.append({"role": role, "content": content})
    return result


def _high_risk_skills(routing_config: dict[str, Any]) -> set[str]:
    return set(routing_config["quality_gate"].get("zero_false_positive_skills", []))


def _explicit_high_risk_signal(skill: str, text: str) -> bool:
    normalized = normalize_phrase(text)
    if skill == "wb-git":
        return any(value in normalized for value in HIGH_RISK_SIGNALS["wb-git"])
    if skill == "sn-cli-ops":
        return any(
            value in normalized
            for value in ("sn-cli", "tmux", "profile", "daemon", "runtime server", "workbench api")
        ) and any(
            value in normalized
            for value in ("状态", "日志", "停止", "恢复", "卡", "运行", "查看", "健康")
        )
    return False


def _changes_grant_scope(text: str) -> bool:
    normalized = normalize_phrase(text)
    return any(phrase in normalized for phrase in ("换成", "改成", "改为", "改到", "另一个目标", "另一个项目", "另一个群", "另一个人", "产品群", "发到", "发给", "发送到", "发送给", "新的目标", "扩大范围", "增加权限", "公开发布"))


def _normalize_execution_grant(value: object, *, project_id: str | None, high_risk_skills: set[str]) -> dict[str, Any] | None:
    try:
        return normalize_execution_grant(value, expected_project_id=project_id, allowed_risk_skills=high_risk_skills)
    except ValueError:
        return None


def resolve_execution_grant(text: str, *, project_id: str | None, routing_config: dict[str, Any], previous: object = None, previous_owners: set[str] | None = None) -> dict[str, Any] | None:
    """Create or continue one host-signed, scope-bound execution intent."""

    high_risk = _high_risk_skills(routing_config)
    mode = infer_interaction_mode(text)
    continuation = _is_continuation(text)
    if continuation or _is_confirmation(text):
        if mode in {"review-only", "discovery-only", "proposal-only"} or _changes_grant_scope(text):
            return None
        if previous is not None:
            inherited = _normalize_execution_grant(previous, project_id=project_id, high_risk_skills=high_risk)
            if inherited is None or not isinstance(inherited["project_id"], str):
                return None
            try:
                record = load_execution_intent(inherited["authorization_ref"], project_id=inherited["project_id"], include_record=True)
            except ExecutionGrantError:
                return None
            if record["grant"] == inherited and (previous_owners is None or previous_owners.intersection(record["authorized_owners"])):
                return inherited
            return None
        # 独立的执行指令可以首次授权，通用续接只沿用已登记的授权。
        if continuation or mode != "execution":
            return None
    if mode == "execution":
        objective = _clean_text(text, 1000)
        writes = [part for part, mode in _request_modes(text) if mode == "execution"]
        risk_skills = sorted(skill for skill in high_risk if any(
            _explicit_high_risk_signal(skill, part) and (skill != "wb-git" or
                re.search(r"提交|暂存|commit|cherry-pick|rebase|合并.{0,8}分支|(?:创建|删除|切换).{0,8}分支", part, re.I))
            for part in writes))
        grant = {
            "schema_version": 1,
            "authorization_ref": execution_grant_ref(project_id=project_id, objective=objective, risk_skills=risk_skills),
            "source": "explicit-user-input",
            "project_id": project_id,
            "objective": objective,
            "scope_binding": "exact-user-input-and-canonical-contract",
            "risk_skills": risk_skills,
            "delegable": True,
        }
        try:
            register_execution_intent(grant)
        except ExecutionGrantError:
            return None
        return grant
    return None


def _grant_authorizes_skill(grant: object, *, skill: str, high_risk_skills: set[str]) -> bool:
    if not isinstance(grant, dict):
        return False
    return skill in set(grant.get("risk_skills") or []) if skill in high_risk_skills else grant.get("delegable") is True


def _attach_execution_grant(result: dict[str, Any], grant: object, *, fallback_skill: str | None = "sn-chat") -> dict[str, Any]:
    if not isinstance(grant, dict):
        return result
    decision = result.get("decision")
    owner = MANAGED_TURN_TASK if decision == "host" else result.get("skill")
    if decision in {"host", "direct"} and isinstance(owner, str):
        try:
            authorize_execution_intent_owner(grant, owner)
        except ExecutionGrantError:
            if decision == "host" or fallback_skill is None:
                return {**host_route(), "reason_codes": ["owner-authorization-failed"]}
            result = {
                **result,
                "decision": "chat",
                "skill": "sn-chat",
                "mode": "triage",
                "reason": "执行意图无法绑定到当前 owner，已安全回退 sn-chat",
                "reason_codes": [*list(result.get("reason_codes") or []), "owner-authorization-failed"],
            }
    result["execution_grant"] = dict(grant)
    return result


def attach_execution_grant(result: dict[str, Any], grant: object, *, fallback_skill: str | None = "sn-chat") -> dict[str, Any]:
    return _attach_execution_grant(result, grant, fallback_skill=fallback_skill)


def build_route_context(*, text: str, project_id: str | None, messages: list[dict[str, Any]], routing_config: dict[str, Any], history_root: Path = DEFAULT_HISTORY_ROOT, host_turn: bool = False) -> dict[str, Any]:
    del history_root
    policy = routing_config["_semantic_routing"]
    state = _route_state_from_messages(messages, project_id)
    previous_owners = None
    if host_turn:
        if state.get("decision") != "host":
            state = {}
        previous_owners = {MANAGED_TURN_TASK}
    else:
        fields = ("active_owner", "pending_handoff")
        for field in fields:
            if (state.get(field) or {}).get("skill") in routing_config.get("retired_skills", []):
                state[field] = None
                previous_owners = set()
        if previous_owners is not None:
            previous_owners.update(owner["skill"] for field in fields if (owner := state.get(field)) and isinstance(owner.get("skill"), str))
        if state.get("decision") == "host":
            state = {}
    grant = resolve_execution_grant(text, project_id=project_id, routing_config=routing_config,
                                    previous=state.get("execution_grant"), previous_owners=previous_owners)
    interaction_mode = "execution" if grant is not None else infer_interaction_mode(text, state.get("interaction_mode") if state.get("interaction_mode") != "execution" else None)
    return {
        "project_id": project_id,
        "interaction_mode": interaction_mode,
        "execution_grant": grant,
        "active_owner": state.get("active_owner"),
        "pending_handoff": state.get("pending_handoff"),
        "recent_messages": [] if host_turn else _recent_messages(messages, maximum=int(policy["max_history_messages"]), max_chars=int(policy["max_message_chars"])),
        "context_truncated": False,
    }


def _portable_catalog(available_skills: set[str], routing_config: dict[str, Any] | None = None, *, text: str | None = None, project_id: str | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime = _runtime()
    catalog = copy.deepcopy(runtime["load_catalog"]((routing_config or {}).get("_catalog_path", DEFAULT_CATALOG)))
    if not catalog["skills"]:
        return catalog
    excluded = set(routing_config.get("_internal_skills", set())) | set(routing_config.get("_explicit_only_skills", set())) if routing_config else set()
    allowed = set(available_skills) - excluded
    if routing_config and text is not None:
        allowed &= configured_available_skills(routing_config, project_id=project_id)
        scoped_available = set(allowed)
        allowed = semantic_eligible_skills(routing_config, allowed, text=text, project_id=project_id)
        if context and (_is_continuation(text) or _is_confirmation(text)):
            active = (context.get("active_owner") or {}).get("skill")
            if active in scoped_available and routing_config.get("_skill_policies", {}).get(active, {}).get("semantic") == "gated":
                allowed.add(active)
    if routing_config:
        allowed &= routing_config["_known_skills"]
    if not routing_config or routing_config["fallback_skill"] == "sn-chat":
        allowed.add("sn-chat")
    by_name = {item["name"]: item for item in catalog["skills"]}
    if routing_config:
        for name, record in routing_config["_skill_records"].items():
            if record.get("scope") == "project" and name in allowed:
                by_name[name] = {
                    "name": name, "description": record["description"],
                    "short_description": record.get("short_description"),
                    "digest": record["digest"], "source": f"skill:{name}/SKILL.md",
                    "routing_metadata": copy.deepcopy(record["routing_metadata"]),
                }
        effective = routing_config["_semantic_routing"]
        catalog["routing_policy"]["thresholds"] = {
            "self_accept": effective["self_accept_threshold"],
            "model_accept": effective["model_accept_threshold"],
            "minimum_margin": effective["minimum_margin"],
        }
        catalog["routing_policy"]["limits"].update({
            "max_context_messages": effective["max_history_messages"],
            "max_message_chars": effective["max_message_chars"],
        })
    catalog["skills"] = [item for name, item in sorted(by_name.items()) if name in allowed]
    visible = {item["name"] for item in catalog["skills"]}
    for item in catalog["skills"]:
        metadata = item["routing_metadata"]
        metadata["adjacent_owners"] = [name for name in metadata["adjacent_owners"] if name in visible]
    return catalog


def _catalog_config(catalog: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": 4, "self_skill": catalog["self_skill"], **catalog["routing_policy"]}


def available_skill_catalog(routing_config: dict[str, Any], available_skills: set[str]) -> list[dict[str, Any]]:
    catalog = _portable_catalog(available_skills, routing_config)
    intent_by_skill = routing_config.get("_intent_family_by_skill", {})
    return [{**item, "intent_family": intent_by_skill.get(item["name"])} for item in catalog["skills"]]


def render_semantic_prompt(*, text: str, context: dict[str, Any], routing_config: dict[str, Any], available_skills: set[str], prompt_path: Path = DEFAULT_PROMPT, schema_path: Path = DEFAULT_SCHEMA) -> str:
    if routing_config["fallback_skill"] is None:
        return ""
    runtime = _runtime()
    catalog = _portable_catalog(available_skills, routing_config, text=text, project_id=context.get("project_id"), context=context)
    if not catalog["skills"]:
        return ""
    return runtime["render_prompt"](
        text=text,
        context=context,
        catalog=catalog,
        config=_catalog_config(catalog),
        prompt_path=prompt_path,
        schema_path=schema_path,
    )


def parse_model_result(raw: str, *, available_skills: set[str], internal_skills: set[str] | None = None, routing_config: dict[str, Any] | None = None) -> dict[str, Any]:
    runtime = _runtime()
    config = routing_config if routing_config is not None else load_config()
    catalog = _portable_catalog(available_skills - set(internal_skills or ()), config)
    return runtime["parse_model_result"](raw, catalog=catalog, config=_catalog_config(catalog))


def _direct_result(skill: str, *, source: str, match_type: str, score: float, margin: float, complexity: str, interaction_mode: str | None, pending_handoff: dict[str, Any] | None = None, reasons: list[str]) -> dict[str, Any]:
    return {
        "decision": "direct", "skill": skill, "mode": None, "workflow": None,
        "match_type": match_type, "router_source": source, "confidence": round(score, 6),
        "margin": round(margin, 6), "complexity": complexity, "interaction_mode": interaction_mode,
        "active_owner": {"skill": skill, "mode": None, "workflow": None},
        "pending_handoff": pending_handoff, "reason_codes": reasons,
        "reason": "portable sn-chat selected one owner; Workbench host gates passed",
    }


def _chat_result(*, mode: str, source: str, match_type: str, complexity: str, interaction_mode: str | None, active_owner: dict[str, Any] | None, pending_handoff: dict[str, Any] | None = None, score: float = 0.0, margin: float = 0.0, question: str | None = None, missing: list[str] | None = None, reasons: list[str], answer: str | None = None) -> dict[str, Any]:
    result = {
        "decision": "chat", "skill": "sn-chat", "mode": mode, "match_type": match_type,
        "router_source": source, "complexity": complexity, "interaction_mode": interaction_mode,
        "active_owner": active_owner, "pending_handoff": pending_handoff,
        "confidence": round(score, 6), "margin": round(margin, 6),
        "missing_context": missing or [], "reason_codes": reasons,
        "reason": "sn-chat retained the turn for a lightweight answer or safe clarification",
    }
    if question:
        result["clarification_question"] = question
    if answer:
        result["answer"] = answer
    return result


def _portable_to_host(payload: dict[str, Any], *, text: str, context: dict[str, Any], routing_config: dict[str, Any], source: str) -> dict[str, Any]:
    decision = payload["decision"]
    if decision == "host":
        return host_route()
    primary = payload["primary"]
    alternatives = payload.get("alternatives") or []
    runner_score = float(alternatives[0]["score"]) if alternatives else 0.0
    margin = float(primary["score"]) - runner_score
    interaction_mode = context.get("interaction_mode")
    grant = context.get("execution_grant")
    high_risk = _high_risk_skills(routing_config)
    if decision == "answer":
        return _chat_result(mode="answer", source=source, match_type="semantic-self-answer" if source == "self" else "semantic-model-answer", complexity=payload["complexity"], interaction_mode=interaction_mode, active_owner=None, score=float(primary["score"]), margin=margin, reasons=list(payload["reason_codes"]), answer=payload.get("answer"))
    if decision == "direct":
        skill = str(primary["skill"])
        authorized = _grant_authorizes_skill(grant, skill=skill, high_risk_skills=high_risk)
        readonly_continuation = (
            interaction_mode == "review-only" and _is_continuation(text)
            and (context.get("active_owner") or {}).get("skill") == skill
        )
        high_risk_blocked = skill in high_risk and not authorized and (
            interaction_mode == "execution" or not _explicit_high_risk_signal(skill, text) and not readonly_continuation)
        write_blocked = skill in WRITE_OWNER_SKILLS and not authorized
        if not high_risk_blocked and not write_blocked:
            match = "semantic-active-owner" if "active-owner-continuation" in payload["reason_codes"] else "semantic-pending-handoff" if "pending-handoff-confirmed" in payload["reason_codes"] else "semantic-self-score" if source == "self" else "semantic-model"
            return _direct_result(skill, source=source, match_type=match, score=float(primary["score"]), margin=margin, complexity=payload["complexity"], interaction_mode=interaction_mode, reasons=list(payload["reason_codes"]))
        pending = {"skill": skill, "mode": None, "workflow": None, "gate": "explicit-request", "reason": "Workbench host authorization or high-risk evidence is required"}
        question = f"请明确说明是否要执行 {skill} 对应的操作。"
        return _chat_result(mode="clarify", source=source, match_type="semantic-host-gate", complexity=payload["complexity"], interaction_mode=interaction_mode, active_owner=context.get("active_owner"), pending_handoff=pending, score=float(primary["score"]), margin=margin, question=question, missing=["host_authorization"], reasons=[*list(payload["reason_codes"]), "host-gate"])
    if decision == "needs_model":
        return _chat_result(mode="triage", source="host_agent_required", match_type="semantic-host-model-required", complexity=payload["complexity"], interaction_mode=interaction_mode, active_owner=context.get("active_owner"), score=float(primary["score"]), margin=margin, missing=list(payload["missing_context"]), reasons=list(payload["reason_codes"]))
    return _chat_result(mode="clarify", source=source, match_type="semantic-model-clarify" if source != "self" else "semantic-self-clarify", complexity=payload["complexity"], interaction_mode=interaction_mode, active_owner=context.get("active_owner"), score=float(primary["score"]), margin=margin, question=payload.get("clarification_question") or "这次请求最希望由哪类能力来处理？", missing=list(payload["missing_context"]), reasons=list(payload["reason_codes"]))


def route_host_turn(text: str, routing_config: dict[str, Any], *, project_id: str | None, messages: list[dict[str, Any]]) -> dict[str, Any]:
    context = build_route_context(text=text, project_id=project_id, messages=messages, routing_config=routing_config, host_turn=True)
    result = host_route()
    if context["interaction_mode"]:
        result["interaction_mode"] = context["interaction_mode"]
    return _attach_execution_grant(result, context["execution_grant"])


def route_locally(text: str, routing_config: dict[str, Any], *, project_id: str | None, available_skills: set[str]) -> dict[str, Any] | None:
    result = route_semantically(text, routing_config, project_id=project_id, available_skills=available_skills)
    return None if result.get("match_type") == "semantic-host-model-required" else result


@business_entry("sn-chat", "route")
def route_semantically(text: str, routing_config: dict[str, Any], *, project_id: str | None, available_skills: set[str], messages: list[dict[str, Any]] | None = None, model_runner: ModelRunner | None = None, history_root: Path = DEFAULT_HISTORY_ROOT) -> dict[str, Any]:
    messages = messages or []
    if routing_config["fallback_skill"] is None:
        return route_host_turn(text, routing_config, project_id=project_id, messages=messages)
    state = _route_state_from_messages(messages, project_id)
    catalog = _portable_catalog(available_skills, routing_config, text=text, project_id=project_id, context=state)
    if not catalog["skills"]:
        return route_host_turn(text, routing_config, project_id=project_id, messages=messages)
    context = build_route_context(text=text, project_id=project_id, messages=messages, routing_config=routing_config, history_root=history_root)
    runtime = _runtime()
    payload = runtime["route_request"](text, catalog=catalog, context=context, no_model=True)
    source = "self"
    if payload["decision"] == "needs_model" and model_runner is not None:
        try:
            raw = model_runner(str(payload["prompt"]), str(routing_config["_semantic_routing"]["stage"]), int(routing_config["_semantic_routing"]["model_timeout_seconds"]))
            payload = runtime["route_request"](text, catalog=catalog, context=context, model_output=raw)
            source = "host_agent"
        except (OSError, ValueError, TypeError):
            payload = runtime["route_request"](text, catalog=catalog, context=context, model_output="invalid")
            source = "unavailable"
    result = _portable_to_host(payload, text=text, context=context, routing_config=routing_config, source=source)
    return attach_intent_family(_attach_execution_grant(result, context.get("execution_grant")), routing_config)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Workbench adapter for portable sn-chat")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--index", default=str(DEFAULT_INDEX))
    parser.add_argument("--text", help="input text; omit to read stdin")
    parser.add_argument("--project")
    parser.add_argument("--print-prompt", action="store_true")
    parser.add_argument("--no-model", action="store_true")
    parser.add_argument("--model-result", type=Path, help="validated by the router: JSON decision from the current host agent")
    args = parser.parse_args(argv)
    if args.no_model and args.model_result:
        parser.error("--no-model and --model-result cannot be combined")
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-chat", args, operation="route")
    try:
        config = load_config(Path(args.config).expanduser().resolve(), Path(args.index).expanduser().resolve())
        text = args.text if args.text is not None else sys.stdin.read()
        project_id = args.project or infer_project_from_path(Path.cwd())
        available = configured_available_skills(config, project_id=project_id)
        if args.print_prompt:
            print(render_semantic_prompt(text=text, context=build_route_context(text=text, project_id=project_id, messages=[], routing_config=config), routing_config=config, available_skills=available))
        else:
            # 当前宿主提供语义决定，仍由既有 catalog、schema 和授权检查准入。
            model_output = args.model_result.read_text(encoding="utf-8") if args.model_result else None
            model_runner = (lambda _prompt, _stage, _timeout: model_output) if model_output is not None else None
            print(json.dumps(route_semantically(text, config, project_id=project_id, available_skills=available, model_runner=model_runner), ensure_ascii=False, indent=2))
        return 0
    except (SemanticRoutingError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
