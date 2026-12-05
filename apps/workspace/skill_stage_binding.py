"""Platform-level Stage binding gate; owner validators retain business semantics.

The agent control plane validates the full portable Stage schema. This shared
gate verifies active registry identity, entry and source before owner dispatch,
without importing an upper-layer agent or project implementation.
"""
from __future__ import annotations

from functools import wraps
from argparse import Namespace
from typing import Mapping

from apps.workspace.config_layers import load_document
from apps.workspace.config_store import load_skill_registry
from apps.workspace.paths import WB_ROOT


class StageEntryError(ValueError):
    pass


def enter_cli(skill: str, args: Namespace, *, operation: str | None = None) -> dict | None:
    if operation is None:
        operation = ".".join(str(getattr(args, key)) for key in (
            "command", "candidate_command", "promotion_command", "config_command", "curate_command", "mirror_command",
        ) if getattr(args, key, None)) or "default"
    return resolve_binding(skill, operation)


def resolve_binding(skill: str, operation: str = "default", *, payload: Mapping | None = None) -> dict | None:
    registry = payload if payload is not None else load_skill_registry(WB_ROOT / "configs/skills.yaml").data
    raw = registry.get("skills", {}).get(skill)
    if not isinstance(raw, dict) or raw.get("enabled") is not True:
        raise StageEntryError(f"disabled or unknown Skill entry: {skill}")
    scope = raw.get("structure", {}).get("scope")
    mode = raw.get("contract_mode", "local")
    if mode != "stage":
        if scope == "workbench":
            raise StageEntryError(f"internal Skill requires Stage contract: {skill}")
        if mode not in {"basic", "local"}:
            raise StageEntryError(f"unsupported Skill contract mode: {mode}")
        return None
    entries = raw.get("entry_stages")
    if not isinstance(entries, dict) or operation not in entries:
        raise StageEntryError(f"unregistered business entry: {skill}:{operation}")
    if scope in {"public", "workbench"}:
        source = WB_ROOT / "skills" / ("public" if scope == "public" else "internal") / skill
    elif scope == "project":
        project = raw["structure"].get("project")
        if not isinstance(project, str) or not project or "/" in project or project in {".", ".."}:
            raise StageEntryError(f"invalid project Stage owner: {skill}")
        source = WB_ROOT / project / "skills" / skill
    else:
        raise StageEntryError(f"invalid Stage scope: {skill}")
    try:
        document = load_document(source / "stages.yaml")
    except (ValueError, OSError) as exc:
        raise StageEntryError(f"Stage contract unavailable: {skill}") from exc
    local = entries[operation]
    if not isinstance(document, dict) or document.get("schema_version") != "portable-skill-stages/v1" or document.get("skill") != skill:
        raise StageEntryError(f"Stage owner mismatch: {skill}")
    stages = document.get("stages", {})
    if not isinstance(local, str) or not isinstance(stages, dict) or not isinstance(stages.get(local), dict):
        raise StageEntryError(f"unregistered Stage: {skill}.{local}")
    return {"skill": skill, "operation": operation, "stage": f"{skill}.{local}", "contract": stages[local]}


def business_entry(skill: str, operation: str):
    def decorate(handler):
        @wraps(handler)
        def call(*args, **kwargs):
            resolve_binding(skill, operation)
            return handler(*args, **kwargs)
        return call
    return decorate
