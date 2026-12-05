from __future__ import annotations

import os
import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from apps.workspace.sn_cli import resolve_sn_cli_binary

from .config import AGENT_ROOT, SchedulerConfig, display_path
from .launchd import launchctl_list
from .registry import (
    Job,
    active_project_ids,
    job_is_active,
    job_is_runnable,
    job_skip_reason,
    load_jobs,
    validate_jobs,
)


REMOVED_ENTRY_PATHS = [
    AGENT_ROOT / "launchd",
    AGENT_ROOT / "scripts" / "crond-jobs.json",
    AGENT_ROOT / "scripts" / "install-launchd-plists.sh",
]


def executable_diagnostics(job: Job) -> list[dict[str, Any]]:
    env = {**os.environ, **job.runtime_env}
    diagnostics: list[dict[str, Any]] = []
    names = list(job.required_executables)
    if job.model_stages and "sn-cli" not in names:
        names.append("sn-cli")
    for name in names:
        resolved = (
            resolve_sn_cli_binary(env=env)
            if name == "sn-cli"
            else shutil.which(name, path=env.get("PATH")) or name
        )
        path = Path(resolved).expanduser()
        available = (
            path.is_file() and os.access(path, os.X_OK)
            if path.is_absolute() or path.parent != Path(".")
            else shutil.which(resolved, path=env.get("PATH")) is not None
        )
        diagnostics.append(
            {
                "name": name,
                "resolved": str(path) if path.is_absolute() else resolved,
                "available": available,
            }
        )
    import apps.agent.model_dispatch as model_dispatch
    import apps.agent.skill_execution as skill_execution
    sn_cli = resolve_sn_cli_binary(env=env)
    for stage in job.model_stages:
        detail: dict[str, Any] = {"name": stage, "stage": stage, "resolved": None, "available": False, "dependency_kind": "model_profile"}
        try:
            execution = skill_execution.resolve_for_caller(stage, env={**env, "WB_MODEL_CALLER": "headless"})
            if not sn_cli or not shutil.which(sn_cli, path=env.get("PATH")):
                raise ValueError("sn-cli unavailable")
            if not execution.profile:
                raise ValueError("headless Stage has no profile")
            profile = model_dispatch.inspect_profile(sn_cli, execution.profile, env=env)
            detail.update(profile=execution.profile, profile_kind=profile["kind"], runner="sn_cli")
            if profile["kind"] == "cli":
                command = profile["command"]
                if not isinstance(command, str) or not command.strip():
                    raise ValueError("CLI profile is missing its executable command")
                resolved = shutil.which(command, path=env.get("PATH"))
                detail.update(executable=command, resolved=resolved)
                if not resolved:
                    raise ValueError("profile executable unavailable")
            checked = subprocess.run(
                [sn_cli, "--json", "profile", "check", execution.profile],
                env=env, text=True, capture_output=True, check=False, timeout=15,
            )
            checked_payload = json.loads(checked.stdout) if checked.returncode == 0 else None
            if not isinstance(checked_payload, dict) or checked_payload.get("ok") is not True:
                raise ValueError("profile check failed")
            detail["available"] = True
        except (ValueError, OSError, subprocess.TimeoutExpired, model_dispatch.DispatchError) as exc:
            detail["error"] = str(exc)
        diagnostics.append(detail)
    return diagnostics


def job_diagnostics(
    job: Job,
    config: SchedulerConfig,
    launchd_state: dict[str, dict[str, str | int | None]],
) -> dict[str, Any]:
    launchctl_label = launchd_state.get(job.label)
    loaded = launchctl_label is not None
    last_status = launchctl_label.get("last_status") if launchctl_label else None
    active = job_is_active(job, config)
    runnable = job_is_runnable(job, config)
    dependencies = executable_diagnostics(job)
    dependencies_available = all(item["available"] for item in dependencies)
    healthy = (not runnable and not loaded) or (
        runnable
        and loaded
        and last_status in (None, 0)
        and dependencies_available
    )
    return {
        "id": job.id,
        "name": job.name,
        "description": job.description,
        "project": job.project,
        "enabled": job.enabled,
        "status": job.status,
        "owner": job.owner,
        "scope": job.scope,
        "owner_project": job.owner_project,
        "active": active,
        "runnable": runnable,
        "label": job.label,
        "owner_app": job.owner_app,
        "task_type": job.task_type,
        "healthy": healthy,
        "dependencies": dependencies,
        "launchctl": {
            "loaded": loaded,
            "label": launchctl_label,
        },
        "paths": {
            "stdout": display_path(job.stdout_path),
            "stderr": display_path(job.stderr_path),
            "stdout_exists": job.stdout_path.exists(),
            "stderr_exists": job.stderr_path.exists(),
        },
    }


def runtime_dependency_errors(
    jobs: list[Job],
    config: SchedulerConfig,
) -> list[str]:
    errors: list[str] = []
    for job in jobs:
        if not job_is_runnable(job, config):
            continue
        for dependency in executable_diagnostics(job):
            if not dependency["available"]:
                errors.append(
                    f"{job.id}: required executable not found: "
                    f"{dependency['name']} (resolved={dependency['resolved']})"
                )
    return errors


def removed_entry_errors() -> list[str]:
    return [f"removed scheduler entry still exists: {display_path(path)}" for path in REMOVED_ENTRY_PATHS if path.exists()]


def launchd_health_findings(
    jobs: list[Job],
    config: SchedulerConfig,
    launchd_state: dict[str, dict[str, str | int | None]],
) -> tuple[list[str], list[str]]:
    """返回 (warnings, errors)。

    结构性失配(应加载未加载、应卸载仍加载)计入 errors,doctor 判失败;
    业务级 last launchd status 只计入 warnings——它是任务自身的暂态执行结果,
    若参与 ok 判定,doctor 会被 governance-review 等消费者在对自身旧状态的
    读取中自锁(warning → 硬失败 → 状态持续非零)。
    """
    warnings: list[str] = []
    errors: list[str] = []
    for job in jobs:
        loaded = launchd_state.get(job.label) is not None
        reason = job_skip_reason(job, config)
        if reason is not None:
            if loaded:
                errors.append(
                    f"{job.id}: {reason} job is loaded in launchd; run scheduler reconcile --apply"
                )
            continue
        launchctl_label = launchd_state.get(job.label)
        if launchctl_label is None:
            errors.append(f"{job.id}: enabled job is not loaded in launchd")
            continue
        last_status = launchctl_label.get("last_status")
        if last_status not in (None, 0):
            warnings.append(f"{job.id}: last launchd status is {last_status}")
    return warnings, errors


def run_doctor() -> dict[str, Any]:
    config = SchedulerConfig.load()
    errors, warnings = validate_jobs(config)
    errors.extend(removed_entry_errors())
    jobs = load_jobs(config)
    launchd_state = launchctl_list()
    active_projects_set: set[str] = set()
    try:
        active_projects_set = active_project_ids(config)
    except ValueError as exc:
        errors.append(str(exc))
    errors.extend(runtime_dependency_errors(jobs, config))
    launchd_warnings, launchd_errors = launchd_health_findings(
        jobs,
        config,
        launchd_state,
    )
    warnings.extend(launchd_warnings)
    errors.extend(launchd_errors)

    return {
        "ok": not errors,
        "app": "workbench-scheduler",
        "scheduler_enabled": config.enabled,
        "active_projects": sorted(active_projects_set),
        "active_projects_config": "enabled_projects",
        "active_projects_source": config.active_projects_source,
        "jobs_path": display_path(config.jobs_path),
        "job_sources": [source.as_dict() for source in config.job_sources],
        "bindings_path": display_path(config.bindings_path),
        "binding_source": config.binding_source.as_dict(),
        "schema_path": display_path(config.schema_path),
        "template_path": display_path(config.template_path),
        "launch_agents_dir": str(config.launch_agents_dir),
        "runs_root": display_path(config.runs_root),
        "job_count": len(jobs),
        "errors": errors,
        "warnings": warnings,
        "jobs": [
            job_diagnostics(job, config, launchd_state)
            for job in jobs
        ],
    }
