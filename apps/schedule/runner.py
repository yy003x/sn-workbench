"""Scheduler trigger adapter that delegates execution to apps.workspace.task."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import subprocess
import sys
from typing import Any
from zoneinfo import ZoneInfo

from apps.workspace.execution_grant import (
    authorize_execution_intent_owner,
    register_execution_intent,
)
from apps.workspace.route_envelope import execution_grant_ref
from apps.workspace.paths import WB_ROOT, agent_python_cmd
from apps.schedule.config import SchedulerConfig, display_path
from apps.schedule.registry import (
    Job,
    get_job,
    job_is_runnable,
    job_skip_reason,
    validate_jobs,
)


SCHEDULE_TIMEZONE = ZoneInfo("Asia/Shanghai")
WEEKDAY_BY_PYTHON = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# 需要签发 execution grant 的 job 白名单；owner skill 从 binding 派生
SCHEDULE_EXECUTION_GRANT_JOBS = {
    "weekly-governance-job",
    "weekly-learning-job",
}


def schedule_execution_grant(job: Job, scheduled_at: datetime) -> dict[str, Any] | None:
    if job.id not in SCHEDULE_EXECUTION_GRANT_JOBS:
        return None
    owner_skill = job.execution_owner
    if not job_is_runnable(job):
        return None
    grant_project_id = job.owner_project or "global"
    objective = ":".join(
        [
            "configured-schedule",
            job.id,
            scheduled_at.astimezone(SCHEDULE_TIMEZONE).isoformat(),
            grant_project_id,
            str(job.action.get("operation") or ""),
        ]
    )
    grant = {
        "schema_version": 1,
        "authorization_ref": execution_grant_ref(
            project_id=grant_project_id,
            objective=objective,
            risk_skills=[],
            source="configured-schedule",
        ),
        "source": "configured-schedule",
        "project_id": grant_project_id,
        "objective": objective,
        "scope_binding": "exact-enabled-schedule-and-canonical-contract",
        "risk_skills": [],
        "delegable": True,
    }
    register_execution_intent(grant)
    authorize_execution_intent_owner(grant, owner_skill)
    return grant


def latest_scheduled_at(job: Job, triggered_at: datetime | None = None) -> datetime:
    current = triggered_at or datetime.now(SCHEDULE_TIMEZONE)
    if current.tzinfo is None:
        current = current.replace(tzinfo=SCHEDULE_TIMEZONE)
    current = current.astimezone(SCHEDULE_TIMEZONE)
    schedule = job.schedule
    if schedule.get("type") != "calendar":
        return current
    entries = [item for item in schedule.get("entries", []) if isinstance(item, dict)]
    for days_back in range(0, 370):
        candidate_date = (current - timedelta(days=days_back)).date()
        candidates: list[datetime] = []
        for entry in entries:
            if entry.get("month") not in {None, candidate_date.month}:
                continue
            if entry.get("day") not in {None, candidate_date.day}:
                continue
            weekday = entry.get("weekday")
            if weekday is not None and weekday != WEEKDAY_BY_PYTHON[candidate_date.weekday()]:
                continue
            hours = [int(entry["hour"])] if "hour" in entry else range(24)
            minute = int(entry.get("minute", 0))
            candidates.extend(
                datetime(
                    candidate_date.year,
                    candidate_date.month,
                    candidate_date.day,
                    hour,
                    minute,
                    tzinfo=SCHEDULE_TIMEZONE,
                )
                for hour in hours
            )
        eligible = [item for item in candidates if item <= current]
        if eligible:
            return max(eligible)
    raise ValueError(f"{job.id}: no calendar fire time found before {current.isoformat()}")


def task_spec_for_job(
    job: Job,
    *,
    scheduled_at: datetime | None = None,
    issue_execution_grant: bool = False,
) -> dict[str, Any]:
    spec = dict(job.task)
    if job.owner_project:
        spec.setdefault("project_id", job.owner_project)
    task_type = str(spec.get("type") or spec.get("kind") or "").strip()
    if task_type == "command":
        spec.setdefault("cwd", display_path(job.workdir))
        spec["env"] = {
            **job.runtime_env,
            "WB_SCHEDULE_JOB_ID": job.id,
        }
        frozen = latest_scheduled_at(job, scheduled_at)
        spec["env"]["WB_SCHEDULED_AT"] = frozen.isoformat()
        scheduled_grant = (
            schedule_execution_grant(job, frozen)
            if issue_execution_grant
            else None
        )
        if scheduled_grant is not None:
            spec["env"].update(
                {
                    "WB_EXECUTION_INTENT_REF": str(
                        scheduled_grant["authorization_ref"]
                    ),
                    "WB_EXECUTION_OWNER_SKILL": job.execution_owner,
                    "WB_EXECUTION_WORKFLOW": str(
                        job.action.get("operation") or ""
                    ),
                    "WB_EXECUTION_PROJECT": job.owner_project or "global",
                }
            )
        if job.scheduled_date_arg:
            report_date = frozen.date() + timedelta(
                days=job.scheduled_date_offset_days
            )
            spec["command"] = [
                *job.command,
                job.scheduled_date_arg,
                report_date.isoformat(),
            ]
    return spec


def trigger_for_job(
    job: Job,
    *,
    scheduled_at: datetime | None = None,
) -> dict[str, Any]:
    frozen = latest_scheduled_at(job, scheduled_at)
    trigger = {
        "type": "schedule",
        "job_id": job.id,
        "job_name": job.name,
        "project": job.project,
        "owner": job.owner,
        "owner_project": job.owner_project,
        "owner_app": job.owner_app,
        "skill_id": job.skill_id,
        "action": job.action,
        "sources": job.sources,
        "label": job.label,
        "scheduled_at": frozen.isoformat(),
    }
    if job.skill_ref:
        trigger.update(
            {
                "apps_script": job.apps_script,
                "stages": list(job.stages),
                "data_contract": job.data_contract,
                "skill_ref": job.skill_ref,
            }
        )
    if job.workflow_id:
        trigger["workflow_id"] = job.workflow_id
    if job.scheduled_date_arg:
        trigger["report_date"] = (
            frozen.date()
            + timedelta(days=job.scheduled_date_offset_days)
        ).isoformat()
    return trigger


def _run_task(spec: dict[str, Any], trigger: dict[str, Any]) -> dict[str, Any]:
    """经 `task` 命令 id 子进程执行任务（跨 app 通道，与 API 消费同一执行面）。"""
    proc = subprocess.run(
        agent_python_cmd(
            "task",
            "run-spec",
            "--spec", json.dumps(spec, ensure_ascii=False),
            "--trigger", json.dumps(trigger, ensure_ascii=False),
            "--json",
        ),
        cwd=str(WB_ROOT),
        text=True,
        capture_output=True,
        check=False,
    )
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        payload = None
    if proc.returncode != 0 or not isinstance(payload, dict):
        message = (proc.stderr or proc.stdout or "").strip()
        return {
            "status": "failed",
            "error": message or f"task run-spec failed: returncode={proc.returncode}",
        }
    return payload


def run_job(job: Job, *, triggered_at: datetime | None = None) -> dict[str, Any]:
    reason = job_skip_reason(job)
    if reason:
        return {
            "status": "skipped",
            "reason": reason,
            "job_id": job.id,
            "owner_project": job.owner_project,
        }
    frozen = latest_scheduled_at(job, triggered_at)
    return _run_task(
        task_spec_for_job(
            job,
            scheduled_at=frozen,
            issue_execution_grant=True,
        ),
        trigger=trigger_for_job(job, scheduled_at=frozen),
    )


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_run(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    job = get_job(args.id, config)
    result = run_job(job)
    if args.json:
        _print_json(result)
    else:
        detail = result.get("run_id") or result.get("reason") or ""
        print(f"{result['status']} {detail}".rstrip())
    return 0 if result.get("status") in {"success", "skipped"} else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workbench-scheduler-runner")
    sub = parser.add_subparsers(dest="command", required=True)

    run_cmd = sub.add_parser("run", help="执行一个 scheduler job 对应的 task")
    run_cmd.add_argument("id", help="scheduler job ID")
    run_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    run_cmd.set_defaults(func=cmd_run)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
