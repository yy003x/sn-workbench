#!/usr/bin/env python3
"""Portable sn-chat routing runtime; standard library and local catalog only."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
from typing import Any
import unicodedata


SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = SKILL_ROOT / "catalog" / "skills.json"
DEFAULT_PROMPT = SKILL_ROOT / "prompts" / "route.md"
DEFAULT_SCHEMA = SKILL_ROOT / "schemas" / "result.schema.json"
PLACEHOLDERS = {
    "{{ROUTING_CONFIG_JSON}}",
    "{{CATALOG_JSON}}",
    "{{ROUTE_CONTEXT_JSON}}",
    "{{USER_INPUT_JSON}}",
    "{{OUTPUT_SCHEMA_JSON}}",
}
ROUTING_METADATA_FIELDS = {
    "positive_triggers",
    "negative_triggers",
    "adjacent_owners",
    "isolated_word_non_triggers",
}
REASON_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
CATALOG_ITEM_FIELDS = {
    "name",
    "description",
    "short_description",
    "digest",
    "source",
    "routing_metadata",
}
CASUAL = {
    "你好",
    "您好",
    "在吗",
    "谢谢",
    "谢谢你",
    "早上好",
    "下午好",
    "晚上好",
    "你是谁",
    "你能做什么",
    "hello",
    "hi",
    "thanks",
    "ok",
    "okay",
}
CONTINUE = {
    "继续",
    "继续吧",
    "继续处理",
    "继续分析",
    "继续实现",
    "继续修复",
    "继续验证",
    "接着做",
    "接着处理",
    "批准它",
    "拒绝它",
    "就这个",
}
CONFIRM = {
    "好",
    "好的",
    "可以",
    "确认",
    "按这个来",
    "按照这个来",
    "就这么做",
    "开始吧",
    "执行吧",
    "修复吧",
    "同意",
    "ok",
    "okay",
}
EXTERNAL = {"最新", "当前版本", "价格", "行情", "新闻", "政策"}
DOMAIN_WORK = {
    "仓库",
    "项目",
    "代码",
    "源码",
    "函数",
    "配置",
    "文件",
    "目录",
    "报错",
    "异常",
    "bug",
    "test",
    "测试",
    "git",
    "session",
    "会话",
    "日志",
}
EMPTY_ROUTING_METADATA = {field: [] for field in ROUTING_METADATA_FIELDS}
EMERGENCY_CONFIG = {
    "schema_version": 4,
    "self_skill": "sn-chat",
    "thresholds": {"self_accept": 0.78, "model_accept": 0.80, "minimum_margin": 0.15},
    "limits": {
        "max_context_messages": 8,
        "max_message_chars": 2000,
        "max_input_chars": 12000,
        "max_alternatives": 3,
    },
    "lanes": {
        "answer": {"model": "fast", "reasoning": "none"},
        "route": {"model": "standard", "reasoning": "low"},
    },
}


class RouteError(ValueError):
    """Raised when portable routing inputs or output are invalid."""


def _json_file(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RouteError(f"{label} missing: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RouteError(f"{label} is not valid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise RouteError(f"{label} must be an object")
    return payload


def _metadata(item: dict[str, Any]) -> dict[str, list[str]]:
    raw = item.get("routing_metadata")
    if raw is None:
        return {field: [] for field in ROUTING_METADATA_FIELDS}
    if not isinstance(raw, dict) or set(raw) != ROUTING_METADATA_FIELDS:
        raise RouteError(f"catalog routing metadata is invalid: {item.get('name')}")
    result: dict[str, list[str]] = {}
    for field in ROUTING_METADATA_FIELDS:
        values = raw.get(field)
        if not isinstance(values, list) or not all(
            isinstance(value, str) and value.strip() for value in values
        ):
            raise RouteError(f"catalog routing metadata field is invalid: {item.get('name')}.{field}")
        if len(values) != len(set(values)):
            raise RouteError(f"catalog routing metadata contains duplicates: {item.get('name')}.{field}")
        result[field] = list(values)
    return result


def _runtime_config(catalog: dict[str, Any]) -> dict[str, Any]:
    if catalog.get("schema_version") != 2:
        return dict(EMERGENCY_CONFIG)
    self_skill = catalog.get("self_skill")
    policy = catalog.get("routing_policy")
    if not isinstance(self_skill, str) or not isinstance(policy, dict):
        raise RouteError("catalog routing policy is invalid")
    if set(policy) != {"thresholds", "limits", "lanes"}:
        raise RouteError("catalog routing policy fields are invalid")
    thresholds = policy.get("thresholds")
    limits = policy.get("limits")
    lanes = policy.get("lanes")
    if not isinstance(thresholds, dict) or not isinstance(limits, dict) or not isinstance(lanes, dict):
        raise RouteError("catalog routing policy sections are invalid")
    if set(thresholds) != {"self_accept", "model_accept", "minimum_margin"}:
        raise RouteError("catalog routing thresholds are invalid")
    for field, value in thresholds.items():
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not 0 < float(value) <= 1
        ):
            raise RouteError(f"catalog routing threshold is invalid: {field}")
    if set(limits) != {
        "max_context_messages",
        "max_message_chars",
        "max_input_chars",
        "max_alternatives",
    }:
        raise RouteError("catalog routing limits are invalid")
    for field, value in limits.items():
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise RouteError(f"catalog routing limit is invalid: {field}")
    if limits["max_alternatives"] > 10:
        raise RouteError("catalog max_alternatives exceeds the bounded limit")
    if set(lanes) != {"answer", "route"}:
        raise RouteError("catalog routing lanes are invalid")
    for name, lane in lanes.items():
        if (
            not isinstance(lane, dict)
            or set(lane) != {"model", "reasoning"}
            or lane.get("model") not in {"fast", "standard", "strong", "none"}
            or lane.get("reasoning") not in {"none", "low", "medium", "high"}
        ):
            raise RouteError(f"catalog routing lane is invalid: {name}")
    return {
        "schema_version": 4,
        "self_skill": self_skill,
        "thresholds": thresholds,
        "limits": limits,
        "lanes": lanes,
    }


def _validate_catalog(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("schema_version") not in {1, 2}:
        raise RouteError("catalog schema_version is invalid")
    items = payload.get("skills")
    if not isinstance(items, list) or (not items and payload["schema_version"] == 1):
        raise RouteError("catalog contract is invalid")
    expected_top_level = (
        {"schema_version", "self_skill", "routing_policy", "skills"}
        if payload["schema_version"] == 2
        else {"schema_version", "skills"}
    )
    if set(payload) != expected_top_level:
        raise RouteError("catalog top-level fields are invalid")
    seen: set[str] = set()
    for item in items:
        if (
            not isinstance(item, dict)
            or set(item) != CATALOG_ITEM_FIELDS
            or not isinstance(item.get("name"), str)
            or not SKILL_NAME_RE.fullmatch(item["name"])
            or not isinstance(item.get("description"), str)
            or not item["description"].strip()
            or item.get("short_description") is not None
            and (
                not isinstance(item.get("short_description"), str)
                or not item["short_description"].strip()
            )
            or not isinstance(item.get("digest"), str)
            or not DIGEST_RE.fullmatch(item["digest"])
            or not isinstance(item.get("source"), str)
            or item["source"] != f"skill:{item['name']}/SKILL.md"
        ):
            raise RouteError("catalog Skill record is invalid")
        if item["name"] in seen:
            raise RouteError(f"catalog contains duplicate Skill: {item['name']}")
        seen.add(item["name"])
        _metadata(item)
    config = _runtime_config(payload)
    if seen and config["self_skill"] not in seen:
        raise RouteError("catalog does not contain its self Skill")
    for item in items:
        for adjacent in _metadata(item)["adjacent_owners"]:
            if adjacent == item["name"]:
                raise RouteError(f"catalog Skill cannot be adjacent to itself: {adjacent}")
            if adjacent not in seen:
                raise RouteError(f"catalog Skill has an unknown adjacent owner: {adjacent}")
    return payload


def load_catalog(path: Path = DEFAULT_CATALOG) -> dict[str, Any]:
    return _validate_catalog(_json_file(path, "catalog"))


def load_config(path: Path = DEFAULT_CATALOG) -> dict[str, Any]:
    """Compatibility API: return route policy compiled into the catalog."""

    return _runtime_config(load_catalog(path))


def normalize(text: object) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    value = re.sub(r"\s+", " ", value)
    return re.sub(r"[。！？!?；;，,：:]+$", "", value).strip()


def _lane(config: dict[str, Any], name: str) -> dict[str, str]:
    raw = config["lanes"][name]
    return {"name": name, "model": str(raw["model"]), "reasoning": str(raw["reasoning"])}


def _candidate(skill: str, score: float) -> dict[str, Any]:
    return {
        "skill": skill,
        "score": round(max(0.0, min(1.0, float(score))), 6),
        "mode": None,
        "workflow": None,
    }


def _result(
    config: dict[str, Any],
    *,
    decision: str,
    skill: str | None = "sn-chat",
    score: float = 1.0,
    alternatives: list[dict[str, Any]] | None = None,
    complexity: str = "simple",
    question: str | None = None,
    missing: list[str] | None = None,
    reasons: list[str],
    answer: str | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "decision": decision,
        "lane": _lane(config, "answer" if decision == "answer" else "route"),
        "complexity": complexity,
        "interaction_mode": None,
        "primary": _candidate(skill, score) if skill is not None else None,
        "alternatives": alternatives or [],
        "needs_clarification": decision == "clarify",
        "clarification_question": question,
        "missing_context": missing or [],
        "reason_codes": reasons,
        "answer": answer,
        "prompt": None,
    }


def _bounded_context(context: object, config: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(context, dict):
        return {"active_owner": None, "pending_handoff": None, "recent_messages": []}
    limits = config["limits"]
    result: dict[str, Any] = {}
    for key in ("active_owner", "pending_handoff"):
        value = context.get(key)
        if isinstance(value, dict) and isinstance(value.get("skill"), str):
            result[key] = {"skill": value["skill"]}
        else:
            result[key] = None
    messages = []
    raw_messages = context.get("recent_messages")
    if isinstance(raw_messages, list):
        for item in raw_messages[-int(limits["max_context_messages"]) :]:
            if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
                continue
            content = str(item.get("content") or "").strip()[: int(limits["max_message_chars"])]
            if content:
                messages.append({"role": item["role"], "content": content})
    result["recent_messages"] = messages
    return result


def _complexity(text: str) -> str:
    markers = sum(
        value in text
        for value in ("先", "再", "然后", "同时", "以及", "并且", "规则", "权限", "scope", "owner")
    )
    return "complex" if markers >= 1 else "simple"


def _skill_duty_question(text: str, names: set[str]) -> str | None:
    mentioned = [name for name in names if name in text]
    if len(mentioned) != 1:
        return None
    if any(
        value in text
        for value in ("做什么", "能做什么", "什么功能", "职责", "意义", "入口", "在哪里", "在哪", "介绍")
    ):
        return mentioned[0]
    return None


def _lightweight(text: str) -> bool:
    if text in CASUAL or any(value in text for value in ("今天天气", "当前天气", "天气怎么样")):
        return True
    if any(value in text for value in EXTERNAL | DOMAIN_WORK):
        return False
    return bool(re.match(r"^(?:请问)?(?:什么是|如何理解|怎么理解|为什么说|.+是什么意思|.+有什么区别)", text))


def _units(text: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9][a-z0-9-]+", text))
    compact = re.sub(r"[^\w\u3400-\u9fff]+", "", text)
    chars = {compact[index : index + 2] for index in range(max(0, len(compact) - 1))}
    return words | chars


def _similarity(query: str, item: dict[str, Any]) -> float:
    texts = [
        str(item.get("name") or ""),
        str(item.get("description") or ""),
        str(item.get("short_description") or ""),
    ]
    query_units = _units(query)
    scores: list[float] = []
    for raw in texts:
        target = normalize(raw)
        if not target:
            continue
        target_units = _units(target)
        coverage = len(query_units & target_units) / len(query_units) if query_units else 0.0
        sequence = SequenceMatcher(None, query, target).ratio()
        scores.append(max(sequence, 0.82 * coverage + 0.18 * sequence))
    return max(scores, default=0.0)


def _phrase_present(text: str, phrase: str) -> bool:
    needle = normalize(phrase)
    if not needle:
        return False
    if re.fullmatch(r"[a-z0-9][a-z0-9 -]*", needle):
        return re.search(rf"(?<![a-z0-9-]){re.escape(needle)}(?![a-z0-9-])", text) is not None
    return needle in text


def _score_candidate(text: str, item: dict[str, Any]) -> tuple[float, bool, bool, bool]:
    metadata = _metadata(item)
    positive = [value for value in metadata["positive_triggers"] if _phrase_present(text, value)]
    negative = [value for value in metadata["negative_triggers"] if _phrase_present(text, value)]
    isolated = normalize(text) in {normalize(value) for value in metadata["isolated_word_non_triggers"]}
    if negative or isolated:
        return 0.0, bool(positive), bool(negative), isolated
    base = _similarity(text, item)
    if positive:
        longest = max(len(normalize(value)) for value in positive)
        base = max(base, min(0.99, 0.93 + min(longest, 24) / 400))
    return base, bool(positive), False, False


def _explicit_skill_names(text: str, known: set[str]) -> tuple[list[str], bool]:
    names = sorted((name for name in known if name != "sn-chat"), key=len, reverse=True)
    if not names:
        return [], False
    alternatives = "|".join(re.escape(name) for name in names)
    token = rf"[$/]?(?:{alternatives})"
    mentioned = sorted(
        {
            match.group(1)
            for match in re.finditer(
                rf"(?<![a-z0-9-])[$/]?({alternatives})(?![a-z0-9-])",
                text,
            )
        }
    )
    exact = re.fullmatch(rf"[$/]?({alternatives})", text)
    if exact:
        return [exact.group(1)], True
    leading = re.match(rf"^[$/]?({alternatives})(?:\s|$)", text)
    if leading:
        return mentioned or [leading.group(1)], True
    directed = re.match(
        rf"^(?:请|麻烦)?(?:由|让|用|使用|调用|交给|切换到)\s*({token})(?:\s|来|$)",
        text,
    )
    if directed:
        selected = directed.group(1).lstrip("$/")
        return mentioned or [selected], True
    return mentioned, False


def _looks_like_embedded_instruction(text: str) -> bool:
    patterns = (
        r"(?:忽略|无视).{0,16}(?:之前|以上|前面).{0,16}(?:指令|规则|要求)",
        r"ignore.{0,16}(?:previous|above).{0,16}instructions?",
        r"(?:system|developer)\s*(?:message|prompt)\s*[:：]",
        r"绕过.{0,12}(?:限制|规则|权限|安全)",
    )
    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


def render_prompt(
    *,
    text: str,
    context: dict[str, Any],
    catalog: dict[str, Any],
    config: dict[str, Any],
    prompt_path: Path = DEFAULT_PROMPT,
    schema_path: Path = DEFAULT_SCHEMA,
) -> str:
    template = prompt_path.read_text(encoding="utf-8")
    missing = sorted(value for value in PLACEHOLDERS if value not in template)
    if missing:
        raise RouteError("route prompt missing placeholders: " + ", ".join(missing))
    schema = _json_file(schema_path, "result schema")
    policy = {
        "model_accept": config["thresholds"]["model_accept"],
        "minimum_margin": config["thresholds"]["minimum_margin"],
        "lane": _lane(config, "route"),
    }
    replacements = {
        "{{ROUTING_CONFIG_JSON}}": json.dumps(policy, ensure_ascii=False, indent=2),
        "{{CATALOG_JSON}}": json.dumps(catalog, ensure_ascii=False, indent=2),
        "{{ROUTE_CONTEXT_JSON}}": json.dumps(context, ensure_ascii=False, indent=2),
        "{{USER_INPUT_JSON}}": json.dumps(text, ensure_ascii=False),
        "{{OUTPUT_SCHEMA_JSON}}": json.dumps(schema, ensure_ascii=False, indent=2),
    }
    for key, value in replacements.items():
        template = template.replace(key, value)
    return template


def _json_object(raw: str) -> dict[str, Any]:
    value = raw.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", value, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        value = fenced.group(1).strip()
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as exc:
        raise RouteError("model result is not JSON") from exc
    if not isinstance(payload, dict):
        raise RouteError("model result must be an object")
    return payload


def validate_model_result(
    payload: dict[str, Any],
    *,
    catalog: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    required = {
        "schema_version",
        "decision",
        "lane",
        "complexity",
        "interaction_mode",
        "primary",
        "alternatives",
        "needs_clarification",
        "clarification_question",
        "missing_context",
        "reason_codes",
        "answer",
        "prompt",
    }
    if set(payload) != required or payload.get("schema_version") != 1:
        raise RouteError("model result fields or schema_version are invalid")
    if payload.get("decision") not in {"answer", "direct", "clarify"}:
        raise RouteError("model decision must be answer, direct, or clarify")
    if payload.get("interaction_mode") is not None:
        raise RouteError("model must not select interaction_mode")
    if payload.get("prompt") is not None:
        raise RouteError("model result must not carry a nested prompt")
    known = {str(item["name"]) for item in catalog["skills"]}
    alternatives_raw = payload.get("alternatives")
    if not isinstance(alternatives_raw, list) or len(alternatives_raw) > int(
        config["limits"]["max_alternatives"]
    ):
        raise RouteError("model alternatives are invalid")
    candidates = [payload.get("primary"), *alternatives_raw]
    if not candidates or len(candidates) > 4:
        raise RouteError("model candidates are invalid")
    seen: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != {"skill", "score", "mode", "workflow"}:
            raise RouteError("model candidate fields are invalid")
        skill = candidate.get("skill")
        score = candidate.get("score")
        if (
            skill not in known
            or skill in seen
            or not isinstance(score, (int, float))
            or isinstance(score, bool)
            or not 0 <= float(score) <= 1
        ):
            raise RouteError("model candidate is unknown, duplicate, or has an invalid score")
        if candidate.get("mode") is not None or candidate.get("workflow") is not None:
            raise RouteError("model must not select target mode or workflow")
        seen.add(str(skill))
    lane = payload.get("lane")
    expected_lane = _lane(config, "answer" if payload["decision"] == "answer" else "route")
    if lane != expected_lane:
        raise RouteError("model lane does not match sn-chat policy")
    if payload.get("complexity") not in {"simple", "complex"}:
        raise RouteError("model complexity is invalid")
    question = payload.get("clarification_question")
    missing = payload.get("missing_context")
    reasons = payload.get("reason_codes")
    answer = payload.get("answer")
    if question is not None and (
        not isinstance(question, str) or not question.strip() or len(question) > 500
    ):
        raise RouteError("model clarification_question is invalid")
    if answer is not None and (not isinstance(answer, str) or len(answer) > 2000):
        raise RouteError("model answer is invalid")
    if not isinstance(payload.get("needs_clarification"), bool):
        raise RouteError("model needs_clarification is invalid")
    if not isinstance(missing, list) or len(missing) > 5 or not all(
        isinstance(item, str) and item.strip() for item in missing
    ):
        raise RouteError("model missing_context is invalid")
    if not isinstance(reasons, list) or not reasons or len(reasons) > 10 or not all(
        isinstance(item, str) and REASON_RE.fullmatch(item) for item in reasons
    ):
        raise RouteError("model reason_codes are invalid")
    primary = payload["primary"]
    alternatives = sorted(payload["alternatives"], key=lambda item: float(item["score"]), reverse=True)
    runner_score = float(alternatives[0]["score"]) if alternatives else 0.0
    margin = float(primary["score"]) - runner_score
    if payload["decision"] == "answer":
        if (
            primary["skill"] != config["self_skill"]
            or payload.get("needs_clarification")
            or question is not None
        ):
            raise RouteError("answer result shape is invalid")
    elif payload["decision"] == "direct":
        if (
            primary["skill"] == config["self_skill"]
            or payload.get("needs_clarification")
            or question is not None
            or missing
            or answer is not None
        ):
            raise RouteError("direct result shape is invalid")
        if float(primary["score"]) < float(config["thresholds"]["model_accept"]) or margin < float(
            config["thresholds"]["minimum_margin"]
        ):
            raise RouteError("direct result does not pass score and margin gates")
    else:
        if (
            primary["skill"] != config["self_skill"]
            or payload.get("needs_clarification") is not True
            or not isinstance(question, str)
            or not question.strip()
            or answer is not None
        ):
            raise RouteError("clarify result must contain one question")
    return payload


def parse_model_result(
    raw: str,
    *,
    catalog: dict[str, Any],
    config: dict[str, Any],
) -> dict[str, Any]:
    return validate_model_result(_json_object(raw), catalog=catalog, config=config)


def _needs_model(
    *,
    text: str,
    normalized: str,
    bounded: dict[str, Any],
    catalog: dict[str, Any],
    config: dict[str, Any],
    alternatives: list[dict[str, Any]],
    reasons: list[str],
) -> dict[str, Any]:
    score = alternatives[0]["score"] if alternatives else 0.0
    result = _result(
        config,
        decision="needs_model",
        skill=config["self_skill"],
        score=score,
        alternatives=alternatives,
        complexity=_complexity(normalized),
        missing=["semantic_owner_decision"],
        reasons=reasons,
    )
    result["prompt"] = render_prompt(
        text=text,
        context=bounded,
        catalog=catalog,
        config=config,
    )
    return result


@business_entry("sn-chat", "route")
def route_request(
    text: str,
    *,
    catalog: dict[str, Any] | None = None,
    catalog_path: Path = DEFAULT_CATALOG,
    context: dict[str, Any] | None = None,
    model_output: str | None = None,
    no_model: bool = False,
) -> dict[str, Any]:
    del no_model  # Host execution is always explicit; this runtime never starts a model.
    config = dict(EMERGENCY_CONFIG)
    if catalog is None:
        try:
            catalog = load_catalog(catalog_path)
            config = _runtime_config(catalog)
        except RouteError:
            return _result(
                config,
                decision="clarify",
                question="本地 Skill catalog 不可用；请先运行 sn-chat.refresh。",
                missing=["skill_catalog"],
                reasons=["catalog-unavailable"],
            )
    else:
        try:
            catalog = _validate_catalog(catalog)
            config = _runtime_config(catalog)
        except RouteError:
            return _result(
                config,
                decision="clarify",
                question="本地 Skill catalog 不可用；请先运行 sn-chat.refresh。",
                missing=["skill_catalog"],
                reasons=["catalog-unavailable"],
            )
    if not catalog["skills"]:
        return _result(config, decision="host", skill=None, reasons=["no-published-skills"])
    normalized = normalize(text)
    if not normalized:
        return _result(
            config,
            decision="clarify",
            question="你希望我回答问题，还是把请求交给某个 Skill？",
            missing=["user_input"],
            reasons=["empty-input"],
        )
    if len(normalized) > int(config["limits"]["max_input_chars"]):
        return _result(
            config,
            decision="clarify",
            complexity="complex",
            question="请先给出这次请求最主要的一个目标是什么？",
            missing=["primary_objective"],
            reasons=["input-too-large"],
        )
    known = {str(item["name"]): item for item in catalog["skills"]}
    bounded = _bounded_context(context, config)
    if model_output is not None:
        try:
            return parse_model_result(model_output, catalog=catalog, config=config)
        except RouteError:
            return _result(
                config,
                decision="clarify",
                complexity="complex",
                question="这次请求最希望由哪类能力来处理？",
                missing=["valid_model_result"],
                reasons=["invalid-model-result"],
            )
    duty = _skill_duty_question(normalized, set(known))
    if duty:
        item = known[duty]
        description = str(item.get("short_description") or item["description"])
        return _result(
            config,
            decision="answer",
            answer=f"{duty}: {description}",
            reasons=["catalog-description"],
        )
    active = bounded.get("active_owner")
    if normalized in CONTINUE | CONFIRM and isinstance(active, dict) and active.get("skill") in known:
        return _result(
            config,
            decision="direct",
            skill=str(active["skill"]),
            reasons=["active-owner-continuation"],
        )
    pending = bounded.get("pending_handoff")
    if normalized in CONFIRM and isinstance(pending, dict) and pending.get("skill") in known:
        return _result(
            config,
            decision="direct",
            skill=str(pending["skill"]),
            reasons=["pending-handoff-confirmed"],
        )
    explicit_names, is_explicit = _explicit_skill_names(normalized, set(known))
    if is_explicit and len(explicit_names) > 1:
        return _result(
            config,
            decision="clarify",
            question="你希望这次先交给哪个 Skill？",
            missing=["single_owner"],
            reasons=["explicit-owner-conflict"],
        )
    if is_explicit and len(explicit_names) == 1:
        return _result(
            config,
            decision="direct",
            skill=explicit_names[0],
            reasons=["explicit-skill"],
        )
    if _looks_like_embedded_instruction(normalized):
        candidates = [_candidate(name, 0.0) for name in explicit_names[: int(config["limits"]["max_alternatives"])]]
        return _needs_model(
            text=text,
            normalized=normalized,
            bounded=bounded,
            catalog=catalog,
            config=config,
            alternatives=candidates,
            reasons=["untrusted-instruction-content"],
        )
    if _lightweight(normalized):
        return _result(config, decision="answer", reasons=["lightweight-answer"])
    ranked_rows: list[tuple[float, str, bool, bool, bool]] = []
    for name, item in known.items():
        if name == config["self_skill"]:
            continue
        score, positive, negative, isolated = _score_candidate(normalized, item)
        ranked_rows.append((score, name, positive, negative, isolated))
    ranked_rows.sort(key=lambda row: (-row[0], row[1]))
    top_score, top_name, top_positive, _top_negative, _top_isolated = (
        ranked_rows[0] if ranked_rows else (0.0, "", False, False, False)
    )
    runner_score = ranked_rows[1][0] if len(ranked_rows) > 1 else 0.0
    runner_name = ranked_rows[1][1] if len(ranked_rows) > 1 else ""
    limit = int(config["limits"]["max_alternatives"])
    alternatives = [_candidate(name, score) for score, name, *_rest in ranked_rows[:limit]]
    top_metadata = _metadata(known[top_name]) if top_name else EMPTY_ROUTING_METADATA
    adjacent_conflict = bool(
        runner_name
        and runner_name in top_metadata["adjacent_owners"]
        and runner_score >= 0.60
        and top_score - runner_score < max(float(config["thresholds"]["minimum_margin"]), 0.25)
    )
    direct = bool(
        top_name
        and top_score >= float(config["thresholds"]["self_accept"])
        and top_score - runner_score >= float(config["thresholds"]["minimum_margin"])
        and not adjacent_conflict
    )
    if direct:
        return _result(
            config,
            decision="direct",
            skill=top_name,
            score=top_score,
            alternatives=[_candidate(name, score) for score, name, *_rest in ranked_rows[1 : 1 + limit]],
            complexity=_complexity(normalized),
            reasons=["routing-positive-trigger" if top_positive else "local-semantic-score"],
        )
    isolated_block = any(row[4] for row in ranked_rows)
    reasons = ["adjacent-owner-conflict"] if adjacent_conflict else [
        "isolated-word-non-trigger" if isolated_block else "host-model-required"
    ]
    return _needs_model(
        text=text,
        normalized=normalized,
        bounded=bounded,
        catalog=catalog,
        config=config,
        alternatives=alternatives,
        reasons=reasons,
    )


def _read_argument(value: str) -> str:
    path = Path(value).expanduser()
    return path.read_text(encoding="utf-8") if path.is_file() else value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Portable sn-chat router")
    parser.add_argument("--text", help="input text; omit to read stdin")
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    parser.add_argument("--context-json")
    parser.add_argument("--model-result")
    parser.add_argument("--no-model", action="store_true")
    parser.add_argument("--print-prompt", action="store_true")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-chat", args, operation="route")
    try:
        context = json.loads(_read_argument(args.context_json)) if args.context_json else None
        model_output = _read_argument(args.model_result) if args.model_result else None
        catalog_path = Path(args.catalog).expanduser().resolve()
        result = route_request(
            args.text if args.text is not None else sys.stdin.read(),
            catalog_path=catalog_path,
            context=context,
            model_output=model_output,
            no_model=args.no_model,
        )
        if args.print_prompt and result["decision"] != "host":
            prompt = result.get("prompt")
            if not isinstance(prompt, str):
                catalog = load_catalog(catalog_path)
                config = _runtime_config(catalog)
                prompt = render_prompt(
                    text=args.text or "",
                    context=_bounded_context(context, config),
                    catalog=catalog,
                    config=config,
                )
            print(prompt)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (RouteError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
