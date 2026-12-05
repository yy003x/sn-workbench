from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace.config_layers import ConfigSource
from apps.workspace.config_store import load_config
from apps.workspace.paths import WB_ROOT
from apps.workspace.workspace_paths import resolve_workspace_dir


AGENT_ROOT = WB_ROOT
APP_DIR = AGENT_ROOT / "apps" / "schedule"
CONF_DIR = APP_DIR / "conf"
GLOBAL_CONFIG_PATH = AGENT_ROOT / "configs" / "schedule.yaml"
BINDINGS_PATH = CONF_DIR / "task-bindings.json"
LABEL_PREFIX = "com.yang.ai-workbench.scheduler."


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(AGENT_ROOT))
    except ValueError:
        return str(path)


def resolve_agent_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else AGENT_ROOT / path


def _source(layer: str, path: Path) -> ConfigSource:
    return ConfigSource(
        layer=layer,
        path=display_path(path),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def _jobs(value: object, *, path: Path) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"schedule jobs must be an array of objects: {display_path(path)}")
    return [dict(item) for item in value]


def _load_bindings(path: Path) -> dict[str, dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"schedule task bindings not found: {display_path(path)}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid schedule task bindings {display_path(path)}: {exc}") from exc
    if not isinstance(payload, dict) or any(
        not isinstance(key, str) or not isinstance(value, dict)
        for key, value in payload.items()
    ):
        raise ValueError(f"schedule task bindings must be an object map: {display_path(path)}")
    return {str(key): dict(value) for key, value in payload.items()}


def _scheduler_enabled(value: object, *, path: Path) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"schedule enabled must be boolean: {display_path(path)}")
    return value


def _active_projects(value: object, *, path: Path) -> tuple[str, ...]:
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise ValueError(
            "schedule enabled_projects must be an array of non-empty project ids: "
            f"{display_path(path)}"
        )
    return tuple(item.strip() for item in value)


@dataclass(frozen=True)
class SchedulerConfig:
    jobs_path: Path
    job_sources: tuple[ConfigSource, ...]
    bindings_path: Path
    binding_source: ConfigSource
    schema_path: Path
    template_path: Path
    jobs: list[dict[str, Any]]
    bindings: dict[str, dict[str, Any]]
    enabled: bool
    active_projects: tuple[str, ...]
    active_projects_source: str

    @classmethod
    def load(cls) -> "SchedulerConfig":
        global_config = load_config("schedule", include_local=False)
        unexpected_global = sorted(
            set(global_config.data) - {"enabled", "enabled_projects", "jobs"}
        )
        if unexpected_global:
            raise ValueError(
                f"{display_path(GLOBAL_CONFIG_PATH)}: unsupported field(s): {', '.join(unexpected_global)}"
            )

        jobs: list[dict[str, Any]] = []
        for raw in _jobs(global_config.data.get("jobs"), path=GLOBAL_CONFIG_PATH):
            jobs.append({**raw, "_source": display_path(GLOBAL_CONFIG_PATH)})

        sources = [
            _source("shared", path)
            for path in global_config.sources
        ]

        bindings = _load_bindings(BINDINGS_PATH)
        enabled = _scheduler_enabled(
            global_config.data.get("enabled"), path=GLOBAL_CONFIG_PATH
        )
        active_projects = _active_projects(
            global_config.data.get("enabled_projects"), path=GLOBAL_CONFIG_PATH
        )
        return cls(
            jobs_path=GLOBAL_CONFIG_PATH,
            job_sources=tuple(sources),
            bindings_path=BINDINGS_PATH,
            binding_source=_source("machine", BINDINGS_PATH),
            schema_path=CONF_DIR / "schema.json",
            template_path=CONF_DIR / "launchd.plist.template",
            jobs=jobs,
            bindings=bindings,
            enabled=enabled,
            active_projects=active_projects,
            active_projects_source=(
                f"{display_path(GLOBAL_CONFIG_PATH)}.enabled_projects"
            ),
        )

    @property
    def label_prefix(self) -> str:
        return LABEL_PREFIX

    @property
    def runs_root(self) -> Path:
        return resolve_workspace_dir("schedule").path

    @property
    def tmp_dir(self) -> Path:
        return self.runs_root / "state" / "current" / "tmp"

    @property
    def launch_agents_dir(self) -> Path:
        return Path("~/Library/LaunchAgents").expanduser()
