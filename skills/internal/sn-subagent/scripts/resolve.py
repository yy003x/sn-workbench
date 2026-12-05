#!/usr/bin/env python3
"""Resolve self-contained portable requests into host-native launch plans."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence


SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = SKILL_DIR / "config" / "hosts.yaml"
REQUEST_SCHEMA_PATH = SKILL_DIR / "schemas" / "delegation-request.schema.json"
REQUEST_SCHEMA = "SubagentRequest/v2"
PLAN_SCHEMA = "SubagentLaunchPlan/v2"
RECEIPT_SCHEMA = "SubagentLaunchReceipt/v2"
HOSTS_SCHEMA = "wb-subagent-hosts/v2"
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")
STAGE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
QUALITIES = frozenset({"economy", "balanced", "strong"})
CONTEXTS = frozenset({"inherit", "fresh"})
ISOLATIONS = frozenset({"none", "preferred"})
DURABILITIES = frozenset({"ephemeral", "durable"})
EFFECTS = frozenset(
    {"readonly", "local_write", "repo_write", "remote_write", "irreversible"}
)
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
RECEIPT_STATUSES = frozenset({"launched", "blocked", "failed_before_start"})


class SubagentPolicyError(ValueError):
    """A request, host policy, plan, or receipt is invalid."""


def digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _object(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SubagentPolicyError(f"{field} must be a JSON object")
    return dict(value)


def _keys(
    value: Mapping[str, object],
    *,
    field: str,
    allowed: set[str],
    required: set[str],
) -> None:
    unknown = sorted(set(value) - allowed)
    missing = sorted(required - set(value))
    if unknown:
        raise SubagentPolicyError(f"{field} has unknown fields: {', '.join(unknown)}")
    if missing:
        raise SubagentPolicyError(f"{field} is missing fields: {', '.join(missing)}")


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SubagentPolicyError(f"{field} must be a non-empty string")
    return value.strip()


def _enum(value: object, allowed: frozenset[str], field: str) -> str:
    item = _text(value, field)
    if item not in allowed:
        raise SubagentPolicyError(f"{field} has unsupported value: {item}")
    return item


def load_registry(path: str | Path = DEFAULT_CONFIG) -> dict[str, Any]:
    config_path = Path(path).expanduser().resolve()
    try:
        registry = _object(
            json.loads(config_path.read_text(encoding="utf-8")),
            "registry",
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise SubagentPolicyError(f"unable to read host policy {config_path}: {exc}") from exc
    _keys(
        registry,
        field="registry",
        allowed={"schema_version", "hosts"},
        required={"schema_version", "hosts"},
    )
    if registry["schema_version"] != HOSTS_SCHEMA:
        raise SubagentPolicyError(f"registry.schema_version must be {HOSTS_SCHEMA}")
    hosts = _object(registry["hosts"], "registry.hosts")
    if not hosts:
        raise SubagentPolicyError("registry.hosts must not be empty")
    for host, raw_value in hosts.items():
        raw = _object(raw_value, f"registry.hosts.{host}")
        _keys(
            raw,
            field=f"registry.hosts.{host}",
            allowed={
                "native_subagent",
                "detection",
                "tool_preference",
                "supported_effects",
                "quality",
            },
            required={
                "native_subagent",
                "detection",
                "tool_preference",
                "supported_effects",
                "quality",
            },
        )
        if not isinstance(raw["native_subagent"], bool):
            raise SubagentPolicyError(
                f"registry.hosts.{host}.native_subagent must be boolean"
            )
        native_subagent = raw["native_subagent"]
        detection = _object(raw["detection"], f"registry.hosts.{host}.detection")
        _keys(
            detection,
            field=f"registry.hosts.{host}.detection",
            allowed={"tools"},
            required={"tools"},
        )
        tools = detection["tools"]
        preference = raw["tool_preference"]
        if not isinstance(tools, list) or not all(
            isinstance(item, str) and item for item in tools
        ):
            raise SubagentPolicyError(f"registry.hosts.{host}.detection.tools is invalid")
        if not isinstance(preference, list) or not all(
            item in tools for item in preference
        ):
            raise SubagentPolicyError(f"registry.hosts.{host}.tool_preference is invalid")
        if native_subagent and (not tools or not preference):
            raise SubagentPolicyError(
                f"registry.hosts.{host} native capability requires tools"
            )
        if not native_subagent and (tools or preference):
            raise SubagentPolicyError(
                f"registry.hosts.{host} unavailable capability cannot declare tools"
            )
        supported = raw["supported_effects"]
        if not isinstance(supported, list) or not supported or not set(supported) <= EFFECTS:
            raise SubagentPolicyError(f"registry.hosts.{host}.supported_effects is invalid")
        quality = _object(raw["quality"], f"registry.hosts.{host}.quality")
        if set(quality) != QUALITIES:
            raise SubagentPolicyError(f"registry.hosts.{host}.quality must cover all qualities")
        for tier, settings_value in quality.items():
            settings = _object(settings_value, f"registry.hosts.{host}.quality.{tier}")
            _keys(
                settings,
                field=f"registry.hosts.{host}.quality.{tier}",
                allowed={"inherit_model", "model", "reasoning_effort"},
                required=set(),
            )
            if settings.get("inherit_model") is True:
                if set(settings) != {"inherit_model"}:
                    raise SubagentPolicyError("inherit_model policy cannot declare model fields")
                continue
            _text(settings.get("model"), f"registry.hosts.{host}.quality.{tier}.model")
            if "reasoning_effort" in settings:
                _enum(
                    settings["reasoning_effort"],
                    EFFORTS,
                    f"registry.hosts.{host}.quality.{tier}.reasoning_effort",
                )
    return registry


def semantic_payload(request: Mapping[str, object]) -> dict[str, object]:
    payload = {
        "prompt": request["prompt"],
        "delegation": request["delegation"],
        "execution_hints": request["execution_hints"],
        "effects": request["effects"],
        "completion": request["completion"],
    }
    if "execution_requirements" in request:
        payload["execution_requirements"] = request["execution_requirements"]
    return payload


def validate_request(payload: object) -> dict[str, Any]:
    request = _object(payload, "request")
    _keys(
        request,
        field="request",
        allowed={
            "schema_version",
            "source",
            "prompt",
            "content_digest",
            "delegation",
            "execution_hints",
            "execution_requirements",
            "effects",
            "completion",
            "instance_id",
        },
        required={
            "schema_version",
            "source",
            "prompt",
            "content_digest",
            "delegation",
            "execution_hints",
            "effects",
            "completion",
        },
    )
    if request["schema_version"] != REQUEST_SCHEMA:
        raise SubagentPolicyError(f"request.schema_version must be {REQUEST_SCHEMA}")
    source = _object(request["source"], "request.source")
    _keys(source, field="request.source", allowed={"skill", "stage"}, required={"skill", "stage"})
    if not SKILL_RE.fullmatch(_text(source["skill"], "request.source.skill")):
        raise SubagentPolicyError("request.source.skill is invalid")
    if not STAGE_RE.fullmatch(_text(source["stage"], "request.source.stage")):
        raise SubagentPolicyError("request.source.stage is invalid")
    _text(request["prompt"], "request.prompt")
    delegation = _object(request["delegation"], "request.delegation")
    _keys(
        delegation,
        field="request.delegation",
        allowed={"role", "instructions"},
        required={"role"},
    )
    if not ROLE_RE.fullmatch(_text(delegation["role"], "request.delegation.role")):
        raise SubagentPolicyError("request.delegation.role must be snake_case")
    instructions = delegation.get("instructions", [])
    if not isinstance(instructions, list) or not all(
        isinstance(item, str) and item.strip() for item in instructions
    ):
        raise SubagentPolicyError("request.delegation.instructions is invalid")
    hints = _object(request["execution_hints"], "request.execution_hints")
    _keys(
        hints,
        field="request.execution_hints",
        allowed={"context", "isolation", "quality", "parallelizable", "durability"},
        required={"context", "isolation", "quality", "parallelizable", "durability"},
    )
    _enum(hints["context"], CONTEXTS, "request.execution_hints.context")
    _enum(hints["isolation"], ISOLATIONS, "request.execution_hints.isolation")
    _enum(hints["quality"], QUALITIES, "request.execution_hints.quality")
    if not isinstance(hints["parallelizable"], bool):
        raise SubagentPolicyError("request.execution_hints.parallelizable must be boolean")
    _enum(hints["durability"], DURABILITIES, "request.execution_hints.durability")
    if "execution_requirements" in request:
        requirements = _object(request["execution_requirements"], "request.execution_requirements")
        _keys(
            requirements,
            field="request.execution_requirements",
            allowed={"isolation", "durability"},
            required=set(),
        )
        if requirements.get("isolation") not in {None, "required"}:
            raise SubagentPolicyError("request.execution_requirements.isolation must be required")
        if requirements.get("durability") not in {None, "durable"}:
            raise SubagentPolicyError("request.execution_requirements.durability must be durable")
    effects = _object(request["effects"], "request.effects")
    _keys(effects, field="request.effects", allowed={"class"}, required={"class"})
    _enum(effects["class"], EFFECTS, "request.effects.class")
    completion = _object(request["completion"], "request.completion")
    _keys(
        completion,
        field="request.completion",
        allowed={"owner_validation"},
        required={"owner_validation"},
    )
    if completion["owner_validation"] != "required":
        raise SubagentPolicyError("request.completion.owner_validation must be required")
    if "instance_id" in request:
        _text(request["instance_id"], "request.instance_id")
    content_digest = _text(request["content_digest"], "request.content_digest")
    if not DIGEST_RE.fullmatch(content_digest) or content_digest != digest(semantic_payload(request)):
        raise SubagentPolicyError("request.content_digest does not match the semantic payload")
    return request


def load_request(path: str | Path | None) -> dict[str, Any]:
    try:
        raw = Path(path).expanduser().resolve().read_text(encoding="utf-8") if path else sys.stdin.read()
        return validate_request(json.loads(raw))
    except (OSError, json.JSONDecodeError) as exc:
        raise SubagentPolicyError(f"unable to read SubagentRequest: {exc}") from exc


def detect_host(
    registry: Mapping[str, Any],
    available_tools: Sequence[str],
    explicit_host: str | None = None,
) -> str:
    if explicit_host:
        host = explicit_host.strip().casefold()
        if host not in registry["hosts"]:
            raise SubagentPolicyError(f"unknown host: {explicit_host}")
        return host
    observed = {str(item).strip() for item in available_tools if str(item).strip()}
    matches = [
        host
        for host, settings in registry["hosts"].items()
        if observed.intersection(settings["detection"]["tools"])
    ]
    if len(matches) != 1:
        raise SubagentPolicyError(
            f"unable to identify exactly one native host: matches={matches}, tools={sorted(observed)}"
        )
    return matches[0]


def _launch_prompt(request: Mapping[str, Any]) -> str:
    delegation = request["delegation"]
    instructions = delegation.get("instructions", [])
    sections = [
        "# Portable native-agent delegation",
        f"role: {delegation['role']}",
        f"effects: {request['effects']['class']}",
        "The business owner must validate completion; do not expand authorization.",
    ]
    if instructions:
        sections.extend(["## Delegation instructions", "\n".join(f"- {item}" for item in instructions)])
    sections.extend(["## Business task", str(request["prompt"]).strip()])
    return "\n\n".join(sections)


def _tool(settings: Mapping[str, Any], available_tools: Sequence[str]) -> str:
    available = set(available_tools)
    for candidate in settings["tool_preference"]:
        if candidate in available:
            return str(candidate)
    raise SubagentPolicyError("detected host has no preferred launch tool")


def _arguments(
    *,
    host: str,
    request: Mapping[str, Any],
    prompt: str,
    quality_policy: Mapping[str, Any],
    model_available: bool,
) -> dict[str, Any]:
    source = request["source"]
    suffix = str(request.get("instance_id") or request["content_digest"][7:19])
    label = f"{source['skill']}-{source['stage']}-{suffix}"
    if host == "codex":
        arguments: dict[str, Any] = {
            "task_name": re.sub(r"[^a-z0-9]+", "_", label).strip("_")[:64],
            "fork_turns": "none" if request["execution_hints"]["context"] == "fresh" else "all",
            "message": prompt,
        }
        if model_available and quality_policy.get("model"):
            arguments["model"] = quality_policy["model"]
        if model_available and quality_policy.get("reasoning_effort"):
            arguments["reasoning_effort"] = quality_policy["reasoning_effort"]
        return arguments
    arguments = {
        "description": label,
        "prompt": prompt,
        "subagent_type": "general-purpose",
    }
    if model_available and quality_policy.get("model"):
        arguments["model"] = quality_policy["model"]
    return arguments


def build_plan(
    request: Mapping[str, Any],
    registry: Mapping[str, Any],
    *,
    available_tools: Sequence[str],
    available_models: Sequence[str] = (),
    host: str | None = None,
) -> dict[str, Any]:
    validated = validate_request(dict(request))
    resolved_host = detect_host(registry, available_tools, host)
    host_policy = registry["hosts"][resolved_host]
    effect_class = validated["effects"]["class"]
    if effect_class not in host_policy["supported_effects"]:
        raise SubagentPolicyError(
            f"host {resolved_host} does not support effect class {effect_class}"
        )
    requirements = validated.get("execution_requirements", {})
    launch_prompt = _launch_prompt(validated)
    if not host_policy["native_subagent"]:
        mandatory = (
            requirements.get("isolation") == "required"
            or requirements.get("durability") == "durable"
        )
        return {
            "schema_version": PLAN_SCHEMA,
            "status": "unavailable" if mandatory else "fallback",
            "source": validated["source"],
            "host": resolved_host,
            "tool": None,
            "arguments": {},
            "request_digest": validated["content_digest"],
            "launch_digest": digest(launch_prompt),
            "policy": {
                "quality": validated["execution_hints"]["quality"],
                "effect_class": effect_class,
                "context": validated["execution_hints"]["context"],
                "isolation": validated["execution_hints"]["isolation"],
                "durability": validated["execution_hints"]["durability"],
                "model_resolution": "not_applicable",
                "configured_model": None,
            },
            "fallback": {
                "when": "native_subagent_unavailable",
                "action": "fail_closed" if mandatory else "execute_in_current_host",
                "max_attempts": 0 if mandatory else 1,
            },
        }
    if requirements.get("durability") == "durable":
        raise SubagentPolicyError("native subagent extension cannot satisfy durable execution")
    quality = validated["execution_hints"]["quality"]
    quality_policy = dict(host_policy["quality"][quality])
    configured_model = quality_policy.get("model")
    observed_models = {str(item).strip() for item in available_models if str(item).strip()}
    model_available = not configured_model or not observed_models or configured_model in observed_models
    tool = _tool(host_policy, available_tools)
    arguments = _arguments(
        host=resolved_host,
        request=validated,
        prompt=launch_prompt,
        quality_policy=quality_policy,
        model_available=model_available,
    )
    return {
        "schema_version": PLAN_SCHEMA,
        "status": "ready" if model_available else "degraded",
        "source": validated["source"],
        "host": resolved_host,
        "tool": tool,
        "arguments": arguments,
        "request_digest": validated["content_digest"],
        "launch_digest": digest(launch_prompt),
        "policy": {
            "quality": quality,
            "effect_class": effect_class,
            "context": validated["execution_hints"]["context"],
            "isolation": validated["execution_hints"]["isolation"],
            "durability": validated["execution_hints"]["durability"],
            "model_resolution": "configured" if model_available and configured_model else "inherit",
            "configured_model": configured_model,
        },
        "fallback": {
            "when": "configured_model_unavailable_before_start",
            "action": "inherit_host_model",
            "max_attempts": 1,
        },
    }


def build_receipt(plan: Mapping[str, Any], *, status: str, executor: str | None = None) -> dict[str, Any]:
    if plan.get("schema_version") != PLAN_SCHEMA:
        raise SubagentPolicyError("plan schema is invalid")
    if status not in RECEIPT_STATUSES:
        raise SubagentPolicyError("receipt status is invalid")
    if executor not in {"subagent", None}:
        raise SubagentPolicyError("receipt executor must be subagent or null before launch")
    if status == "launched" and executor != "subagent":
        raise SubagentPolicyError("launched receipt requires subagent executor")
    if status != "launched" and executor is not None:
        raise SubagentPolicyError("non-launched receipt requires executor=null")
    return {
        "schema_version": RECEIPT_SCHEMA,
        "status": status,
        "source": plan["source"],
        "host": plan["host"],
        "tool": plan["tool"],
        "executor": executor,
        "request_digest": plan["request_digest"],
        "launch_digest": plan["launch_digest"],
        "model_resolution": plan["policy"]["model_resolution"],
        "persisted": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve portable native-agent requests")
    parser.add_argument("command", choices=("validate-config", "plan", "receipt"))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--request-file")
    parser.add_argument("--plan-file")
    parser.add_argument("--available-tool", action="append", default=[])
    parser.add_argument("--available-model", action="append", default=[])
    parser.add_argument("--host")
    parser.add_argument("--status", choices=sorted(RECEIPT_STATUSES))
    parser.add_argument("--executor", choices=("subagent",))
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-subagent", args)
    try:
        registry = load_registry(args.config)
        if args.command == "validate-config":
            try:
                schema = json.loads(REQUEST_SCHEMA_PATH.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise SubagentPolicyError(f"invalid request schema: {exc}") from exc
            if schema.get("title") != "SubagentRequest v2":
                raise SubagentPolicyError("request schema title is invalid")
            print(json.dumps({"status": "pass", "hosts": sorted(registry["hosts"])}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "plan":
            request = load_request(args.request_file)
            plan = build_plan(
                request,
                registry,
                available_tools=args.available_tool,
                available_models=args.available_model,
                host=args.host,
            )
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0
        if not args.plan_file or not args.status:
            raise SubagentPolicyError("receipt requires --plan-file and --status; launched also requires --executor subagent")
        plan = json.loads(Path(args.plan_file).expanduser().resolve().read_text(encoding="utf-8"))
        print(json.dumps(build_receipt(plan, status=args.status, executor=args.executor), ensure_ascii=False, indent=2))
        return 0
    except (SubagentPolicyError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
