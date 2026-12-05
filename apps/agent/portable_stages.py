#!/usr/bin/env python3
"""Load and validate owner-local portable Skill Stage contracts.

The contracts inside each authoritative Skill Source describe business semantics only.
They are safe to copy with a public Skill and never select an executor,
provider, model, profile, or host-native tool.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping

import yaml

from apps.agent import skill_scope
from apps.workspace.paths import WB_ROOT, display_path


SCHEMA_VERSION = "portable-skill-stages/v1"
SCHEMA_PATH = (
    WB_ROOT
    / "apps"
    / "agent"
    / "conf"
    / "schemas"
    / "portable-skill-stages.schema.json"
)
SKILLS_ROOT = WB_ROOT / "skills"  # compatibility default for explicit fixture roots
SKILL_RE = re.compile(r"^[a-z][a-z0-9-]*$")
STAGE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

EFFECT_CLASSES = frozenset(
    {"readonly", "local_write", "repo_write", "remote_write", "irreversible"}
)
CONTEXT_HINTS = frozenset({"inherit", "fresh"})
ISOLATION_HINTS = frozenset({"none", "preferred"})
QUALITY_HINTS = frozenset({"economy", "balanced", "strong"})
DURABILITY_HINTS = frozenset({"ephemeral", "durable"})
REQUIRED_ISOLATION = frozenset({"required"})
REQUIRED_DURABILITY = frozenset({"durable"})

ROOT_KEYS = frozenset({"schema_version", "skill", "stages"})
STAGE_KEYS = frozenset(
    {
        "description",
        "input",
        "output",
        "effects",
        "delegation",
        "execution_hints",
        "execution_requirements",
        "completion",
        "retry",
    }
)
HINT_KEYS = frozenset(
    {"context", "isolation", "quality", "parallelizable", "durability"}
)
DEFAULT_EXECUTION_HINTS: Mapping[str, object] = {
    "context": "inherit",
    "isolation": "preferred",
    "quality": "balanced",
    "parallelizable": False,
    "durability": "ephemeral",
}
REQUIREMENT_KEYS = frozenset({"isolation", "durability"})
FORBIDDEN_STAGE_KEYS = frozenset(
    {
        "executor",
        "provider",
        "model",
        "profile",
        "tool",
        "reasoning_effort",
        "transport",
        "adapter",
    }
)
EXECUTABLE_SUFFIXES = frozenset({".py", ".sh", ".js", ".mjs", ".ts"})
FORBIDDEN_EXECUTABLE_MARKERS = (
    "sn-subagent",
    "sn-model",
    "sn-cli",
    "collaboration.spawn_agent",
    "spawn_agent",
    "Claude Agent",
)


class PortableStageError(ValueError):
    """A portable Stage document or request is incomplete or unsafe."""


def canonical_digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PortableStageError(f"{field} must be an object")
    return dict(value)


def _strict_keys(
    value: Mapping[str, object],
    *,
    field: str,
    allowed: frozenset[str],
    required: frozenset[str] = frozenset(),
) -> None:
    unknown = sorted(set(value) - allowed)
    missing = sorted(required - set(value))
    if unknown:
        raise PortableStageError(f"{field} has unknown keys: {', '.join(unknown)}")
    if missing:
        raise PortableStageError(f"{field} is missing keys: {', '.join(missing)}")


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PortableStageError(f"{field} must be a non-empty string")
    return value.strip()


def _enum(value: object, allowed: frozenset[str], field: str) -> str:
    item = _text(value, field)
    if item not in allowed:
        raise PortableStageError(
            f"{field} must be one of {', '.join(sorted(allowed))}"
        )
    return item


def _validate_stage(stage: str, raw_value: object, *, path: Path) -> dict[str, Any]:
    if not STAGE_RE.fullmatch(stage):
        raise PortableStageError(f"invalid local Stage id in {display_path(path)}: {stage}")
    raw = _mapping(raw_value, f"stages.{stage}")
    forbidden = sorted(set(raw) & FORBIDDEN_STAGE_KEYS)
    if forbidden:
        raise PortableStageError(
            f"stages.{stage} contains execution-extension keys: {', '.join(forbidden)}"
        )
    _strict_keys(
        raw,
        field=f"stages.{stage}",
        allowed=STAGE_KEYS,
        required=frozenset(
            {"description", "effects", "delegation", "completion"}
        ),
    )
    _text(raw["description"], f"stages.{stage}.description")
    for name in ("input", "output"):
        if name in raw:
            _text(raw[name], f"stages.{stage}.{name}")

    effects = _mapping(raw["effects"], f"stages.{stage}.effects")
    _strict_keys(
        effects,
        field=f"stages.{stage}.effects",
        allowed=frozenset({"class"}),
        required=frozenset({"class"}),
    )
    _enum(effects["class"], EFFECT_CLASSES, f"stages.{stage}.effects.class")

    delegation = _mapping(raw["delegation"], f"stages.{stage}.delegation")
    _strict_keys(
        delegation,
        field=f"stages.{stage}.delegation",
        allowed=frozenset({"role", "instructions"}),
        required=frozenset({"role"}),
    )
    role = _text(delegation["role"], f"stages.{stage}.delegation.role")
    if not ROLE_RE.fullmatch(role):
        raise PortableStageError(f"stages.{stage}.delegation.role must be snake_case")
    instructions = delegation.get("instructions", [])
    if not isinstance(instructions, list) or not all(
        isinstance(item, str) and item.strip() for item in instructions
    ):
        raise PortableStageError(
            f"stages.{stage}.delegation.instructions must be a string array"
        )

    if "execution_hints" in raw:
        hints = _mapping(raw["execution_hints"], f"stages.{stage}.execution_hints")
        _strict_keys(
            hints,
            field=f"stages.{stage}.execution_hints",
            allowed=HINT_KEYS,
            required=HINT_KEYS,
        )
        _enum(hints["context"], CONTEXT_HINTS, f"stages.{stage}.execution_hints.context")
        _enum(
            hints["isolation"],
            ISOLATION_HINTS,
            f"stages.{stage}.execution_hints.isolation",
        )
        _enum(hints["quality"], QUALITY_HINTS, f"stages.{stage}.execution_hints.quality")
        if not isinstance(hints["parallelizable"], bool):
            raise PortableStageError(
                f"stages.{stage}.execution_hints.parallelizable must be boolean"
            )
        _enum(
            hints["durability"],
            DURABILITY_HINTS,
            f"stages.{stage}.execution_hints.durability",
        )

    if "execution_requirements" in raw:
        requirements = _mapping(
            raw["execution_requirements"],
            f"stages.{stage}.execution_requirements",
        )
        _strict_keys(
            requirements,
            field=f"stages.{stage}.execution_requirements",
            allowed=REQUIREMENT_KEYS,
        )
        if "isolation" in requirements:
            _enum(
                requirements["isolation"],
                REQUIRED_ISOLATION,
                f"stages.{stage}.execution_requirements.isolation",
            )
        if "durability" in requirements:
            _enum(
                requirements["durability"],
                REQUIRED_DURABILITY,
                f"stages.{stage}.execution_requirements.durability",
            )

    completion = _mapping(raw["completion"], f"stages.{stage}.completion")
    _strict_keys(
        completion,
        field=f"stages.{stage}.completion",
        allowed=frozenset({"owner_validation"}),
        required=frozenset({"owner_validation"}),
    )
    if completion["owner_validation"] != "required":
        raise PortableStageError(
            f"stages.{stage}.completion.owner_validation must be required"
        )
    if "retry" in raw:
        retry = _mapping(raw["retry"], f"stages.{stage}.retry")
        _strict_keys(
            retry,
            field=f"stages.{stage}.retry",
            allowed=frozenset({"after_start"}),
            required=frozenset({"after_start"}),
        )
        if retry["after_start"] not in {"owner_decides", "forbidden"}:
            raise PortableStageError(
                f"stages.{stage}.retry.after_start must be owner_decides or forbidden"
            )
    return raw


def load_document(path: str | Path) -> dict[str, Any]:
    resolved = Path(path).expanduser().resolve()
    try:
        payload = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    except FileNotFoundError as exc:
        raise PortableStageError(f"Stage contract not found: {display_path(resolved)}") from exc
    except yaml.YAMLError as exc:
        raise PortableStageError(
            f"invalid Stage YAML {display_path(resolved)}: {exc}"
        ) from exc
    document = _mapping(payload, display_path(resolved))
    _strict_keys(
        document,
        field=display_path(resolved),
        allowed=ROOT_KEYS,
        required=ROOT_KEYS,
    )
    if document["schema_version"] != SCHEMA_VERSION:
        raise PortableStageError(
            f"{display_path(resolved)} schema_version must be {SCHEMA_VERSION}"
        )
    skill = _text(document["skill"], f"{display_path(resolved)}.skill")
    if not SKILL_RE.fullmatch(skill) or resolved.parent.name != skill:
        raise PortableStageError(
            f"{display_path(resolved)} skill must match its parent directory"
        )
    stages = _mapping(document["stages"], f"{display_path(resolved)}.stages")
    if not stages:
        raise PortableStageError(f"{display_path(resolved)}.stages cannot be empty")
    document["stages"] = {
        name: _validate_stage(name, raw, path=resolved)
        for name, raw in stages.items()
    }
    return document


def _stage_paths(root: Path | None) -> list[Path]:
    if root is not None:
        return sorted(root.glob("**/stages.yaml"))
    try:
        identities = skill_scope.load_identities()
    except skill_scope.SkillScopeError as exc:
        raise PortableStageError(str(exc)) from exc
    return sorted(
        identity.source / "stages.yaml"
        for identity in identities.values()
        if (identity.source / "stages.yaml").is_file()
    )


def discover(root: Path | None = None) -> dict[str, dict[str, Any]]:
    catalog: dict[str, dict[str, Any]] = {}
    for path in _stage_paths(root):
        document = load_document(path)
        skill = str(document["skill"])
        if skill in catalog:
            raise PortableStageError(f"duplicate Stage owner: {skill}")
        catalog[skill] = document
    return catalog


def resolve(stage_id: str, *, root: Path | None = None) -> dict[str, Any]:
    skill, separator, local = str(stage_id or "").partition(".")
    if not separator or not SKILL_RE.fullmatch(skill) or not STAGE_RE.fullmatch(local):
        raise PortableStageError("Stage id must be <skill>.<snake_case_stage>")
    catalog = discover(root)
    try:
        return dict(catalog[skill]["stages"][local])
    except KeyError as exc:
        raise PortableStageError(f"portable Stage is not registered: {stage_id}") from exc


def stage_ids(root: Path | None = None) -> tuple[str, ...]:
    return tuple(
        f"{skill}.{local}"
        for skill, document in discover(root).items()
        for local in document["stages"]
    )


def validate_extension_free(skill_dir: Path) -> list[str]:
    issues: list[str] = []
    stage_path = skill_dir / "stages.yaml"
    if stage_path.is_file():
        try:
            load_document(stage_path)
        except PortableStageError as exc:
            issues.append(str(exc))
    for directory in (skill_dir / "scripts", skill_dir / "config"):
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*")):
            if not path.is_file() or path.suffix not in EXECUTABLE_SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for marker in FORBIDDEN_EXECUTABLE_MARKERS:
                if marker in text:
                    issues.append(
                        f"{display_path(path)} contains optional extension marker: {marker}"
                    )
    return issues


def _validate_schema_file(path: Path = SCHEMA_PATH) -> None:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise PortableStageError(f"invalid portable Stage schema: {exc}") from exc
    if schema.get("title") != "Portable Skill Stages v1":
        raise PortableStageError("portable Stage schema title is invalid")


def validate_all(root: Path | None = None) -> dict[str, object]:
    _validate_schema_file()
    catalog = discover(root)
    issues: list[str] = []
    for skill in catalog:
        if skill in {"sn-subagent", "sn-model"}:
            continue
        document_path = next(path for path in _stage_paths(root) if path.parent.name == skill)
        issues.extend(validate_extension_free(document_path.parent))
    if issues:
        raise PortableStageError("; ".join(issues))
    return {
        "schema_version": SCHEMA_VERSION,
        "skills": len(catalog),
        "stages": sum(len(item["stages"]) for item in catalog.values()),
        "status": "pass",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate portable Skill Stage contracts")
    parser.add_argument("command", choices=("validate", "list"), nargs="?", default="validate")
    parser.add_argument("--skills-root")
    args = parser.parse_args(argv)
    try:
        root = Path(args.skills_root).expanduser().resolve() if args.skills_root else None
        payload: object = (
            {"stages": list(stage_ids(root)), "status": "pass"}
            if args.command == "list"
            else validate_all(root)
        )
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except PortableStageError as exc:
        print(json.dumps({"status": "fail", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
