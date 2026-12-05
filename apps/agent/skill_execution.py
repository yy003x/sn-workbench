"""Workbench host policy for portable Stage execution.

Public Skills own business contracts in owner-local ``stages.yaml`` files.
This module is a host concern: interactive callers execute directly, while a
headless Workbench may resolve generic quality hints through the optional
``sn-model`` deployment policy. Stage identity is used only for an optional,
strictly bounded optimization override.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping

from apps.agent import portable_stages, skill_scope
from apps.workspace.paths import WB_ROOT, display_path


def _registered_model_skill_dir() -> Path:
    """Resolve the adapter Source from the canonical structure registry."""

    try:
        return skill_scope.load_identities()["sn-model"].source
    except (KeyError, OSError, skill_scope.SkillScopeError):
        # Keep imports diagnosable when the registry itself is under repair;
        # validation will report the missing config instead of silently
        # selecting a private legacy source.
        return skill_scope.source_for("sn-model", "workbench")


MODEL_SKILL_DIR = _registered_model_skill_dir()
DEFAULT_CONFIG = MODEL_SKILL_DIR / "config" / "profiles.yaml"
DEFAULT_OVERRIDE_CONFIG = MODEL_SKILL_DIR / "config" / "overrides.yaml"
DEFAULT_SOURCE_CONFIG = DEFAULT_CONFIG
DEFAULT_RUNTIME_CONFIG = DEFAULT_CONFIG
CANONICAL_EXECUTION_CONFIG = DEFAULT_CONFIG
CANONICAL_RUNTIME_CONFIG = DEFAULT_CONFIG
DEFAULT_SCHEMA = MODEL_SKILL_DIR / "schemas" / "model-execution-request.schema.json"

PROFILES_SCHEMA = "wb-model-profiles/v1"
OVERRIDES_SCHEMA = "wb-model-overrides/v1"
PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
STAGE_RE = re.compile(r"^[a-z][a-z0-9-]*\.[a-z][a-z0-9_]*$")
QUALITIES = frozenset({"economy", "balanced", "strong"})
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
DEFAULT_MODEL_TIMEOUT_SECONDS = 1800
EXECUTOR_HOST_AGENT = "host"
EXECUTOR_SN_CLI = "headless"
CALLER_CONTEXT_ENV = "WB_MODEL_CALLER"
CALLER_HOST_AGENT = "host_agent"
CALLER_HEADLESS = "headless"
CALLER_CONTEXTS = frozenset({CALLER_HOST_AGENT, CALLER_HEADLESS})
HOST_AGENT_ENV_MARKERS = (
    "CODEX_THREAD_ID",
    "CLAUDECODE",
    "CLAUDE_CODE_ENTRYPOINT",
)
TRANSPORT_PROFILE = "profile"
TRANSPORT_SESSION = "session"
TRANSPORTS = frozenset({TRANSPORT_PROFILE})
_UNSET = object()


class SkillExecutionError(ValueError):
    """Portable host execution policy is invalid or cannot satisfy a request."""


@dataclass(frozen=True)
class FailureRecoverySettings:
    host_agent: str
    headless_profile: str

    def as_dict(self) -> dict[str, object]:
        return {
            "host_agent": self.host_agent,
            "headless": {"profile": self.headless_profile},
        }


@dataclass(frozen=True)
class ExecutionSettings:
    stage: str | None
    executor: str
    transport: str | None
    profile: str | None
    effort: str | None
    fallback_profile: str | None
    live_progress: bool
    timeout_seconds: int | None
    failure_recovery: FailureRecoverySettings | None
    config_path: Path
    quality: str | None = None
    override_applied: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": 8,
            "stage": self.stage,
            "executor": self.executor,
            "transport": self.transport,
            "profile": self.profile,
            "effort": self.effort,
            "fallback_profile": self.fallback_profile,
            "live_progress": self.live_progress,
            "timeout_seconds": self.timeout_seconds,
            "failure_recovery": (
                self.failure_recovery.as_dict()
                if self.failure_recovery is not None
                else None
            ),
            "quality": self.quality,
            "override_applied": self.override_applied,
            "config_path": display_path(self.config_path),
        }


@dataclass(frozen=True)
class ExecutionPolicy:
    config_path: Path
    override_path: Path | None
    defaults: Mapping[str, object]
    quality_profiles: Mapping[str, Mapping[str, object]]
    overrides: Mapping[str, Mapping[str, object]]
    recovery: FailureRecoverySettings
    supported_effects: frozenset[str]

    def resolve(
        self,
        stage: str | None,
        *,
        quality: str | None = None,
        durability: str = "ephemeral",
        profile: str | None = None,
        effort: str | None | object = _UNSET,
        fallback_profile: str | None | object = _UNSET,
        live_progress: bool | None = None,
    ) -> ExecutionSettings:
        normalized_stage = _validated_stage(stage) if stage else None
        resolved_quality = _validated_quality(
            quality if quality is not None else self.defaults.get("quality")
        )
        if durability != "ephemeral":
            raise SkillExecutionError(
                "sn-model is an ephemeral extension; durable work requires a Session or Workflow"
            )
        merged = dict(self.defaults)
        merged.update(self.quality_profiles[resolved_quality])
        override = dict(self.overrides.get(normalized_stage, {})) if normalized_stage else {}
        merged.update(override)

        resolved_profile = validated_profile(
            profile if profile is not None else merged.get("profile"),
            "profile",
        )
        effort_value = merged.get("effort") if effort is _UNSET else effort
        resolved_effort = _validated_optional_effort(effort_value, "effort")
        fallback_value = (
            merged.get("fallback_profile")
            if fallback_profile is _UNSET
            else fallback_profile
        )
        resolved_fallback = _validated_optional_profile(
            fallback_value,
            "fallback_profile",
        )
        resolved_live_progress = (
            _validated_bool(merged.get("live_progress"), "live_progress")
            if live_progress is None
            else bool(live_progress)
        )
        timeout_seconds = _validated_positive_int(
            merged.get("timeout_seconds", DEFAULT_MODEL_TIMEOUT_SECONDS),
            "timeout_seconds",
        )
        recover_on_failure = _validated_bool(
            merged.get("recover_on_failure", False),
            "recover_on_failure",
        )
        return ExecutionSettings(
            stage=normalized_stage,
            executor=EXECUTOR_SN_CLI,
            transport=TRANSPORT_PROFILE,
            profile=resolved_profile,
            effort=resolved_effort,
            fallback_profile=resolved_fallback,
            live_progress=resolved_live_progress,
            timeout_seconds=timeout_seconds,
            failure_recovery=self.recovery if recover_on_failure else None,
            config_path=self.config_path,
            quality=resolved_quality,
            override_applied=bool(override),
        )


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SkillExecutionError(f"{field} must be an object")
    return dict(value)


def _load_json_yaml(path: Path, field: str) -> dict[str, Any]:
    try:
        return _mapping(json.loads(path.read_text(encoding="utf-8")), field)
    except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        raise SkillExecutionError(f"unable to load {display_path(path)}: {exc}") from exc


def validated_profile(value: object, field: str = "profile") -> str:
    profile = str(value or "").strip()
    if not profile or not PROFILE_RE.fullmatch(profile):
        raise SkillExecutionError(f"{field} must be a valid sn-cli profile id")
    return profile


def _validated_optional_profile(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    return validated_profile(value, field)


def _validated_optional_effort(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    effort = str(value).strip()
    if effort not in EFFORTS:
        raise SkillExecutionError(f"{field} has unsupported value: {effort}")
    return effort


def _validated_quality(value: object) -> str:
    quality = str(value or "").strip()
    if quality not in QUALITIES:
        raise SkillExecutionError(
            f"quality must be one of {', '.join(sorted(QUALITIES))}"
        )
    return quality


def _validated_bool(value: object, field: str) -> bool:
    if not isinstance(value, bool):
        raise SkillExecutionError(f"{field} must be boolean")
    return value


def _validated_positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SkillExecutionError(f"{field} must be a positive integer")
    return value


def _validated_stage(value: object) -> str:
    stage = str(value or "").strip()
    if not STAGE_RE.fullmatch(stage):
        raise SkillExecutionError("stage must be <skill>.<snake_case_stage>")
    return stage


def _validated_recovery_settings(raw: Mapping[str, object]) -> FailureRecoverySettings:
    headless = _mapping(raw.get("headless", {}), "recovery.headless")
    profile = headless.get("profile", raw.get("headless_profile"))
    return FailureRecoverySettings(
        host_agent=str(raw.get("host_agent") or "direct"),
        headless_profile=validated_profile(profile, "recovery.headless.profile"),
    )


def _validate_setting_keys(raw: Mapping[str, object], *, field: str) -> None:
    allowed = {
        "profile",
        "effort",
        "fallback_profile",
        "live_progress",
        "timeout_seconds",
        "recover_on_failure",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise SkillExecutionError(f"{field} has unknown keys: {', '.join(unknown)}")


def load_policy(
    path: str | Path | None = None,
    *,
    runtime_path: str | Path | None = None,
    override_path: str | Path | None = None,
) -> ExecutionPolicy:
    del runtime_path
    config_path = Path(
        path
        or os.environ.get("WB_MODEL_PROFILES_CONFIG")
        or DEFAULT_CONFIG
    ).expanduser().resolve()
    explicit_override = override_path or os.environ.get("WB_MODEL_OVERRIDES_CONFIG")
    resolved_override = (
        Path(explicit_override).expanduser().resolve()
        if explicit_override
        else (
            DEFAULT_OVERRIDE_CONFIG
            if config_path == DEFAULT_CONFIG.resolve()
            else config_path.with_name("overrides.yaml")
        )
    )
    payload = _load_json_yaml(config_path, "profiles")
    if payload.get("schema_version") != PROFILES_SCHEMA:
        raise SkillExecutionError(f"profiles.schema_version must be {PROFILES_SCHEMA}")
    if set(payload) != {
        "schema_version",
        "defaults",
        "quality_profiles",
        "recovery",
        "supported_effects",
    }:
        raise SkillExecutionError("profiles config has unknown or missing root keys")
    supported_raw = payload["supported_effects"]
    if not isinstance(supported_raw, list) or not supported_raw:
        raise SkillExecutionError("profiles.supported_effects must be a non-empty list")
    supported_effects = frozenset(str(item) for item in supported_raw)
    if not supported_effects <= {"readonly", "local_write", "repo_write"}:
        raise SkillExecutionError(
            "sn-model supported_effects may only include readonly, local_write and repo_write"
        )
    defaults = _mapping(payload["defaults"], "profiles.defaults")
    if set(defaults) != {
        "quality",
        "fallback_profile",
        "live_progress",
        "timeout_seconds",
        "recover_on_failure",
    }:
        raise SkillExecutionError("profiles.defaults keys are invalid")
    _validated_quality(defaults["quality"])
    _validated_optional_profile(defaults["fallback_profile"], "fallback_profile")
    _validated_bool(defaults["live_progress"], "live_progress")
    _validated_positive_int(defaults["timeout_seconds"], "timeout_seconds")
    _validated_bool(defaults["recover_on_failure"], "recover_on_failure")

    quality_profiles = _mapping(payload["quality_profiles"], "profiles.quality_profiles")
    if set(quality_profiles) != QUALITIES:
        raise SkillExecutionError("quality_profiles must cover economy, balanced and strong")
    for quality, raw_value in quality_profiles.items():
        settings = _mapping(raw_value, f"quality_profiles.{quality}")
        if set(settings) != {"profile", "effort"}:
            raise SkillExecutionError(f"quality_profiles.{quality} keys are invalid")
        validated_profile(settings["profile"], f"quality_profiles.{quality}.profile")
        _validated_optional_effort(settings["effort"], f"quality_profiles.{quality}.effort")

    recovery_raw = _mapping(payload["recovery"], "profiles.recovery")
    if set(recovery_raw) != {"headless_profile"}:
        raise SkillExecutionError("profiles.recovery keys are invalid")
    recovery = FailureRecoverySettings(
        host_agent="direct",
        headless_profile=validated_profile(
            recovery_raw["headless_profile"],
            "profiles.recovery.headless_profile",
        ),
    )

    overrides: dict[str, Mapping[str, object]] = {}
    if resolved_override.is_file():
        override_payload = _load_json_yaml(resolved_override, "overrides")
        if override_payload.get("schema_version") != OVERRIDES_SCHEMA:
            raise SkillExecutionError(
                f"overrides.schema_version must be {OVERRIDES_SCHEMA}"
            )
        if set(override_payload) != {"schema_version", "overrides"}:
            raise SkillExecutionError("overrides config root keys are invalid")
        raw_overrides = _mapping(override_payload["overrides"], "overrides.overrides")
        for stage, raw_value in raw_overrides.items():
            normalized = _validated_stage(stage)
            settings = _mapping(raw_value, f"overrides.{stage}")
            _validate_setting_keys(settings, field=f"overrides.{stage}")
            if "profile" in settings:
                validated_profile(settings["profile"], f"overrides.{stage}.profile")
            if "effort" in settings:
                _validated_optional_effort(settings["effort"], f"overrides.{stage}.effort")
            if "fallback_profile" in settings:
                _validated_optional_profile(
                    settings["fallback_profile"],
                    f"overrides.{stage}.fallback_profile",
                )
            if "live_progress" in settings:
                _validated_bool(settings["live_progress"], f"overrides.{stage}.live_progress")
            if "timeout_seconds" in settings:
                _validated_positive_int(
                    settings["timeout_seconds"],
                    f"overrides.{stage}.timeout_seconds",
                )
            if "recover_on_failure" in settings:
                _validated_bool(
                    settings["recover_on_failure"],
                    f"overrides.{stage}.recover_on_failure",
                )
            overrides[normalized] = settings
    return ExecutionPolicy(
        config_path=config_path,
        override_path=resolved_override if resolved_override.is_file() else None,
        defaults=defaults,
        quality_profiles=quality_profiles,
        overrides=overrides,
        recovery=recovery,
        supported_effects=supported_effects,
    )


def resolve_caller_context(
    env: Mapping[str, str] | None = None,
) -> str:
    values = os.environ if env is None else env
    explicit = str(values.get(CALLER_CONTEXT_ENV) or "").strip()
    if explicit:
        if explicit not in CALLER_CONTEXTS:
            raise SkillExecutionError(f"{CALLER_CONTEXT_ENV} must be host_agent or headless")
        return explicit
    if any(str(values.get(name) or "").strip() for name in HOST_AGENT_ENV_MARKERS):
        return CALLER_HOST_AGENT
    return CALLER_HEADLESS


def config_override_is_explicit(
    path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> bool:
    values = os.environ if env is None else env
    return path is not None or bool(str(values.get("WB_MODEL_PROFILES_CONFIG") or "").strip())


def _host_agent_settings(stage: str | None) -> ExecutionSettings:
    return ExecutionSettings(
        stage=stage,
        executor=EXECUTOR_HOST_AGENT,
        transport=None,
        profile=None,
        effort=None,
        fallback_profile=None,
        live_progress=False,
        timeout_seconds=None,
        failure_recovery=None,
        config_path=DEFAULT_CONFIG,
        quality=None,
        override_applied=False,
    )


def host_agent_settings(
    stage: str | None,
    *,
    config_path: str | Path = DEFAULT_CONFIG,
    profile: str | None = None,
    effort: str | None | object = _UNSET,
) -> ExecutionSettings:
    del config_path
    normalized_stage = _validated_stage(stage) if stage else None
    if profile is not None or effort is not _UNSET:
        raise SkillExecutionError("direct host execution does not accept profile or effort")
    return _host_agent_settings(normalized_stage)


def resolve_for_caller(
    stage: str | None,
    *,
    path: str | Path | None = None,
    runtime_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    profile: str | None = None,
    effort: str | None | object = _UNSET,
    fallback_profile: str | None | object = _UNSET,
    live_progress: bool | None = None,
) -> ExecutionSettings:
    del runtime_path
    normalized_stage = _validated_stage(stage) if stage else None
    if normalized_stage is None:
        raise SkillExecutionError("portable execution requires a Stage source identity")
    try:
        contract = portable_stages.resolve(normalized_stage)
    except portable_stages.PortableStageError as exc:
        raise SkillExecutionError(str(exc)) from exc
    caller = resolve_caller_context(env)
    if caller == CALLER_HOST_AGENT:
        if profile is not None or effort is not _UNSET or fallback_profile is not _UNSET:
            raise SkillExecutionError("direct host execution does not accept model overrides")
        return _host_agent_settings(normalized_stage)
    requirements = contract.get("execution_requirements", {})
    if isinstance(requirements, dict) and requirements.get("isolation") == "required":
        raise SkillExecutionError("headless profile execution cannot prove required context isolation")
    hints = contract.get("execution_hints", portable_stages.DEFAULT_EXECUTION_HINTS)
    assert isinstance(hints, Mapping)
    return load_policy(path).resolve(
        normalized_stage,
        quality=str(hints["quality"]),
        durability=str(hints["durability"]),
        profile=profile,
        effort=effort,
        fallback_profile=fallback_profile,
        live_progress=live_progress,
    )


def validate_stage_comments(path: Path, stages: set[str]) -> None:
    del path
    available = set(portable_stages.stage_ids())
    missing = sorted(stages - available)
    if missing:
        raise SkillExecutionError(
            "portable Stage contracts are missing: " + ", ".join(missing)
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resolve portable Stage host policy")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("validate")
    resolve_parser = subparsers.add_parser("resolve")
    resolve_parser.add_argument("--stage", required=True)
    resolve_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        policy = load_policy()
        if args.command == "validate":
            payload = {
                "status": "pass",
                "schema_version": PROFILES_SCHEMA,
                "qualities": sorted(policy.quality_profiles),
                "optional_overrides": sorted(policy.overrides),
                "portable_stages": len(portable_stages.stage_ids()),
            }
        else:
            payload = resolve_for_caller(args.stage).as_dict()
            payload["status"] = "pass"
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except SkillExecutionError as exc:
        print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
