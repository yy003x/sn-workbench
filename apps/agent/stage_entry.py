"""Resolve business entrypoints through their owner-local Stage contract.

This is a cooperative entry/contract gate, not an OS authorization broker.
Existing owner input, scope, grant, write and readback gates remain mandatory.
Deterministic handlers never acquire an Agent executor merely by being Stages.
"""
from __future__ import annotations

from argparse import Namespace
from functools import wraps
from typing import Any, Mapping

from apps.agent import portable_stages, skill_scope
from apps.workspace.skill_stage_binding import StageEntryError, resolve_binding


def business_entry(skill: str, operation: str):
    """Keep CLI and direct owner API calls behind the same contract gate."""
    def decorate(handler):
        @wraps(handler)
        def call(*args, **kwargs):
            resolve_entry(skill, operation)
            return handler(*args, **kwargs)
        return call
    return decorate


def resolve_entry(skill: str, operation: str = "default", *, payload: Mapping | None = None) -> dict[str, Any] | None:
    registry = payload if payload is not None else skill_scope.load_payload()
    binding = resolve_binding(skill, operation, payload=registry)
    if binding is None:
        return None
    try:
        contract = portable_stages.resolve(binding["stage"])
    except portable_stages.PortableStageError as exc:
        raise StageEntryError(str(exc)) from exc
    return {**binding, "contract": contract}


def enter_cli(skill: str, args: Namespace, *, operation: str | None = None) -> dict | None:
    if operation is None:
        parts = [str(getattr(args, key)) for key in (
            "command", "candidate_command", "promotion_command", "config_command",
            "curate_command", "mirror_command",
        ) if getattr(args, key, None)]
        operation = ".".join(parts) or "default"
    return resolve_entry(skill, operation)


def validate_bindings(payload: Mapping, catalog: Mapping) -> None:
    for skill, raw in payload["skills"].items():
        if raw.get("contract_mode") != "stage":
            if "entry_stages" in raw:
                raise StageEntryError(f"entry_stages requires contract_mode=stage: {skill}")
            continue
        document = catalog.get(skill)
        stages = document.get("stages", {}) if isinstance(document, dict) else {}
        if not stages:
            raise StageEntryError(f"Stage contract missing: {skill}")
        entries = raw.get("entry_stages")
        if not isinstance(entries, dict) or "default" not in entries:
            raise StageEntryError(f"Stage entry bindings missing: {skill}")
        for entry, stage in entries.items():
            if not isinstance(entry, str) or not entry or stage not in stages:
                raise StageEntryError(f"invalid Stage entry binding: {skill}:{entry} -> {stage}")


def main(argv=None) -> int:
    import argparse
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("skill")
    parser.add_argument("operation", nargs="?", default="default")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(resolve_entry(args.skill, args.operation), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
