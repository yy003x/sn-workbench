#!/usr/bin/env python3
"""Registered Workbench project data lifecycle runtime.

The runtime intentionally separates deterministic inventory/archive mechanics
from human policy. Scheduled runs never physically delete quarantine data.
"""

from __future__ import annotations

from apps.workspace.skill_stage_binding import business_entry

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from apps.workspace.config_layers import load_document
from apps.workspace.config_store import load_skill_registry
from apps.workspace.jsonio import read_json, write_json_atomic
from apps.workspace.paths import WB_ROOT
from apps.workspace.run_journal import RunJournal, begin_run
from apps.workspace.skill_access import workbench_skill_view


SCHEMA_VERSION = "sn-lifecycle.v1"
CURSOR_SCHEMA_VERSION = "wb-lifecycle-cursor.v1"
INVENTORY_SCHEMA_VERSION = "wb-lifecycle-inventory.v1"
PLAN_SCHEMA_VERSION = "wb-lifecycle-plan.v1"
ARCHIVE_SCHEMA_VERSION = "wb-lifecycle-archive.v1"
RESTORE_SCHEMA_VERSION = "wb-lifecycle-restore.v1"
TZ = ZoneInfo("Asia/Shanghai")
DAILY_RE = re.compile(r"^(?P<day>\d{4}-\d{2}-\d{2})$")
WEEKLY_RE = re.compile(
    r"^(?P<start>\d{4}-?\d{2}-?\d{2})[_-](?P<end>\d{4}-?\d{2}-?\d{2})$"
)
SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class DataLifecycleError(ValueError):
    """Lifecycle policy, source or transaction violates the contract."""


@dataclass(frozen=True)
class ProjectPaths:
    project_id: str
    root: Path
    outputs: Path
    knowledge: Path
    runs: Path


@dataclass(frozen=True)
class SourceSpec:
    domain: str
    source_id: str
    owner: str
    root: Path
    layout: str
    consumer: dict[str, Any]
    file_extensions: tuple[str, ...] = ()
    git_tracked_only: bool = False
    excluded_partitions: tuple[str, ...] = ()


def _now() -> datetime:
    return datetime.now(TZ)


def _parse_at(value: str | None) -> datetime:
    if not value:
        return _now()
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.astimezone(TZ)


def _digest_json(value: Any) -> str:
    def encode(item: Any) -> str:
        if isinstance(item, (datetime, date)):
            return item.isoformat()
        raise TypeError(
            f"unsupported lifecycle fingerprint value: {type(item).__name__}"
        )

    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=encode,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _under(path: Path, root: Path) -> bool:
    resolved = path.resolve(strict=False)
    base = root.resolve(strict=False)
    return resolved == base or base in resolved.parents


def _relative(path: Path, root: Path) -> str:
    try:
        return (
            path.resolve(strict=False)
            .relative_to(root.resolve(strict=False))
            .as_posix()
        )
    except ValueError as exc:
        raise DataLifecycleError(f"path escapes WB_ROOT: {path}") from exc


def _resolve_relative(root: Path, raw: str, *, context: str) -> Path:
    value = Path(raw)
    if value.is_absolute() or ".." in value.parts:
        raise DataLifecycleError(f"{context}: path must be repository-relative")
    resolved = (root / value).resolve(strict=False)
    if not _under(resolved, root):
        raise DataLifecycleError(f"{context}: path escapes WB_ROOT")
    return resolved


def _safe_segment(value: str, *, context: str) -> str:
    if not SAFE_SEGMENT_RE.fullmatch(value):
        raise DataLifecycleError(f"{context}: unsafe path segment: {value!r}")
    return value


def _period_date(value: str) -> date | None:
    match = DAILY_RE.fullmatch(value)
    if match:
        return date.fromisoformat(match.group("day"))
    return None


def _weekly_range(value: str) -> tuple[date, date] | None:
    match = WEEKLY_RE.fullmatch(value)
    if not match:
        return None
    try:
        start = date.fromisoformat(_normalize_compact_date(match.group("start")))
        end = date.fromisoformat(_normalize_compact_date(match.group("end")))
    except ValueError:
        return None
    return (start, end) if start <= end else None


def _normalize_compact_date(value: str) -> str:
    cleaned = value.replace("-", "")
    if len(cleaned) != 8 or not cleaned.isdigit():
        raise ValueError(value)
    return f"{cleaned[:4]}-{cleaned[4:6]}-{cleaned[6:]}"


def _write_markdown(path: Path, result: dict[str, Any]) -> None:
    lines = [
        "# Workbench Repo 瘦身结果",
        "",
        f"- run_id: `{result['run_id']}`",
        f"- window_end: `{result['window_end']}`",
        f"- status: `{result['status']}`",
        f"- projects: `{result['project_count']}`",
        f"- archived: `{result['archived_count']}`",
        f"- owner_handoffs: `{result['owner_handoff_count']}`",
        "",
        "## Project / Domain",
        "",
    ]
    for item in result["domains"]:
        lines.append(
            "- "
            f"`{item['project_id']}/{item['domain']}`: `{item['status']}`, "
            f"files={item['file_count']}, size={item['size_bytes']}, "
            f"scheduled_actions={item['scheduled_action_count']}, "
            f"candidates={item['candidate_count']}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class LifecycleRuntime:
    def __init__(self, *, root: Path = WB_ROOT, at: datetime | None = None) -> None:
        self.root = Path(root).resolve(strict=False)
        self.at = (at or _now()).astimezone(TZ)
        self.policy_path = self.root / "configs" / "lifecycle.yaml"
        self.machine_path = (
            self.root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
        )
        self.managers_path = (
            self.root / "apps" / "workspace" / "conf" / "managers.yaml"
        )
        self.skills_path = self.root / "configs" / "skills.yaml"
        self.policy = load_document(self.policy_path)
        self.machine = load_document(self.machine_path)
        self.managers = load_document(self.managers_path)
        self.skills = load_skill_registry(self.skills_path).data
        self.projects = self._load_projects()
        self.archive_root = self.root / "archives"
        self._tracked_paths: set[str] | None = None
        self.cooldown_cycles = self._validate_config()
        self.plan_root = _resolve_relative(
            self.root,
            str(self.machine["plans"]["scan_persistence"]),
            context="plans.scan_persistence",
        )
        self.config_fingerprint = _digest_json(
            {
                "policy": self.policy,
                "machine": self.machine,
                "dependencies": self._config_dependencies(),
            }
        )

    def _config_dependencies(self) -> dict[str, Any]:
        dependencies: dict[str, Any] = {
            "apps/workspace/conf/managers.yaml": self.managers,
            "configs/skills.yaml": self.skills,
        }
        for path in sorted((self.root / "configs" / "projects").glob("*.yaml")):
            dependencies[_relative(path, self.root)] = load_document(path)

        referenced: set[str] = set()

        def collect(value: Any) -> None:
            if isinstance(value, dict):
                raw_path = value.get("path")
                if isinstance(raw_path, str) and Path(raw_path).parts[:1] == (
                    "configs",
                ):
                    referenced.add(raw_path)
                for nested in value.values():
                    collect(nested)
            elif isinstance(value, list):
                for nested in value:
                    collect(nested)

        collect(self.machine.get("domains"))
        for relative in sorted(referenced):
            path = _resolve_relative(
                self.root,
                relative,
                context="lifecycle config dependency",
            )
            if not _under(path, self.root / "configs") or not path.is_file():
                raise DataLifecycleError(
                    f"lifecycle config dependency does not exist: {relative}"
                )
            dependencies[relative] = load_document(path)
        return dependencies

    def _validate_config(self) -> int:
        if self.machine.get("schema_version") != 1:
            raise DataLifecycleError("machine config schema_version must be 1")
        if set(self.machine) != {
            "schema_version",
            "scope",
            "archive",
            "cleanup",
            "plans",
            "legacy_owner_aliases",
            "domains",
            "safety",
        }:
            raise DataLifecycleError(
                "machine config must contain only the registered lifecycle sections"
            )
        if self.managers.get("schema_version") != 1:
            raise DataLifecycleError("manager registry schema_version must be 1")
        manager_items = self.managers.get("managers")
        if not isinstance(manager_items, dict) or not manager_items:
            raise DataLifecycleError("manager registry must contain managers")
        if any(
            not isinstance(manager_id, str)
            or not manager_id.strip()
            or not isinstance(manager, dict)
            for manager_id, manager in manager_items.items()
        ):
            raise DataLifecycleError("manager registry contains an invalid manager")
        aliases = self.machine.get("legacy_owner_aliases")
        if not isinstance(aliases, dict):
            raise DataLifecycleError("legacy_owner_aliases must be an object")
        skill_items = self.skills.get("skills")
        enabled_skills = {
            skill_id
            for skill_id, skill in (
                skill_items.items() if isinstance(skill_items, dict) else ()
            )
            if isinstance(skill_id, str)
            and isinstance(skill, dict)
            and bool(skill.get("enabled"))
        }
        for alias, owner in aliases.items():
            if (
                not isinstance(alias, str)
                or not SAFE_SEGMENT_RE.fullmatch(alias)
                or alias in manager_items
                or alias in enabled_skills
            ):
                raise DataLifecycleError(
                    "legacy_owner_aliases contains an invalid or conflicting alias"
                )
            if (
                not isinstance(owner, str)
                or owner not in manager_items
                or alias == owner
            ):
                raise DataLifecycleError(
                    f"legacy_owner_aliases.{alias} must target a registered manager"
                )
        if set(self.policy) != {"eligibility", "domains"}:
            raise DataLifecycleError(
                "human config may contain only eligibility and domains"
            )
        scope = self.machine.get("scope")
        if not isinstance(scope, dict) or scope != {
            "projects": "registered",
            "source_registry": "registered",
        }:
            raise DataLifecycleError(
                "machine scope must use registered projects and sources"
            )
        archive = self.machine.get("archive")
        if not isinstance(archive, dict):
            raise DataLifecycleError("machine archive config must be an object")
        if archive.get("root") != "$WB_ROOT/archives":
            raise DataLifecycleError(
                "archive_root must be $WB_ROOT/archives in the first contract"
            )
        eligibility = self.policy.get("eligibility")
        if not isinstance(eligibility, dict) or set(eligibility) != {"cooldown_cycles"}:
            raise DataLifecycleError("eligibility must contain only cooldown_cycles")
        cooldown = eligibility.get("cooldown_cycles")
        if isinstance(cooldown, bool) or not isinstance(cooldown, int) or cooldown < 1:
            raise DataLifecycleError(
                "eligibility.cooldown_cycles must be an integer >= 1"
            )
        cleanup = self.machine.get("cleanup")
        if (
            not isinstance(cleanup, dict)
            or cleanup.get("quarantine_delete") != "explicit_confirmation"
        ):
            raise DataLifecycleError(
                "cleanup.quarantine_delete must be explicit_confirmation"
            )
        plans = self.machine.get("plans")
        if (
            not isinstance(plans, dict)
            or plans.get("scan_persistence") != "outputs/global/wb-lifecycle"
        ):
            raise DataLifecycleError(
                "plans.scan_persistence must be outputs/global/wb-lifecycle"
            )
        policy_domains = self.policy.get("domains")
        machine_domains = self.machine.get("domains")
        if not isinstance(policy_domains, dict) or not isinstance(
            machine_domains, dict
        ):
            raise DataLifecycleError("domains must be objects")
        if set(policy_domains) != set(machine_domains):
            raise DataLifecycleError(
                "human and machine domain registries must contain the same ids"
            )
        for domain, raw in policy_domains.items():
            if not isinstance(raw, dict):
                raise DataLifecycleError(f"domains.{domain} must be an object")
            if not isinstance(raw.get("enabled"), bool):
                raise DataLifecycleError(f"domains.{domain}.enabled must be boolean")
            if set(raw) != {"enabled"}:
                raise DataLifecycleError(f"domains.{domain} may contain only enabled")
            machine_raw = machine_domains[domain]
            if not isinstance(machine_raw, dict):
                raise DataLifecycleError(f"machine domains.{domain} must be an object")
            action = machine_raw.get("action")
            if action not in {
                "archive",
                "candidate_only",
                "inventory_only",
            }:
                raise DataLifecycleError(f"machine domains.{domain}.action is invalid")
            if machine_raw.get("scope") not in {"project", "repo"}:
                raise DataLifecycleError(f"machine domains.{domain}.scope is invalid")
            owner = machine_raw.get("owner")
            if (
                not isinstance(owner, str)
                or not owner.strip()
                or owner not in manager_items
            ):
                raise DataLifecycleError(
                    f"machine domains.{domain}.owner is not a registered manager"
                )
            if action == "archive" and domain != "producer_outputs":
                raise DataLifecycleError(
                    "only producer_outputs may use scheduled archive"
                )
            owner_from_partition = machine_raw.get("owner_from_partition", False)
            if not isinstance(owner_from_partition, bool):
                raise DataLifecycleError(
                    f"machine domains.{domain}.owner_from_partition must be boolean"
                )
        if archive.get("format") != "tar.gz" or archive.get("checksum") != "sha256":
            raise DataLifecycleError("archive format/checksum must be tar.gz/sha256")
        quarantine_subdir = archive.get("quarantine_subdir")
        if (
            not isinstance(quarantine_subdir, str)
            or not quarantine_subdir
            or Path(quarantine_subdir).is_absolute()
            or len(Path(quarantine_subdir).parts) != 1
            or quarantine_subdir in {".", ".."}
        ):
            raise DataLifecycleError(
                "archive.quarantine_subdir must be one safe path segment"
            )
        if self.archive_root != (self.root / "archives").resolve(strict=False):
            raise DataLifecycleError("archive root mismatch")
        safety = self.machine.get("safety")
        inventory_limit = (
            safety.get("max_inventory_entries_per_partition")
            if isinstance(safety, dict)
            else None
        )
        if (
            isinstance(inventory_limit, bool)
            or not isinstance(inventory_limit, int)
            or inventory_limit < 1
        ):
            raise DataLifecycleError(
                "safety.max_inventory_entries_per_partition "
                "must be an integer >= 1"
            )
        return cooldown

    def _load_projects(self) -> dict[str, ProjectPaths]:
        config_root = self.root / "configs" / "projects"
        result: dict[str, ProjectPaths] = {}
        for path in sorted(config_root.glob("*.yaml")):
            project_id = _safe_segment(path.stem, context="project id")
            raw = load_document(path)
            paths = raw.get("paths") or {}
            if not isinstance(paths, dict):
                raise DataLifecycleError(f"{path}: paths must be an object")
            project_root = self.root / project_id
            outputs = self._project_path(
                project_id,
                project_root,
                paths.get("outputs", f"outputs/{project_id}"),
                repo_scoped=True,
                key="outputs",
            )
            knowledge = self._project_path(
                project_id,
                project_root,
                paths.get("knowledge", "knowledge"),
                repo_scoped=False,
                key="knowledge",
            )
            runs = self._project_path(
                project_id,
                project_root,
                paths.get("runs", f"runs/{project_id}"),
                repo_scoped=True,
                key="runs",
            )
            result[project_id] = ProjectPaths(
                project_id=project_id,
                root=project_root.resolve(strict=False),
                outputs=outputs,
                knowledge=knowledge,
                runs=runs,
            )
        if not result:
            raise DataLifecycleError("project registry is empty")
        return result

    def _project_path(
        self,
        project_id: str,
        project_root: Path,
        value: Any,
        *,
        repo_scoped: bool,
        key: str,
    ) -> Path:
        if not isinstance(value, str) or not value.strip():
            raise DataLifecycleError(f"project {project_id}.paths.{key} is invalid")
        raw = Path(value)
        if raw.is_absolute() or ".." in raw.parts:
            raise DataLifecycleError(
                f"project {project_id}.paths.{key} must be relative"
            )
        base = self.root if repo_scoped else project_root
        resolved = (base / raw).resolve(strict=False)
        if not _under(resolved, base):
            raise DataLifecycleError(
                f"project {project_id}.paths.{key} escapes its base"
            )
        return resolved

    def _skill_item(self, skill: str) -> dict[str, Any]:
        items = self.skills.get("skills")
        raw = items.get(skill) if isinstance(items, dict) else None
        if not isinstance(raw, dict) or not bool(raw.get("enabled")):
            raise DataLifecycleError(f"producer skill is not enabled: {skill}")
        try:
            return workbench_skill_view(raw, context=f"skills.{skill}")
        except ValueError as exc:
            raise DataLifecycleError(str(exc)) from exc

    def _canonical_handoff_owner(self, raw_owner: str) -> dict[str, Any]:
        """Resolve a handoff target through the manager and skill registries."""
        owner = raw_owner.strip()
        manager_items = self.managers["managers"]
        from apps.workspace.skill_identity import canonical_skill_id
        canonical = canonical_skill_id(owner)
        if canonical != owner and canonical in manager_items:
            return {"ok": True, "owner": canonical, "source_owner": owner, "resolved_via": "legacy_alias"}
        if owner in manager_items:
            return {
                "ok": True,
                "owner": owner,
                "source_owner": owner,
                "resolved_via": "manager",
            }

        skill_items = self.skills.get("skills")
        skill = skill_items.get(owner) if isinstance(skill_items, dict) else None
        if isinstance(skill, dict) and bool(skill.get("enabled")):
            configured_owner = skill.get("owner")
            if (
                not isinstance(configured_owner, str)
                or not configured_owner.strip()
                or configured_owner not in manager_items
            ):
                return {
                    "ok": False,
                    "code": "unknown_owner",
                    "source_owner": owner,
                    "message": (
                        f"skill {owner!r} has no canonical owner in the "
                        "manager registry"
                    ),
                }
            return {
                "ok": True,
                "owner": configured_owner,
                "source_owner": owner,
                "resolved_via": "skill",
            }

        aliases = self.machine["legacy_owner_aliases"]
        if owner in aliases:
            return {
                "ok": True,
                "owner": aliases[owner],
                "source_owner": owner,
                "resolved_via": "legacy_alias",
            }
        return {
            "ok": False,
            "code": "unknown_owner",
            "source_owner": owner,
            "message": (
                f"owner {owner!r} is neither a registered manager, an enabled "
                "skill, nor an explicit legacy alias"
            ),
        }

    def _skill_output_root(
        self,
        *,
        project_id: str,
        producer: str,
        output_key: str,
    ) -> Path:
        item = self._skill_item(producer)
        allowed_projects = item.get("projects")
        if isinstance(allowed_projects, list) and project_id not in allowed_projects:
            raise DataLifecycleError(
                f"producer {producer} is not registered for project {project_id}"
            )
        data = item.get("data")
        output = data.get("output") if isinstance(data, dict) else None
        template = output.get(output_key) if isinstance(output, dict) else None
        if not isinstance(template, str) or not template.strip():
            raise DataLifecycleError(
                f"producer {producer} has no data.output.{output_key}"
            )
        if "~" in template or "$" in template:
            raise DataLifecycleError(
                f"producer output must not use home/env expansion: {producer}"
            )
        rendered = template.replace("<repo>", str(self.root)).replace(
            "<project>", project_id
        )
        path = Path(rendered)
        if not path.is_absolute():
            raise DataLifecycleError(
                f"producer output does not resolve to an absolute path: {producer}"
            )
        resolved = path.resolve(strict=False)
        project = self.projects[project_id]
        if not _under(resolved, project.outputs):
            raise DataLifecycleError(
                f"producer output is outside registered project outputs: {producer}"
            )
        if _under(resolved, self.archive_root):
            raise DataLifecycleError("archive root cannot be a lifecycle source")
        return resolved

    def _configured_output_root(
        self,
        *,
        project_id: str,
        config: dict[str, Any],
    ) -> Path:
        raw_path = Path(str(config.get("path") or ""))
        key = str(config.get("key") or "")
        if (
            raw_path.is_absolute()
            or ".." in raw_path.parts
            or raw_path.parts[:1] != ("configs",)
            or not key
        ):
            raise DataLifecycleError("producer config output reference is invalid")
        path = (self.root / raw_path).resolve(strict=False)
        if not _under(path, self.root / "configs") or not path.is_file():
            raise DataLifecycleError(f"producer config does not exist: {raw_path}")
        value: Any = load_document(path)
        for segment in key.split("."):
            if not isinstance(value, dict) or segment not in value:
                raise DataLifecycleError(
                    f"producer config key does not exist: {raw_path}#{key}"
                )
            value = value[segment]
        if not isinstance(value, str) or not value:
            raise DataLifecycleError(
                f"producer config output is not a path: {raw_path}#{key}"
            )
        if "~" in value or "$" in value:
            raise DataLifecycleError(
                f"producer config output uses home/env expansion: {raw_path}#{key}"
            )
        rendered = value.replace("<repo>", str(self.root)).replace(
            "<project>", project_id
        )
        rendered_path = Path(rendered)
        if not rendered_path.is_absolute():
            raise DataLifecycleError(
                f"producer config output does not resolve to an absolute path: "
                f"{raw_path}#{key}"
            )
        resolved = rendered_path.resolve(strict=False)
        project = self.projects[project_id]
        if not _under(resolved, project.outputs):
            raise DataLifecycleError(
                f"producer config output is outside project outputs: {raw_path}#{key}"
            )
        return resolved

    def selected_projects(self, requested: Iterable[str] | None) -> list[str]:
        if not requested:
            return sorted(self.projects)
        values: list[str] = []
        for item in requested:
            values.extend(part.strip() for part in item.split(",") if part.strip())
        unknown = sorted(set(values) - set(self.projects))
        if unknown:
            raise DataLifecycleError(f"unknown project(s): {', '.join(unknown)}")
        return sorted(set(values))

    def _source_specs(self, project_id: str, domain: str) -> list[SourceSpec]:
        machine_domain = self.machine["domains"][domain]
        scope = str(machine_domain.get("scope") or "")
        if scope == "repo":
            if project_id != "global":
                raise DataLifecycleError(f"repo domain {domain} must use global scope")
            extensions = tuple(
                str(item) for item in machine_domain.get("file_extensions") or []
            )
            tracked_only = bool(machine_domain.get("git_tracked_only"))
            excluded_partitions = tuple(
                str(item) for item in machine_domain.get("exclude_partitions") or []
            )
            result: list[SourceSpec] = []
            for raw_root in machine_domain.get("roots") or []:
                root = _resolve_relative(
                    self.root,
                    str(raw_root),
                    context=f"domains.{domain}.roots",
                )
                source_name = str(raw_root).replace("/", "-")
                result.append(
                    SourceSpec(
                        domain=domain,
                        source_id=f"{domain}-{source_name}",
                        owner=str(machine_domain.get("owner") or ""),
                        root=root,
                        layout=str(machine_domain.get("layout") or "children"),
                        consumer={},
                        file_extensions=extensions,
                        git_tracked_only=tracked_only,
                        excluded_partitions=excluded_partitions,
                    )
                )
            return result
        project = self.projects[project_id]
        if domain == "producer_outputs":
            result: list[SourceSpec] = []
            for adapter in machine_domain.get("adapters") or []:
                if not isinstance(adapter, dict):
                    raise DataLifecycleError(
                        f"machine domains.{domain}.adapters item must be an object"
                    )
                producer = str(adapter.get("producer") or "")
                item = self._skill_item(producer)
                allowed = item.get("projects")
                if isinstance(allowed, list) and project_id not in allowed:
                    continue
                config_ref = adapter.get("config")
                root = (
                    self._configured_output_root(
                        project_id=project_id,
                        config=config_ref,
                    )
                    if isinstance(config_ref, dict)
                    else self._skill_output_root(
                        project_id=project_id,
                        producer=producer,
                        output_key=str(adapter.get("output_key") or ""),
                    )
                )
                relative_root = str(adapter.get("relative_root") or ".")
                if (
                    Path(relative_root).is_absolute()
                    or ".." in Path(relative_root).parts
                ):
                    raise DataLifecycleError(
                        f"adapter {adapter.get('id')}: unsafe relative_root"
                    )
                source_root = (root / relative_root).resolve(strict=False)
                if not _under(source_root, root):
                    raise DataLifecycleError(
                        f"adapter {adapter.get('id')}: source escapes producer output"
                    )
                result.append(
                    SourceSpec(
                        domain=domain,
                        source_id=str(adapter.get("id") or ""),
                        owner=producer,
                        root=source_root,
                        layout=str(adapter.get("partition_layout") or ""),
                        consumer=dict(adapter.get("consumer") or {}),
                    )
                )
            return result

        path_key = str(machine_domain.get("project_path_key") or "")
        base = getattr(project, path_key, None)
        if not isinstance(base, Path):
            raise DataLifecycleError(
                f"domains.{domain}.project_path_key is not registered"
            )
        owner = str(machine_domain.get("owner") or "")
        if domain == "stale_runs":
            return self._stale_run_sources(project, owner)
        if domain == "project_facts":
            return [
                SourceSpec(
                    domain=domain,
                    source_id=f"project-facts-{project_id}",
                    owner=owner,
                    root=base.resolve(strict=False),
                    layout=str(machine_domain.get("layout") or "children"),
                    consumer={},
                    git_tracked_only=bool(machine_domain.get("git_tracked_only")),
                    excluded_partitions=tuple(
                        str(item)
                        for item in machine_domain.get("exclude_partitions") or []
                    ),
                )
            ]
        if domain == "registered_outputs":
            return [
                SourceSpec(
                    domain=domain,
                    source_id=f"outputs-{project_id}",
                    owner=owner,
                    root=base.resolve(strict=False),
                    layout=str(machine_domain.get("layout") or "children"),
                    consumer={},
                    excluded_partitions=tuple(
                        str(item)
                        for item in machine_domain.get("exclude_partitions") or []
                    ),
                )
            ]
        result = []
        for root_name in machine_domain.get("roots") or []:
            segment = _safe_segment(str(root_name), context=f"{domain} root")
            result.append(
                SourceSpec(
                    domain=domain,
                    source_id=f"{domain}-{segment}",
                    owner=owner,
                    root=(base / segment).resolve(strict=False),
                    layout=str(machine_domain.get("layout") or "children"),
                    consumer={},
                    file_extensions=tuple(
                        str(item)
                        for item in machine_domain.get("file_extensions") or []
                    ),
                    git_tracked_only=bool(machine_domain.get("git_tracked_only")),
                    excluded_partitions=tuple(
                        str(item)
                        for item in machine_domain.get("exclude_partitions") or []
                    ),
                )
            )
        return result

    def _stale_run_sources(self, project: ProjectPaths, owner: str) -> list[SourceSpec]:
        if not project.runs.is_dir():
            return []
        result: list[SourceSpec] = []
        for child in sorted(project.runs.iterdir()):
            if (
                child.name == "sn-lifecycle"
                or child.is_symlink()
                or not child.is_dir()
            ):
                continue
            result.append(
                SourceSpec(
                    domain="stale_runs",
                    source_id=f"runs-{child.name}",
                    owner=child.name,
                    root=child.resolve(strict=False),
                    layout="run-residue",
                    consumer={},
                )
            )
        return result

    def _partitions(self, source: SourceSpec) -> list[tuple[str, Path]]:
        if not source.root.exists():
            return []
        if source.root.is_symlink():
            return [(source.root.name, source.root)]
        if source.layout == "daily":
            return [
                (child.name, child)
                for child in sorted(source.root.iterdir())
                if (child.is_dir() or child.is_symlink())
                and DAILY_RE.fullmatch(child.name)
                and not self._excluded_path(child)
            ]
        if source.layout == "children":
            return [
                (child.name, child)
                for child in sorted(source.root.iterdir())
                if not child.name.startswith(".")
                and child.name not in source.excluded_partitions
                and not self._excluded_path(child)
            ]
        if source.layout == "self":
            if self._excluded_path(source.root):
                return []
            return [(source.root.name, source.root)]
        if source.layout == "run-residue":
            excluded = set(
                self.machine["domains"]["stale_runs"].get("exclude_segments") or []
            )
            return [
                (child.name, child)
                for child in sorted(source.root.iterdir())
                if child.name not in excluded
                and not child.name.startswith(".")
                and not self._excluded_path(child)
            ]
        raise DataLifecycleError(
            f"unknown partition layout for {source.source_id}: {source.layout}"
        )

    def _inventory_path(self, project_id: str, domain: str, run_id: str) -> Path:
        return (
            self._state_root(project_id)
            / "sn-lifecycle"
            / "state"
            / domain
            / "inventories"
            / f"{run_id}.json"
        )

    def _cursor_path(self, project_id: str, domain: str) -> Path:
        return (
            self._state_root(project_id)
            / "sn-lifecycle"
            / "state"
            / domain
            / "cursor.json"
        )

    def _state_root(self, project_id: str) -> Path:
        if project_id == "global":
            return (self.root / "runs" / "global").resolve(strict=False)
        project = self.projects.get(project_id)
        if project is None:
            raise DataLifecycleError(f"unknown lifecycle scope: {project_id}")
        return project.runs

    def _load_cursor(self, project_id: str, domain: str) -> dict[str, Any]:
        raw = read_json(self._cursor_path(project_id, domain), {})
        if not isinstance(raw, dict):
            return {}
        if raw and raw.get("schema_version") != CURSOR_SCHEMA_VERSION:
            raise DataLifecycleError(
                f"unsupported cursor schema: {project_id}/{domain}"
            )
        return raw

    def _load_previous_inventory(self, cursor: dict[str, Any]) -> dict[str, Any]:
        reference = cursor.get("inventory_ref")
        if not isinstance(reference, str) or not reference:
            return {}
        path = _resolve_relative(self.root, reference, context="cursor.inventory_ref")
        raw = read_json(path, {})
        return raw if isinstance(raw, dict) else {}

    def _excluded_path(self, path: Path) -> bool:
        excluded = {
            str(item)
            for item in self.machine.get("safety", {}).get("excluded_names", [])
        }
        return any(
            part in excluded
            or part.endswith(".lock")
            or part.endswith(".tmp")
            or part.startswith(".tmp")
            for part in path.parts
        )

    def _git_tracked(self) -> set[str]:
        if self._tracked_paths is not None:
            return self._tracked_paths
        proc = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=self.root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            raise DataLifecycleError("git tracked inventory is unavailable")
        self._tracked_paths = {
            item.decode("utf-8") for item in proc.stdout.split(b"\0") if item
        }
        return self._tracked_paths

    def _tracked_entries_under(self, path: Path) -> list[str]:
        if not (self.root / ".git").exists():
            return []
        relative = _relative(path, self.root).rstrip("/")
        prefix = f"{relative}/"
        return sorted(
            item
            for item in self._git_tracked()
            if item == relative or item.startswith(prefix)
        )

    def _scan_files(
        self,
        path: Path,
        *,
        file_extensions: tuple[str, ...] = (),
        git_tracked_only: bool = False,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        files: list[dict[str, Any]] = []
        blockers: list[str] = []
        tracked = self._git_tracked() if git_tracked_only else None
        limit = int(
            self.machine["safety"]["max_inventory_entries_per_partition"]
        )
        visited = 0
        candidates = [path] if path.is_file() or path.is_symlink() else path.rglob("*")
        for item in candidates:
            visited += 1
            if visited > limit:
                blockers.append(f"inventory_truncated:{limit}")
                break
            if item.is_symlink():
                try:
                    rel = item.relative_to(self.root).as_posix()
                except ValueError as exc:
                    raise DataLifecycleError(
                        f"symlink path escapes WB_ROOT lexically: {item}"
                    ) from exc
                blockers.append(f"symlink:{rel}")
                continue
            rel = _relative(item, self.root)
            if self._excluded_path(item):
                blockers.append(f"protected:{rel}")
                continue
            if not item.is_file():
                continue
            if file_extensions and item.suffix not in file_extensions:
                continue
            if tracked is not None and rel not in tracked:
                continue
            stat = item.stat()
            files.append(
                {
                    "path": rel,
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "mtime": datetime.fromtimestamp(stat.st_mtime, tz=TZ).isoformat(),
                }
            )
        files.sort(key=lambda item: item["path"])
        return files, sorted(set(blockers))

    def _reference_evidence(
        self,
        relative_path: str,
        *,
        window_start: datetime | None,
        window_end: datetime,
    ) -> list[str]:
        evidence: list[str] = []
        probes = [
            *sorted((self.root / "configs").rglob("*.yaml")),
            *sorted((self.root / "apps" / "schedule" / "conf").glob("*.json")),
        ]
        history = self.root / "history" / "tasks"
        if history.is_dir():
            for path in history.rglob("*.json"):
                stat = path.stat()
                changed = datetime.fromtimestamp(stat.st_mtime, tz=TZ)
                if changed <= window_end and (
                    window_start is None or changed > window_start
                ):
                    probes.append(path)
        needle = relative_path.encode("utf-8")
        for path in probes:
            try:
                if needle in path.read_bytes():
                    evidence.append(_relative(path, self.root))
            except OSError:
                continue
        return sorted(set(evidence))

    def _consumer_evidence(
        self,
        project_id: str,
        source: SourceSpec,
        period: str,
        *,
        partition: Path,
        latest_mtime: datetime | None,
    ) -> list[str]:
        consumer = source.consumer
        if not consumer or consumer.get("type") == "none":
            return []
        if consumer.get("type") == "containing-weekly-report":
            day = _period_date(period)
            if day is None:
                return []
            root = source.root.parent
            weekly_root = root / str(consumer.get("relative_root") or "weekly")
            report_name = str(consumer.get("report_name") or "week.md")
            result: list[str] = []
            if weekly_root.is_dir():
                for candidate in weekly_root.iterdir():
                    period_range = _weekly_range(candidate.name)
                    report = candidate / report_name
                    if (
                        period_range
                        and period_range[0] <= day <= period_range[1]
                        and report.is_file()
                        and (
                            latest_mtime is None
                            or datetime.fromtimestamp(report.stat().st_mtime, tz=TZ)
                            >= latest_mtime
                        )
                    ):
                        result.append(_relative(report, self.root))
            return sorted(result)
        producer = str(consumer.get("producer") or "")
        output_key = str(consumer.get("output_key") or "")
        self._skill_item(producer)
        config_ref = consumer.get("config")
        root = (
            self._configured_output_root(
                project_id=project_id,
                config=config_ref,
            )
            if isinstance(config_ref, dict)
            else self._skill_output_root(
                project_id=project_id,
                producer=producer,
                output_key=output_key,
            )
        )
        required = consumer.get("required")
        if not isinstance(required, list) or not required:
            return []
        paths = [
            (root / str(pattern).replace("{period}", period)).resolve(strict=False)
            for pattern in required
        ]
        if not all(_under(path, root) and path.is_file() for path in paths):
            return []
        if latest_mtime is not None and any(
            datetime.fromtimestamp(path.stat().st_mtime, tz=TZ) < latest_mtime
            for path in paths
        ):
            return []
        manifest_pattern = consumer.get("manifest")
        if manifest_pattern:
            manifest_path = (
                root / str(manifest_pattern).replace("{period}", period)
            ).resolve(strict=False)
            if not _under(manifest_path, root) or not manifest_path.is_file():
                return []
            manifest = read_json(manifest_path, {})
            if (
                not isinstance(manifest, dict)
                or manifest.get("ok") is not True
                or bool(manifest.get("blocking_errors"))
            ):
                return []
            manifest_source_id = str(consumer.get("manifest_source_id") or "")
            source_rows = manifest.get("sources")
            selected = [
                item
                for item in source_rows or []
                if isinstance(item, dict)
                and (not manifest_source_id or item.get("id") == manifest_source_id)
            ]
            if not selected or any(item.get("status") != "ready" for item in selected):
                return []
            matched_artifacts = 0
            for item in selected:
                for artifact in item.get("artifacts") or []:
                    if not isinstance(artifact, dict):
                        continue
                    artifact_path = _resolve_relative(
                        self.root,
                        str(artifact.get("path") or ""),
                        context="consumer manifest artifact",
                    )
                    if not _under(artifact_path, partition):
                        continue
                    if not artifact_path.is_file() or _sha256(
                        artifact_path
                    ) != artifact.get("sha256"):
                        return []
                    matched_artifacts += 1
            if matched_artifacts == 0:
                return []
        return [_relative(path, self.root) for path in paths]

    def _incomplete(self, partition: Path, files: list[dict[str, Any]]) -> bool:
        excluded = {
            str(item)
            for item in self.machine.get("safety", {}).get("excluded_names", [])
        }
        names = {partition.name}
        for item in files:
            names.update(Path(str(item["path"])).parts)
        return any(
            name in excluded or name.endswith(".tmp") or name.startswith(".tmp")
            for name in names
        )

    @business_entry("sn-lifecycle", "inventory")
    def inventory(
        self,
        *,
        project_id: str,
        domain: str,
        run_id: str,
        window_end: datetime,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        inventory_detail = (
            "full"
            if self.machine["domains"][domain]["action"] == "archive"
            else "aggregate"
        )
        cursor = self._load_cursor(project_id, domain)
        cursor_config_drift = (
            bool(cursor) and cursor.get("config_fingerprint") != self.config_fingerprint
        )
        window_start_raw = cursor.get("window_end")
        window_start = (
            datetime.fromisoformat(str(window_start_raw)) if window_start_raw else None
        )
        if window_start and window_start.tzinfo is None:
            window_start = window_start.replace(tzinfo=TZ)
        if window_start is not None and window_end <= window_start:
            raise DataLifecycleError(
                f"window_end must advance after cursor: {project_id}/{domain}"
            )
        previous = {} if cursor_config_drift else self._load_previous_inventory(cursor)
        previous_partitions = {
            str(item.get("key")): item
            for item in previous.get("partitions") or []
            if isinstance(item, dict)
        }
        previous_stable = {} if cursor_config_drift else cursor.get("stable_cycles")
        if not isinstance(previous_stable, dict):
            previous_stable = {}
        partition_rows: list[dict[str, Any]] = []
        stable_cycles: dict[str, int] = {}
        for source in self._source_specs(project_id, domain):
            for period, partition in self._partitions(source):
                owner = (
                    period
                    if bool(
                        self.machine["domains"][domain].get("owner_from_partition")
                    )
                    and partition.is_dir()
                    else source.owner
                )
                files, blockers = self._scan_files(
                    partition,
                    file_extensions=source.file_extensions,
                    git_tracked_only=source.git_tracked_only,
                )
                if domain == "producer_outputs":
                    blockers.extend(
                        f"git_tracked:{item}"
                        for item in self._tracked_entries_under(partition)
                    )
                    blockers = sorted(set(blockers))
                digest = _digest_json(
                    [(item["path"], item["size"], item["mtime_ns"]) for item in files]
                )
                key = f"{source.source_id}:{period}"
                activity = [
                    item["path"]
                    for item in files
                    if window_start is not None
                    and window_start
                    < datetime.fromisoformat(str(item["mtime"]))
                    <= window_end
                ]
                previous_item = previous_partitions.get(key)
                if (
                    previous_item
                    and previous_item.get("digest") == digest
                    and not activity
                ):
                    stable = int(previous_stable.get(key) or 0) + 1
                else:
                    stable = 0
                stable_cycles[key] = stable
                rel = _relative(partition, self.root)
                references = (
                    self._reference_evidence(
                        rel,
                        window_start=window_start,
                        window_end=window_end,
                    )
                    if domain == "producer_outputs"
                    else []
                )
                latest_mtime = max(
                    (datetime.fromisoformat(str(item["mtime"])) for item in files),
                    default=None,
                )
                consumer = (
                    self._consumer_evidence(
                        project_id,
                        source,
                        period,
                        partition=partition,
                        latest_mtime=latest_mtime,
                    )
                    if project_id != "global"
                    else []
                )
                row = {
                    "key": key,
                    "source_id": source.source_id,
                    "owner": owner,
                    "period": period,
                    "path": rel,
                    "digest": digest,
                    "file_count": len(files),
                    "size_bytes": sum(int(item["size"]) for item in files),
                    "latest_mtime": (
                        latest_mtime.isoformat() if latest_mtime is not None else None
                    ),
                    "activity_evidence": activity,
                    "reference_evidence": references,
                    "consumer_evidence": consumer,
                    "blockers": blockers,
                    "incomplete": self._incomplete(partition, files),
                    "stable_cycles": stable,
                    "inventory_detail": inventory_detail,
                }
                if inventory_detail == "full":
                    row["files"] = files
                partition_rows.append(row)
        partition_rows.sort(key=lambda item: item["key"])
        inventory = {
            "schema_version": INVENTORY_SCHEMA_VERSION,
            "project_id": project_id,
            "domain": domain,
            "window_start": window_start.isoformat() if window_start else None,
            "window_end": window_end.isoformat(),
            "generated_at": self.at.isoformat(),
            "config_fingerprint": self.config_fingerprint,
            "cursor_config_drift": cursor_config_drift,
            "inventory_detail": inventory_detail,
            "partitions": partition_rows,
            "file_count": sum(item["file_count"] for item in partition_rows),
            "size_bytes": sum(item["size_bytes"] for item in partition_rows),
        }
        inventory["inventory_digest"] = _digest_json(
            [(item["key"], item["digest"]) for item in inventory["partitions"]]
        )
        return inventory, cursor, stable_cycles

    def _classification(
        self,
        *,
        domain: str,
        action: str,
        row: dict[str, Any],
        baseline: bool,
        window_end: datetime,
    ) -> tuple[str, list[str]]:
        reasons: list[str] = []
        if row["file_count"] == 0:
            reasons.append("empty")
        if row["blockers"]:
            reasons.append("unsafe_entry")
        if row["incomplete"]:
            reasons.append("producer_incomplete")
        if row["activity_evidence"]:
            reasons.append("activity_in_window")
        if row["reference_evidence"]:
            reasons.append("strong_reference")
        period_day = _period_date(str(row["period"]))
        if period_day is not None and period_day >= window_end.date():
            reasons.append("current_period")
        if baseline:
            if domain == "producer_outputs" and not row["consumer_evidence"]:
                reasons.append("missing_consumer_evidence")
            return ("baseline", reasons or ["first_inventory"])
        if int(row["stable_cycles"]) < self.cooldown_cycles:
            reasons.append("cooldown")
        if domain == "producer_outputs" and not row["consumer_evidence"]:
            reasons.append("missing_consumer_evidence")
        if reasons:
            if reasons == ["missing_consumer_evidence"]:
                return "candidate_unused", reasons
            return "keep", reasons
        if action == "archive":
            return "archive", ["eligible"]
        if action == "inventory_only":
            return "observation", ["inventory_only"]
        return "candidate", ["candidate_only"]

    def _action_from_row(
        self, project_id: str, domain: str, row: dict[str, Any]
    ) -> dict[str, Any]:
        period_key = f"{row['period']}--{row['source_id']}".replace("/", "-").replace(
            " ", "-"
        )
        _safe_segment(period_key, context="archive period")
        return {
            "project_id": project_id,
            "domain": domain,
            "period": period_key,
            "planned_at": self.at.isoformat(),
            "source_id": row["source_id"],
            "source_owner": row["owner"],
            "path": row["path"],
            "inventory_digest": row["digest"],
            "file_count": row["file_count"],
            "size_bytes": row["size_bytes"],
            "consumer_evidence": row["consumer_evidence"],
        }

    def build_plan(
        self,
        *,
        projects: list[str],
        run_id: str,
        window_end: datetime,
    ) -> tuple[dict[str, Any], dict[tuple[str, str], dict[str, Any]]]:
        units: list[dict[str, Any]] = []
        inventories: dict[tuple[str, str], dict[str, Any]] = {}
        execution_scopes: list[tuple[str, str]] = []
        for domain, policy_domain in self.policy["domains"].items():
            if not bool(policy_domain["enabled"]):
                continue
            scope = self.machine["domains"][domain]["scope"]
            if scope == "repo":
                execution_scopes.append(("global", domain))
            else:
                execution_scopes.extend((project_id, domain) for project_id in projects)
        for project_id, domain in execution_scopes:
            machine_domain = self.machine["domains"][domain]
            inventory, cursor, stable = self.inventory(
                project_id=project_id,
                domain=domain,
                run_id=run_id,
                window_end=window_end,
            )
            baseline = not bool(cursor) or bool(inventory.get("cursor_config_drift"))
            action = str(machine_domain["action"])
            scheduled_actions: list[dict[str, Any]] = []
            manual_actions: list[dict[str, Any]] = []
            handoffs: list[dict[str, Any]] = []
            diagnostics: list[dict[str, Any]] = []
            candidates = 0
            rows: list[dict[str, Any]] = []
            for row in inventory["partitions"]:
                classification, reasons = self._classification(
                    domain=domain,
                    action=action,
                    row=row,
                    baseline=baseline,
                    window_end=window_end,
                )
                summary = {
                    key: row[key]
                    for key in (
                        "key",
                        "source_id",
                        "owner",
                        "period",
                        "path",
                        "digest",
                        "file_count",
                        "size_bytes",
                        "stable_cycles",
                    )
                }
                summary.update(
                    {
                        "classification": classification,
                        "reasons": reasons,
                        "activity_evidence": row["activity_evidence"],
                        "reference_evidence": row["reference_evidence"],
                        "consumer_evidence": row["consumer_evidence"],
                        "blockers": row["blockers"],
                    }
                )
                rows.append(summary)
                if classification == "archive":
                    scheduled_actions.append(
                        self._action_from_row(project_id, domain, row)
                    )
                elif classification in {
                    "candidate",
                    "candidate_unused",
                }:
                    candidates += 1
                if classification in {"candidate", "candidate_unused"}:
                    resolution = self._canonical_handoff_owner(str(row["owner"]))
                    if bool(resolution["ok"]):
                        handoff = {
                            "project_id": project_id,
                            "domain": domain,
                            "owner": resolution["owner"],
                            "source_owner": resolution["source_owner"],
                            "owner_resolution": resolution["resolved_via"],
                            "path": row["path"],
                            "reason": classification,
                        }
                        handoffs.append(handoff)
                    else:
                        blocker = f"unknown_owner:{resolution['source_owner']}"
                        summary["blockers"] = sorted(
                            {*summary["blockers"], blocker}
                        )
                        summary["reasons"] = [
                            *summary["reasons"],
                            "unknown_owner",
                        ]
                        diagnostics.append(
                            {
                                "code": resolution["code"],
                                "project_id": project_id,
                                "domain": domain,
                                "source_owner": resolution["source_owner"],
                                "path": row["path"],
                                "message": resolution["message"],
                            }
                        )
                if (
                    baseline
                    and domain == "producer_outputs"
                    and row["file_count"] > 0
                    and not row["blockers"]
                    and not row["incomplete"]
                    and not row["reference_evidence"]
                    and row["consumer_evidence"]
                    and (
                        _period_date(str(row["period"])) is None
                        or _period_date(str(row["period"])) < window_end.date()
                    )
                ):
                    manual_actions.append(
                        self._action_from_row(project_id, domain, row)
                    )
            unit = {
                "project_id": project_id,
                "domain": domain,
                "action": action,
                "baseline": baseline,
                "baseline_reason": (
                    "config_changed"
                    if inventory.get("cursor_config_drift")
                    else "first_inventory"
                    if baseline
                    else None
                ),
                "window_start": inventory["window_start"],
                "window_end": inventory["window_end"],
                "inventory_digest": inventory["inventory_digest"],
                "file_count": inventory["file_count"],
                "size_bytes": inventory["size_bytes"],
                "partitions": rows,
                "scheduled_actions": scheduled_actions,
                "manual_actions": manual_actions,
                "owner_handoffs": handoffs,
                "diagnostics": diagnostics,
                "blocked": bool(diagnostics),
                "candidate_count": candidates,
                "stable_cycles": stable,
            }
            units.append(unit)
            inventories[(project_id, domain)] = inventory
        plan = {
            "schema_version": PLAN_SCHEMA_VERSION,
            "run_id": run_id,
            "window_end": window_end.isoformat(),
            "config_fingerprint": self.config_fingerprint,
            "projects": projects,
            "domains": units,
            "scheduled_actions": [
                action for unit in units for action in unit["scheduled_actions"]
            ],
            "manual_actions": [
                action for unit in units for action in unit["manual_actions"]
            ],
            "owner_handoffs": [
                handoff for unit in units for handoff in unit["owner_handoffs"]
            ],
            "diagnostics": [
                diagnostic for unit in units for diagnostic in unit["diagnostics"]
            ],
        }
        plan["plan_sha256"] = _digest_json(plan)
        return plan, inventories

    @business_entry("sn-lifecycle", "scan")
    def scan(self, *, projects: list[str], persist: bool = True) -> dict[str, Any]:
        run_id = self.at.strftime("scan-%Y%m%dT%H%M%S%f")
        plan, inventories = self.build_plan(
            projects=projects,
            run_id=run_id,
            window_end=self.at,
        )
        plan_path: Path | None = None
        if persist:
            output_dir = self.plan_root / run_id
            plan_path = output_dir / "plan.json"
            write_json_atomic(plan_path, plan)
            for (project_id, domain), inventory in inventories.items():
                write_json_atomic(
                    output_dir / "inventories" / project_id / f"{domain}.json",
                    inventory,
                )
        result = {
            "ok": True,
            "status": "preview",
            "run_id": run_id,
            "window_end": self.at.isoformat(),
            "config_fingerprint": self.config_fingerprint,
            "project_count": len(projects),
            "domain_count": len(plan["domains"]),
            "scheduled_action_count": len(plan["scheduled_actions"]),
            "manual_action_count": len(plan["manual_actions"]),
            "owner_handoff_count": len(plan["owner_handoffs"]),
            "diagnostic_count": len(plan["diagnostics"]),
            "diagnostics": plan["diagnostics"],
            "domains": [
                {
                    "project_id": unit["project_id"],
                    "domain": unit["domain"],
                    "baseline": unit["baseline"],
                    "file_count": unit["file_count"],
                    "size_bytes": unit["size_bytes"],
                    "candidate_count": unit["candidate_count"],
                    "scheduled_action_count": len(unit["scheduled_actions"]),
                    "manual_action_count": len(unit["manual_actions"]),
                    "diagnostic_count": len(unit["diagnostics"]),
                }
                for unit in plan["domains"]
            ],
            "inventories": {
                f"{project}/{domain}": {
                    "inventory_digest": inventory["inventory_digest"],
                    "partition_count": len(inventory["partitions"]),
                    "file_count": inventory["file_count"],
                    "size_bytes": inventory["size_bytes"],
                }
                for (project, domain), inventory in inventories.items()
            },
        }
        if plan_path is not None:
            result["plan"] = _relative(plan_path, self.root)
            result["persisted"] = True
        else:
            result["persisted"] = False
        return result

    def _archive_manifest_files(self, source: Path) -> list[dict[str, Any]]:
        files, blockers = self._scan_files(source)
        if blockers:
            raise DataLifecycleError(
                f"archive source contains unsafe entries: {', '.join(blockers)}"
            )
        result: list[dict[str, Any]] = []
        for item in files:
            path = _resolve_relative(
                self.root, str(item["path"]), context="archive file"
            )
            result.append(
                {
                    "path": item["path"],
                    "size": item["size"],
                    "sha256": _sha256(path),
                }
            )
        return result

    def _verify_archive(
        self, archive_path: Path, expected_files: list[dict[str, Any]]
    ) -> None:
        expected = {str(item["path"]): item for item in expected_files}
        with tarfile.open(archive_path, "r:gz") as archive:
            members = archive.getmembers()
            names: set[str] = set()
            for member in members:
                member_path = Path(member.name)
                if (
                    member_path.is_absolute()
                    or ".." in member_path.parts
                    or member.issym()
                    or member.islnk()
                ):
                    raise DataLifecycleError(f"unsafe archive member: {member.name}")
                if member.isfile():
                    names.add(member.name)
            if names != set(expected):
                raise DataLifecycleError(
                    "archive member set does not match the manifest"
                )
            for member in members:
                if not member.isfile():
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise DataLifecycleError(
                        f"archive member cannot be read: {member.name}"
                    )
                digest = hashlib.sha256()
                size = 0
                for chunk in iter(lambda: extracted.read(1024 * 1024), b""):
                    size += len(chunk)
                    digest.update(chunk)
                expected_item = expected[member.name]
                if (
                    size != int(expected_item["size"])
                    or digest.hexdigest() != expected_item["sha256"]
                ):
                    raise DataLifecycleError(
                        f"archive checksum mismatch: {member.name}"
                    )

    def _current_partition_digest(self, source: Path) -> str:
        files, blockers = self._scan_files(source)
        if blockers:
            raise DataLifecycleError(
                f"source contains unsafe entries: {', '.join(blockers)}"
            )
        return _digest_json(
            [(item["path"], item["size"], item["mtime_ns"]) for item in files]
        )

    def _validate_archive_registration(
        self,
        *,
        action: dict[str, Any],
        source: Path,
    ) -> tuple[SourceSpec, str]:
        project_id = str(action.get("project_id") or "")
        source_id = str(action.get("source_id") or "")
        source_owner = str(action.get("source_owner") or "")
        for spec in self._source_specs(project_id, "producer_outputs"):
            if spec.source_id != source_id or spec.owner != source_owner:
                continue
            for period, partition in self._partitions(spec):
                if partition.resolve(strict=False) == source:
                    return spec, period
        raise DataLifecycleError(
            "archive action no longer matches a registered producer partition"
        )

    def _archive_action(self, action: dict[str, Any], *, run_id: str) -> dict[str, Any]:
        if action.get("domain") != "producer_outputs":
            raise DataLifecycleError("only producer_outputs can be archived")
        source = _resolve_relative(
            self.root, str(action.get("path") or ""), context="action.path"
        )
        project_id = _safe_segment(
            str(action.get("project_id") or ""), context="action.project_id"
        )
        period = _safe_segment(str(action.get("period") or ""), context="action.period")
        if not source.is_dir() or source.is_symlink():
            raise DataLifecycleError(f"archive source is not a directory: {source}")
        project = self.projects.get(project_id)
        if project is None or not _under(source, project.outputs):
            raise DataLifecycleError(
                "archive source is outside registered project outputs"
            )
        source_spec, source_period = self._validate_archive_registration(
            action=action,
            source=source,
        )
        tracked = self._tracked_entries_under(source)
        if tracked:
            raise DataLifecycleError(
                f"archive source contains Git tracked facts: {', '.join(tracked)}"
            )
        if self._current_partition_digest(source) != action.get("inventory_digest"):
            raise DataLifecycleError(
                f"archive source changed after planning: {action.get('path')}"
            )
        current_files, current_blockers = self._scan_files(source)
        if current_blockers:
            raise DataLifecycleError(
                f"archive source contains protected entries: {', '.join(current_blockers)}"
            )
        latest_mtime = max(
            (datetime.fromisoformat(str(item["mtime"])) for item in current_files),
            default=None,
        )
        if not self._consumer_evidence(
            project_id,
            source_spec,
            source_period,
            partition=source,
            latest_mtime=latest_mtime,
        ):
            raise DataLifecycleError("archive consumer evidence changed after planning")
        planned_at_raw = action.get("planned_at")
        try:
            planned_at = datetime.fromisoformat(str(planned_at_raw))
        except ValueError as exc:
            raise DataLifecycleError("archive action planned_at is invalid") from exc
        if planned_at.tzinfo is None:
            planned_at = planned_at.replace(tzinfo=TZ)
        references = self._reference_evidence(
            _relative(source, self.root),
            window_start=planned_at,
            window_end=self.at,
        )
        if references:
            raise DataLifecycleError(
                "archive reference evidence changed after planning"
            )
        target = self.archive_root / project_id / "producer_outputs" / period
        if target.exists():
            raise DataLifecycleError(f"archive target already exists: {target}")
        quarantine = (
            self.archive_root
            / str(self.machine["archive"].get("quarantine_subdir", ".quarantine"))
            / _safe_segment(run_id, context="run_id")
            / str(action["path"])
        )
        if quarantine.exists() or source in quarantine.parents:
            raise DataLifecycleError(
                f"quarantine target is unsafe or already exists: {quarantine}"
            )
        files = self._archive_manifest_files(source)
        if not files:
            raise DataLifecycleError(f"archive source is empty: {source}")
        required = int(
            sum(int(item["size"]) for item in files)
            * float(self.machine["archive"].get("minimum_free_space_ratio", 1.1))
        )
        self.archive_root.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.archive_root).free < required:
            raise DataLifecycleError("insufficient free space for recoverable archive")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_dir = Path(tempfile.mkdtemp(prefix=f".{period}.", dir=str(target.parent)))
        temp_archive = temp_dir / "archive.tar.gz"
        moved = False
        try:
            with tarfile.open(temp_archive, "w:gz") as archive:
                for item in files:
                    file_path = _resolve_relative(
                        self.root,
                        str(item["path"]),
                        context="manifest file",
                    )
                    archive.add(
                        file_path,
                        arcname=str(item["path"]),
                        recursive=False,
                    )
            self._verify_archive(temp_archive, files)
            archive_sha = _sha256(temp_archive)
            manifest = {
                "schema_version": ARCHIVE_SCHEMA_VERSION,
                "project_id": project_id,
                "domain": "producer_outputs",
                "period": period,
                "source_id": action["source_id"],
                "source_owner": action["source_owner"],
                "source_entries": [str(action["path"])],
                "created_at": self.at.isoformat(),
                "archive": _relative(target / "archive.tar.gz", self.root),
                "archive_sha256": archive_sha,
                "quarantine": _relative(quarantine, self.root),
                "file_count": len(files),
                "size_bytes": sum(int(item["size"]) for item in files),
                "files": files,
            }
            write_json_atomic(temp_dir / "manifest.json", manifest)
            restore = {
                "schema_version": RESTORE_SCHEMA_VERSION,
                "project_id": project_id,
                "domain": "producer_outputs",
                "period": period,
                "source_entries": [str(action["path"])],
                "archive_sha256": archive_sha,
                "restore_policy": "fail_if_target_exists",
            }
            write_json_atomic(temp_dir / "restore.json", restore)
            os.replace(temp_dir, target)
            quarantine.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(quarantine))
            moved = True
            self._verify_archive(target / "archive.tar.gz", files)
            return {
                "project_id": project_id,
                "domain": "producer_outputs",
                "period": period,
                "source": str(action["path"]),
                "archive": _relative(target / "archive.tar.gz", self.root),
                "manifest": _relative(target / "manifest.json", self.root),
                "restore": _relative(target / "restore.json", self.root),
                "quarantine": _relative(quarantine, self.root),
                "file_count": len(files),
                "size_bytes": manifest["size_bytes"],
            }
        except BaseException:
            if moved and quarantine.exists() and not source.exists():
                source.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(quarantine), str(source))
            if target.exists():
                shutil.rmtree(target)
            if temp_dir.exists():
                shutil.rmtree(temp_dir)
            raise

    def _rollback_archive(self, record: dict[str, Any]) -> None:
        source = _resolve_relative(
            self.root, str(record["source"]), context="rollback source"
        )
        quarantine = _resolve_relative(
            self.root,
            str(record["quarantine"]),
            context="rollback quarantine",
        )
        archive = _resolve_relative(
            self.root, str(record["archive"]), context="rollback archive"
        )
        if quarantine.exists() and not source.exists():
            source.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(quarantine), str(source))
        target = archive.parent
        if target.exists():
            shutil.rmtree(target)

    def _journal(self, run_id: str, *, trigger: str) -> RunJournal:
        return begin_run(
            skill="sn-lifecycle",
            manager="sn-lifecycle",
            project_id=None,
            scope_project_id=None,
            trigger=trigger,
            run_id=run_id,
            root=self.root,
        )

    def _reuse_covering_run(
        self, *, projects: list[str], window_end: datetime
    ) -> dict[str, Any] | None:
        scopes: list[tuple[str, str]] = []
        for domain, policy_domain in self.policy["domains"].items():
            if not bool(policy_domain["enabled"]):
                continue
            if self.machine["domains"][domain]["scope"] == "repo":
                scopes.append(("global", domain))
            else:
                scopes.extend((project_id, domain) for project_id in projects)

        cursors = {scope: self._load_cursor(*scope) for scope in scopes}
        if not any(cursors.values()):
            return None
        if not all(cursors.values()):
            raise DataLifecycleError(
                "scheduled replay found incomplete lifecycle cursor coverage"
            )

        parsed_windows: dict[tuple[str, str], datetime] = {}
        for scope, cursor in cursors.items():
            try:
                parsed = datetime.fromisoformat(str(cursor.get("window_end")))
            except ValueError as exc:
                raise DataLifecycleError(
                    f"scheduled replay found invalid cursor window: {scope[0]}/{scope[1]}"
                ) from exc
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=TZ)
            parsed_windows[scope] = parsed.astimezone(TZ)

        relations = {value >= window_end for value in parsed_windows.values()}
        if relations == {False}:
            return None
        if relations != {True}:
            raise DataLifecycleError(
                "scheduled replay found mixed lifecycle cursor windows"
            )
        covering_windows = {value.isoformat() for value in parsed_windows.values()}
        if len(covering_windows) != 1:
            raise DataLifecycleError(
                "scheduled replay requires one consistent covering cursor window"
            )

        result_refs: set[str] = set()
        for (project_id, domain), cursor in cursors.items():
            if cursor.get("config_fingerprint") != self.config_fingerprint:
                raise DataLifecycleError(
                    f"scheduled replay found config drift: {project_id}/{domain}"
                )
            for field in ("inventory_ref", "result_ref"):
                reference = cursor.get(field)
                if not isinstance(reference, str) or not reference:
                    raise DataLifecycleError(
                        f"scheduled replay cursor is missing {field}: {project_id}/{domain}"
                    )
                path = _resolve_relative(
                    self.root, reference, context=f"cursor.{field}"
                )
                if not path.is_file():
                    raise DataLifecycleError(
                        f"scheduled replay cursor reference is missing: {reference}"
                    )
            result_refs.add(str(cursor["result_ref"]))
        if len(result_refs) != 1:
            raise DataLifecycleError(
                "scheduled replay cursors do not share one result"
            )

        result_ref = next(iter(result_refs))
        result_path = _resolve_relative(
            self.root, result_ref, context="cursor.result_ref"
        )
        if not _under(result_path, self.plan_root):
            raise DataLifecycleError("scheduled replay result is outside lifecycle output root")
        result = read_json(result_path, {})
        if not isinstance(result, dict):
            raise DataLifecycleError("scheduled replay result readback is invalid")
        result_domains = result.get("domains")
        if not isinstance(result_domains, list):
            raise DataLifecycleError("scheduled replay result readback is invalid")
        expected_scopes = set(scopes)
        result_scopes = {
            (str(item.get("project_id")), str(item.get("domain")))
            for item in result_domains
            if isinstance(item, dict)
        }
        covering_window = next(iter(covering_windows))
        if (
            result.get("schema_version") != SCHEMA_VERSION
            or result.get("ok") is not True
            or result.get("status") not in {"baseline", "success"}
            or result.get("window_end") != covering_window
            or result.get("project_count") != len(projects)
            or result.get("domain_count") != len(scopes)
            or result_scopes != expected_scopes
            or any(
                not isinstance(item, dict)
                or item.get("status") not in {"baseline", "success", "handoff"}
                for item in result_domains
            )
        ):
            raise DataLifecycleError("scheduled replay result readback is invalid")
        return {
            **result,
            "reused": True,
            "requested_window_end": window_end.isoformat(),
            "reused_result": result_ref,
        }

    @business_entry("sn-lifecycle", "run")
    def run(self, *, projects: list[str], scheduled: bool) -> dict[str, Any]:
        if not scheduled:
            raise DataLifecycleError(
                "run requires --scheduled; use scan for preview or apply for a confirmed plan"
            )
        reused = self._reuse_covering_run(projects=projects, window_end=self.at)
        if reused is not None:
            return reused
        run_id = self.at.strftime("run-%Y%m%dT%H%M%S%f")
        output_dir = self.plan_root / run_id
        result_path = output_dir / "result.json"
        plan_path = output_dir / "plan.json"
        report_path = output_dir / "report.md"
        cleanup_path = output_dir / "cleanup-plan.json"
        journal = self._journal(run_id, trigger="schedule" if scheduled else "user")
        try:
            plan, inventories = self.build_plan(
                projects=projects,
                run_id=run_id,
                window_end=self.at,
            )
            output_dir.mkdir(parents=True, exist_ok=True)
            write_json_atomic(plan_path, plan)
            domain_results: list[dict[str, Any]] = []
            archived: list[dict[str, Any]] = []
            successful_units: list[dict[str, Any]] = []
            for unit in plan["domains"]:
                unit_records: list[dict[str, Any]] = []
                status = "baseline" if unit["baseline"] else "success"
                error: str | None = None
                if unit["blocked"]:
                    status = "blocked"
                    error = "candidate handoff owner is not registered"
                elif scheduled and not unit["baseline"]:
                    try:
                        for action in unit["scheduled_actions"]:
                            unit_records.append(
                                self._archive_action(action, run_id=run_id)
                            )
                    except Exception as exc:  # noqa: BLE001 - isolate domain transaction.
                        for record in reversed(unit_records):
                            self._rollback_archive(record)
                        unit_records = []
                        status = "failed"
                        error = str(exc)
                archived.extend(unit_records)
                row = {
                    "project_id": unit["project_id"],
                    "domain": unit["domain"],
                    "status": status,
                    "window_start": unit["window_start"],
                    "window_end": unit["window_end"],
                    "file_count": unit["file_count"],
                    "size_bytes": unit["size_bytes"],
                    "candidate_count": unit["candidate_count"],
                    "scheduled_action_count": len(unit["scheduled_actions"]),
                    "manual_action_count": len(unit["manual_actions"]),
                    "archived": unit_records,
                    "owner_handoffs": unit["owner_handoffs"],
                    "diagnostics": unit["diagnostics"],
                }
                if error:
                    row["error"] = error
                domain_results.append(row)
                if status in {"baseline", "success", "handoff"}:
                    successful_units.append(unit)
            failures = [
                item
                for item in domain_results
                if item["status"] in {"failed", "blocked"}
            ]
            baselines = [
                item for item in domain_results if item["status"] == "baseline"
            ]
            status = "partial" if failures else "baseline" if baselines else "success"
            result = {
                "schema_version": SCHEMA_VERSION,
                "ok": not failures,
                "status": status,
                "run_id": run_id,
                "scheduled": scheduled,
                "window_end": self.at.isoformat(),
                "project_count": len(projects),
                "domain_count": len(domain_results),
                "archived_count": len(archived),
                "owner_handoff_count": len(plan["owner_handoffs"]),
                "diagnostic_count": len(plan["diagnostics"]),
                "diagnostics": plan["diagnostics"],
                "plan": _relative(plan_path, self.root),
                "cleanup_plan": _relative(cleanup_path, self.root),
                "domains": domain_results,
            }
            cleanup = {
                "schema_version": "wb-lifecycle-cleanup-plan.v1",
                "run_id": run_id,
                "created_at": self.at.isoformat(),
                "status": ("pending_confirmation" if archived else "not_required"),
                "confirmation_required": bool(archived),
                "entries": [
                    {
                        "project_id": item["project_id"],
                        "domain": item["domain"],
                        "period": item["period"],
                        "quarantine": item["quarantine"],
                        "archive": item["archive"],
                        "manifest": item["manifest"],
                        "file_count": item["file_count"],
                        "size_bytes": item["size_bytes"],
                    }
                    for item in archived
                ],
            }
            cleanup["plan_sha256"] = _digest_json(cleanup)
            write_json_atomic(cleanup_path, cleanup)
            write_json_atomic(result_path, result)
            _write_markdown(report_path, result)
            for unit in successful_units:
                key = (unit["project_id"], unit["domain"])
                inventory = inventories[key]
                inventory_path = self._inventory_path(
                    unit["project_id"], unit["domain"], run_id
                )
                write_json_atomic(inventory_path, inventory)
                cursor = {
                    "schema_version": CURSOR_SCHEMA_VERSION,
                    "project_id": unit["project_id"],
                    "domain": unit["domain"],
                    "window_start": unit["window_start"],
                    "window_end": unit["window_end"],
                    "inventory_ref": _relative(inventory_path, self.root),
                    "result_ref": _relative(result_path, self.root),
                    "config_fingerprint": self.config_fingerprint,
                    "stable_cycles": unit["stable_cycles"],
                    "updated_at": self.at.isoformat(),
                }
                write_json_atomic(
                    self._cursor_path(unit["project_id"], unit["domain"]),
                    cursor,
                )
                journal.record_write(inventory_path)
                journal.record_write(
                    self._cursor_path(unit["project_id"], unit["domain"])
                )
            for path in (plan_path, result_path, report_path, cleanup_path):
                journal.record_write(path)
            journal.finish(
                "success" if result["ok"] else "partial",
                summary=f"{status}: archived={len(archived)}",
            )
            return result
        except BaseException as exc:
            journal.finish("failure", summary=str(exc))
            raise

    def _load_plan(self, path: Path) -> dict[str, Any]:
        resolved = path.resolve(strict=False)
        if not _under(resolved, self.plan_root):
            raise DataLifecycleError("plan must be under outputs/global/wb-lifecycle")
        plan = read_json(resolved, {})
        if (
            not isinstance(plan, dict)
            or plan.get("schema_version") != PLAN_SCHEMA_VERSION
        ):
            raise DataLifecycleError("unsupported lifecycle plan")
        digest = plan.pop("plan_sha256", None)
        actual = _digest_json(plan)
        plan["plan_sha256"] = digest
        if digest != actual:
            raise DataLifecycleError("plan checksum mismatch")
        if plan.get("config_fingerprint") != self.config_fingerprint:
            raise DataLifecycleError("lifecycle config changed after planning")
        return plan

    @business_entry("sn-lifecycle", "apply")
    def apply(self, *, plan_path: Path, confirmed: bool) -> dict[str, Any]:
        if not confirmed:
            raise DataLifecycleError("manual apply requires --confirmed")
        plan = self._load_plan(plan_path)
        actions = list(plan.get("manual_actions") or [])
        if not actions:
            raise DataLifecycleError("plan contains no manual actions")
        run_id = self.at.strftime("manual-%Y%m%dT%H%M%S%f")
        records: list[dict[str, Any]] = []
        try:
            for action in actions:
                records.append(self._archive_action(action, run_id=run_id))
        except BaseException:
            for record in reversed(records):
                self._rollback_archive(record)
            raise
        cleanup = {
            "schema_version": "wb-lifecycle-cleanup-plan.v1",
            "run_id": run_id,
            "created_at": self.at.isoformat(),
            "status": "pending_confirmation",
            "confirmation_required": True,
            "entries": [
                {
                    key: record[key]
                    for key in (
                        "project_id",
                        "domain",
                        "period",
                        "quarantine",
                        "archive",
                        "manifest",
                        "file_count",
                        "size_bytes",
                    )
                }
                for record in records
            ],
        }
        cleanup["plan_sha256"] = _digest_json(cleanup)
        cleanup_path = plan_path.parent / f"cleanup-plan-{run_id}.json"
        write_json_atomic(cleanup_path, cleanup)
        return {
            "ok": True,
            "status": "archived",
            "run_id": run_id,
            "archived": records,
            "cleanup_plan": _relative(cleanup_path, self.root),
        }

    @business_entry("sn-lifecycle", "restore")
    def restore(self, *, project_id: str, domain: str, period: str) -> dict[str, Any]:
        _safe_segment(project_id, context="project")
        _safe_segment(domain, context="domain")
        _safe_segment(period, context="period")
        if project_id not in self.projects:
            raise DataLifecycleError(f"unknown project: {project_id}")
        domain_root = self.archive_root / project_id / domain
        target = domain_root / period
        if not target.is_dir():
            matches = sorted(domain_root.glob(f"{period}--*"))
            if len(matches) != 1:
                raise DataLifecycleError(
                    f"archive period must resolve uniquely: {period}"
                )
            target = matches[0]
        manifest = read_json(target / "manifest.json", {})
        restore = read_json(target / "restore.json", {})
        if (
            not isinstance(manifest, dict)
            or manifest.get("schema_version") != ARCHIVE_SCHEMA_VERSION
            or not isinstance(restore, dict)
            or restore.get("schema_version") != RESTORE_SCHEMA_VERSION
        ):
            raise DataLifecycleError("archive restore metadata is invalid")
        archive_path = target / "archive.tar.gz"
        if _sha256(archive_path) != manifest.get("archive_sha256"):
            raise DataLifecycleError("archive checksum mismatch")
        files = manifest.get("files")
        if not isinstance(files, list):
            raise DataLifecycleError("archive manifest files are invalid")
        self._verify_archive(archive_path, files)
        source_entries = restore.get("source_entries")
        if not isinstance(source_entries, list) or not source_entries:
            raise DataLifecycleError("restore source_entries are invalid")
        roots = [
            _resolve_relative(self.root, str(item), context="restore target")
            for item in source_entries
        ]
        if any(path.exists() for path in roots):
            raise DataLifecycleError("restore target already exists")
        written: list[Path] = []
        try:
            with tarfile.open(archive_path, "r:gz") as archive:
                for member in archive.getmembers():
                    if not member.isfile():
                        continue
                    destination = _resolve_relative(
                        self.root, member.name, context="archive member"
                    )
                    if destination.exists():
                        raise DataLifecycleError(
                            f"restore target already exists: {destination}"
                        )
                    extracted = archive.extractfile(member)
                    if extracted is None:
                        raise DataLifecycleError(
                            f"archive member cannot be read: {member.name}"
                        )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with destination.open("xb") as handle:
                        shutil.copyfileobj(extracted, handle)
                    written.append(destination)
            for item in files:
                path = _resolve_relative(
                    self.root, str(item["path"]), context="restored file"
                )
                if (
                    path.stat().st_size != int(item["size"])
                    or _sha256(path) != item["sha256"]
                ):
                    raise DataLifecycleError(
                        f"restored file checksum mismatch: {item['path']}"
                    )
        except BaseException:
            for path in reversed(written):
                path.unlink(missing_ok=True)
            for root in roots:
                if root.exists() and root.is_dir():
                    shutil.rmtree(root)
            raise
        return {
            "ok": True,
            "status": "restored",
            "project_id": project_id,
            "domain": domain,
            "period": target.name,
            "restored_entries": [_relative(path, self.root) for path in roots],
            "file_count": len(files),
        }

    def _verify_quarantine(
        self,
        *,
        quarantine: Path,
        manifest: dict[str, Any],
    ) -> None:
        if not quarantine.is_dir() or quarantine.is_symlink():
            raise DataLifecycleError(
                f"cleanup quarantine is not a safe directory: {quarantine}"
            )
        source_entries = manifest.get("source_entries")
        files = manifest.get("files")
        if (
            not isinstance(source_entries, list)
            or len(source_entries) != 1
            or not isinstance(files, list)
        ):
            raise DataLifecycleError("cleanup manifest source entries are invalid")
        source = _resolve_relative(
            self.root,
            str(source_entries[0]),
            context="cleanup manifest source",
        )
        expected: dict[str, dict[str, Any]] = {}
        for item in files:
            if not isinstance(item, dict):
                raise DataLifecycleError("cleanup manifest file entry is invalid")
            original = _resolve_relative(
                self.root,
                str(item.get("path") or ""),
                context="cleanup manifest file",
            )
            try:
                relative = original.relative_to(source).as_posix()
            except ValueError as exc:
                raise DataLifecycleError(
                    "cleanup manifest file is outside its source entry"
                ) from exc
            if not relative or relative in expected:
                raise DataLifecycleError("cleanup manifest file set is invalid")
            expected[relative] = item

        actual: dict[str, Path] = {}
        for path in quarantine.rglob("*"):
            if path.is_symlink():
                raise DataLifecycleError(f"cleanup quarantine contains symlink: {path}")
            if not path.is_file():
                continue
            relative = path.relative_to(quarantine).as_posix()
            actual[relative] = path
        if set(actual) != set(expected):
            raise DataLifecycleError(
                "cleanup quarantine changed after archive: file set mismatch"
            )
        for relative, path in actual.items():
            item = expected[relative]
            if path.stat().st_size != int(item.get("size") or -1) or _sha256(
                path
            ) != item.get("sha256"):
                raise DataLifecycleError(
                    f"cleanup quarantine changed after archive: {relative}"
                )

    @business_entry("sn-lifecycle", "cleanup")
    def cleanup(self, *, plan_path: Path, confirmed: bool) -> dict[str, Any]:
        if not confirmed:
            raise DataLifecycleError("quarantine cleanup requires --confirmed")
        resolved = plan_path.resolve(strict=False)
        if not _under(resolved, self.plan_root):
            raise DataLifecycleError(
                "cleanup plan must be under outputs/global/wb-lifecycle"
            )
        plan = read_json(resolved, {})
        if (
            not isinstance(plan, dict)
            or plan.get("schema_version") != "wb-lifecycle-cleanup-plan.v1"
        ):
            raise DataLifecycleError("unsupported cleanup plan")
        digest = plan.pop("plan_sha256", None)
        actual = _digest_json(plan)
        plan["plan_sha256"] = digest
        if digest != actual:
            raise DataLifecycleError("cleanup plan checksum mismatch")
        if plan.get("status") not in {
            "pending_confirmation",
            "in_progress",
            "partial",
        }:
            raise DataLifecycleError("cleanup plan is not resumable")
        entries = plan.get("entries")
        if not isinstance(entries, list) or not entries:
            raise DataLifecycleError("cleanup plan entries are invalid")
        quarantine_root = self.archive_root / str(
            self.machine["archive"].get("quarantine_subdir", ".quarantine")
        )

        def persist() -> None:
            plan.pop("plan_sha256", None)
            plan["plan_sha256"] = _digest_json(plan)
            write_json_atomic(resolved, plan)

        def removed_paths() -> list[str]:
            return [
                str(entry["quarantine"])
                for entry in entries
                if isinstance(entry, dict)
                and isinstance(entry.get("cleanup"), dict)
                and entry["cleanup"].get("status") == "removed"
            ]

        def fail(
            *,
            index: int,
            quarantine: Path | None,
            error: BaseException,
            state: str = "failed",
            update_entry: bool = True,
        ) -> None:
            failed_at = self.at.isoformat()
            relative = (
                _relative(quarantine, self.root)
                if quarantine is not None
                else (
                    str(entries[index].get("quarantine") or "")
                    if isinstance(entries[index], dict)
                    else ""
                )
            )
            if update_entry and isinstance(entries[index], dict):
                previous = entries[index].get("cleanup")
                attempts = (
                    int(previous.get("attempts") or 0)
                    if isinstance(previous, dict)
                    else 0
                )
                entries[index]["cleanup"] = {
                    "status": state,
                    "attempts": attempts,
                    "failed_at": failed_at,
                    "error": str(error),
                }
            removed = removed_paths()
            plan["status"] = "partial"
            plan["confirmation_required"] = True
            plan["removed"] = removed
            plan["removed_count"] = len(removed)
            plan["last_error"] = {
                "entry_index": index,
                "quarantine": relative,
                "error_type": type(error).__name__,
                "error": str(error),
                "failed_at": failed_at,
            }
            plan.pop("current_entry", None)
            persist()

        verified: list[tuple[int, Path]] = []
        seen_quarantines: set[str] = set()
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                error = DataLifecycleError("cleanup plan entry is invalid")
                fail(
                    index=index,
                    quarantine=None,
                    error=error,
                    update_entry=False,
                )
                raise error
            quarantine = _resolve_relative(
                self.root,
                str(entry.get("quarantine") or ""),
                context="cleanup quarantine",
            )
            archive = _resolve_relative(
                self.root,
                str(entry.get("archive") or ""),
                context="cleanup archive",
            )
            manifest_path = _resolve_relative(
                self.root,
                str(entry.get("manifest") or ""),
                context="cleanup manifest",
            )
            if not _under(quarantine, quarantine_root):
                error = DataLifecycleError(
                    f"cleanup target is outside quarantine: {quarantine}"
                )
                fail(index=index, quarantine=quarantine, error=error)
                raise error
            relative_quarantine = _relative(quarantine, self.root)
            if relative_quarantine in seen_quarantines:
                error = DataLifecycleError(
                    f"cleanup plan contains duplicate target: {quarantine}"
                )
                fail(index=index, quarantine=quarantine, error=error)
                raise error
            seen_quarantines.add(relative_quarantine)

            cleanup = entry.get("cleanup")
            if cleanup is not None and not isinstance(cleanup, dict):
                error = DataLifecycleError("cleanup entry checkpoint is invalid")
                fail(index=index, quarantine=quarantine, error=error)
                raise error
            checkpoint = (
                str(cleanup.get("status") or "pending")
                if isinstance(cleanup, dict)
                else "pending"
            )
            if checkpoint not in {
                "pending",
                "deleting",
                "failed",
                "unknown_missing",
                "removed",
            }:
                error = DataLifecycleError(
                    f"cleanup entry checkpoint is invalid: {checkpoint}"
                )
                fail(index=index, quarantine=quarantine, error=error)
                raise error
            if checkpoint == "removed":
                if quarantine.exists() or quarantine.is_symlink():
                    error = DataLifecycleError(
                        f"completed cleanup target reappeared: {quarantine}"
                    )
                    fail(
                        index=index,
                        quarantine=quarantine,
                        error=error,
                        update_entry=False,
                    )
                    raise error
                continue
            if not quarantine.exists():
                error = DataLifecycleError(
                    "cleanup quarantine is missing without a completed checkpoint: "
                    f"{quarantine}"
                )
                fail(
                    index=index,
                    quarantine=quarantine,
                    error=error,
                    state="unknown_missing",
                )
                raise error
            try:
                manifest = read_json(manifest_path, {})
                files = (
                    manifest.get("files") if isinstance(manifest, dict) else None
                )
                if (
                    not isinstance(manifest, dict)
                    or manifest.get("schema_version") != ARCHIVE_SCHEMA_VERSION
                    or not isinstance(files, list)
                    or manifest.get("archive") != entry.get("archive")
                    or manifest.get("quarantine") != entry.get("quarantine")
                    or _sha256(archive) != manifest.get("archive_sha256")
                ):
                    raise DataLifecycleError(
                        f"archive readback failed before cleanup: {archive}"
                    )
                self._verify_archive(archive, files)
                self._verify_quarantine(
                    quarantine=quarantine,
                    manifest=manifest,
                )
            except BaseException as exc:
                fail(index=index, quarantine=quarantine, error=exc)
                raise
            verified.append((index, quarantine))

        plan.setdefault("started_at", self.at.isoformat())
        for index, quarantine in verified:
            previous = entries[index].get("cleanup")
            attempts = (
                int(previous.get("attempts") or 0) + 1
                if isinstance(previous, dict)
                else 1
            )
            relative_quarantine = _relative(quarantine, self.root)
            entries[index]["cleanup"] = {
                "status": "deleting",
                "attempts": attempts,
                "started_at": self.at.isoformat(),
            }
            plan["status"] = "in_progress"
            plan["confirmation_required"] = True
            plan["current_entry"] = {
                "entry_index": index,
                "quarantine": relative_quarantine,
            }
            plan["removed"] = removed_paths()
            plan["removed_count"] = len(plan["removed"])
            plan.pop("last_error", None)
            persist()
            try:
                shutil.rmtree(quarantine)
                if quarantine.exists() or quarantine.is_symlink():
                    raise DataLifecycleError(
                        f"cleanup target still exists after removal: {quarantine}"
                    )
            except BaseException as exc:
                fail(
                    index=index,
                    quarantine=quarantine,
                    error=exc,
                    state=(
                        "failed"
                        if quarantine.exists() or quarantine.is_symlink()
                        else "unknown_missing"
                    ),
                )
                raise
            entries[index]["cleanup"] = {
                "status": "removed",
                "attempts": attempts,
                "started_at": self.at.isoformat(),
                "removed_at": self.at.isoformat(),
            }
            plan["status"] = "in_progress"
            plan["removed"] = removed_paths()
            plan["removed_count"] = len(plan["removed"])
            plan.pop("current_entry", None)
            persist()

            parent = quarantine.parent
            try:
                while (
                    parent != quarantine_root
                    and _under(parent, quarantine_root)
                    and parent.is_dir()
                    and not any(parent.iterdir())
                ):
                    parent.rmdir()
                    parent = parent.parent
            except OSError:
                # Empty-parent pruning is opportunistic; the target checkpoint
                # already proves the requested quarantine deletion completed.
                pass

        removed = removed_paths()
        plan["status"] = "completed"
        plan["completed_at"] = self.at.isoformat()
        plan["removed"] = removed
        plan["removed_count"] = len(removed)
        plan["confirmation_required"] = False
        plan.pop("current_entry", None)
        plan.pop("last_error", None)
        persist()
        return {
            "ok": True,
            "status": "cleaned",
            "removed": removed,
            "removed_count": len(removed),
            "cleanup_plan": _relative(resolved, self.root),
            "completed_at": self.at.isoformat(),
        }

    @business_entry("sn-lifecycle", "status")
    def status(self, *, projects: list[str]) -> dict[str, Any]:
        domains = [
            domain
            for domain, raw in self.policy["domains"].items()
            if bool(raw["enabled"])
        ]
        rows: list[dict[str, Any]] = []
        for domain in domains:
            scope = self.machine["domains"][domain]["scope"]
            scope_ids = ["global"] if scope == "repo" else projects
            for project_id in scope_ids:
                cursor = self._load_cursor(project_id, domain)
                inventory_ref = cursor.get("inventory_ref")
                result_ref = cursor.get("result_ref")
                missing_refs = [
                    field
                    for field, reference in (
                        ("inventory_ref", inventory_ref),
                        ("result_ref", result_ref),
                    )
                    if isinstance(reference, str)
                    and reference
                    and not _resolve_relative(
                        self.root,
                        reference,
                        context=f"cursor.{field}",
                    ).exists()
                ]
                config_drift = (
                    bool(cursor)
                    and cursor.get("config_fingerprint") != self.config_fingerprint
                )
                if not cursor:
                    state = "uninitialized"
                elif missing_refs:
                    state = "stale"
                elif config_drift:
                    state = "config_drift"
                else:
                    state = "ready"
                rows.append(
                    {
                        "project_id": project_id,
                        "domain": domain,
                        "status": state,
                        "window_end": cursor.get("window_end"),
                        "inventory_ref": inventory_ref,
                        "result_ref": result_ref,
                        "config_drift": config_drift,
                        "missing_refs": missing_refs,
                    }
                )
        quarantine_root = self.archive_root / str(
            self.machine["archive"].get("quarantine_subdir", ".quarantine")
        )
        archive_manifests = 0
        foreign_archive_manifests = 0
        if self.archive_root.is_dir():
            for path in self.archive_root.glob("*/*/*/manifest.json"):
                manifest = read_json(path, {})
                if (
                    isinstance(manifest, dict)
                    and manifest.get("schema_version") == ARCHIVE_SCHEMA_VERSION
                ):
                    archive_manifests += 1
                else:
                    foreign_archive_manifests += 1
        quarantine_entries = (
            len([path for path in quarantine_root.iterdir()])
            if quarantine_root.is_dir()
            else 0
        )
        cleanup_plans: list[dict[str, Any]] = []
        lifecycle_outputs = self.plan_root
        if lifecycle_outputs.is_dir():
            for path in sorted(lifecycle_outputs.rglob("cleanup-plan*.json")):
                raw = read_json(path, {})
                if (
                    not isinstance(raw, dict)
                    or raw.get("schema_version") != "wb-lifecycle-cleanup-plan.v1"
                ):
                    continue
                cleanup_plans.append(
                    {
                        "path": _relative(path, self.root),
                        "run_id": raw.get("run_id"),
                        "status": raw.get("status", "legacy_unknown"),
                        "created_at": raw.get("created_at"),
                        "completed_at": raw.get("completed_at"),
                        "entry_count": len(raw.get("entries") or []),
                    }
                )
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "config_fingerprint": self.config_fingerprint,
            "archive_root": _relative(self.archive_root, self.root),
            "archive_count": archive_manifests,
            "foreign_archive_count": foreign_archive_manifests,
            "quarantine_run_count": quarantine_entries,
            "pending_cleanup_count": sum(
                item["status"]
                in {"pending_confirmation", "in_progress", "partial"}
                for item in cleanup_plans
            ),
            "cleanup_plans": cleanup_plans,
            "domains": rows,
        }


def _print(payload: dict[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print(f"status: {payload.get('status', 'ok')}")
    for key in (
        "run_id",
        "project_count",
        "domain_count",
        "archived_count",
        "owner_handoff_count",
    ):
        if key in payload:
            print(f"{key}: {payload[key]}")


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project",
        action="append",
        help="project id；可重复或使用逗号分隔，默认全部已登记项目",
    )
    parser.add_argument(
        "--at",
        help="冻结执行时间 ISO-8601；主要用于 scheduler retry 和测试",
    )
    parser.add_argument("--json", action="store_true")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan and safely slim registered Workbench project data."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    scan_parser = subparsers.add_parser("scan", help="只读盘点和计划预览")
    _common(scan_parser)
    scan_parser.add_argument(
        "--no-persist",
        action="store_true",
        help="不写入可确认 plan；默认持久化到 outputs/global/wb-lifecycle",
    )
    run_parser = subparsers.add_parser("run", help="建立 baseline 或执行允许动作")
    _common(run_parser)
    run_parser.add_argument("--scheduled", action="store_true")
    apply_parser = subparsers.add_parser("apply", help="执行精确人工 archive plan")
    apply_parser.add_argument("--plan", type=Path, required=True)
    apply_parser.add_argument("--confirmed", action="store_true")
    apply_parser.add_argument("--at")
    apply_parser.add_argument("--json", action="store_true")
    restore_parser = subparsers.add_parser("restore", help="恢复一个 archive period")
    restore_parser.add_argument("--project", required=True)
    restore_parser.add_argument("--domain", required=True)
    restore_parser.add_argument("--period", required=True)
    restore_parser.add_argument("--at")
    restore_parser.add_argument("--json", action="store_true")
    cleanup_parser = subparsers.add_parser(
        "cleanup", help="物理删除已确认 cleanup plan 的 quarantine"
    )
    cleanup_parser.add_argument("--plan", type=Path, required=True)
    cleanup_parser.add_argument("--confirmed", action="store_true")
    cleanup_parser.add_argument("--at")
    cleanup_parser.add_argument("--json", action="store_true")
    status_parser = subparsers.add_parser("status", help="读取 cursor/archive 状态")
    _common(status_parser)
    args = parser.parse_args(argv)
    from apps.workspace.skill_stage_binding import resolve_binding
    resolve_binding("sn-lifecycle", getattr(args, "command", None) or "default")
    try:
        runtime = LifecycleRuntime(at=_parse_at(getattr(args, "at", None)))
        if args.command == "scan":
            payload = runtime.scan(
                projects=runtime.selected_projects(args.project),
                persist=not bool(args.no_persist),
            )
        elif args.command == "run":
            payload = runtime.run(
                projects=runtime.selected_projects(args.project),
                scheduled=bool(args.scheduled),
            )
        elif args.command == "apply":
            payload = runtime.apply(plan_path=args.plan, confirmed=bool(args.confirmed))
        elif args.command == "restore":
            payload = runtime.restore(
                project_id=args.project,
                domain=args.domain,
                period=args.period,
            )
        elif args.command == "cleanup":
            payload = runtime.cleanup(
                plan_path=args.plan, confirmed=bool(args.confirmed)
            )
        else:
            payload = runtime.status(projects=runtime.selected_projects(args.project))
    except (DataLifecycleError, OSError, tarfile.TarError) as exc:
        payload = {"ok": False, "status": "blocked", "error": str(exc)}
        _print(payload, as_json=bool(getattr(args, "json", False)))
        return 2
    _print(payload, as_json=bool(getattr(args, "json", False)))
    return 0 if payload.get("ok", False) else 1


if __name__ == "__main__":
    raise SystemExit(main())
