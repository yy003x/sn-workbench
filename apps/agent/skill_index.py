#!/usr/bin/env python3
"""Generate the derived Workbench Skill source and Scope index."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

from apps.agent import skill_scope
from apps.workspace.paths import WB_ROOT
from apps.workspace import skill_access


ROOT = WB_ROOT
INDEX_PATH = ROOT / "skills" / "index.json"
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.S)
VALID_CATEGORIES = {"public", "workbench"}
ROUTING_METADATA_FIELDS = (
    "positive_triggers", "negative_triggers", "adjacent_owners", "isolated_word_non_triggers",
)


def read_routing_metadata(skill_dir: Path) -> dict[str, list[str]]:
    """Read optional Source-owned recall hints without importing its business runtime."""
    path = skill_dir / "routing.yaml"
    import yaml
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{skill_dir.name}/routing.yaml is invalid YAML") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{skill_dir.name}/routing.yaml must be an object")
    if set(payload) - set(ROUTING_METADATA_FIELDS):
        raise ValueError(f"{skill_dir.name}/routing.yaml has unknown fields")
    result: dict[str, list[str]] = {}
    for key in ROUTING_METADATA_FIELDS:
        values = payload.get(key, [])
        if not isinstance(values, list) or not all(isinstance(value, str) and value.strip() for value in values):
            raise ValueError(f"{skill_dir.name}/routing.yaml: {key} must be a string array")
        values = [value.strip() for value in values]
        if len(values) != len(set(values)):
            raise ValueError(f"{skill_dir.name}/routing.yaml: duplicate {key}")
        result[key] = values
    return result


def load_yaml(raw: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore

        value = yaml.safe_load(raw) or {}
        return value if isinstance(value, dict) else {}
    except Exception:
        parsed: dict[str, Any] = {}
        current_parent: str | None = None
        for line in raw.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith((" ", "\t")) and line.rstrip().endswith(":"):
                current_parent = line.strip()[:-1]
                parsed.setdefault(current_parent, {})
                continue
            target = parsed
            stripped = line.strip()
            if current_parent and line.startswith((" ", "\t")):
                parent = parsed.setdefault(current_parent, {})
                target = parent if isinstance(parent, dict) else parsed
            if ":" not in stripped:
                continue
            key, value = stripped.split(":", 1)
            target[key.strip()] = value.strip().strip('"').strip("'")
        return parsed


def read_skill_frontmatter(skill_file: Path) -> dict[str, Any]:
    text = skill_file.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError(f"missing frontmatter: {skill_file.relative_to(ROOT)}")
    metadata = load_yaml(match.group(1))
    if not metadata.get("name"):
        raise ValueError(f"missing frontmatter name: {skill_file.relative_to(ROOT)}")
    if not metadata.get("description"):
        raise ValueError(f"missing frontmatter description: {skill_file.relative_to(ROOT)}")
    return metadata


def read_openai_metadata(skill_dir: Path) -> dict[str, str]:
    openai_file = skill_dir / "agents" / "openai.yaml"
    if not openai_file.exists():
        return {}
    payload = load_yaml(openai_file.read_text(encoding="utf-8"))
    interface = payload.get("interface")
    if not isinstance(interface, dict):
        return {}
    return {
        key: value
        for key in ("display_name", "short_description", "default_prompt")
        if isinstance((value := interface.get(key)), str) and value
    }


def _metadata_list(metadata: dict[str, Any], key: str, *, lower: bool = False) -> list[str]:
    extra = metadata.get("metadata")
    raw = extra.get(key) if isinstance(extra, dict) else None
    if raw is None:
        return []
    if isinstance(raw, str):
        items = raw.strip().strip("[]").split(",")
    elif isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    else:
        return []
    result: list[str] = []
    for item in items:
        value = str(item).strip().strip("\"'")
        if lower:
            value = value.lower()
        if value and value not in result:
            result.append(value)
    return result


def read_short_description(metadata: dict[str, Any]) -> str | None:
    extra = metadata.get("metadata")
    if isinstance(extra, dict):
        for key in ("short-description", "short_description"):
            value = extra.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def read_category(metadata: dict[str, Any]) -> str:
    extra = metadata.get("metadata")
    raw = extra.get("category") if isinstance(extra, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"missing metadata.category for skill {metadata.get('name')}")
    category = raw.strip().lower()
    if category not in VALID_CATEGORIES:
        raise ValueError(
            f"invalid metadata.category {raw!r} for skill {metadata.get('name')}"
        )
    return category


def iter_skill_dirs() -> list[tuple[Path, str | None]]:
    identities = skill_scope.load_identities()
    return [
        (item.source, item.project)
        for item in sorted(identities.values(), key=lambda value: value.name)
    ]


def build_index() -> dict[str, Any]:
    configured = skill_access.configured_skills()
    identities = skill_scope.load_identities()
    findings = skill_scope.validate_identities(identities)
    if findings:
        first = findings[0]
        raise ValueError(f"{first.code}: {first.skill or '*'}: {first.message}")

    skills: list[dict[str, Any]] = []
    for identity in sorted(identities.values(), key=lambda value: value.name):
        skill_file = identity.source / "SKILL.md"
        metadata = read_skill_frontmatter(skill_file)
        name = str(metadata["name"])
        if name != identity.name or name != identity.source.name:
            raise ValueError(
                f"frontmatter/registry/directory name mismatch: {identity.source.relative_to(ROOT)}"
            )
        config = configured[name]
        category = read_category(metadata)
        if identity.scope == "project" and category != identity.project:
            raise ValueError(
                f"project Skill {name} category/path must match project {identity.project}"
            )
        if identity.scope == "public" and category != "public":
            raise ValueError(f"Public Skill {name} must use metadata.category public")

        entry: dict[str, Any] = {
            "name": name,
            "scope": identity.scope,
            "source": identity.source_display(),
            "projection": None if identity.host_retired else identity.projection_display(),
            "host_retired": identity.host_retired,
            "dependencies": list(identity.dependencies),
            "contract_mode": identity.contract_mode,
            "description": str(metadata["description"]),
            "category": category,
            "enabled": bool(config["enabled"]),
            "digest": "sha256:" + hashlib.sha256(skill_file.read_bytes()).hexdigest(),
            "routing_metadata": read_routing_metadata(identity.source),
        }
        if identity.project:
            entry["project"] = identity.project
        if config.get("relationships"):
            entry["relationships"] = config["relationships"]
        taxonomy = config.get("taxonomy")
        if isinstance(taxonomy, dict):
            entry["taxonomy_category"] = str(taxonomy.get("category") or "")
            entry["taxonomy_role"] = str(taxonomy.get("role") or "")
        invocation = config.get("invocation")
        if isinstance(invocation, dict) and invocation.get("explicit_user"):
            entry["explicit_user"] = str(invocation["explicit_user"])
        if config.get("visibility"):
            entry["visibility"] = str(config["visibility"])
        if isinstance(config.get("routing"), dict):
            entry["semantic"] = config["routing"]["semantic"]
        short_description = read_short_description(metadata)
        if short_description:
            entry["short_description"] = short_description
        entry.update(read_openai_metadata(identity.source))
        for adjacent in entry["routing_metadata"]["adjacent_owners"]:
            if adjacent not in identities or adjacent == name:
                raise ValueError(f"{name}/routing.yaml has invalid adjacent owner: {adjacent}")
        targets = _metadata_list(metadata, "targets")
        if targets:
            entry["targets"] = targets
        tags = _metadata_list(metadata, "tags", lower=True)
        if tags:
            entry["tags"] = tags
        skills.append(entry)

    if set(configured) != set(identities):
        raise ValueError("Skill registry and structural identity set diverged")
    return {
        "schema_version": 3,
        "description": (
            "Derived Workbench Skill source/Scope index. "
            "Generated by .bin/agent_python -m apps.agent.skill_index."
        ),
        "count": len(skills),
        "skills": skills,
    }


def render_index(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate skills/index.json from authoritative Skill sources"
    )
    parser.add_argument("--check", action="store_true", help="fail if the derived index is stale")
    args = parser.parse_args(argv)
    try:
        rendered = render_index(build_index())
    except Exception as exc:  # noqa: BLE001 - CLI normalizes governance failures.
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if args.check:
        if not INDEX_PATH.exists() or INDEX_PATH.read_text(encoding="utf-8") != rendered:
            print(
                "FAIL: stale skills/index.json; run "
                ".bin/agent_python -m apps.agent.skill_index",
                file=sys.stderr,
            )
            return 1
        print("OK: skills/index.json is up to date")
        return 0
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(rendered, encoding="utf-8")
    print("skills/index.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
