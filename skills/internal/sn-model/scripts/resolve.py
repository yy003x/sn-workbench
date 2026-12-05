#!/usr/bin/env python3
"""Resolve and optionally run a portable headless model request."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any, Mapping


SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_PROFILES = SKILL_DIR / "config" / "profiles.yaml"
DEFAULT_OVERRIDES = SKILL_DIR / "config" / "overrides.yaml"
REQUEST_SCHEMA = "ModelExecutionRequest/v1"
PROFILES_SCHEMA = "wb-model-profiles/v1"
OVERRIDES_SCHEMA = "wb-model-overrides/v1"
QUALITIES = frozenset({"economy", "balanced", "strong"})
EFFECTS = frozenset({"readonly", "local_write", "repo_write"})
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")
STAGE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class ModelPolicyError(ValueError):
    pass


def digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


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


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ModelPolicyError(f"{field} must be an object")
    return dict(value)


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelPolicyError(f"{field} must be a non-empty string")
    return value.strip()


def _read_json(path: str | Path, field: str) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    try:
        return _mapping(json.loads(source.read_text(encoding="utf-8")), field)
    except (OSError, json.JSONDecodeError) as exc:
        raise ModelPolicyError(f"unable to read {field} from {source}: {exc}") from exc


def validate_request(value: object) -> dict[str, Any]:
    request = _mapping(value, "request")
    required = {
        "schema_version",
        "source",
        "prompt",
        "content_digest",
        "delegation",
        "execution_hints",
        "effects",
        "completion",
    }
    allowed = required | {"execution_requirements", "instance_id"}
    if set(request) - allowed or required - set(request):
        raise ModelPolicyError("request has unknown or missing fields")
    if request["schema_version"] != REQUEST_SCHEMA:
        raise ModelPolicyError(f"request.schema_version must be {REQUEST_SCHEMA}")

    source = _mapping(request["source"], "request.source")
    if set(source) != {"skill", "stage"}:
        raise ModelPolicyError("request.source must contain skill and stage")
    if not SKILL_RE.fullmatch(_text(source["skill"], "request.source.skill")):
        raise ModelPolicyError("request.source.skill is invalid")
    if not STAGE_RE.fullmatch(_text(source["stage"], "request.source.stage")):
        raise ModelPolicyError("request.source.stage is invalid")
    _text(request["prompt"], "request.prompt")

    delegation = _mapping(request["delegation"], "request.delegation")
    if "role" not in delegation or set(delegation) - {"role", "instructions"}:
        raise ModelPolicyError("request.delegation is invalid")
    if not ROLE_RE.fullmatch(_text(delegation["role"], "request.delegation.role")):
        raise ModelPolicyError("request.delegation.role is invalid")
    instructions = delegation.get("instructions", [])
    if not isinstance(instructions, list) or not all(
        isinstance(item, str) and item.strip() for item in instructions
    ):
        raise ModelPolicyError("request.delegation.instructions is invalid")

    hints = _mapping(request["execution_hints"], "request.execution_hints")
    expected_hints = {"context", "isolation", "quality", "parallelizable", "durability"}
    if set(hints) != expected_hints:
        raise ModelPolicyError("request.execution_hints fields are invalid")
    if hints["context"] not in {"inherit", "fresh"}:
        raise ModelPolicyError("request.execution_hints.context is invalid")
    if hints["isolation"] not in {"none", "preferred"}:
        raise ModelPolicyError("request.execution_hints.isolation is invalid")
    if hints["quality"] not in QUALITIES:
        raise ModelPolicyError("request.execution_hints.quality is invalid")
    if not isinstance(hints["parallelizable"], bool):
        raise ModelPolicyError("request.execution_hints.parallelizable must be boolean")
    if hints["durability"] not in {"ephemeral", "durable"}:
        raise ModelPolicyError("request.execution_hints.durability is invalid")

    requirements = _mapping(
        request.get("execution_requirements", {}), "request.execution_requirements"
    )
    if set(requirements) - {"isolation", "durability"}:
        raise ModelPolicyError("request.execution_requirements fields are invalid")
    if requirements.get("isolation") not in {None, "required"}:
        raise ModelPolicyError("request.execution_requirements.isolation is invalid")
    if requirements.get("durability") not in {None, "durable"}:
        raise ModelPolicyError("request.execution_requirements.durability is invalid")

    effects = _mapping(request["effects"], "request.effects")
    if set(effects) != {"class"} or not isinstance(effects["class"], str):
        raise ModelPolicyError("request.effects is invalid")
    completion = _mapping(request["completion"], "request.completion")
    if completion != {"owner_validation": "required"}:
        raise ModelPolicyError("request.completion.owner_validation must be required")
    if "instance_id" in request:
        _text(request["instance_id"], "request.instance_id")

    content_digest = _text(request["content_digest"], "request.content_digest")
    if not DIGEST_RE.fullmatch(content_digest):
        raise ModelPolicyError("request.content_digest is invalid")
    if content_digest != digest(semantic_payload(request)):
        raise ModelPolicyError("request.content_digest does not match semantic payload")
    return request


def load_policy(
    profiles_path: str | Path = DEFAULT_PROFILES,
    overrides_path: str | Path = DEFAULT_OVERRIDES,
) -> tuple[dict[str, Any], dict[str, Any]]:
    profiles = _read_json(profiles_path, "profiles")
    overrides = _read_json(overrides_path, "overrides")
    if profiles.get("schema_version") != PROFILES_SCHEMA:
        raise ModelPolicyError(f"profiles.schema_version must be {PROFILES_SCHEMA}")
    if overrides.get("schema_version") != OVERRIDES_SCHEMA:
        raise ModelPolicyError(f"overrides.schema_version must be {OVERRIDES_SCHEMA}")
    if set(profiles) != {
        "schema_version",
        "supported_effects",
        "defaults",
        "quality_profiles",
        "recovery",
    }:
        raise ModelPolicyError("profiles has unknown or missing fields")
    if set(overrides) != {"schema_version", "overrides"}:
        raise ModelPolicyError("overrides has unknown or missing fields")
    quality_profiles = _mapping(profiles.get("quality_profiles"), "quality_profiles")
    if set(quality_profiles) != QUALITIES:
        raise ModelPolicyError("quality_profiles must cover all quality values")
    supported = profiles.get("supported_effects")
    if not isinstance(supported, list) or not supported or not set(supported) <= EFFECTS:
        raise ModelPolicyError("supported_effects is invalid")
    defaults = _mapping(profiles.get("defaults"), "defaults")
    if set(defaults) != {
        "quality",
        "fallback_profile",
        "live_progress",
        "timeout_seconds",
        "recover_on_failure",
    }:
        raise ModelPolicyError("defaults has unknown or missing fields")
    if defaults.get("quality") not in QUALITIES:
        raise ModelPolicyError("defaults.quality is invalid")
    if defaults.get("fallback_profile") is not None and not PROFILE_RE.fullmatch(
        _text(defaults["fallback_profile"], "defaults.fallback_profile")
    ):
        raise ModelPolicyError("defaults.fallback_profile is invalid")
    if not isinstance(defaults.get("live_progress"), bool):
        raise ModelPolicyError("defaults.live_progress must be boolean")
    timeout = defaults.get("timeout_seconds")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ModelPolicyError("defaults.timeout_seconds must be a positive integer")
    if not isinstance(defaults.get("recover_on_failure"), bool):
        raise ModelPolicyError("defaults.recover_on_failure must be boolean")
    for quality, raw in quality_profiles.items():
        settings = _mapping(raw, f"quality_profiles.{quality}")
        if set(settings) != {"profile", "effort"}:
            raise ModelPolicyError(
                f"quality_profiles.{quality} has unknown or missing fields"
            )
        profile = _text(settings.get("profile"), f"quality_profiles.{quality}.profile")
        if not PROFILE_RE.fullmatch(profile):
            raise ModelPolicyError(f"quality_profiles.{quality}.profile is invalid")
        if settings.get("effort") is not None and settings["effort"] not in EFFORTS:
            raise ModelPolicyError(f"quality_profiles.{quality}.effort is invalid")
    recovery = _mapping(profiles.get("recovery"), "recovery")
    if set(recovery) != {"headless_profile"} or not PROFILE_RE.fullmatch(
        _text(recovery.get("headless_profile"), "recovery.headless_profile")
    ):
        raise ModelPolicyError("recovery is invalid")
    override_map = _mapping(overrides.get("overrides"), "overrides.overrides")
    for key, raw in override_map.items():
        _text(key, "override key")
        settings = _mapping(raw, f"overrides.{key}")
        unknown = set(settings) - {
            "profile",
            "effort",
            "fallback_profile",
            "live_progress",
            "timeout_seconds",
            "recover_on_failure",
        }
        if unknown:
            raise ModelPolicyError(f"overrides.{key} has unsupported fields")
        profile = settings.get("profile")
        if profile is not None and not PROFILE_RE.fullmatch(_text(profile, "profile")):
            raise ModelPolicyError(f"overrides.{key}.profile is invalid")
        if settings.get("effort") is not None and settings["effort"] not in EFFORTS:
            raise ModelPolicyError(f"overrides.{key}.effort is invalid")
        fallback = settings.get("fallback_profile")
        if fallback is not None and not PROFILE_RE.fullmatch(
            _text(fallback, f"overrides.{key}.fallback_profile")
        ):
            raise ModelPolicyError(f"overrides.{key}.fallback_profile is invalid")
        if "live_progress" in settings and not isinstance(settings["live_progress"], bool):
            raise ModelPolicyError(f"overrides.{key}.live_progress must be boolean")
        override_timeout = settings.get("timeout_seconds")
        if "timeout_seconds" in settings and (
            isinstance(override_timeout, bool)
            or not isinstance(override_timeout, int)
            or override_timeout <= 0
        ):
            raise ModelPolicyError(
                f"overrides.{key}.timeout_seconds must be a positive integer"
            )
        if "recover_on_failure" in settings and not isinstance(
            settings["recover_on_failure"], bool
        ):
            raise ModelPolicyError(
                f"overrides.{key}.recover_on_failure must be boolean"
            )
    return profiles, overrides


def _resolve_binary(candidate: str) -> str | None:
    expanded = str(Path(candidate).expanduser()) if "/" in candidate else candidate
    return shutil.which(expanded)


def build_plan(
    request: Mapping[str, Any],
    profiles: Mapping[str, Any],
    overrides: Mapping[str, Any],
    *,
    sn_cli: str = "sn-cli",
    profile: str | None = None,
    effort: str | None = None,
) -> dict[str, Any]:
    validated = validate_request(dict(request))
    source = validated["source"]
    source_key = f"{source['skill']}.{source['stage']}"
    quality = validated["execution_hints"]["quality"]
    settings = dict(profiles["defaults"])
    settings.update(profiles["quality_profiles"][quality])
    override = dict(overrides["overrides"].get(source_key, {}))
    settings.update(override)
    if profile is not None:
        settings["profile"] = profile
    if effort is not None:
        settings["effort"] = effort

    selected_profile = _text(settings.get("profile"), "resolved profile")
    if not PROFILE_RE.fullmatch(selected_profile):
        raise ModelPolicyError("resolved profile is invalid")
    selected_effort = settings.get("effort")
    if selected_effort is not None and selected_effort not in EFFORTS:
        raise ModelPolicyError("resolved effort is invalid")
    effect_class = validated["effects"]["class"]
    requirements = validated.get("execution_requirements", {})
    unsupported_requirement = (
        requirements.get("isolation") == "required"
        or requirements.get("durability") == "durable"
        or validated["execution_hints"]["durability"] == "durable"
    )
    unsupported_effect = effect_class not in profiles["supported_effects"]
    binary = _resolve_binary(sn_cli)
    ready = binary is not None and not unsupported_requirement and not unsupported_effect
    reason = None
    if unsupported_requirement:
        reason = "headless_ephemeral_adapter_cannot_satisfy_requirement"
    elif unsupported_effect:
        reason = "effect_class_not_supported"
    elif binary is None:
        reason = "sn_cli_unavailable"

    command: list[str] = []
    if binary:
        command = [".bin/agent_python", "sn-model", "--profile", selected_profile]
    return {
        "schema_version": "ModelExecutionPlan/v1",
        "status": "ready" if ready else "unavailable",
        "reason": reason,
        "source": source,
        "request_digest": validated["content_digest"],
        "quality": quality,
        "override_applied": bool(override),
        "profile": selected_profile,
        "effort": selected_effort,
        "timeout_seconds": settings.get("timeout_seconds", 1800),
        "command": command,
        "prompt_delivery": "stdin",
        "owner_validation": "required",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Portable optional headless model adapter")
    parser.add_argument("command", choices=("validate-config", "plan"))
    parser.add_argument("--request-file")
    parser.add_argument("--profiles", default=str(DEFAULT_PROFILES))
    parser.add_argument("--overrides", default=str(DEFAULT_OVERRIDES))
    parser.add_argument("--sn-cli", default="sn-cli")
    parser.add_argument("--profile")
    parser.add_argument("--effort")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-model", args)
    try:
        profiles, overrides = load_policy(args.profiles, args.overrides)
        if args.command == "validate-config":
            print(
                json.dumps(
                    {
                        "status": "pass",
                        "qualities": sorted(profiles["quality_profiles"]),
                        "overrides": sorted(overrides["overrides"]),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        raw = (
            Path(args.request_file).expanduser().resolve().read_text(encoding="utf-8")
            if args.request_file
            else sys.stdin.read()
        )
        request = validate_request(json.loads(raw))
        plan = build_plan(
            request,
            profiles,
            overrides,
            sn_cli=args.sn_cli,
            profile=args.profile,
            effort=args.effort,
        )
        if args.command == "plan":
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0 if plan["status"] == "ready" else 2
    except (ModelPolicyError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
