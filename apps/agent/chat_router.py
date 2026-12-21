#!/usr/bin/env python3
"""Host turn envelope: interaction mode and scope-bound execution grant.

Every conversation turn is handled by the host; no Skill is selected here.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from apps.agent.finalize import redact_text
from apps.workspace.execution_grant import (
    ExecutionGrantError,
    authorize_execution_intent_owner,
    load_execution_intent,
    register_execution_intent,
)
from apps.workspace.route_envelope import execution_grant_ref, normalize_execution_grant

MANAGED_TURN_TASK = "workbench.managed_session_turn"
TERMINAL_PUNCTUATION_RE = re.compile(r"[。！？!?；;，,、.]+$")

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


def normalize_phrase(value: str) -> str:
    """Return the canonical complete-phrase form used for confirmations."""

    normalized = unicodedata.normalize("NFKC", value).casefold().strip()
    normalized = re.sub(r"\s+", " ", normalized)
    return TERMINAL_PUNCTUATION_RE.sub("", normalized).strip()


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


def _previous_host_state(messages: list[dict[str, Any]], project_id: str | None) -> dict[str, Any]:
    """Return the latest same-project host turn state; other decisions are not resumed."""

    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        routing = message.get("routing")
        if not isinstance(routing, dict) or routing.get("decision") != "host" or (
            "project_id" in routing and (routing["project_id"] or "global") != (project_id or "global")
        ):
            return {}
        mode = routing.get("interaction_mode")
        grant = routing.get("execution_grant")
        return {
            "interaction_mode": mode if mode in INTERACTION_MODES else None,
            "execution_grant": grant if isinstance(grant, dict) else None,
        }
    return {}


def _changes_grant_scope(text: str) -> bool:
    normalized = normalize_phrase(text)
    return any(phrase in normalized for phrase in ("换成", "改成", "改为", "改到", "另一个目标", "另一个项目", "另一个群", "另一个人", "产品群", "发到", "发给", "发送到", "发送给", "新的目标", "扩大范围", "增加权限", "公开发布"))


def _normalize_execution_grant(value: object, *, project_id: str | None) -> dict[str, Any] | None:
    try:
        return normalize_execution_grant(value, expected_project_id=project_id, allowed_risk_skills=set())
    except ValueError:
        return None


def resolve_execution_grant(text: str, *, project_id: str | None, previous: object = None, previous_owners: set[str] | None = None) -> dict[str, Any] | None:
    """Create or continue one host-signed, scope-bound execution intent."""

    mode = infer_interaction_mode(text)
    continuation = _is_continuation(text)
    if continuation or _is_confirmation(text):
        if mode in {"review-only", "discovery-only", "proposal-only"} or _changes_grant_scope(text):
            return None
        if previous is not None:
            inherited = _normalize_execution_grant(previous, project_id=project_id)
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
        grant = {
            "schema_version": 1,
            "authorization_ref": execution_grant_ref(project_id=project_id, objective=objective, risk_skills=[]),
            "source": "explicit-user-input",
            "project_id": project_id,
            "objective": objective,
            "scope_binding": "exact-user-input-and-canonical-contract",
            "risk_skills": [],
            "delegable": True,
        }
        try:
            register_execution_intent(grant)
        except ExecutionGrantError:
            return None
        return grant
    return None


def host_route() -> dict[str, Any]:
    return {"decision": "host", "match_type": "host", "router_source": "host"}


def attach_execution_grant(result: dict[str, Any], grant: object) -> dict[str, Any]:
    if not isinstance(grant, dict):
        return result
    try:
        authorize_execution_intent_owner(grant, MANAGED_TURN_TASK)
    except ExecutionGrantError:
        return {**host_route(), "reason_codes": ["owner-authorization-failed"]}
    result["execution_grant"] = dict(grant)
    return result


def route_host_turn(text: str, *, project_id: str | None, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the host envelope for one turn: interaction mode plus an optional grant."""

    state = _previous_host_state(messages, project_id)
    grant = resolve_execution_grant(text, project_id=project_id, previous=state.get("execution_grant"),
                                    previous_owners={MANAGED_TURN_TASK})
    previous_mode = state.get("interaction_mode")
    interaction_mode = "execution" if grant is not None else infer_interaction_mode(
        text, previous_mode if previous_mode != "execution" else None)
    result = host_route()
    if interaction_mode:
        result["interaction_mode"] = interaction_mode
    return attach_execution_grant(result, grant)
