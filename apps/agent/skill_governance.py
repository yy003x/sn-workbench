#!/usr/bin/env python3
"""sn-create-skill structure, Scope, dependency, and projection governance.

The registry and Skill source directories are authoritative.  Every Host Skill
entry managed here is a derived symlink recorded in a surface-local ownership
manifest. Public Host HOME environment names come only from
``configs/skills.yaml#control_plane.projections.home_envs``; an explicit --surface
may add a non-HOME compatibility target. Unknown user entries are never adopted,
overwritten, or removed.
"""
from __future__ import annotations

import argparse
import copy
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Mapping, Sequence

import yaml

from apps.agent import skill_scope
from apps.workspace.paths import WB_ROOT
from apps.workspace.config_store import load_skill_registry, skill_registration_path


ROOT = WB_ROOT
CONFIG_PATH = ROOT / "configs" / "skills.yaml"
INDEX_PATH = ROOT / "skills" / "index.json"
MANIFEST_NAME = ".wb-create-skill-projections.json"
MANIFEST_OWNER = "wb-create-skill"
MANIFEST_SCHEMA_VERSION = 2
RECEIPT_CONTRACT = "WB_SKILL_PROJECTION_RECEIPT_V1"
SOURCE_DIGEST_EXCLUDED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}
SOURCE_DIGEST_EXCLUDED_FILES = {".DS_Store"}
HOST_RE = re.compile(r"^[a-z][a-z0-9-]*$")


class SkillGovernanceError(ValueError):
    """A governance operation cannot safely proceed."""


@dataclass(frozen=True)
class ProjectionSurface:
    """One exact, explicitly governed Skill discovery surface."""

    host: str
    scope: str
    base: Path
    project: str | None = None
    retired: bool = False

    @property
    def identifier(self) -> str:
        suffix = f":{self.project}" if self.project else ""
        return f"{self.scope}:{self.host}{suffix}"

    def manifest_metadata(self) -> dict[str, str]:
        result = {
            "host": self.host,
            "scope": self.scope,
            "target_root": str(self.base.absolute()),
        }
        if self.project:
            result["project"] = self.project
        return result


@dataclass(frozen=True)
class ProjectionFinding:
    status: str
    skill: str
    projection: Path
    message: str
    managed: bool
    source: Path | None = None
    host: str | None = None

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": self.status,
            "skill": self.skill,
            "projection": str(self.projection),
            "managed": self.managed,
            "message": self.message,
        }
        if self.source is not None:
            result["source"] = str(self.source)
        if self.host is not None:
            result["host"] = self.host
        return result


@dataclass(frozen=True)
class ManifestState:
    surface: ProjectionSurface
    payload: dict[str, Any]
    raw_content: str | None
    needs_upgrade: bool = False

    @property
    def path(self) -> Path:
        return self.surface.base / MANIFEST_NAME


@dataclass(frozen=True)
class SurfacePlan:
    surface: ProjectionSurface
    manifest_before: str | None
    manifest_after: str | None
    link_actions: tuple[dict[str, Any], ...]
    base_existed: bool

    @property
    def changed(self) -> int:
        if self.link_actions:
            return len(self.link_actions)
        return int(self.manifest_before != self.manifest_after)


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def _parse_additional_surface(value: str) -> ProjectionSurface:
    host, separator, raw_path = value.partition("=")
    host = host.strip()
    raw_path = raw_path.strip()
    if not separator or not HOST_RE.fullmatch(host) or not raw_path:
        raise SkillGovernanceError(
            "--surface must use <host>=<absolute-skills-directory>"
        )
    if any(marker in raw_path for marker in ("*", "?", "[", "]")):
        raise SkillGovernanceError("projection surface paths must not contain glob syntax")
    base = Path(raw_path).expanduser()
    if not base.is_absolute():
        raise SkillGovernanceError("projection surface path must be absolute")
    return ProjectionSurface(host=host, scope="public", base=base.absolute())


def _host_id_for_home_environment(environment: str) -> str:
    stem = environment
    for suffix in ("_CONFIG_DIR", "_HOME", "_DIR"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    host = stem.lower().replace("_", "-")
    if not HOST_RE.fullmatch(host):
        raise SkillGovernanceError(
            f"cannot derive a Host id from HOME environment: {environment}"
        )
    return host


def configured_projection_surfaces(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> tuple[ProjectionSurface, ...]:
    """Resolve every operation's surfaces from one config plus explicit targets."""

    normalized_additional: list[ProjectionSurface] = []
    for surface in additional_surfaces:
        if surface.scope != "public":
            raise SkillGovernanceError("additional Host surfaces must use public scope")
        if not HOST_RE.fullmatch(surface.host):
            raise SkillGovernanceError(f"invalid projection Host id: {surface.host!r}")
        normalized_additional.append(
            ProjectionSurface(
                host=surface.host,
                scope="public",
                base=surface.base.expanduser().absolute(),
            )
        )

    additional_by_identity = {surface.identifier: surface for surface in normalized_additional}
    if len(additional_by_identity) != len(normalized_additional):
        raise SkillGovernanceError("additional Host surface ids must be unique")

    try:
        home_environments = skill_scope.load_projection_home_environments(
            root / "configs" / "skills.yaml"
        )
    except skill_scope.SkillScopeError as exc:
        raise SkillGovernanceError(str(exc)) from exc

    result: list[ProjectionSurface] = []
    for home_environment in home_environments:
        raw_root = os.environ.get(home_environment, "").strip()
        if not raw_root:
            continue
        if any(marker in raw_root for marker in ("*", "?", "[", "]")):
            raise SkillGovernanceError(
                f"{home_environment} must not contain projection glob syntax"
            )
        host_root = Path(raw_root).expanduser()
        if not host_root.is_absolute():
            raise SkillGovernanceError(
                f"{home_environment} must be an absolute directory"
            )
        result.append(
            ProjectionSurface(
                host=_host_id_for_home_environment(home_environment),
                scope="public",
                base=(host_root / "skills").absolute(),
            )
        )
    result.append(
        ProjectionSurface(
            host="agents",
            scope="workbench",
            base=(root / ".agents" / "skills").absolute(),
        )
    )
    projects = skill_scope.configured_project_ids(root / "configs" / "projects")
    # 独立工作区沿用原 surface 身份，只让 owner 清理历史 manifest 认领的链接。
    layout_path = root / "apps/workspace/conf/workspace.yaml"
    if layout_path.is_file():
        layout = yaml.safe_load(layout_path.read_text(encoding="utf-8"))["layout"]
        standalone = layout.get("standalone_skill_workspaces", [])
        if not isinstance(standalone, list) or not all(
            isinstance(name, str) and skill_scope.PROJECT_RE.fullmatch(name) for name in standalone
        ):
            raise SkillGovernanceError("invalid standalone_skill_workspaces in workspace layout")
        for name in sorted(set(standalone) - projects):
            base = (root / name / ".agents" / "skills").absolute()
            if base.resolve(strict=False) != root.resolve() / name / ".agents" / "skills":
                raise SkillGovernanceError(f"retired projection surface follows a symlink: {base}")
            result.append(ProjectionSurface("agents", "project", base, name, retired=True))
    for project in sorted(projects - {"global"}):
        result.append(
            ProjectionSurface(
                host="agents",
                scope="project",
                project=project,
                base=(root / project / ".agents" / "skills").absolute(),
            )
        )
    for identity in identities.values():
        if identity.scope == "public":
            continue
        result.append(
            ProjectionSurface(
                host="agents",
                scope=identity.scope,
                project=identity.project,
                base=identity.projection.parent.absolute(),
            )
        )
    result.extend(normalized_additional)

    by_base: dict[Path, ProjectionSurface] = {}
    by_identity: dict[str, ProjectionSurface] = {}
    for surface in result:
        existing = by_base.get(surface.base)
        if existing is not None and existing != surface:
            raise SkillGovernanceError(
                f"projection surface path has conflicting owners: {surface.base}"
            )
        key = surface.identifier
        existing = by_identity.get(key)
        if existing is not None and existing.base != surface.base:
            raise SkillGovernanceError(
                f"projection Host surface must be configured once: {key}"
            )
        by_base[surface.base] = surface
        by_identity[key] = surface
    return tuple(sorted(by_base.values(), key=lambda item: (str(item.base), item.identifier)))


def _surface_bases(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> dict[Path, ProjectionSurface]:
    return {
        surface.base: surface
        for surface in configured_projection_surfaces(
            identities,
            root=root,
            home=home,
            additional_surfaces=additional_surfaces,
        )
    }


def _desired_by_surface(
    identities: Mapping[str, skill_scope.SkillIdentity],
    surfaces: Mapping[Path, ProjectionSurface],
) -> dict[Path, dict[str, skill_scope.SkillIdentity]]:
    desired: dict[Path, dict[str, skill_scope.SkillIdentity]] = {}
    for identity in identities.values():
        if not identity.enabled or identity.host_retired:
            continue
        for base, surface in surfaces.items():
            applies = identity.scope == "public" and surface.scope == "public"
            if base == identity.projection.parent.absolute():
                applies = True
            if applies:
                desired.setdefault(base, {})[identity.name] = identity
    return desired


def _empty_manifest(surface: ProjectionSurface) -> dict[str, Any]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "owner": MANIFEST_OWNER,
        "surface": surface.manifest_metadata(),
        "projections": {},
    }


def _source_digest(source: Path) -> str | None:
    if not source.is_dir() or source.is_symlink():
        return None
    digest = hashlib.sha256()
    for path in sorted(source.rglob("*"), key=lambda item: item.relative_to(source).as_posix()):
        relative_path = path.relative_to(source)
        if any(part in SOURCE_DIGEST_EXCLUDED_DIRS for part in relative_path.parts):
            continue
        if path.name in SOURCE_DIGEST_EXCLUDED_FILES or path.suffix == ".pyc":
            continue
        relative = relative_path.as_posix().encode("utf-8")
        if path.is_symlink():
            digest.update(b"L\0" + relative + b"\0" + os.readlink(path).encode("utf-8") + b"\0")
        elif path.is_dir():
            digest.update(b"D\0" + relative + b"\0")
        elif path.is_file():
            digest.update(b"F\0" + relative + b"\0")
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            digest.update(b"\0")
    return digest.hexdigest()


def _validate_manifest_entry(
    name: str,
    raw: Any,
    *,
    state_path: Path,
    surface: ProjectionSurface,
) -> dict[str, Any]:
    if not isinstance(name, str) or not skill_scope.SKILL_RE.fullmatch(name) or not isinstance(raw, dict):
        raise SkillGovernanceError(f"projection manifest entry is invalid: {state_path}")
    fields = {"host", "source", "source_digest", "target", "scope", "project"}
    if set(raw) != fields:
        raise SkillGovernanceError(
            f"projection manifest entry fields are invalid: {state_path}:{name}"
        )
    source = raw.get("source")
    target = raw.get("target")
    source_digest = raw.get("source_digest")
    if not isinstance(source, str) or not Path(source).is_absolute():
        raise SkillGovernanceError(
            f"projection manifest source must be absolute: {state_path}:{name}"
        )
    if not isinstance(target, str) or Path(target) != surface.base / name:
        raise SkillGovernanceError(
            f"projection manifest target mismatch: {state_path}:{name}"
        )
    if source_digest is not None and (
        not isinstance(source_digest, str)
        or not re.fullmatch(r"[0-9a-f]{64}", source_digest)
    ):
        raise SkillGovernanceError(
            f"projection manifest source digest is invalid: {state_path}:{name}"
        )
    if (
        raw.get("host") != surface.host
        or (raw.get("scope") != surface.scope and not (
            surface.scope == "workbench" and raw.get("scope") == "public"
            and Path(source) == surface.base.parents[1].resolve() / "skills" / "public" / name
        ))
        or raw.get("project") != surface.project
    ):
        raise SkillGovernanceError(
            f"projection manifest entry surface mismatch: {state_path}:{name}"
        )
    return dict(raw)


def _load_manifest(surface: ProjectionSurface) -> ManifestState:
    path = surface.base / MANIFEST_NAME
    if not path.exists() and not path.is_symlink():
        return ManifestState(surface, _empty_manifest(surface), None)
    if path.is_symlink() or not path.is_file():
        raise SkillGovernanceError(f"projection manifest is not a regular file: {path}")
    raw_content = path.read_text(encoding="utf-8")
    try:
        payload = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise SkillGovernanceError(f"invalid projection manifest {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SkillGovernanceError(f"projection manifest must be an object: {path}")
    if payload.get("owner") != MANIFEST_OWNER:
        raise SkillGovernanceError(f"projection manifest has a foreign owner: {path}")
    version = payload.get("schema_version")
    if version not in {1, MANIFEST_SCHEMA_VERSION}:
        raise SkillGovernanceError(f"projection manifest schema mismatch: {path}")
    if surface.scope == "workbench" and payload.get("surface", {}).get("target_root") == ".":
        payload["surface"]["target_root"] = str(surface.base.absolute())
        for name, raw in payload.get("projections", {}).items():
            if not isinstance(raw, dict) or name in {".", ".."} or "/" in name:
                raise SkillGovernanceError(f"invalid local projection: {name}")
            allowed = {f"../../skills/{kind}/{name}" for kind in ("public", "internal")}
            if raw.get("source") not in allowed or raw.get("target") != name:
                raise SkillGovernanceError(f"invalid local projection path: {name}")
            raw["source"] = str((surface.base / raw["source"]).resolve())
            raw["target"] = str(surface.base / name)
    expected_surface = _empty_manifest(surface)["surface"]
    legacy_surface = {"scope": surface.scope}
    if surface.project:
        legacy_surface["project"] = surface.project
    actual_surface = payload.get("surface")
    if actual_surface != (legacy_surface if version == 1 else expected_surface):
        raise SkillGovernanceError(
            f"projection manifest surface mismatch: {path}; expected {expected_surface!r}"
        )
    entries = payload.get("projections")
    if not isinstance(entries, dict):
        raise SkillGovernanceError(f"projection manifest entries are invalid: {path}")
    if version == 1:
        normalized = _empty_manifest(surface)
        for name, raw in entries.items():
            if (
                not isinstance(name, str)
                or not skill_scope.SKILL_RE.fullmatch(name)
                or not isinstance(raw, dict)
                or set(raw) != {"source", "scope", "project"}
                or not isinstance(raw.get("source"), str)
                or not Path(raw["source"]).is_absolute()
                or raw.get("scope") != surface.scope
                or raw.get("project") != surface.project
            ):
                raise SkillGovernanceError(
                    f"projection manifest legacy entry is invalid: {path}:{name}"
                )
            source = Path(raw["source"])
            normalized["projections"][name] = {
                "host": surface.host,
                "source": str(source.resolve(strict=False)),
                "source_digest": _source_digest(source),
                "target": str(surface.base / name),
                "scope": surface.scope,
                "project": surface.project,
            }
        return ManifestState(surface, normalized, raw_content, needs_upgrade=True)

    normalized = _empty_manifest(surface)
    normalized["projections"] = {
        name: _validate_manifest_entry(
            name,
            raw,
            state_path=path,
            surface=surface,
        )
        for name, raw in entries.items()
    }
    return ManifestState(surface, normalized, raw_content)


def _render_manifest(payload: Mapping[str, Any]) -> str:
    surface = payload.get("surface", {})
    if surface.get("scope") == "workbench":
        base = Path(surface["target_root"])
        projections = {}
        for name, raw in payload["projections"].items():
            projections[name] = dict(raw, source=os.path.relpath(raw["source"], base.resolve()), target=name)
        payload = dict(payload, surface=dict(surface, target_root="."), projections=projections)
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _link_target(link: Path) -> Path | None:
    if not link.is_symlink():
        return None
    raw = Path(os.readlink(link))
    if not raw.is_absolute():
        raw = link.parent / raw
    return raw.resolve(strict=False)


def _entry(
    identity: skill_scope.SkillIdentity,
    surface: ProjectionSurface,
    *,
    source_digest: str | None = None,
) -> dict[str, Any]:
    return {
        "host": surface.host,
        "source": str(identity.source.resolve(strict=False)),
        "source_digest": source_digest if source_digest is not None else _source_digest(identity.source),
        "target": str(surface.base / identity.name),
        "scope": identity.scope,
        "project": identity.project,
    }


def inspect_projections(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> list[ProjectionFinding]:
    surfaces = _surface_bases(
        identities,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    desired = _desired_by_surface(identities, surfaces)
    findings: list[ProjectionFinding] = []
    claims_by_surface: dict[Path, set[str]] = {}
    digest_cache: dict[Path, str | None] = {}
    expected_locations: dict[str, set[Path]] = {}
    for base, expected in desired.items():
        for name in expected:
            expected_locations.setdefault(name, set()).add(base / name)

    for base, surface in surfaces.items():
        try:
            state = _load_manifest(surface)
        except SkillGovernanceError as exc:
            findings.append(
                ProjectionFinding(
                    "invalid",
                    "*",
                    base / MANIFEST_NAME,
                    str(exc),
                    True,
                    host=surface.host,
                )
            )
            continue
        managed = state.payload["projections"]
        claims_by_surface[base] = set(managed)
        expected = desired.get(base, {})
        for name, identity in sorted(expected.items()):
            link = base / name
            claim = managed.get(name)
            if claim is None:
                if link.is_symlink() or link.exists():
                    findings.append(
                        ProjectionFinding(
                            "conflict",
                            name,
                            link,
                            "projection path exists but is not owned by sn-create-skill",
                            False,
                            identity.source,
                            surface.host,
                        )
                    )
                else:
                    findings.append(
                        ProjectionFinding(
                            "missing",
                            name,
                            link,
                            "projection is missing",
                            False,
                            identity.source,
                            surface.host,
                        )
                    )
                continue
            target = _link_target(link)
            if target is None:
                status = "conflict" if link.exists() else "missing"
                findings.append(
                    ProjectionFinding(
                        status,
                        name,
                        link,
                        "managed projection is absent or is not a symlink",
                        True,
                        identity.source,
                        surface.host,
                    )
                )
                continue
            expected_source = identity.source.resolve(strict=False)
            if target != expected_source:
                findings.append(
                    ProjectionFinding(
                        "wrong_target",
                        name,
                        link,
                        f"managed projection points to {target}",
                        True,
                        identity.source,
                        surface.host,
                    )
                )
            elif not target.exists():
                findings.append(
                    ProjectionFinding(
                        "dangling",
                        name,
                        link,
                        "managed projection target is missing",
                        True,
                        identity.source,
                        surface.host,
                    )
                )
            elif not (link / "SKILL.md").is_file():
                findings.append(
                    ProjectionFinding(
                        "dangling",
                        name,
                        link / "SKILL.md",
                        "projection SKILL.md is unreadable",
                        True,
                        identity.source,
                        surface.host,
                    )
                )
            else:
                source_digest = digest_cache.setdefault(
                    expected_source,
                    _source_digest(identity.source),
                )
                expected_claim = _entry(
                    identity,
                    surface,
                    source_digest=source_digest,
                )
                stale_receipt = state.needs_upgrade or claim != expected_claim
                findings.append(
                    ProjectionFinding(
                        "stale" if stale_receipt else "ready",
                        name,
                        link,
                        "projection ownership receipt is stale"
                        if stale_receipt
                        else "projection is ready",
                        True,
                        identity.source,
                        surface.host,
                    )
                )
        for name, claim in sorted(managed.items()):
            if name in expected:
                continue
            link = base / name
            target = _link_target(link)
            replaced = (link.exists() and not link.is_symlink()) or (
                target is not None
                and target != Path(str(claim["source"])).resolve(strict=False)
            )
            findings.append(
                ProjectionFinding(
                    "conflict" if replaced else "stale",
                    name,
                    link,
                    "stale owned projection was replaced outside sn-create-skill"
                    if replaced
                    else "owned projection is no longer declared for this surface",
                    True,
                    Path(claim["source"]),
                    surface.host,
                )
            )

    # A same-name entry on another Scope surface changes what Codex may
    # discover even when it is not Workbench-owned.  Report the collision but
    # never adopt, rewrite, or remove that foreign entry.
    recorded = {(item.skill, item.projection) for item in findings}
    for identity in identities.values():
        if not identity.enabled and not identity.host_retired:
            continue
        for base, surface in surfaces.items():
            if surface.retired:
                continue
            candidate = base / identity.name
            if candidate in expected_locations.get(identity.name, set()):
                continue
            if not candidate.is_symlink() and not candidate.exists():
                continue
            key = (identity.name, candidate)
            if key in recorded:
                continue
            if identity.host_retired and _link_target(candidate) != identity.source.resolve(strict=False):
                continue
            findings.append(
                ProjectionFinding(
                    "conflict",
                    identity.name,
                    candidate,
                    "unowned link still exposes the retired Skill source" if identity.host_retired
                    else "duplicate same-name projection exists on another Scope surface",
                    identity.name in claims_by_surface.get(base, set()),
                    identity.source,
                    surface.host,
                )
            )
            recorded.add(key)
    return findings


def _link_state(link: Path) -> dict[str, Any]:
    if link.is_symlink():
        return {
            "kind": "symlink",
            "target": str(_link_target(link)),
            "raw_target": os.readlink(link),
        }
    if link.exists():
        return {"kind": "foreign"}
    return {"kind": "missing"}


def _state_matches(link: Path, expected: Mapping[str, Any]) -> bool:
    actual = _link_state(link)
    if actual.get("kind") != expected.get("kind"):
        return False
    if actual.get("kind") == "symlink":
        return actual.get("target") == expected.get("target")
    return True


def _set_link_state(link: Path, state: Mapping[str, Any]) -> None:
    kind = state.get("kind")
    if kind not in {"missing", "symlink"}:
        raise SkillGovernanceError(f"receipt contains unsupported link state: {link}")
    current = _link_state(link)
    if current["kind"] == "foreign":
        raise SkillGovernanceError(f"refuse to replace foreign projection path: {link}")
    if current["kind"] == "symlink":
        link.unlink()
    if kind == "symlink":
        raw_target = state.get("raw_target") or state.get("target")
        if not isinstance(raw_target, str) or not raw_target:
            raise SkillGovernanceError(f"receipt symlink target is invalid: {link}")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(raw_target)


def _manifest_content(path: Path) -> str | None:
    if not path.exists() and not path.is_symlink():
        return None
    if path.is_symlink() or not path.is_file():
        raise SkillGovernanceError(f"projection manifest is not a regular file: {path}")
    return path.read_text(encoding="utf-8")


def _prepare_surface_plans(
    identities: Mapping[str, skill_scope.SkillIdentity],
    surfaces: Mapping[Path, ProjectionSurface],
    *,
    clean_public: bool = False,
) -> tuple[SurfacePlan, ...]:
    desired = _desired_by_surface(identities, surfaces)
    digest_cache: dict[Path, str | None] = {}
    plans: list[SurfacePlan] = []
    for base, surface in surfaces.items():
        if clean_public and surface.scope != "public":
            continue
        state = _load_manifest(surface)
        managed: dict[str, Any] = dict(state.payload["projections"])
        expected = {} if clean_public else desired.get(base, {})
        link_actions: list[dict[str, Any]] = []

        for name in sorted(set(managed) - set(expected)):
            link = base / name
            before = _link_state(link)
            if before["kind"] == "foreign":
                raise SkillGovernanceError(
                    f"refuse to remove stale projection replaced by a non-symlink: {link}"
                )
            recorded = Path(str(managed[name]["source"])).resolve(strict=False)
            if before["kind"] == "symlink" and Path(str(before["target"])) != recorded:
                raise SkillGovernanceError(
                    "refuse to remove stale projection whose target differs from "
                    f"ownership manifest: {link}"
                )
            if before["kind"] != "missing":
                link_actions.append(
                    {
                        "action": "prune",
                        "skill": name,
                        "projection": str(link),
                        "before": before,
                        "after": {"kind": "missing"},
                    }
                )
            managed.pop(name)

        for name, identity in sorted(expected.items()):
            link = base / name
            claim = managed.get(name)
            expected_source = identity.source.resolve(strict=False)
            source_digest = digest_cache.setdefault(
                expected_source,
                _source_digest(identity.source),
            )
            expected_claim = _entry(
                identity,
                surface,
                source_digest=source_digest,
            )
            before = _link_state(link)
            after = {
                "kind": "symlink",
                "target": str(expected_source),
                "raw_target": os.path.relpath(expected_source, base.resolve()) if surface.scope == "workbench" else str(expected_source),
            }
            if claim is None:
                if before["kind"] != "missing":
                    raise SkillGovernanceError(
                        f"projection conflict; refusing to overwrite unowned path: {link}"
                    )
                link_actions.append(
                    {
                        "action": "create",
                        "skill": name,
                        "projection": str(link),
                        "before": before,
                        "after": after,
                    }
                )
            elif before["kind"] == "foreign":
                raise SkillGovernanceError(
                    f"projection conflict; managed path is no longer a symlink: {link}"
                )
            elif before["kind"] == "missing":
                link_actions.append(
                    {
                        "action": "restore",
                        "skill": name,
                        "projection": str(link),
                        "before": before,
                        "after": after,
                    }
                )
            elif Path(str(before["target"])) != expected_source:
                recorded_source = Path(str(claim["source"])).resolve(strict=False)
                if Path(str(before["target"])) != recorded_source:
                    raise SkillGovernanceError(
                        "projection conflict; managed symlink target differs from its "
                        f"ownership receipt: {link}"
                    )
                link_actions.append(
                    {
                        "action": "repair",
                        "skill": name,
                        "projection": str(link),
                        "before": before,
                        "after": after,
                    }
                )
            managed[name] = expected_claim

        manifest_after: str | None
        if clean_public or not managed:
            manifest_after = None
        else:
            manifest = _empty_manifest(surface)
            manifest["projections"] = managed
            manifest_after = _render_manifest(manifest)
        if state.raw_content == manifest_after and not link_actions:
            continue
        plans.append(
            SurfacePlan(
                surface=surface,
                manifest_before=state.raw_content,
                manifest_after=manifest_after,
                link_actions=tuple(link_actions),
                base_existed=base.exists(),
            )
        )
    return tuple(plans)


def _plan_actions(plans: Sequence[SurfacePlan]) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for plan in plans:
        actions.extend(dict(action, host=plan.surface.host) for action in plan.link_actions)
        if not plan.link_actions and plan.manifest_before != plan.manifest_after:
            actions.append(
                {
                    "action": "refresh_manifest"
                    if plan.manifest_after is not None
                    else "remove_manifest",
                    "host": plan.surface.host,
                    "projection": str(plan.surface.base / MANIFEST_NAME),
                }
            )
    return actions


def _receipt(
    operation: str,
    status: str,
    *,
    changed: int,
    plans: Sequence[SurfacePlan] = (),
    findings: Sequence[Mapping[str, Any]] = (),
    applied: bool = False,
    original_receipt_id: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "schema_version": 1,
        "contract": RECEIPT_CONTRACT,
        "operation": operation,
        "status": status,
        "changed": changed,
        "applied": applied,
        "reversible": bool(applied and changed and operation in {"sync", "clean"}),
        "surfaces": [
            {
                "id": plan.surface.identifier,
                **plan.surface.manifest_metadata(),
                "base_existed": plan.base_existed,
                "manifest": {
                    "path": str(plan.surface.base / MANIFEST_NAME),
                    "before": plan.manifest_before,
                    "after": plan.manifest_after,
                },
                "actions": list(plan.link_actions),
            }
            for plan in plans
        ],
        "findings": list(findings),
    }
    if original_receipt_id:
        body["original_receipt_id"] = original_receipt_id
    digest = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return {**body, "receipt_id": f"spr_{digest[:24]}"}


def _result_with_receipt(payload: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "receipt_id": receipt["receipt_id"], "receipt": receipt}


def _preflight_plans(plans: Sequence[SurfacePlan]) -> None:
    for plan in plans:
        manifest_path = plan.surface.base / MANIFEST_NAME
        if _manifest_content(manifest_path) != plan.manifest_before:
            raise SkillGovernanceError(
                f"projection manifest changed after preflight: {manifest_path}"
            )
        for action in plan.link_actions:
            link = Path(str(action["projection"]))
            if not _state_matches(link, action["before"]):
                raise SkillGovernanceError(
                    f"projection changed after preflight: {link}"
                )


def _restore_plans(plans: Sequence[SurfacePlan], *, strict_after: bool) -> None:
    for plan in reversed(plans):
        for action in reversed(plan.link_actions):
            link = Path(str(action["projection"]))
            if _state_matches(link, action["before"]):
                continue
            if strict_after and not _state_matches(link, action["after"]):
                raise SkillGovernanceError(
                    f"rollback blocked; projection no longer matches receipt: {link}"
                )
            _set_link_state(link, action["before"])
        manifest_path = plan.surface.base / MANIFEST_NAME
        current_manifest = _manifest_content(manifest_path)
        if current_manifest != plan.manifest_before:
            if strict_after and current_manifest != plan.manifest_after:
                raise SkillGovernanceError(
                    f"rollback blocked; manifest no longer matches receipt: {manifest_path}"
                )
            if plan.manifest_before is None:
                manifest_path.unlink(missing_ok=True)
            else:
                _atomic_write(manifest_path, plan.manifest_before)
        if not plan.base_existed and plan.surface.base.is_dir():
            try:
                plan.surface.base.rmdir()
            except OSError:
                pass


def _apply_plans(plans: Sequence[SurfacePlan]) -> None:
    _preflight_plans(plans)
    applied: list[SurfacePlan] = []
    try:
        for plan in plans:
            applied.append(plan)
            for action in plan.link_actions:
                link = Path(str(action["projection"]))
                if not _state_matches(link, action["before"]):
                    raise SkillGovernanceError(
                        f"projection changed during apply: {link}"
                    )
                _set_link_state(link, action["after"])
            manifest_path = plan.surface.base / MANIFEST_NAME
            if plan.manifest_after is None:
                manifest_path.unlink(missing_ok=True)
            else:
                _atomic_write(manifest_path, plan.manifest_after)
    except BaseException as exc:
        try:
            _restore_plans(applied, strict_after=False)
        except Exception as rollback_exc:
            raise SkillGovernanceError(
                f"projection apply failed ({exc}); automatic rollback failed ({rollback_exc})"
            ) from exc
        raise


def relocate_projection_metadata(
    identities: Mapping[str, skill_scope.SkillIdentity], *, previous_root: Path,
    root: Path = ROOT, home: Path | None = None, allow_write: bool = False,
) -> dict[str, Any]:
    """Explicitly rebind owned manifests after moving a checkout, not adopt them.

    Only target coordinates change here. Recorded source targets and actual
    symlinks remain untouched until ordinary sync verifies and repairs them.
    Every affected surface is validated before the first write.
    """
    old = previous_root.absolute()
    current = root.absolute()
    if not previous_root.is_absolute() or old == current or old.exists() or old.is_symlink():
        raise SkillGovernanceError("previous root must be an explicit, absent old checkout path")
    if old.parent == old or current.parent == current:
        raise SkillGovernanceError("filesystem root is not a checkout migration target")
    plans: list[SurfacePlan] = []
    for surface in configured_projection_surfaces(identities, root=root, home=home):
        path = surface.base / MANIFEST_NAME
        raw = _manifest_content(path)
        if raw is None:
            continue
        payload = json.loads(raw)
        if payload.get("surface") == surface.manifest_metadata():
            _load_manifest(surface)  # Validate unchanged and user-level surfaces too.
            continue
        if not surface.base.is_relative_to(current) or surface.scope not in {"project", "workbench"}:
            raise SkillGovernanceError(f"cannot relocate a foreign surface: {path}")
        old_surface = ProjectionSurface(surface.host, surface.scope, old / surface.base.relative_to(current), surface.project)
        if payload.get("owner") != MANIFEST_OWNER or payload.get("schema_version") != MANIFEST_SCHEMA_VERSION or payload.get("surface") != old_surface.manifest_metadata():
            raise SkillGovernanceError(f"old checkout ownership does not match: {path}")
        entries = payload.get("projections")
        if not isinstance(entries, dict):
            raise SkillGovernanceError(f"invalid old projection entries: {path}")
        updated = copy.deepcopy(payload)
        updated["surface"] = surface.manifest_metadata()
        for name, entry in entries.items():
            _validate_manifest_entry(name, entry, surface=old_surface, state_path=path)
            source = Path(entry["source"])
            link = surface.base / name
            if not source.is_relative_to(old.resolve(strict=False)) or _link_target(link) != source:
                raise SkillGovernanceError(f"old projection target no longer matches ownership: {link}")
            updated["projections"][name]["target"] = str(link)
        plans.append(SurfacePlan(surface, raw, _render_manifest(updated), (), True))
    _preflight_plans(plans)
    if allow_write:
        _apply_plans(plans)
        for plan in plans:
            if _manifest_content(plan.surface.base / MANIFEST_NAME) != plan.manifest_after:
                raise SkillGovernanceError("relocated manifest readback mismatch")
            _load_manifest(plan.surface)
    status = "ready" if allow_write else "dry_run"
    receipt = _receipt("sync", status, changed=len(plans), plans=plans, applied=allow_write)
    return _result_with_receipt({"status": status, "changed": len(plans), "previous_root": str(old), "actions": _plan_actions(plans)}, receipt)


def sync_projections(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    check: bool = False,
    dry_run: bool = False,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> dict[str, Any]:
    validation = skill_scope.validate_identities(identities, root=root)
    if validation:
        raise SkillGovernanceError(validation[0].message)
    surfaces = _surface_bases(
        identities,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    before = inspect_projections(
        identities,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    drift = [item for item in before if item.status != "ready"]
    if check:
        findings = [item.as_dict() for item in drift]
        receipt = _receipt(
            "check",
            "ready" if not drift else "drift",
            changed=0,
            findings=findings,
        )
        return _result_with_receipt({
            "status": "ready" if not drift else "drift",
            "changed": 0,
            "findings": findings,
        }, receipt)

    blocking = [item for item in drift if item.status in {"conflict", "invalid"}]
    if blocking:
        first = blocking[0]
        raise SkillGovernanceError(
            f"projection preflight failed: {first.projection}: {first.message}"
        )

    plans = _prepare_surface_plans(identities, surfaces)
    changed = sum(plan.changed for plan in plans)
    actions = _plan_actions(plans)
    if not dry_run:
        _apply_plans(plans)
    after = before if dry_run else inspect_projections(
        identities,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    remaining = [item for item in after if item.status != "ready"]
    status = "dry_run" if dry_run else "ready" if not remaining else "conflict"
    receipt = _receipt(
        "sync",
        status,
        changed=changed,
        plans=plans,
        findings=[item.as_dict() for item in remaining],
        applied=not dry_run,
    )
    return _result_with_receipt({
        "status": status,
        "changed": changed,
        "actions": actions,
        "findings": [item.as_dict() for item in remaining],
    }, receipt)


def clean_global_projections(
    *,
    root: Path = ROOT,
    home: Path | None = None,
    check: bool = False,
    dry_run: bool = False,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> dict[str, Any]:
    """Remove only receipt-matching owned Public projections on exact surfaces."""

    surfaces = _surface_bases(
        {},
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    plans = _prepare_surface_plans({}, surfaces, clean_public=True)
    changed = sum(plan.changed for plan in plans)
    actions = _plan_actions(plans)
    if check:
        status = "drift" if plans else "ready"
        receipt = _receipt("clean-check", status, changed=0)
        return _result_with_receipt({
            "status": status,
            "changed": 0,
            "actions": actions,
        }, receipt)
    if dry_run:
        receipt = _receipt("clean", "dry_run", changed=changed, plans=plans)
        return _result_with_receipt({
            "status": "dry_run",
            "changed": changed,
            "actions": actions,
        }, receipt)

    _apply_plans(plans)
    receipt = _receipt(
        "clean",
        "ready",
        changed=changed,
        plans=plans,
        applied=True,
    )
    return _result_with_receipt({
        "status": "ready",
        "changed": changed,
        "actions": actions,
    }, receipt)


def _verify_receipt(receipt: Mapping[str, Any]) -> None:
    if receipt.get("contract") != RECEIPT_CONTRACT or receipt.get("schema_version") != 1:
        raise SkillGovernanceError("rollback receipt contract is invalid")
    receipt_id = receipt.get("receipt_id")
    if not isinstance(receipt_id, str):
        raise SkillGovernanceError("rollback receipt id is missing")
    body = {key: value for key, value in receipt.items() if key != "receipt_id"}
    digest = hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    if receipt_id != f"spr_{digest[:24]}":
        raise SkillGovernanceError("rollback receipt digest mismatch")
    if receipt.get("operation") not in {"sync", "clean"} or receipt.get("applied") is not True:
        raise SkillGovernanceError("receipt does not describe an applied projection operation")


def _plans_from_receipt(
    receipt: Mapping[str, Any],
    *,
    root: Path,
    home: Path | None,
    additional_surfaces: Sequence[ProjectionSurface],
) -> tuple[SurfacePlan, ...]:
    _verify_receipt(receipt)
    allowed = {
        surface.identifier: surface
        for surface in configured_projection_surfaces(
            {},
            root=root,
            home=home,
            additional_surfaces=additional_surfaces,
        )
    }
    raw_surfaces = receipt.get("surfaces")
    if not isinstance(raw_surfaces, list):
        raise SkillGovernanceError("rollback receipt surfaces are invalid")
    plans: list[SurfacePlan] = []
    seen: set[str] = set()
    for raw_surface in raw_surfaces:
        if not isinstance(raw_surface, dict):
            raise SkillGovernanceError("rollback receipt surface is invalid")
        identifier = raw_surface.get("id")
        if not isinstance(identifier, str) or identifier in seen or identifier not in allowed:
            raise SkillGovernanceError("rollback receipt references an unknown surface")
        seen.add(identifier)
        surface = allowed[identifier]
        for key, value in surface.manifest_metadata().items():
            if raw_surface.get(key) != value:
                raise SkillGovernanceError(
                    f"rollback receipt surface metadata mismatch: {identifier}"
                )
        manifest = raw_surface.get("manifest")
        if not isinstance(manifest, dict) or set(manifest) != {"path", "before", "after"}:
            raise SkillGovernanceError("rollback receipt manifest snapshot is invalid")
        if manifest.get("path") != str(surface.base / MANIFEST_NAME):
            raise SkillGovernanceError("rollback receipt manifest path is outside its surface")
        if manifest.get("before") is not None and not isinstance(manifest.get("before"), str):
            raise SkillGovernanceError("rollback receipt manifest before snapshot is invalid")
        if manifest.get("after") is not None and not isinstance(manifest.get("after"), str):
            raise SkillGovernanceError("rollback receipt manifest after snapshot is invalid")
        raw_actions = raw_surface.get("actions")
        if not isinstance(raw_actions, list):
            raise SkillGovernanceError("rollback receipt actions are invalid")
        actions: list[dict[str, Any]] = []
        for raw_action in raw_actions:
            if not isinstance(raw_action, dict) or set(raw_action) != {
                "action",
                "skill",
                "projection",
                "before",
                "after",
            }:
                raise SkillGovernanceError("rollback receipt action is invalid")
            name = raw_action.get("skill")
            if not isinstance(name, str) or not skill_scope.SKILL_RE.fullmatch(name):
                raise SkillGovernanceError("rollback receipt Skill id is invalid")
            if raw_action.get("projection") != str(surface.base / name):
                raise SkillGovernanceError("rollback receipt projection escapes its surface")
            if raw_action.get("action") not in {"create", "restore", "repair", "prune"}:
                raise SkillGovernanceError("rollback receipt action kind is invalid")
            for state_name in ("before", "after"):
                state = raw_action.get(state_name)
                if not isinstance(state, dict) or state.get("kind") not in {
                    "missing",
                    "symlink",
                }:
                    raise SkillGovernanceError("rollback receipt link state is invalid")
                if state.get("kind") == "symlink" and not isinstance(
                    state.get("target"), str
                ):
                    raise SkillGovernanceError("rollback receipt symlink target is invalid")
            actions.append(dict(raw_action))
        base_existed = raw_surface.get("base_existed")
        if not isinstance(base_existed, bool):
            raise SkillGovernanceError("rollback receipt base state is invalid")
        plans.append(
            SurfacePlan(
                surface=surface,
                manifest_before=manifest.get("before"),
                manifest_after=manifest.get("after"),
                link_actions=tuple(actions),
                base_existed=base_existed,
            )
        )
    return tuple(plans)


def rollback_projection_receipt(
    receipt: Mapping[str, Any],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
    allow_write: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    plans = _plans_from_receipt(
        receipt,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    # Preflight every surface before restoring any of them.
    for plan in plans:
        manifest_path = plan.surface.base / MANIFEST_NAME
        if _manifest_content(manifest_path) != plan.manifest_after:
            raise SkillGovernanceError(
                f"rollback blocked; manifest no longer matches receipt: {manifest_path}"
            )
        for action in plan.link_actions:
            link = Path(str(action["projection"]))
            if not _state_matches(link, action["after"]):
                raise SkillGovernanceError(
                    f"rollback blocked; projection no longer matches receipt: {link}"
                )
    changed = sum(plan.changed for plan in plans)
    preview = dry_run or not allow_write
    if not preview:
        _restore_plans(plans, strict_after=True)
    status = "dry_run" if preview else "ready"
    rollback_receipt = _receipt(
        "rollback",
        status,
        changed=changed,
        applied=not preview,
        original_receipt_id=str(receipt["receipt_id"]),
    )
    return _result_with_receipt(
        {
            "status": status,
            "changed": changed if not preview else 0,
            "planned_changes": changed,
            "original_receipt_id": receipt["receipt_id"],
        },
        rollback_receipt,
    )


def _load_receipt_file(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise SkillGovernanceError(f"rollback receipt is not a regular file: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SkillGovernanceError(f"invalid rollback receipt JSON: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise SkillGovernanceError("rollback receipt document must be an object")
    nested = payload.get("receipt")
    if isinstance(nested, dict):
        return nested
    return payload


def validate_workspace(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
) -> dict[str, Any]:
    findings = skill_scope.validate_identities(identities, root=root)
    return {
        "status": "pass" if not findings else "fail",
        "skill_count": len(identities),
        "counts": {
            scope: sum(1 for item in identities.values() if item.scope == scope)
            for scope in sorted(skill_scope.STRUCTURE_SCOPES)
        },
        "findings": [item.as_dict() for item in findings],
    }


def training_projection_preview(contents: Mapping[str, str], *, root: Path = ROOT) -> dict[str, Any]:
    """Resolve the exact governed projection surface before a training write.

    Training may evolve registered sources. Scope/home relocation remains a
    lifecycle operation, because it has additional move/delete authorization.
    """
    current = skill_scope.load_payload(root / "configs" / "skills.yaml")
    proposed = load_skill_registry(root / "configs" / "skills.yaml", overrides=dict(contents)).data
    before = skill_scope.identities_from_payload(current, root=root)
    after = skill_scope.identities_from_payload(proposed, root=root)
    if (set(before) != set(after) or any(before[key].source != after[key].source or before[key].enabled != after[key].enabled for key in before)
        or current.get("control_plane", {}).get("projections") != proposed.get("control_plane", {}).get("projections")):
        raise SkillGovernanceError("training cannot relocate/register/remove projection surfaces; use Skill lifecycle")
    findings = inspect_projections(before, root=root)
    if any(item.status in {"conflict", "invalid"} for item in findings):
        raise SkillGovernanceError("training projection preflight has conflicting assets")
    surfaces = _surface_bases(before, root=root)
    return {
        "targets": sorted({str(item.projection) for item in findings} | {str(base / MANIFEST_NAME) for base in surfaces}),
        "manifests": {str(base / MANIFEST_NAME): _manifest_content(base / MANIFEST_NAME) for base in surfaces},
        "sources": {key: str(item.source) for key, item in after.items()},
    }


def doctor_workspace(
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> dict[str, Any]:
    validation = validate_workspace(identities, root=root)
    projections = inspect_projections(
        identities,
        root=root,
        home=home,
        additional_surfaces=additional_surfaces,
    )
    projection_issues = [item for item in projections if item.status != "ready"]
    status = "pass" if validation["status"] == "pass" and not projection_issues else "fail"
    receipt = _receipt(
        "doctor",
        status,
        changed=0,
        findings=[item.as_dict() for item in projection_issues],
    )
    return _result_with_receipt({
        **validation,
        "status": status,
        "projection_counts": {
            status: sum(1 for item in projections if item.status == status)
            for status in sorted({item.status for item in projections})
        },
        "projection_findings": [item.as_dict() for item in projection_issues],
    }, receipt)


def inspect_skill(
    identity: skill_scope.SkillIdentity,
    identities: Mapping[str, skill_scope.SkillIdentity],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    additional_surfaces: Sequence[ProjectionSurface] = (),
) -> dict[str, Any]:
    dependency_issues = [
        item.as_dict()
        for item in skill_scope.dependency_findings(identities)
        if item.skill == identity.name
    ]
    projection_findings = tuple(
        item
        for item in inspect_projections(
            identities,
            root=root,
            home=home,
            additional_surfaces=additional_surfaces,
        )
        if item.skill == identity.name
    )
    projection = next(
        (item for item in projection_findings if item.projection == identity.projection),
        None,
    )
    expected = [
        item.as_dict()
        for item in projection_findings
        if item.source == identity.source
    ]
    if identity.host_retired:
        projection_status = next((item.status for item in projection_findings if item.status == "conflict"),
                                 projection_findings[0].status if projection_findings else "retired")
    elif identity.scope == "public":
        if not expected:
            projection_status = "not_configured"
        else:
            projection_status = next(
                (
                    item["status"]
                    for item in expected
                    if item["status"] != "ready"
                ),
                "ready",
            )
    else:
        projection_status = projection.status if projection else "invalid"
    return {
        "name": identity.name,
        "scope": identity.scope,
        "project": identity.project,
        "source": str(identity.source),
        "projection": None if identity.host_retired else str(identity.projection),
        "projection_status": projection_status,
        "projections": expected,
        "dependency_status": "ready" if not dependency_issues else "invalid",
        "dependencies": list(identity.dependencies),
        "dependency_findings": dependency_issues,
        "bindings": {"workbench": identity.workbench_binding}
        if identity.workbench_binding is not None
        else {},
    }


def _replace_structure(
    config_text: str,
    *,
    name: str,
    scope: str,
    project: str | None,
    dependencies: tuple[str, ...],
) -> str:
    lines = config_text.splitlines(keepends=True)
    marker = f"  {name}:"
    try:
        start = next(index for index, line in enumerate(lines) if line.rstrip() == marker)
    except StopIteration as exc:
        raise SkillGovernanceError(f"Skill is not registered: {name}") from exc
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("  ") and not line.startswith("    ") and line.strip():
            end = index
            break
        if line and not line.startswith((" ", "\t", "\n", "\r", "#")):
            end = index
            break
    try:
        structure_start = next(
            index
            for index in range(start + 1, end)
            if lines[index].startswith("    structure:")
        )
    except StopIteration as exc:
        raise SkillGovernanceError(f"Skill has no structure metadata: {name}") from exc
    structure_end = structure_start + 1
    if lines[structure_start].rstrip() == "    structure:":
        while structure_end < end:
            line = lines[structure_end]
            if line.strip() and not line.startswith("      "):
                break
            structure_end += 1
    fields = [f"scope: {scope}"]
    if project:
        fields.append(f"project: {project}")
    deps = ", ".join(dependencies)
    fields.append(f"dependencies: [{deps}]")
    replacement = "    structure: {" + ", ".join(fields) + "}\n"
    return "".join([*lines[:structure_start], replacement, *lines[structure_end:]])


def _replace_project_membership(
    config_text: str,
    *,
    name: str,
    project: str | None,
) -> str:
    """Set or remove the structural Project membership in one Skill block."""

    lines = config_text.splitlines(keepends=True)
    marker = f"  {name}:"
    try:
        start = next(index for index, line in enumerate(lines) if line.rstrip() == marker)
    except StopIteration as exc:
        raise SkillGovernanceError(f"Skill is not registered: {name}") from exc
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("  ") and not line.startswith("    ") and line.strip():
            end = index
            break
        if line and not line.startswith((" ", "\t", "\n", "\r", "#")):
            end = index
            break
    field_start = next(
        (
            index
            for index in range(start + 1, end)
            if lines[index].startswith("    projects:")
        ),
        None,
    )
    if field_start is not None:
        field_end = field_start + 1
        if lines[field_start].rstrip() == "    projects:":
            while field_end < end:
                line = lines[field_end]
                if line.strip() and not line.startswith("      "):
                    break
                field_end += 1
        replacement = [f"    projects: [{project}]\n"] if project else []
        return "".join([*lines[:field_start], *replacement, *lines[field_end:]])
    if project:
        return "".join([*lines[: start + 1], f"    projects: [{project}]\n", *lines[start + 1 :]])
    return config_text


def _replace_workbench_binding_fields(
    config_text: str,
    *,
    name: str,
    candidate: Mapping[str, Any],
) -> str:
    """Rewrite only ``projects/data/bindings`` inside one registry item."""

    lines = config_text.splitlines(keepends=True)
    marker = f"  {name}:"
    try:
        start = next(index for index, line in enumerate(lines) if line.rstrip() == marker)
    except StopIteration as exc:
        raise SkillGovernanceError(f"Skill is not registered: {name}") from exc
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if line.startswith("  ") and not line.startswith("    ") and line.strip():
            end = index
            break
        if line and not line.startswith((" ", "\t", "\n", "\r", "#")):
            end = index
            break

    removable = {"projects", "data", "bindings"}
    kept: list[str] = []
    index = start + 1
    while index < end:
        line = lines[index]
        field = next(
            (
                item
                for item in removable
                if line.startswith(f"    {item}:")
            ),
            None,
        )
        if field is None:
            kept.append(line)
            index += 1
            continue
        index += 1
        while index < end:
            nested = lines[index]
            if nested.strip() and not nested.startswith(("      ", "    - ", "\t", "#")):
                break
            index += 1

    selected = {
        field: copy.deepcopy(candidate[field])
        for field in ("projects", "data", "bindings")
        if field in candidate
    }
    rendered: list[str] = []
    if selected:
        yaml_text = yaml.safe_dump(selected, allow_unicode=True, sort_keys=False)
        rendered = [f"    {line}" if line.strip() else line for line in yaml_text.splitlines(keepends=True)]

    structure_end = next(
        (
            index + 1
            for index, line in enumerate(kept)
            if line.startswith("    structure:")
        ),
        0,
    )
    if structure_end and kept[structure_end - 1].rstrip() == "    structure:":
        while structure_end < len(kept):
            line = kept[structure_end]
            if line.strip() and not line.startswith("      "):
                break
            structure_end += 1
    updated_block = [*kept[:structure_end], *rendered, *kept[structure_end:]]
    return "".join([*lines[: start + 1], *updated_block, *lines[end:]])


def _refresh_generated_views(root: Path) -> None:
    """Refresh repository-derived views after an in-place Scope move."""

    if root.resolve(strict=False) != ROOT.resolve(strict=False):
        return
    commands = (
        [sys.executable, "-m", "apps.agent.skill_control_plane", "generate"],
        [sys.executable, "-m", "apps.agent.skill_index"],
    )
    for command in commands:
        completed = subprocess.run(
            command,
            cwd=root,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise SkillGovernanceError(
                f"generated view refresh failed ({' '.join(command)}): {detail}"
            )


def move_scope(
    name: str,
    target_scope: str,
    *,
    project: str | None,
    root: Path = ROOT,
    home: Path | None = None,
    allow_write: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    payload = skill_scope.load_payload(root / "configs" / "skills.yaml")
    identities = skill_scope.identities_from_payload(payload, root=root, home=home)
    if name not in identities:
        raise SkillGovernanceError(f"Skill is not registered: {name}")
    current = identities[name]
    if target_scope not in skill_scope.STRUCTURE_SCOPES:
        raise SkillGovernanceError(f"invalid target Scope: {target_scope}")
    if target_scope == "project" and not project:
        raise SkillGovernanceError("--project is required for project Scope")
    if target_scope != "project" and project:
        raise SkillGovernanceError("--project is only valid for project Scope")
    destination = skill_scope.source_for(
        name, target_scope, project=project, root=root
    )
    if destination == current.source:
        return {"status": "ready", "skill": name, "source": str(destination), "changed": 0}
    if destination.exists():
        raise SkillGovernanceError(f"target Skill source already exists: {destination}")

    raw_skills = payload.get("skills")
    assert isinstance(raw_skills, dict)
    raw = raw_skills[name]
    assert isinstance(raw, dict)
    candidate = dict(raw)
    candidate_structure = dict(candidate["structure"])
    candidate_structure["scope"] = target_scope
    current_binding = copy.deepcopy(current.workbench_binding or {})
    if target_scope == "public":
        binding = {
            field: copy.deepcopy(candidate.pop(field))
            for field in ("projects", "data")
            if field in candidate
        }
        if binding:
            candidate["bindings"] = {"workbench": binding}
    else:
        candidate.pop("bindings", None)
        for field, value in current_binding.items():
            if field in candidate:
                raise SkillGovernanceError(
                    f"cannot restore bindings.workbench.{field}; top-level field exists: {name}"
                )
            candidate[field] = copy.deepcopy(value)
    if project:
        existing_projects = candidate.get("projects")
        if existing_projects not in (None, [project], [current.project]):
            raise SkillGovernanceError(
                f"existing projects metadata requires manual resolution before move: {name}"
            )
        candidate_structure["project"] = project
        candidate["projects"] = [project]
    else:
        candidate_structure.pop("project", None)
        if current.scope == "project" and target_scope != "public":
            candidate.pop("projects", None)
    candidate["structure"] = candidate_structure
    candidate_payload = dict(payload)
    candidate_skills = dict(raw_skills)
    candidate_skills[name] = candidate
    candidate_payload["skills"] = candidate_skills
    candidate_identities = skill_scope.identities_from_payload(
        candidate_payload, root=root, home=home
    )
    candidate_identity = candidate_identities[name]
    candidate_identity = skill_scope.SkillIdentity(
        **{**candidate_identity.__dict__, "source": current.source}
    )
    candidate_for_validation = dict(candidate_identities)
    candidate_for_validation[name] = candidate_identity
    issues = skill_scope.dependency_findings(candidate_for_validation)
    if target_scope == "public":
        issues.extend(skill_scope.public_portability_findings(candidate_identity))
    if issues:
        raise SkillGovernanceError(issues[0].message)

    result = {
        "status": "dry_run" if dry_run or not allow_write else "ready",
        "skill": name,
        "from": str(current.source),
        "to": str(destination),
        "scope": target_scope,
        "project": project,
        "changed": 0 if dry_run or not allow_write else 1,
    }
    if dry_run or not allow_write:
        return result

    registry_path = root / "configs" / "skills.yaml"
    config_path = skill_registration_path(name, registry_path)
    original_registry = registry_path.read_text(encoding="utf-8")
    original_config = config_path.read_text(encoding="utf-8")
    try:
        target_config = destination / config_path.relative_to(current.source)
    except ValueError:
        target_config = config_path
    derived_paths = (
        root / "apps" / "agent" / "conf" / "skill-routing.yaml",
        root / "skills" / "index.json",
    )
    derived_snapshots = {
        path: path.read_bytes() if path.exists() else None for path in derived_paths
    }
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        current.source.rename(destination)
        updated = _replace_structure(
            original_config,
            name=name,
            scope=target_scope,
            project=project,
            dependencies=current.dependencies,
        )
        updated = _replace_workbench_binding_fields(
            updated,
            name=name,
            candidate=candidate,
        )
        _atomic_write(target_config, updated)
        if target_config != config_path:
            _atomic_write(registry_path, original_registry.replace(config_path.relative_to(root).as_posix(), target_config.relative_to(root).as_posix()))
        refreshed = skill_scope.load_identities(registry_path, root=root, home=home)
        validation = skill_scope.validate_identities(refreshed, root=root)
        if validation:
            raise SkillGovernanceError(validation[0].message)
        _refresh_generated_views(root)
        sync_projections(refreshed, root=root, home=home)
    except BaseException:
        if destination.exists() and not current.source.exists():
            current.source.parent.mkdir(parents=True, exist_ok=True)
            destination.rename(current.source)
        _atomic_write(config_path, original_config)
        if registry_path != config_path:
            _atomic_write(registry_path, original_registry)
        for path, snapshot in derived_snapshots.items():
            if snapshot is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(snapshot)
        try:
            restored = skill_scope.load_identities(registry_path, root=root, home=home)
            sync_projections(restored, root=root, home=home)
        except Exception:
            pass
        raise
    return result


def set_dependencies(
    name: str,
    dependencies: tuple[str, ...],
    *,
    root: Path = ROOT,
    home: Path | None = None,
    allow_write: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Replace one Skill's declared dependencies after full Scope validation."""

    if len(set(dependencies)) != len(dependencies):
        raise SkillGovernanceError("dependencies must not contain duplicates")
    payload = skill_scope.load_payload(root / "configs" / "skills.yaml")
    identities = skill_scope.identities_from_payload(payload, root=root, home=home)
    current = identities.get(name)
    if current is None:
        raise SkillGovernanceError(f"Skill is not registered: {name}")
    if name in dependencies:
        raise SkillGovernanceError(f"Skill cannot depend on itself: {name}")
    candidate = skill_scope.SkillIdentity(
        **{**current.__dict__, "dependencies": dependencies}
    )
    candidate_identities = {**identities, name: candidate}
    issues = skill_scope.dependency_findings(candidate_identities)
    if issues:
        raise SkillGovernanceError(issues[0].message)
    changed = int(dependencies != current.dependencies)
    result = {
        "status": "dry_run" if dry_run or not allow_write else "ready",
        "skill": name,
        "dependencies": list(dependencies),
        "changed": changed if allow_write and not dry_run else 0,
    }
    if not changed or dry_run or not allow_write:
        return result

    registry_path = root / "configs" / "skills.yaml"
    config_path = skill_registration_path(name, registry_path)
    original_config = config_path.read_text(encoding="utf-8")
    derived_paths = (
        root / "apps" / "agent" / "conf" / "skill-routing.yaml",
        root / "skills" / "index.json",
    )
    derived_snapshots = {
        path: path.read_bytes() if path.exists() else None for path in derived_paths
    }
    try:
        updated = _replace_structure(
            original_config,
            name=name,
            scope=current.scope,
            project=current.project,
            dependencies=dependencies,
        )
        _atomic_write(config_path, updated)
        refreshed = skill_scope.load_identities(registry_path, root=root, home=home)
        validation = skill_scope.validate_identities(refreshed, root=root)
        if validation:
            raise SkillGovernanceError(validation[0].message)
        _refresh_generated_views(root)
    except BaseException:
        _atomic_write(config_path, original_config)
        for path, snapshot in derived_snapshots.items():
            if snapshot is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(snapshot)
        raise
    return result


def _print(payload: Mapping[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return
    print(f"status={payload.get('status', 'unknown')}")
    for key in ("skill_count", "changed", "receipt_id"):
        if key in payload:
            print(f"{key}={payload[key]}")
    for item in payload.get("findings", []):
        print(f"{item.get('status', item.get('code', 'issue'))}: {item.get('skill', '*')}: {item.get('message')}")
    for item in payload.get("projection_findings", []):
        print(f"{item['status']}: {item['skill']}: {item['message']}")


def main(argv: list[str] | None = None) -> int:
    args_list = list(argv if argv is not None else os.sys.argv[1:])
    if args_list and args_list[0] == "create":
        from apps.agent import scaffold_skill

        return scaffold_skill.main(args_list[1:])

    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate_parser = subparsers.add_parser("validate")
    validate_parser.add_argument("--json", action="store_true")
    doctor_parser = subparsers.add_parser("doctor")
    doctor_parser.add_argument(
        "--surface",
        action="append",
        default=[],
        help="additional exact Public Host surface: <host>=<absolute-skills-directory>",
    )
    doctor_parser.add_argument("--json", action="store_true")
    inspect_parser = subparsers.add_parser("inspect")
    inspect_parser.add_argument("--skill")
    inspect_parser.add_argument("--surface", action="append", default=[])
    inspect_parser.add_argument("--json", action="store_true")
    sync_parser = subparsers.add_parser("sync")
    mode = sync_parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    sync_parser.add_argument("--surface", action="append", default=[])
    sync_parser.add_argument("--json", action="store_true")
    relocate_parser = subparsers.add_parser("relocate-projections")
    relocate_parser.add_argument("--previous-root", required=True)
    relocate_parser.add_argument("--allow-write", action="store_true")
    relocate_parser.add_argument("--json", action="store_true")
    clean_parser = subparsers.add_parser("clean")
    clean_mode = clean_parser.add_mutually_exclusive_group()
    clean_mode.add_argument("--check", action="store_true")
    clean_mode.add_argument("--dry-run", action="store_true")
    clean_parser.add_argument("--surface", action="append", default=[])
    clean_parser.add_argument("--json", action="store_true")
    rollback_parser = subparsers.add_parser("rollback")
    rollback_parser.add_argument("--receipt", required=True)
    rollback_parser.add_argument("--allow-write", action="store_true")
    rollback_parser.add_argument("--dry-run", action="store_true")
    rollback_parser.add_argument("--surface", action="append", default=[])
    rollback_parser.add_argument("--json", action="store_true")
    move_parser = subparsers.add_parser("move")
    move_parser.add_argument("--skill", required=True)
    move_parser.add_argument("--scope", required=True, choices=sorted(skill_scope.STRUCTURE_SCOPES))
    move_parser.add_argument("--project")
    move_parser.add_argument("--allow-write", action="store_true")
    move_parser.add_argument("--dry-run", action="store_true")
    move_parser.add_argument("--json", action="store_true")
    dependencies_parser = subparsers.add_parser("set-dependencies")
    dependencies_parser.add_argument("--skill", required=True)
    dependencies_parser.add_argument(
        "--dependency",
        action="append",
        default=[],
        help="replace the dependency set; repeat for multiple dependencies",
    )
    dependencies_parser.add_argument("--allow-write", action="store_true")
    dependencies_parser.add_argument("--dry-run", action="store_true")
    dependencies_parser.add_argument("--json", action="store_true")
    args = parser.parse_args(args_list)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-create-skill", args)

    try:
        additional_surfaces = tuple(
            _parse_additional_surface(value)
            for value in getattr(args, "surface", [])
        )
        if args.command == "relocate-projections":
            payload = relocate_projection_metadata(
                skill_scope.load_identities(), previous_root=Path(args.previous_root),
                allow_write=args.allow_write,
            )
        elif args.command == "clean":
            payload = clean_global_projections(
                check=args.check,
                dry_run=args.dry_run,
                additional_surfaces=additional_surfaces,
            )
        elif args.command == "rollback":
            payload = rollback_projection_receipt(
                _load_receipt_file(Path(args.receipt).expanduser()),
                additional_surfaces=additional_surfaces,
                allow_write=args.allow_write,
                dry_run=args.dry_run,
            )
        elif args.command == "move":
            payload = move_scope(
                args.skill,
                args.scope,
                project=args.project,
                allow_write=args.allow_write,
                dry_run=args.dry_run,
            )
        elif args.command == "set-dependencies":
            payload = set_dependencies(
                args.skill,
                tuple(args.dependency),
                allow_write=args.allow_write,
                dry_run=args.dry_run,
            )
        else:
            identities = skill_scope.load_identities()
            if args.command == "validate":
                payload = validate_workspace(identities)
            elif args.command == "doctor":
                payload = doctor_workspace(
                    identities,
                    additional_surfaces=additional_surfaces,
                )
            elif args.command == "inspect":
                selected = (
                    {args.skill: identities[args.skill]}
                    if args.skill in identities
                    else identities
                    if not args.skill
                    else None
                )
                if selected is None:
                    raise SkillGovernanceError(f"Skill is not registered: {args.skill}")
                records = [
                    inspect_skill(
                        item,
                        identities,
                        additional_surfaces=additional_surfaces,
                    )
                    for item in sorted(selected.values(), key=lambda value: value.name)
                ]
                payload = {"status": "pass", "count": len(records), "skills": records}
            else:
                payload = sync_projections(
                    identities,
                    check=args.check,
                    dry_run=args.dry_run,
                    additional_surfaces=additional_surfaces,
                )
        _print(payload, as_json=bool(getattr(args, "json", False)))
        return 0 if payload.get("status") in {"pass", "ready", "dry_run"} else 1
    except (SkillGovernanceError, skill_scope.SkillScopeError, KeyError) as exc:
        payload = {"status": "fail", "error": str(exc)}
        _print(payload, as_json=bool(getattr(args, "json", False)))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
