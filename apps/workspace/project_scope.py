"""Project scope routing for shared workbench skills."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace import skill_access
from apps.workspace.yaml_lite import load_yaml as load_yaml_lite
from apps.workspace.paths import WB_ROOT, display_path as _display_path, resolve_wb_path, wb_model_cache_root

try:
    import yaml
except ImportError:  # pragma: no cover - validate.sh runs with PyYAML installed.
    yaml = None  # type: ignore[assignment]


ROOT = WB_ROOT
PROJECTS_CONFIG = ROOT / "configs" / "projects"
PROJECT_ENV = "WB_PROJECT"
PROJECT_SOURCE_ENV = "WB_PROJECT_SOURCE"
LEARNING_DOCS_ROOT = ROOT / "documents" / "learning"
INSIGHTS_DOCS_ROOT = ROOT / "documents" / "insights"
WB_LEARNING_RUNS_ROOT = ROOT / "runs" / "global" / "wb-learning"

PROJECT_PATH_KEYS = (
    "memory",
    "rules",
    "documents",
    "knowledge",
    "media_inbox",
    "media_store",
    "runs",
    "knowledge_runs",
    "outputs",
)
REPO_ROOT_PROJECT_PATH_KEYS = {
    "runs",
    "knowledge_runs",
    "outputs",
}
DEFAULT_PROJECT_PATHS = {
    "memory": "memory",
    "rules": "rules",
    "documents": "documents",
    "knowledge": "knowledge",
    "media_inbox": "knowledge/inbox",
    "media_store": "knowledge/domains",
    "outputs": "outputs",
}


class ProjectScopeError(ValueError):
    """Project scope cannot be resolved or is invalid."""


@dataclass(frozen=True)
class KnowledgeReference:
    path: Path
    domain: str
    provider: str


@dataclass(frozen=True)
class ProjectScope:
    id: str
    title: str
    root: Path
    config_path: Path
    paths: dict[str, Path]
    knowledge_references: tuple[KnowledgeReference, ...]

    def path(self, key: str) -> Path:
        try:
            return self.paths[key]
        except KeyError as exc:
            raise ProjectScopeError(f"project {self.id}: missing path bucket: {key}") from exc

    @property
    def memory_root(self) -> Path:
        return self.path("memory")

    @property
    def rules_root(self) -> Path:
        return self.path("rules")

    @property
    def documents_root(self) -> Path:
        return self.path("documents")

    @property
    def insights_root(self) -> Path:
        return self.path("documents") / "insights"

    @property
    def knowledge_root(self) -> Path:
        return self.path("knowledge")

    @property
    def kb_root(self) -> Path:
        return self.knowledge_root

    @property
    def media_inbox(self) -> Path:
        return self.path("media_inbox")

    @property
    def media_store(self) -> Path:
        return self.path("media_store")

    @property
    def learning_root(self) -> Path:
        return self.learning_docs_root

    @property
    def learning_events_root(self) -> Path:
        return WB_LEARNING_RUNS_ROOT

    @property
    def learning_docs_root(self) -> Path:
        return self.path("documents") / "learning"

    @property
    def research_docs_root(self) -> Path:
        return self.path("documents") / "research"

    @property
    def training_docs_root(self) -> Path:
        return self.path("documents") / "training"

    @property
    def source_pack_root(self) -> Path:
        return self.learning_docs_root

    @property
    def project_capability_root(self) -> Path:
        return self.learning_docs_root

    @property
    def runs_root(self) -> Path:
        return self.path("runs")

    @property
    def knowledge_runs_root(self) -> Path:
        return self.path("knowledge_runs")

    @property
    def wb_learning_runs_root(self) -> Path:
        return WB_LEARNING_RUNS_ROOT

    @property
    def outputs_root(self) -> Path:
        return self.path("outputs")


@dataclass(frozen=True)
class ProjectResolutionCandidate:
    source: str
    project_id: str
    trusted: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source": self.source,
            "project_id": self.project_id,
            "trusted": self.trusted,
        }
        if self.detail:
            payload["detail"] = self.detail
        return payload


@dataclass(frozen=True)
class ProjectResolution:
    project_id: str | None
    source: str | None
    trusted: bool
    shadowed_sources: tuple[ProjectResolutionCandidate, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "project_id": self.project_id,
            "source": self.source,
            "trusted": self.trusted,
        }
        if self.shadowed_sources:
            payload["shadowed_sources"] = [item.as_dict() for item in self.shadowed_sources]
        return payload


@dataclass(frozen=True)
class SkillScope:
    skill: str
    path: Path
    allowed_projects: tuple[str, ...]
    read_targets: dict[str, Path]
    write_targets: dict[str, Path]


def agent_path(value: str | Path) -> Path:
    return resolve_wb_path(value)


def display_path(path: Path) -> str:
    return _display_path(path)


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) if yaml is not None else load_yaml_lite(path)
        payload = payload or {}
    except FileNotFoundError as exc:
        raise ProjectScopeError(f"missing YAML file: {display_path(path)}") from exc
    except Exception as exc:  # noqa: BLE001 - PyYAML exposes several parser exception classes.
        raise ProjectScopeError(f"invalid YAML file: {display_path(path)}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProjectScopeError(f"YAML root must be object: {display_path(path)}")
    return payload


def _required_str(raw: dict[str, Any], key: str, *, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ProjectScopeError(f"{context}: missing {key}")
    return value.strip()


def _resolve_under(base: Path, value: str | Path, *, context: str) -> Path:
    raw = Path(os.path.expandvars(str(value))).expanduser()
    if raw.is_absolute():
        raise ProjectScopeError(f"{context}: path must be relative, got absolute path")
    if any(part == ".." for part in raw.parts):
        raise ProjectScopeError(f"{context}: path must not contain '..'")
    root = base.resolve(strict=False)
    path = (base / raw).resolve(strict=False)
    if path != root and root not in path.parents:
        raise ProjectScopeError(f"{context}: path escapes configured root: {value}")
    return path


def _project_config_paths() -> list[Path]:
    paths = sorted(PROJECTS_CONFIG.glob("*.yaml"))
    if not paths:
        raise ProjectScopeError(f"project config directory is empty: {display_path(PROJECTS_CONFIG)}")
    return paths


def active_project_id() -> str | None:
    value = os.environ.get(PROJECT_ENV, "").strip()
    return value or None


def active_project_source() -> str | None:
    value = os.environ.get(PROJECT_SOURCE_ENV, "").strip()
    return value or None


def _dotenv_value(key: str, *, path: Path | None = None) -> str | None:
    env_path = path or (ROOT / ".env")
    try:
        lines = env_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        name, sep, value = stripped.partition("=")
        if not sep or name.strip() != key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            return value[1:-1].strip() or None
        for marker in (" #", "\t#"):
            index = value.find(marker)
            if index >= 0:
                value = value[:index].rstrip()
        return value or None
    return None


def dotenv_value(key: str, *, path: Path | None = None) -> str | None:
    return _dotenv_value(key, path=path)


def dotenv_project_id() -> str | None:
    return dotenv_value(PROJECT_ENV)


def _reference_items(project_id: str, refs: Any, *, base: Path, repo_root: Path) -> tuple[KnowledgeReference, ...]:
    if refs is None:
        refs = []
    if not isinstance(refs, list):
        raise ProjectScopeError(f"project {project_id}: knowledge_references must be a list")
    out: list[KnowledgeReference] = []
    for index, item in enumerate(refs):
        context = f"project {project_id}.knowledge_references[{index}]"
        if not isinstance(item, dict):
            raise ProjectScopeError(f"{context}: item must be an object")
        scope = str(item.get("scope") or "project").strip()
        if scope not in {"project", "repo"}:
            raise ProjectScopeError(f"{context}.scope must be project or repo")
        reference_base = repo_root if scope == "repo" else base
        out.append(
            KnowledgeReference(
                path=_resolve_under(reference_base, _required_str(item, "path", context=context), context=f"{context}.path"),
                domain=str(item.get("domain") or project_id),
                provider=str(item.get("provider") or project_id),
            )
        )
    return tuple(out)


def project_from_config(config_path: Path, repo_root: Path) -> ProjectScope:
    config = _load_yaml(config_path)
    project_id = config_path.stem
    title = _required_str(config, "title", context=display_path(config_path))
    domain = _required_str(config, "domain", context=display_path(config_path))
    if "root" in config:
        raise ProjectScopeError(
            f"{display_path(config_path)}: root is derived from project id and must not be configured"
        )
    root = repo_root if project_id == "global" else _resolve_under(
        repo_root,
        project_id,
        context=f"project {project_id}.root",
    )
    paths_raw = config.get("paths", {})
    if not isinstance(paths_raw, dict):
        raise ProjectScopeError(f"{display_path(config_path)}: paths must be an object")
    unknown_paths = sorted(set(paths_raw) - set(PROJECT_PATH_KEYS))
    if unknown_paths:
        raise ProjectScopeError(
            f"{display_path(config_path)}: unknown paths: {', '.join(unknown_paths)}"
        )

    paths: dict[str, Path] = {}
    for key in PROJECT_PATH_KEYS:
        if key == "runs":
            default = f"runs/{project_id}"
        elif key == "knowledge_runs":
            default = f"runs/{project_id}/knowledge"
        elif key == "outputs":
            default = f"outputs/{project_id}"
        else:
            default = DEFAULT_PROJECT_PATHS[key]
        value = paths_raw.get(key, default)
        if not isinstance(value, str) or not value.strip():
            raise ProjectScopeError(f"{display_path(config_path)}: paths.{key} must be a non-empty string")
        base = repo_root if key in REPO_ROOT_PROJECT_PATH_KEYS else root
        paths[key] = _resolve_under(base, value, context=f"{project_id}.paths.{key}")

    refs = config.get("knowledge_references")
    if refs is None:
        refs = [
            {"path": "documents", "domain": domain, "provider": project_id},
            {"path": "memory", "domain": domain, "provider": project_id},
            {"path": "rules", "domain": domain, "provider": project_id},
            {
                "scope": "project",
                "path": "documents/learning",
                "domain": domain,
                "provider": "sn-learning",
            },
        ]
    return ProjectScope(
        id=project_id,
        title=title,
        root=root,
        config_path=config_path,
        paths=paths,
        knowledge_references=_reference_items(project_id, refs, base=root, repo_root=repo_root),
    )


def projects() -> dict[str, ProjectScope]:
    seen: dict[str, ProjectScope] = {}
    for config_path in _project_config_paths():
        item = project_from_config(config_path, ROOT)
        if item.id in seen:
            raise ProjectScopeError(f"duplicate project id: {item.id}")
        seen[item.id] = item
    return seen


def project_ids() -> list[str]:
    return sorted(projects())


def get_project(project_id: str) -> ProjectScope:
    normalized = project_id.strip()
    items = projects()
    if normalized not in items:
        raise ProjectScopeError(f"unknown project: {project_id}")
    return items[normalized]


def skill_scope_path(skill: str) -> Path:
    """兼容旧 API；所有 skill 都指向同一份集中配置。"""
    try:
        skill_access.policy(skill)
    except skill_access.SkillAccessError as exc:
        raise ProjectScopeError(str(exc)) from exc
    return skill_access.CONFIG


def skill_allowed_projects(skill: str) -> tuple[str, ...] | None:
    try:
        policy = skill_access.policy(skill)
    except skill_access.SkillAccessError as exc:
        raise ProjectScopeError(str(exc)) from exc
    unknown = sorted(set(policy.projects) - set(project_ids()))
    if unknown:
        raise ProjectScopeError(
            f"skill {skill} contains unknown project(s): {', '.join(unknown)}"
        )
    return policy.projects or None


def load_skill_scope(project_id: str, skill: str) -> SkillScope:
    project = get_project(project_id)
    try:
        policy = skill_access.policy(skill)
        operation = policy.operation()
    except skill_access.SkillAccessError as exc:
        raise ProjectScopeError(str(exc)) from exc
    allowed_projects = skill_allowed_projects(skill)
    if allowed_projects and project.id not in allowed_projects:
        raise ProjectScopeError(
            f"skill {skill} is not allowed for project {project.id}; "
            f"projects={','.join(allowed_projects)}"
        )
    try:
        read_targets = {
            name: skill_access.resolve_template(template, project_id=project.id)
            for name, template in operation.read_path.items()
        }
        write_targets = {
            name: skill_access.resolve_template(template, project_id=project.id)
            for name, template in operation.write_path.items()
        }
    except skill_access.SkillAccessError as exc:
        raise ProjectScopeError(str(exc)) from exc
    return SkillScope(
        skill=skill,
        path=skill_access.CONFIG,
        allowed_projects=allowed_projects or (),
        read_targets=read_targets,
        write_targets=write_targets,
    )


def skill_targets(project_id: str, skill: str, *, access: str = "write") -> dict[str, Path]:
    scope = load_skill_scope(project_id, skill)
    if access == "read":
        return scope.read_targets
    if access == "write":
        return scope.write_targets
    raise ProjectScopeError(f"access must be read or write: {access}")


def resolve_skill_target(project_id: str, skill: str, target: str, *, access: str = "write") -> Path:
    targets = skill_targets(project_id, skill, access=access)
    if target not in targets:
        raise ProjectScopeError(f"skill {skill}: unknown {access} target: {target}")
    return targets[target]


def scoped_skill_names() -> list[str]:
    try:
        return sorted(skill_access.policies())
    except skill_access.SkillAccessError as exc:
        raise ProjectScopeError(str(exc)) from exc


def infer_project_from_path(path: str | Path) -> str | None:
    resolved = agent_path(path)
    matches: list[tuple[int, str]] = []
    for project in projects().values():
        roots = [project.root, *project.paths.values()]
        for root in roots:
            if resolved.is_relative_to(root):
                matches.append((len(root.parts), project.id))
    if not matches:
        return None
    matches.sort(reverse=True)
    best = matches[0][1]
    if len({item[1] for item in matches if item[0] == matches[0][0]}) > 1:
        return None
    return best


def _validate_resolved_project(value: str, *, source: str, allow_all: bool) -> str:
    if value == "all":
        if allow_all and source == "explicit":
            return value
        raise ProjectScopeError(f"{source} project=all is not allowed; use explicit --project all for read-only aggregate commands")
    get_project(value)
    return value


def project_resolution_candidate(
    source: str,
    value: str | None,
    *,
    trusted: bool,
    detail: str = "",
) -> ProjectResolutionCandidate | None:
    project_id = (value or "").strip()
    if not project_id:
        return None
    return ProjectResolutionCandidate(source=source, project_id=project_id, trusted=trusted, detail=detail)


def path_project_candidate(
    *,
    input_paths: list[str | Path] | None = None,
    use_cwd: bool = True,
) -> ProjectResolutionCandidate | None:
    paths_to_check: list[str | Path] = list(input_paths or [])
    cwd_used = False
    if use_cwd:
        paths_to_check.append(Path.cwd())
        cwd_used = True
    inferred = {infer_project_from_path(path) for path in paths_to_check}
    inferred.discard(None)
    if len(inferred) == 1:
        source = "cwd" if cwd_used and len(paths_to_check) == 1 else "path"
        detail = ", ".join(display_path(agent_path(path)) for path in paths_to_check)
        return project_resolution_candidate(source, next(iter(inferred)), trusted=True, detail=detail)
    if len(inferred) > 1:
        raise ProjectScopeError(f"multiple projects inferred from paths: {', '.join(sorted(inferred))}")
    return None


def project_context_candidates(
    *,
    producer_project: str | None = None,
    use_process_env: bool = True,
    use_dotenv: bool = True,
) -> tuple[ProjectResolutionCandidate, ...]:
    candidates: list[ProjectResolutionCandidate] = []
    producer = project_resolution_candidate("producer_context", producer_project, trusted=False)
    if producer:
        candidates.append(producer)
    active_source = active_project_source()
    process_source = f"active.{active_source}" if active_source else f"process_env.{PROJECT_ENV}"
    process_trusted = active_source in {"explicit", "manager.default_project_id", "cwd", "path", f"root_dotenv.{PROJECT_ENV}"}
    process_env = project_resolution_candidate(process_source, active_project_id(), trusted=process_trusted)
    if use_process_env and process_env:
        candidates.append(process_env)
    dotenv = project_resolution_candidate(
        f"root_dotenv.{PROJECT_ENV}",
        dotenv_project_id(),
        trusted=True,
        detail=display_path(ROOT / ".env"),
    )
    if use_dotenv and dotenv:
        candidates.append(dotenv)
    return tuple(candidates)


def select_project_resolution(
    candidates: list[ProjectResolutionCandidate | None] | tuple[ProjectResolutionCandidate | None, ...],
    *,
    allow_all: bool = False,
    require: bool = False,
    require_message: str | None = None,
) -> ProjectResolution:
    clean_candidates = tuple(item for item in candidates if item is not None)
    if clean_candidates:
        selected = clean_candidates[0]
        project_id = _validate_resolved_project(selected.project_id, source=selected.source, allow_all=allow_all)
        shadowed = tuple(item for item in clean_candidates[1:] if item.project_id != project_id)
        return ProjectResolution(
            project_id=project_id,
            source=selected.source,
            trusted=selected.trusted,
            shadowed_sources=shadowed,
        )
    if require:
        raise ProjectScopeError(require_message or f"project is required; use --project one of: {', '.join(project_ids())}")
    return ProjectResolution(project_id=None, source=None, trusted=False)


def resolve_project_detail(
    explicit: str | None = None,
    *,
    allow_all: bool = False,
    input_paths: list[str | Path] | None = None,
    require: bool = False,
    use_cwd: bool = True,
    producer_project: str | None = None,
    use_process_env: bool = True,
    use_dotenv: bool = True,
) -> ProjectResolution:
    raw = (explicit or "").strip()
    candidates: list[ProjectResolutionCandidate | None] = []
    if raw:
        candidates.append(project_resolution_candidate("explicit", raw, trusted=True))
    else:
        candidates.append(path_project_candidate(input_paths=input_paths, use_cwd=use_cwd))
        candidates.extend(
            project_context_candidates(
                producer_project=producer_project,
                use_process_env=use_process_env,
                use_dotenv=use_dotenv,
            )
        )
    return select_project_resolution(candidates, allow_all=allow_all, require=require)


def resolve_project(
    explicit: str | None = None,
    *,
    allow_all: bool = False,
    input_paths: list[str | Path] | None = None,
    require: bool = False,
    use_cwd: bool = True,
    producer_project: str | None = None,
    use_process_env: bool = True,
    use_dotenv: bool = True,
) -> str | None:
    return resolve_project_detail(
        explicit,
        allow_all=allow_all,
        input_paths=input_paths,
        require=require,
        use_cwd=use_cwd,
        producer_project=producer_project,
        use_process_env=use_process_env,
        use_dotenv=use_dotenv,
    ).project_id


def set_active_project(project_id: str, *, source: str = "active") -> ProjectScope:
    project = get_project(project_id)
    os.environ[PROJECT_ENV] = project.id
    os.environ[PROJECT_SOURCE_ENV] = source
    return project


def _target_or(project: ProjectScope, skill: str, target: str, default: Path) -> Path:
    try:
        return resolve_skill_target(project.id, skill, target, access="write")
    except ProjectScopeError:
        return default


def knowledge_env(project: ProjectScope) -> dict[str, str]:
    skill = "sn-knowledge"
    knowledge_root = _target_or(project, skill, "knowledge_root", project.knowledge_root)
    runs = _target_or(project, skill, "runs", project.knowledge_runs_root)
    processed = _target_or(project, skill, "processed", runs / "processed")
    manifests = _target_or(project, skill, "manifests", runs / "manifests")
    vector = _target_or(project, skill, "vector", knowledge_root / "index" / "vector")
    media_inbox = _target_or(project, skill, "media_inbox", project.media_inbox)
    media_store = _target_or(project, skill, "media_store", project.media_store)
    logs = _target_or(project, skill, "logs", runs / "logs")
    tmp = _target_or(project, skill, "tmp", runs / "tmp")
    cache = wb_model_cache_root()
    return {
        PROJECT_ENV: project.id,
        "KNOWLEDGE_RUNTIME_ROOT": display_path(knowledge_root),
        "KNOWLEDGE_RUNTIME_KB_ROOT": display_path(knowledge_root),
        "KNOWLEDGE_RUNTIME_PROCESSED_ROOT": display_path(processed),
        "KNOWLEDGE_RUNTIME_MANIFESTS_ROOT": display_path(manifests),
        "KNOWLEDGE_RUNTIME_VECTOR_DIR": display_path(vector),
        "KNOWLEDGE_RUNTIME_MEDIA_INBOX": display_path(media_inbox),
        "KNOWLEDGE_RUNTIME_MEDIA_STORE": display_path(media_store),
        "KNOWLEDGE_RUNTIME_RUNS_ROOT": display_path(runs),
        "KNOWLEDGE_RUNTIME_LOG_DIR": display_path(logs),
        "KNOWLEDGE_RUNTIME_TMP_DIR": display_path(tmp),
        "KNOWLEDGE_RUNTIME_CACHE_DIR": display_path(cache),
    }


def apply_knowledge_env(project_id: str, *, source: str = "active") -> ProjectScope:
    project = set_active_project(project_id, source=source)
    os.environ.update(knowledge_env(project))
    return project


def _project_row(project: ProjectScope) -> dict[str, Any]:
    return {
        "id": project.id,
        "title": project.title,
        "root": display_path(project.root),
        "config": display_path(project.config_path),
        "documents_root": display_path(project.documents_root),
        "knowledge_root": display_path(project.knowledge_root),
        "kb_root": display_path(project.kb_root),
        "learning_docs_root": display_path(project.learning_docs_root),
        "runs_root": display_path(project.runs_root),
        "outputs_root": display_path(project.outputs_root),
        "paths": {name: display_path(path) for name, path in sorted(project.paths.items())},
        "knowledge_references": [
            {"path": display_path(item.path), "domain": item.domain, "provider": item.provider}
            for item in project.knowledge_references
        ],
        "exists": {name: path.exists() for name, path in sorted({"root": project.root, **project.paths}.items())},
    }


def doctor_payload(*, strict: bool = False) -> dict[str, Any]:
    items = projects()
    project_rows: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    dotenv_project = dotenv_project_id()
    if dotenv_project:
        try:
            get_project(dotenv_project)
        except ProjectScopeError as exc:
            errors.append(f"{display_path(ROOT / '.env')}: invalid {PROJECT_ENV}: {exc}")
    try:
        current_resolution = resolve_project_detail().as_dict()
    except ProjectScopeError as exc:
        current_resolution = {"project_id": None, "source": None, "trusted": False, "error": str(exc)}
        errors.append(f"current project resolution failed: {exc}")
    for project in items.values():
        row = _project_row(project)
        project_rows.append(row)

    access_rows: list[dict[str, Any]] = []
    for skill in scoped_skill_names():
        try:
            allowed_projects = skill_allowed_projects(skill)
        except ProjectScopeError as exc:
            errors.append(f"{skill}: {exc}")
            allowed_projects = ()
        row = {
            "skill": skill,
            "config": display_path(skill_scope_path(skill)),
            "allowed_projects": list(allowed_projects) if allowed_projects is not None else None,
            "projects": {},
        }
        checked_projects = allowed_projects if allowed_projects is not None else tuple(items)
        for project_id in checked_projects:
            try:
                scope = load_skill_scope(project_id, skill)
            except ProjectScopeError as exc:
                errors.append(f"{project_id}/{skill}: {exc}")
                continue
            row["projects"][project_id] = {
                "read_path": {name: display_path(path) for name, path in sorted(scope.read_targets.items())},
                "write_path": {name: display_path(path) for name, path in sorted(scope.write_targets.items())},
            }
        if allowed_projects is not None:
            for denied_project in sorted(set(items) - set(allowed_projects)):
                try:
                    load_skill_scope(denied_project, skill)
                except ProjectScopeError:
                    continue
                errors.append(f"{denied_project}/{skill}: project allowlist was not enforced")
        access_rows.append(row)

    return {
        "ok": not errors and (not strict or not warnings),
        "registry": display_path(PROJECTS_CONFIG),
        "schema_version": 1,
        "strict": strict,
        "project_env": PROJECT_ENV,
        "active_project": active_project_id(),
        "active_project_source": active_project_source() or (f"process_env.{PROJECT_ENV}" if active_project_id() else None),
        "dotenv_project": dotenv_project,
        "dotenv_project_source": f"root_dotenv.{PROJECT_ENV}" if dotenv_project else None,
        "current_resolution": current_resolution,
        "project_count": len(items),
        "projects": project_rows,
        "skill_access_count": len(access_rows),
        "skill_access": access_rows,
        "warnings": warnings,
        "errors": errors,
    }


def _cmd_doctor(args: argparse.Namespace) -> int:
    payload = doctor_payload(strict=args.strict)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"projects: {payload['project_count']}")
        print(f"{payload['project_env']}: {payload['active_project'] or '(unset)'} source={payload['active_project_source'] or '(none)'}")
        print(f".env {payload['project_env']}: {payload['dotenv_project'] or '(unset)'}")
        resolution = payload["current_resolution"]
        print(f"current project: {resolution['project_id'] or '(unresolved)'} source={resolution['source'] or '(none)'}")
        for item in payload["projects"]:
            print(f"- {item['id']}: root={item['root']} kb={item['kb_root']} learning={item['learning_docs_root']}")
        print(f"configured skill access: {payload['skill_access_count']}")
        if payload["errors"]:
            print("errors:")
            for error in payload["errors"]:
                print(f"- {error}")
        if payload["warnings"]:
            print("warnings:")
            for warning in payload["warnings"]:
                print(f"- {warning}")
        if args.strict and payload["warnings"] and not payload["errors"]:
            print(f"strict mode found {len(payload['warnings'])} warning(s)")
    return 0 if payload["ok"] else 1


def _cmd_resolve(args: argparse.Namespace) -> int:
    try:
        resolution = resolve_project_detail(args.project, allow_all=args.allow_all, require=args.require)
        resolved = resolution.project_id
        payload: dict[str, Any] = resolution.as_dict()
        if resolved and resolved != "all":
            project = get_project(resolved)
            payload["root"] = display_path(project.root)
            if args.skill and args.target:
                payload["target"] = display_path(resolve_skill_target(resolved, args.skill, args.target, access=args.access))
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(resolved or "")
        return 0
    except ProjectScopeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect project scope routing for shared workbench skills.")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="Validate project registry and centralized skill access.")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--strict", action="store_true", help="treat warnings as failures")
    doctor.set_defaults(func=_cmd_doctor)

    resolve = sub.add_parser("resolve", help="Resolve the effective project or skill target.")
    resolve.add_argument("--project")
    resolve.add_argument("--allow-all", action="store_true")
    resolve.add_argument("--require", action="store_true")
    resolve.add_argument("--skill")
    resolve.add_argument("--target")
    resolve.add_argument("--access", choices=["read", "write"], default="write")
    resolve.add_argument("--json", action="store_true")
    resolve.set_defaults(func=_cmd_resolve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
