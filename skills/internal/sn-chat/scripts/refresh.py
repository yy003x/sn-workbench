#!/usr/bin/env python3
"""Compile user-level Skill discovery roots into sn-chat's local catalog."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterable


SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = SKILL_ROOT / "config.yaml"
DEFAULT_CATALOG = SKILL_ROOT / "catalog" / "skills.json"
DEFAULT_MANIFEST = SKILL_ROOT / "catalog" / "manifest.json"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
ROUTING_METADATA_FIELDS = (
    "positive_triggers",
    "negative_triggers",
    "adjacent_owners",
    "isolated_word_non_triggers",
)


class RefreshError(ValueError):
    """Raised when catalog inputs violate the portable contract."""


def _strip_yaml_comment(raw: str) -> str:
    single = False
    double = False
    escaped = False
    for index, char in enumerate(raw):
        if escaped:
            escaped = False
            continue
        if char == "\\" and double:
            escaped = True
            continue
        if char == "'" and not double:
            single = not single
            continue
        if char == '"' and not single:
            double = not double
            continue
        if char == "#" and not single and not double and (
            index == 0 or raw[index - 1].isspace()
        ):
            return raw[:index].rstrip()
    if single or double:
        raise RefreshError("unterminated quoted YAML scalar")
    return raw.rstrip()


def _yaml_scalar(raw: str, *, label: str, line_number: int) -> Any:
    value = raw.strip()
    if not value:
        raise RefreshError(f"{label}:{line_number}: empty YAML scalar")
    if value.startswith(("&", "*", "!", "|", ">")) or value == "<<":
        raise RefreshError(
            f"{label}:{line_number}: YAML tags, anchors, aliases, and block scalars are unsupported"
        )
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise RefreshError(f"{label}:{line_number}: invalid double-quoted YAML scalar") from exc
        if not isinstance(parsed, str):
            raise RefreshError(f"{label}:{line_number}: quoted YAML scalar must be a string")
        return parsed
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise RefreshError(f"{label}:{line_number}: invalid single-quoted YAML scalar")
        return value[1:-1].replace("''", "'")
    if value.startswith(("[", "{")):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise RefreshError(f"{label}:{line_number}: inline collections must use JSON quoting") from exc
    lowered = value.lower()
    if lowered in {"null", "~"}:
        return None
    if lowered in {"true", "false"}:
        return lowered == "true"
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value):
        return int(value)
    if re.fullmatch(r"-?(?:0|[1-9][0-9]*)\.[0-9]+", value):
        return float(value)
    return value


def _parse_yaml_subset(text: str, *, label: str) -> Any:
    tokens: list[tuple[int, int, str]] = []
    for line_number, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise RefreshError(f"{label}:{line_number}: tabs are not allowed for YAML indentation")
        content = _strip_yaml_comment(raw).rstrip()
        if not content.strip() or (
            content.lstrip().startswith("---") and content.strip() in {"---", "..."}
        ):
            continue
        indent = len(content) - len(content.lstrip(" "))
        tokens.append((line_number, indent, content.strip()))
    if not tokens:
        raise RefreshError(f"{label} is empty")

    def parse_block(index: int, indent: int) -> tuple[Any, int]:
        if index >= len(tokens) or tokens[index][1] != indent:
            raise RefreshError(f"{label}: invalid YAML indentation")
        is_list = tokens[index][2] == "-" or tokens[index][2].startswith("- ")
        result: Any = [] if is_list else {}
        while index < len(tokens):
            line_number, current_indent, content = tokens[index]
            if current_indent < indent:
                break
            if current_indent > indent:
                raise RefreshError(f"{label}:{line_number}: unexpected YAML indentation")
            current_is_list = content == "-" or content.startswith("- ")
            if current_is_list != is_list:
                raise RefreshError(f"{label}:{line_number}: cannot mix YAML sequences and mappings")
            if is_list:
                raw_value = content[1:].strip()
                if raw_value:
                    if re.match(r"^[A-Za-z0-9_-]+:\s*", raw_value):
                        raise RefreshError(f"{label}:{line_number}: sequence mappings are unsupported")
                    result.append(_yaml_scalar(raw_value, label=label, line_number=line_number))
                    index += 1
                    continue
                index += 1
                if index >= len(tokens) or tokens[index][1] <= indent:
                    raise RefreshError(f"{label}:{line_number}: sequence item requires a nested value")
                value, index = parse_block(index, tokens[index][1])
                result.append(value)
                continue
            match = re.fullmatch(r"([A-Za-z0-9_-]+):(?:\s+(.*))?", content)
            if not match:
                raise RefreshError(f"{label}:{line_number}: expected a simple YAML mapping key")
            key, raw_value = match.groups()
            if key in result:
                raise RefreshError(f"{label}:{line_number}: duplicate YAML key: {key}")
            index += 1
            if raw_value is not None:
                result[key] = _yaml_scalar(raw_value, label=label, line_number=line_number)
                continue
            if index >= len(tokens) or tokens[index][1] <= indent:
                result[key] = None
                continue
            result[key], index = parse_block(index, tokens[index][1])
        return result, index

    payload, final_index = parse_block(0, tokens[0][1])
    if tokens[0][1] != 0 or final_index != len(tokens):
        raise RefreshError(f"{label}: YAML document must have one root mapping")
    return payload


def _load_yaml(path: Path, label: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RefreshError(f"{label} missing: {path}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = _parse_yaml_subset(text, label=str(path))
    if not isinstance(payload, dict):
        raise RefreshError(f"{label} must be a mapping: {path}")
    return payload


def _scalar(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if value[0:1] == '"':
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise RefreshError(f"invalid quoted frontmatter scalar: {value}") from exc
        if not isinstance(parsed, str):
            raise RefreshError("frontmatter scalar must be a string")
        return parsed.strip()
    if value[0:1] == "'" and value[-1:] == "'":
        return value[1:-1].replace("''", "'").strip()
    return value.split(" #", 1)[0].strip()


def parse_frontmatter(path: Path) -> dict[str, str | None]:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise RefreshError(f"SKILL.md missing frontmatter: {path}")
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration as exc:
        raise RefreshError(f"SKILL.md frontmatter is not closed: {path}") from exc
    values: dict[str, str | None] = {"name": None, "description": None, "short_description": None}
    in_metadata = False
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        match = re.match(r"^\s*([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            continue
        key, raw_value = match.groups()
        if indent == 0:
            in_metadata = key == "metadata"
            if key in {"name", "description"}:
                values[key] = _scalar(raw_value)
        elif in_metadata and key == "short-description":
            values["short_description"] = _scalar(raw_value)
    name = values["name"]
    description = values["description"]
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise RefreshError(f"invalid or missing skill name in {path}")
    if name != path.parent.name:
        raise RefreshError(f"skill name {name!r} does not match directory {path.parent.name!r}")
    if not isinstance(description, str) or not description:
        raise RefreshError(f"missing skill description in {path}")
    return {
        "name": name,
        "description": description,
        "short_description": values["short_description"],
        "digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
    }


def _string_list(value: object, *, field: str, names_only: bool = False) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise RefreshError(f"{field} must be an array of non-empty strings")
    result = [item.strip() for item in value]
    if names_only and not all(NAME_RE.fullmatch(item) for item in result):
        raise RefreshError(f"{field} must contain valid Skill ids")
    if len(set(result)) != len(result):
        raise RefreshError(f"{field} must not contain duplicates")
    return result


def normalize_routing_metadata(value: object, *, label: str) -> dict[str, list[str]]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise RefreshError(f"{label} must be a mapping")
    unknown = sorted(set(value) - set(ROUTING_METADATA_FIELDS))
    if unknown:
        raise RefreshError(f"{label} contains unsupported routing keys: {', '.join(unknown)}")
    return {
        "positive_triggers": _string_list(value.get("positive_triggers"), field=f"{label}.positive_triggers"),
        "negative_triggers": _string_list(value.get("negative_triggers"), field=f"{label}.negative_triggers"),
        "adjacent_owners": _string_list(value.get("adjacent_owners"), field=f"{label}.adjacent_owners", names_only=True),
        "isolated_word_non_triggers": _string_list(value.get("isolated_word_non_triggers"), field=f"{label}.isolated_word_non_triggers"),
    }


def _merge_routing_metadata(*values: dict[str, list[str]]) -> dict[str, list[str]]:
    merged: dict[str, list[str]] = {field: [] for field in ROUTING_METADATA_FIELDS}
    for value in values:
        for field in ROUTING_METADATA_FIELDS:
            for item in value[field]:
                if item not in merged[field]:
                    merged[field].append(item)
    return merged


def _routing_digest(value: dict[str, list[str]]) -> str:
    stable = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(stable).hexdigest()


def _path(raw: str, *, config_path: Path) -> Path:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = config_path.resolve().parent / candidate
    return candidate.resolve(strict=False)


def _registry_roots(
    config: dict[str, Any],
    config_path: Path,
    roots_override: Iterable[Path | str] | None = None,
) -> tuple[Path, ...]:
    registry = config.get("skill_registry")
    if not isinstance(registry, dict) or set(registry) != {"roots"}:
        raise RefreshError("config.skill_registry must contain only roots")
    raw_roots: list[Path | str]
    if roots_override is not None:
        raw_roots = list(roots_override)
    else:
        configured = registry.get("roots")
        if not isinstance(configured, list) or not configured or not all(
            isinstance(item, str) and item.strip() for item in configured
        ):
            raise RefreshError("config.skill_registry.roots must contain discovery root paths")
        raw_roots = configured
    roots = tuple(_path(str(raw), config_path=config_path) for raw in raw_roots)
    if len(set(roots)) != len(roots):
        raise RefreshError("config.skill_registry.roots must be unique")
    missing = [str(root) for root in roots if not root.is_dir()]
    if missing:
        raise RefreshError("configured discovery roots are not directories: " + ", ".join(missing))
    return roots


def _routing_policy(config: dict[str, Any]) -> dict[str, Any]:
    policy = config.get("routing_policy")
    if not isinstance(policy, dict) or set(policy) != {"thresholds", "limits", "lanes"}:
        raise RefreshError("config.routing_policy must contain only thresholds, limits, and lanes")
    thresholds = policy.get("thresholds")
    if not isinstance(thresholds, dict) or set(thresholds) != {
        "self_accept",
        "model_accept",
        "minimum_margin",
    }:
        raise RefreshError("config.routing_policy.thresholds contract is invalid")
    for name, raw in thresholds.items():
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not 0 < float(raw) <= 1:
            raise RefreshError(f"config.routing_policy.thresholds.{name} must be in (0, 1]")
    limits = policy.get("limits")
    required_limits = {
        "max_context_messages",
        "max_message_chars",
        "max_input_chars",
        "max_alternatives",
    }
    if not isinstance(limits, dict) or set(limits) != required_limits:
        raise RefreshError("config.routing_policy.limits contract is invalid")
    for name, raw in limits.items():
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
            raise RefreshError(f"config.routing_policy.limits.{name} must be a positive integer")
    lanes = policy.get("lanes")
    if not isinstance(lanes, dict) or set(lanes) != {"answer", "route"}:
        raise RefreshError("config.routing_policy.lanes must contain only answer and route")
    normalized_lanes: dict[str, dict[str, str]] = {}
    for name, value in lanes.items():
        if not isinstance(value, dict) or set(value) != {"model", "reasoning"}:
            raise RefreshError(f"config.routing_policy.lanes.{name} contract is invalid")
        model = value.get("model")
        reasoning = value.get("reasoning")
        if model not in {"fast", "standard", "strong", "none"} or reasoning not in {
            "none",
            "low",
            "medium",
            "high",
        }:
            raise RefreshError(f"config.routing_policy.lanes.{name} values are invalid")
        normalized_lanes[name] = {"model": str(model), "reasoning": str(reasoning)}
    return {
        "thresholds": {name: float(value) for name, value in thresholds.items()},
        "limits": dict(limits),
        "lanes": normalized_lanes,
    }


def _config(
    config_path: Path,
    roots_override: Iterable[Path | str] | None = None,
) -> tuple[
    dict[str, Any],
    tuple[Path, ...],
    dict[str, dict[str, list[str]]],
    dict[str, Any],
]:
    config = _load_yaml(config_path, "config")
    expected = {
        "schema_version",
        "self_skill",
        "skill_registry",
        "routing_policy",
        "routing_overlays",
    }
    if set(config) != expected or config.get("schema_version") != 4:
        raise RefreshError("config must be a schema_version=4 mapping with the portable sn-chat fields")
    self_skill = config.get("self_skill")
    if not isinstance(self_skill, str) or not NAME_RE.fullmatch(self_skill):
        raise RefreshError("config.self_skill must be a valid Skill id")
    overlays_raw = config.get("routing_overlays")
    if not isinstance(overlays_raw, dict):
        raise RefreshError("config.routing_overlays must be a mapping")
    overlays: dict[str, dict[str, list[str]]] = {}
    for name, value in overlays_raw.items():
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise RefreshError(f"config.routing_overlays contains an invalid Skill id: {name!r}")
        overlays[name] = normalize_routing_metadata(value, label=f"config.routing_overlays.{name}")
    roots = _registry_roots(config, config_path, roots_override)
    return config, roots, overlays, _routing_policy(config)


def _candidate_directories(root: Path) -> list[Path]:
    if (root / "SKILL.md").is_file():
        return [root]
    return sorted(
        (
            child
            for child in root.iterdir()
            if not child.name.startswith(".") and (child / "SKILL.md").is_file()
        ),
        key=lambda path: path.name,
    )


def _source_routing(skill_dir: Path) -> dict[str, list[str]]:
    path = skill_dir / "routing.yaml"
    if not path.is_file():
        return normalize_routing_metadata({}, label=f"{skill_dir.name}/routing.yaml")
    return normalize_routing_metadata(
        _load_yaml(path, "candidate routing metadata"),
        label=str(path),
    )


def compile_catalog(
    config_path: Path = DEFAULT_CONFIG,
    *,
    roots_override: Iterable[Path | str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    config_path = config_path.expanduser().resolve()
    config, roots, overlays, policy = _config(config_path, roots_override)
    self_skill = str(config["self_skill"])
    # Workbench 部署按已发布的身份编目。独立使用时仍可显式指定 Source。
    workbench_root = config_path.parent.parent.parent.parent
    registry = workbench_root / "configs" / "skills.yaml"
    workbench_deployment = (roots_override is None and registry.is_file()
                            and config_path == workbench_root / "skills/internal/sn-chat/config.yaml")
    if workbench_deployment:
        from apps.agent.skill_scope import load_identities

        identities = load_identities(registry, root=workbench_root)
        published = [item for item in identities.values() if item.enabled and not item.host_retired]
        roots = tuple(item.source for item in published if item.source in roots or item.source.parent in roots)
        if identities[self_skill].source not in roots:
            roots = ()
    discovered: dict[str, dict[str, Any]] = {}
    source_routing: dict[str, dict[str, list[str]]] = {}
    for root in roots:
        for skill_dir in _candidate_directories(root):
            item = parse_frontmatter(skill_dir / "SKILL.md")
            name = str(item["name"])
            routing_metadata = _source_routing(skill_dir)
            existing = discovered.get(name)
            if existing is not None:
                if existing["digest"] != item["digest"]:
                    raise RefreshError(f"conflicting user-level Skill definitions: {name}")
                if source_routing[name] != routing_metadata:
                    raise RefreshError(f"conflicting user-level Skill routing metadata: {name}")
                continue
            discovered[name] = {
                **item,
                "source": f"skill:{name}/SKILL.md",
            }
            source_routing[name] = routing_metadata
    if roots and self_skill not in discovered:
        raise RefreshError(f"self Skill is not present in discovery roots: {self_skill}")
    empty_metadata = normalize_routing_metadata({}, label="empty routing metadata")
    skills: list[dict[str, Any]] = []
    for name in sorted(discovered):
        merged = _merge_routing_metadata(source_routing[name], overlays.get(name, empty_metadata))
        if workbench_deployment:
            merged["adjacent_owners"] = [owner for owner in merged["adjacent_owners"] if owner in discovered]
        skills.append({**discovered[name], "routing_metadata": merged})
    catalog = {
        "schema_version": 2,
        "self_skill": self_skill,
        "routing_policy": policy,
        "skills": skills,
    }
    stable = json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    effective_config = {
        "schema_version": config["schema_version"],
        "self_skill": self_skill,
        "roots": [str(root) for root in roots],
        "routing_policy": policy,
        "routing_overlays": overlays,
    }
    config_stable = json.dumps(
        effective_config,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    manifest = {
        "schema_version": 2,
        "source_digest": "sha256:" + hashlib.sha256(stable).hexdigest(),
        "configuration_digest": "sha256:" + hashlib.sha256(config_stable).hexdigest(),
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "sources": [
            {
                "source": item["source"],
                "digest": item["digest"],
                "routing_digest": _routing_digest(source_routing[str(item["name"])]),
            }
            for item in skills
        ],
    }
    return catalog, manifest


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


@business_entry("sn-chat", "refresh")
def refresh(
    *,
    check: bool = False,
    config_path: Path = DEFAULT_CONFIG,
    catalog_path: Path = DEFAULT_CATALOG,
    manifest_path: Path = DEFAULT_MANIFEST,
    roots_override: Iterable[Path | str] | None = None,
) -> dict[str, Any]:
    catalog, manifest = compile_catalog(config_path, roots_override=roots_override)
    if check:
        current_catalog = _load_yaml(catalog_path, "catalog")
        current_manifest = _load_yaml(manifest_path, "manifest")
        comparable_manifest = {key: value for key, value in manifest.items() if key != "generated_at"}
        current_comparable = {
            key: value for key, value in current_manifest.items() if key != "generated_at"
        }
        if current_catalog != catalog or current_comparable != comparable_manifest:
            raise RefreshError("catalog is stale; run refresh without --check")
        return {
            "ok": True,
            "status": "current",
            "skill_count": len(catalog["skills"]),
            "source_digest": manifest["source_digest"],
        }
    # Inputs are fully parsed and validated before either destination is touched.
    # Each published file is replaced atomically, and the hot-path catalog is last.
    _atomic_json(manifest_path, manifest)
    _atomic_json(catalog_path, catalog)
    return {
        "ok": True,
        "status": "refreshed",
        "skill_count": len(catalog["skills"]),
        "source_digest": manifest["source_digest"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compile sn-chat's local user-level Skill catalog")
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG),
        help="portable YAML registry and routing overlay config",
    )
    parser.add_argument(
        "--root",
        action="append",
        default=[],
        help="explicit discovery root; repeat to replace configured roots",
    )
    parser.add_argument("--catalog", default=str(DEFAULT_CATALOG))
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-chat", args, operation="refresh")
    try:
        result = refresh(
            check=args.check,
            config_path=Path(args.config),
            catalog_path=Path(args.catalog),
            manifest_path=Path(args.manifest),
            roots_override=args.root or None,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (RefreshError, OSError, UnicodeError) as exc:
        print(f"ERROR: {exc}", file=__import__("sys").stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
