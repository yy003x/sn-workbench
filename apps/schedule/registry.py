from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import (
    AGENT_ROOT,
    LABEL_PREFIX,
    SchedulerConfig,
    resolve_agent_path,
)
from apps.workspace.sn_cli import resolve_sn_cli_binary
from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT, wb_runtime_path
from apps.workspace.workspace_paths import resolve_workspace_dir


JOB_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
JOB_ID_SUFFIX = "-job"
MODEL_CALLER_ENV = "WB_MODEL_CALLER"
HUMAN_JOB_FIELDS = {
    "id",
    "project",
    "name",
    "description",
    "enabled",
    "workdir",
    "env",
    "_source",
}
BINDING_FIELDS = {
    "owner_app",
    "workflow_id",
    "skill_id",
    "apps_script",
    "stages",
    "data_contract",
    "skill_ref",
    "cron",
    "action",
    "sources",
    "task",
    "scheduled_date_arg",
    "scheduled_date_offset_days",
    "required_executables",
    "model_stages",
    "run_at_load",
    "keep_alive",
}
# apps_script + stages + data_contract + skill_ref 是"schedule 直接触发 apps script、
# 底层能力映射到 skill stage"的元数据块：声明了其中任一字段就必须整组声明，
# 且不得与旧的单数 skill_id 混用（旧字段保留给未迁移的 binding）。
STAGE_BINDING_FIELDS = ("apps_script", "stages", "data_contract", "skill_ref")
WEEKDAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")
CRON_FIELD_RANGES = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day", 1, 31),
    ("month", 1, 12),
    ("weekday", 0, 7),
)


def launchd_weekday(value: object) -> int:
    if not isinstance(value, str) or value not in WEEKDAYS:
        raise ValueError("weekday must be one of sun|mon|tue|wed|thu|fri|sat")
    return WEEKDAYS.index(value)


def apscheduler_weekday(value: object) -> int:
    launchd_value = launchd_weekday(value)
    return (launchd_value - 1) % 7


def _normalize_cron_expressions(value: object) -> tuple[str, ...] | None:
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else None
    if isinstance(value, list) and value and all(
        isinstance(item, str) and item.strip() for item in value
    ):
        return tuple(item.strip() for item in value)
    return None


def _cron_field_values(
    raw: str,
    *,
    field: str,
    minimum: int,
    maximum: int,
) -> list[int] | None:
    if raw == "*":
        return None
    values: set[int] = set()
    for item in raw.split(","):
        if not item:
            raise ValueError(f"{field} contains an empty list item")
        base, separator, step_text = item.partition("/")
        if separator:
            if not step_text.isdecimal() or int(step_text) <= 0:
                raise ValueError(f"{field} has an invalid step {item!r}")
            step = int(step_text)
        else:
            step = 1
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            if not start_text.isdecimal() or not end_text.isdecimal():
                raise ValueError(f"{field} has an invalid range {base!r}")
            start, end = int(start_text), int(end_text)
        elif base.isdecimal() and not separator:
            start = end = int(base)
        else:
            raise ValueError(f"{field} has an invalid item {item!r}")
        if start < minimum or end > maximum or start > end:
            raise ValueError(
                f"{field} value must be between {minimum} and {maximum}"
            )
        values.update(range(start, end + 1, step))
    return sorted(values)


def calendar_entries_for_cron(expression: str) -> list[dict[str, int | str]]:
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("must have five fields: minute hour day month weekday")
    parsed = [
        _cron_field_values(raw, field=name, minimum=minimum, maximum=maximum)
        for raw, (name, minimum, maximum) in zip(fields, CRON_FIELD_RANGES)
    ]
    minute_values, hour_values, day_values, month_values, weekday_values = parsed
    if day_values is not None and weekday_values is not None:
        raise ValueError("cannot restrict both day and weekday")
    entries: list[dict[str, int | str]] = []
    for minute in minute_values or list(range(60)):
        for hour in hour_values or [None]:
            for day in day_values or [None]:
                for month in month_values or [None]:
                    for weekday in weekday_values or [None]:
                        entry: dict[str, int | str] = {"minute": minute}
                        if hour is not None:
                            entry["hour"] = hour
                        if day is not None:
                            entry["day"] = day
                        if month is not None:
                            entry["month"] = month
                        if weekday is not None:
                            entry["weekday"] = WEEKDAYS[weekday % 7]
                        entries.append(entry)
    return entries


@dataclass(frozen=True)
class Job:
    data: dict[str, Any]
    binding: dict[str, Any] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return str(self.data.get("id", ""))

    @property
    def name(self) -> str:
        return str(self.data.get("name", ""))

    @property
    def description(self) -> str:
        return str(self.data.get("description", ""))

    @property
    def owner_app(self) -> str:
        return str(self.binding.get("owner_app", ""))

    @property
    def project(self) -> str:
        return str(self.data.get("project", ""))

    @property
    def owner(self) -> str:
        return self.project

    @property
    def owner_project(self) -> str:
        return "" if self.project == "workbench" else self.project

    @property
    def scope(self) -> str:
        return "workbench" if self.project == "workbench" else "project"

    @property
    def source(self) -> str:
        return str(self.data.get("_source", ""))

    @property
    def skill_id(self) -> str:
        """授权与展示面的兼容字段：优先 skill_ref，其次旧 skill_id，最后 owner_app。"""
        return str(
            self.binding.get("skill_ref")
            or self.binding.get("skill_id")
            or self.owner_app
        )

    @property
    def workflow_id(self) -> str:
        """调度任务的统一 workflow owner；普通单 Skill 任务为空。"""
        return str(self.binding.get("workflow_id") or "")

    @property
    def execution_owner(self) -> str:
        """授权 owner：workflow 优先，兼容已有 Skill binding。"""
        return self.workflow_id or self.skill_id

    @property
    def skill_ref(self) -> str:
        return str(self.binding.get("skill_ref") or "")

    @property
    def apps_script(self) -> str:
        return str(self.binding.get("apps_script") or "")

    @property
    def stages(self) -> tuple[str, ...]:
        raw = self.binding.get("stages")
        if not isinstance(raw, list):
            return ()
        return tuple(str(item) for item in raw)

    @property
    def data_contract(self) -> str:
        return str(self.binding.get("data_contract") or "")

    @property
    def label(self) -> str:
        return f"{LABEL_PREFIX}{self.id}"

    @property
    def enabled(self) -> bool:
        return self.data.get("enabled") is True

    @property
    def status(self) -> str:
        return "enabled" if self.enabled else "disabled"

    @property
    def schedule_desc(self) -> str:
        return " ; ".join(self.cron_expressions)

    @property
    def frequency(self) -> str:
        """兼容旧 API 字段；值由同一个 schedule item 的 summary 提供。"""
        return self.schedule_desc

    @property
    def trigger(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.schedule.items()
            if key in {"type", "seconds", "entries"}
        }

    @property
    def schedule(self) -> dict[str, Any]:
        entries: list[dict[str, int | str]] = []
        seen: set[tuple[tuple[str, int | str], ...]] = set()
        for expression in self.cron_expressions:
            for entry in calendar_entries_for_cron(expression):
                key = tuple(sorted(entry.items()))
                if key not in seen:
                    seen.add(key)
                    entries.append(entry)
        entries.sort(
            key=lambda entry: (
                int(entry.get("month", 0)),
                int(entry.get("day", 0)),
                WEEKDAYS.index(str(entry["weekday"]))
                if "weekday" in entry
                else -1,
                int(entry.get("hour", 0)),
                int(entry.get("minute", 0)),
            )
        )
        return {"type": "calendar", "entries": entries}

    @property
    def cron_expressions(self) -> tuple[str, ...]:
        return _normalize_cron_expressions(self.binding.get("cron")) or ()

    @property
    def action(self) -> dict[str, str]:
        value = self.binding.get("action", {})
        if not isinstance(value, dict):
            return {}
        return {str(key): str(item) for key, item in value.items()}

    @property
    def sources(self) -> list[dict[str, str]]:
        value = self.binding.get("sources", [])
        if not isinstance(value, list):
            return []
        return [
            {str(key): str(item) for key, item in source.items()}
            for source in value
            if isinstance(source, dict)
        ]

    @property
    def command(self) -> list[str]:
        value = self.task.get("command", [])
        return [str(item) for item in value] if isinstance(value, list) else []

    @property
    def task(self) -> dict[str, Any]:
        value = self.binding.get("task", {})
        return value if isinstance(value, dict) else {}

    @property
    def task_type(self) -> str:
        return str(self.task.get("type") or self.task.get("kind") or "")

    @property
    def runner_command(self) -> list[str]:
        # launchd 只负责定位仓库内入口；WB_ROOT 与 cwd 由 agent_python 自身建立。
        return [
            "./.bin/agent_python",
            "-m",
            "apps.schedule.runner",
            "run",
            self.id,
            "--json",
        ]

    @property
    def workdir(self) -> Path:
        raw = self.data.get("workdir")
        return AGENT_ROOT if raw is None else resolve_agent_path(str(raw))

    @property
    def stdout_path(self) -> Path:
        return self._default_log_path("out")

    @property
    def stderr_path(self) -> Path:
        return self._default_log_path("err")

    def _default_log_path(self, stream: str) -> Path:
        if self.owner_project:
            return resolve_workspace_dir(
                "schedule",
                bucket="project_runs_owner",
                project_id=self.owner_project,
                leaf=f"state/current/logs/{self.id}.{stream}.log",
            ).path
        return resolve_workspace_dir(
            "schedule",
            leaf=f"state/current/logs/{self.id}.{stream}.log",
        ).path

    @property
    def run_at_load(self) -> bool:
        return bool(self.binding.get("run_at_load", False))

    @property
    def keep_alive(self) -> bool:
        return bool(self.binding.get("keep_alive", False))

    @property
    def required_executables(self) -> tuple[str, ...]:
        value = self.binding.get("required_executables", [])
        if not isinstance(value, list):
            return ()
        return tuple(
            str(item).strip()
            for item in value
            if isinstance(item, str) and item.strip()
        )

    @property
    def model_stages(self) -> tuple[str, ...]:
        value = self.binding.get("model_stages", [])
        return tuple(value) if isinstance(value, list) else ()

    @property
    def scheduled_date_arg(self) -> str:
        return str(self.binding.get("scheduled_date_arg") or "").strip()

    @property
    def scheduled_date_offset_days(self) -> int:
        value = self.binding.get("scheduled_date_offset_days")
        return value if type(value) is int else 0

    @property
    def env(self) -> dict[str, str]:
        value = self.data.get("env", {})
        if not isinstance(value, dict):
            return {}
        return {str(key): str(item) for key, item in value.items()}

    @property
    def runtime_env(self) -> dict[str, str]:
        env = dict(self.env)
        env[MODEL_CALLER_ENV] = "headless"
        if self.owner_project:
            env[project_scope.PROJECT_ENV] = self.owner_project
        env["PATH"] = wb_runtime_path(env.get("PATH"))
        if "sn-cli" in self.required_executables or self.model_stages:
            env.setdefault(
                "SN_CLI_BIN",
                resolve_sn_cli_binary(env={**os.environ, **env}),
            )
        return env


def load_jobs(
    config: SchedulerConfig | None = None,
    *,
    active_only: bool = False,
    runnable_only: bool = False,
) -> list[Job]:
    config = config or SchedulerConfig.load()
    jobs = [
        Job(item, config.bindings.get(str(item.get("id") or ""), {}))
        for item in config.jobs
    ]
    if runnable_only:
        return [job for job in jobs if job_is_runnable(job, config)]
    if active_only:
        return [job for job in jobs if job_is_active(job, config)]
    return jobs


def get_job(
    job_id: str,
    config: SchedulerConfig | None = None,
    *,
    active_only: bool = False,
    runnable_only: bool = False,
) -> Job:
    for job in load_jobs(
        config,
        active_only=active_only,
        runnable_only=runnable_only,
    ):
        if job.id == job_id:
            return job
    raise KeyError(f"unknown job: {job_id}")


def active_project_ids(config: SchedulerConfig | None = None) -> set[str]:
    config = config or SchedulerConfig.load()
    values = [item.strip() for item in config.active_projects if item.strip()]
    known = set(project_scope.project_ids())
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(
            "configs/schedule.yaml enabled_projects contains unknown project(s): "
            f"{', '.join(unknown)}"
        )
    if len(values) != len(set(values)):
        raise ValueError("configs/schedule.yaml enabled_projects contains duplicate project ids")
    return set(values)


def job_is_active(job: Job, config: SchedulerConfig | None = None) -> bool:
    config = config or SchedulerConfig.load()
    if not config.enabled:
        return False
    if not job.owner_project:
        return True
    return job.owner_project in active_project_ids(config)


def job_is_runnable(job: Job, config: SchedulerConfig | None = None) -> bool:
    return job.enabled and job_is_active(job, config)


def job_skip_reason(job: Job, config: SchedulerConfig | None = None) -> str | None:
    config = config or SchedulerConfig.load()
    if not config.enabled:
        return "scheduler disabled"
    if not job.enabled:
        return "disabled"
    if not job_is_active(job, config):
        return "inactive owner_project"
    return None


def validate_jobs(config: SchedulerConfig | None = None) -> tuple[list[str], list[str]]:
    config = config or SchedulerConfig.load()
    errors: list[str] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()
    seen_labels: set[str] = set()

    for job in load_jobs(config):
        unexpected_human = sorted(set(job.data) - HUMAN_JOB_FIELDS)
        if unexpected_human:
            errors.append(
                f"{job.id or '<missing>'}: unsupported human config field(s): "
                f"{', '.join(unexpected_human)}"
            )
        if not isinstance(job.data.get("id"), str) or not JOB_ID_RE.fullmatch(job.id):
            errors.append(f"{job.id or '<missing>'}: invalid id")
        elif not job.id.endswith(JOB_ID_SUFFIX):
            errors.append(f"{job.id}: job id must end with {JOB_ID_SUFFIX}")
        if job.id in seen_ids:
            errors.append(f"{job.id}: duplicated id")
        seen_ids.add(job.id)
        if job.label in seen_labels:
            errors.append(f"{job.id}: duplicated label {job.label}")
        seen_labels.add(job.label)
        if not isinstance(job.data.get("name"), str) or not job.name.strip():
            errors.append(f"{job.id}: missing name")
        if (
            not isinstance(job.data.get("description"), str)
            or not job.description.strip()
        ):
            errors.append(f"{job.id}: missing description")
        if type(job.data.get("enabled")) is not bool:
            errors.append(f"{job.id}: enabled must be true or false")
        raw_project = job.data.get("project")
        valid_projects = {"workbench", *project_scope.project_ids()}
        project_valid = not (
            not isinstance(raw_project, str)
            or not raw_project.strip()
            or job.project not in valid_projects
        )
        if not project_valid:
            errors.append(
                f"{job.id}: project must be workbench or a registered project id"
            )
        if not job.source:
            errors.append(f"{job.id}: missing config source")
        raw_workdir = job.data.get("workdir")
        if raw_workdir is not None and (
            not isinstance(raw_workdir, str) or not raw_workdir.strip()
        ):
            errors.append(f"{job.id}: workdir must be a non-empty string")

        unexpected_binding = sorted(set(job.binding) - BINDING_FIELDS)
        if unexpected_binding:
            errors.append(
                f"{job.id}: unsupported task binding field(s): "
                f"{', '.join(unexpected_binding)}"
            )
        if not job.binding:
            errors.append(f"{job.id}: missing task binding")
        if not job.owner_app:
            errors.append(f"{job.id}: missing owner_app in task binding")
        elif (
            not isinstance(job.binding.get("owner_app"), str)
            or not JOB_ID_RE.fullmatch(job.owner_app)
        ):
            errors.append(f"{job.id}: invalid owner_app")
        if job.skill_id and not JOB_ID_RE.fullmatch(job.skill_id):
            errors.append(f"{job.id}: invalid skill_id")
        raw_workflow_id = job.binding.get("workflow_id")
        if raw_workflow_id is not None and (
            not isinstance(raw_workflow_id, str)
            or not JOB_ID_RE.fullmatch(raw_workflow_id)
        ):
            errors.append(f"{job.id}: invalid workflow_id")
        _validate_stage_binding(job, errors)
        for field_name in ("run_at_load", "keep_alive"):
            if field_name in job.binding and type(job.binding[field_name]) is not bool:
                errors.append(f"{job.id}: task binding {field_name} must be true or false")
        scheduled_date_arg = job.binding.get("scheduled_date_arg")
        if scheduled_date_arg is not None and (
            not isinstance(scheduled_date_arg, str)
            or not scheduled_date_arg.startswith("--")
            or not scheduled_date_arg[2:].replace("-", "").isalnum()
            or job.task_type != "command"
            or not job.cron_expressions
        ):
            errors.append(
                f"{job.id}: task binding scheduled_date_arg must be a CLI flag "
                "for a crontab command task"
            )
        scheduled_date_offset_days = job.binding.get(
            "scheduled_date_offset_days"
        )
        if scheduled_date_offset_days is not None and (
            type(scheduled_date_offset_days) is not int
            or not job.scheduled_date_arg
            or not -366 <= scheduled_date_offset_days <= 366
        ):
            errors.append(
                f"{job.id}: task binding scheduled_date_offset_days must be "
                "an integer from -366 to 366 and requires scheduled_date_arg"
            )
        raw_required_executables = job.binding.get("required_executables", [])
        stages = job.binding.get("model_stages", [])
        if not isinstance(stages, list) or not all(isinstance(item, str) for item in stages):
            errors.append(f"{job.id}: model_stages must be a string list")
        elif len(stages) != len(set(stages)):
            errors.append(f"{job.id}: model_stages must be unique")
        else:
            import apps.agent.portable_stages as portable_stages
            for stage in stages:
                try:
                    portable_stages.resolve(stage)
                except portable_stages.PortableStageError as exc:
                    errors.append(f"{job.id}: {exc}")
        if (
            not isinstance(raw_required_executables, list)
            or any(
                not isinstance(item, str) or not item.strip()
                for item in raw_required_executables
            )
        ):
            errors.append(
                f"{job.id}: task binding required_executables must be a string list"
            )
        elif len(raw_required_executables) != len(set(raw_required_executables)):
            errors.append(
                f"{job.id}: task binding required_executables must not contain duplicates"
            )
        raw_env = job.data.get("env", {})
        if not isinstance(raw_env, dict):
            errors.append(f"{job.id}: env must be an object")
        else:
            if project_scope.PROJECT_ENV in raw_env:
                errors.append(
                    f"{job.id}: env.{project_scope.PROJECT_ENV} is derived from task ownership"
                )
            if any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in raw_env.items()
            ):
                errors.append(f"{job.id}: env keys and values must be strings")

        _validate_task(job, errors)
        _validate_schedule(job, errors)
        _validate_action(job, errors)
        _validate_sources(job, errors)
        if project_valid:
            if not str(job.stdout_path).startswith(str(AGENT_ROOT / "runs")):
                errors.append(f"{job.id}: stdout must be under runs/")
            if not str(job.stderr_path).startswith(str(AGENT_ROOT / "runs")):
                errors.append(f"{job.id}: stderr must be under runs/")

    unused_bindings = sorted(set(config.bindings) - seen_ids)
    if unused_bindings:
        errors.append(f"unused task binding(s): {', '.join(unused_bindings)}")
    invalid_binding_ids = sorted(
        binding_id
        for binding_id in config.bindings
        if not JOB_ID_RE.fullmatch(binding_id)
        or not binding_id.endswith(JOB_ID_SUFFIX)
    )
    if invalid_binding_ids:
        errors.append(f"invalid task binding id(s): {', '.join(invalid_binding_ids)}")
    try:
        active_project_ids(config)
    except ValueError as exc:
        errors.append(str(exc))
    return errors, warnings


def _validate_task(job: Job, errors: list[str]) -> None:
    if not job.task:
        errors.append(f"{job.id}: missing task in machine binding")
        return
    if job.task_type == "command":
        if not job.command:
            errors.append(f"{job.id}: command task requires command")
            return
        if not _resolve_command_program(job).exists():
            errors.append(f"{job.id}: command program not found: {job.command[0]}")
        command_project = _command_project(job.command)
        if command_project and command_project != job.owner_project:
            errors.append(
                f"{job.id}: command --project {command_project} must match "
                f"owner_project {job.owner_project or 'workbench'}"
            )
    elif job.task_type == "workflow":
        if not str(job.task.get("workflow") or "").strip():
            errors.append(f"{job.id}: workflow task requires workflow")
    elif job.task_type == "runtime":
        if not (
            str(job.task.get("prompt") or "").strip()
            or str(job.task.get("prompt_file") or "").strip()
        ):
            errors.append(f"{job.id}: runtime task requires prompt or prompt_file")
    else:
        errors.append(f"{job.id}: invalid task.type {job.task_type or '<missing>'}")
    timeout = job.task.get("timeout_seconds")
    if type(timeout) is not int or timeout <= 0:
        errors.append(f"{job.id}: task timeout_seconds must be a positive integer")


def _validate_schedule(job: Job, errors: list[str]) -> None:
    expressions = _normalize_cron_expressions(job.binding.get("cron"))
    if expressions is None:
        errors.append(
            f"{job.id}: task binding cron must be a non-empty crontab string or string list"
        )
        return
    if len(expressions) != len(set(expressions)):
        errors.append(f"{job.id}: task binding cron must not contain duplicates")
    for expression in expressions:
        try:
            calendar_entries_for_cron(expression)
        except ValueError as exc:
            errors.append(
                f"{job.id}: invalid crontab expression {expression!r}: {exc}"
            )


def _validate_stage_binding(job: Job, errors: list[str]) -> None:
    declared = [name for name in STAGE_BINDING_FIELDS if name in job.binding]
    if not declared:
        return
    missing = [name for name in STAGE_BINDING_FIELDS if name not in job.binding]
    if missing:
        errors.append(
            f"{job.id}: task binding stage metadata requires "
            f"{', '.join(STAGE_BINDING_FIELDS)} when any is declared "
            f"(missing: {', '.join(missing)})"
        )
        return
    if "skill_id" in job.binding:
        errors.append(
            f"{job.id}: task binding skill_id is replaced by skill_ref and "
            "must not be declared together with stage metadata"
        )
    for name in ("skill_ref", "apps_script"):
        value = job.binding.get(name)
        if not isinstance(value, str) or not JOB_ID_RE.fullmatch(str(value)):
            errors.append(f"{job.id}: task binding {name} must be a stable hyphen id")
    raw_stages = job.binding.get("stages")
    if (
        not isinstance(raw_stages, list)
        or not raw_stages
        or any(
            not isinstance(item, str) or not JOB_ID_RE.fullmatch(item)
            for item in raw_stages
        )
    ):
        errors.append(
            f"{job.id}: task binding stages must be a non-empty list of stable hyphen ids"
        )
    elif len(raw_stages) != len(set(raw_stages)):
        errors.append(f"{job.id}: task binding stages must not contain duplicates")
    data_contract = job.binding.get("data_contract")
    contract_path = None
    if not isinstance(data_contract, str) or "#" not in data_contract:
        errors.append(
            f"{job.id}: task binding data_contract must be a '<path>#<anchor>' pointer"
        )
    else:
        contract_path = data_contract.split("#", 1)[0]
        if not contract_path.strip() or not (AGENT_ROOT / contract_path).is_file():
            errors.append(
                f"{job.id}: task binding data_contract file not found: {contract_path}"
            )
    # 声明的 apps script 必须就是 task 实际触发的命令 id，防止元数据与执行链漂移。
    if (
        job.apps_script
        and job.command
        and Path(job.command[0]).name == "agent_python"
        and len(job.command) > 1
        and not job.command[1].startswith("-")
        and job.command[1] != job.apps_script
    ):
        errors.append(
            f"{job.id}: task binding apps_script {job.apps_script} must match "
            f"the invoked command id {job.command[1]}"
        )


def _validate_action(job: Job, errors: list[str]) -> None:
    raw_action = job.binding.get("action")
    if not isinstance(raw_action, dict):
        errors.append(f"{job.id}: task binding action must be an object")
        return
    unexpected = sorted(set(raw_action) - {"target", "operation"})
    if unexpected:
        errors.append(
            f"{job.id}: unsupported task binding action field(s): {', '.join(unexpected)}"
        )
    for key in ("target", "operation"):
        value = raw_action.get(key)
        if not isinstance(value, str) or not JOB_ID_RE.fullmatch(value):
            errors.append(
                f"{job.id}: task binding action.{key} must be a stable hyphen id"
            )
    target = raw_action.get("target")
    allowed_targets = {job.owner_app, job.skill_id, job.workflow_id} - {""}
    if isinstance(target, str) and target not in allowed_targets:
        errors.append(
            f"{job.id}: task binding action.target {target} must match binding owner/skill "
            f"{'/'.join(sorted(allowed_targets))}"
        )


def _validate_sources(job: Job, errors: list[str]) -> None:
    raw_sources = job.binding.get("sources")
    if not isinstance(raw_sources, list):
        errors.append(f"{job.id}: task binding sources must be an array")
        return
    seen: set[str] = set()
    for index, source in enumerate(raw_sources):
        if not isinstance(source, dict):
            errors.append(f"{job.id}: sources[{index}] must be an object")
            continue
        unexpected = sorted(set(source) - {"id", "path", "config"})
        if unexpected:
            errors.append(
                f"{job.id}: task binding sources[{index}] has unsupported field(s): "
                f"{', '.join(unexpected)}"
            )
        source_id = source.get("id")
        if not isinstance(source_id, str) or not JOB_ID_RE.fullmatch(source_id):
            errors.append(
                f"{job.id}: task binding sources[{index}].id must be a stable hyphen id"
            )
        elif source_id in seen:
            errors.append(f"{job.id}: duplicate task binding source id: {source_id}")
        else:
            seen.add(source_id)
        locations = [
            key
            for key in ("path", "config")
            if isinstance(source.get(key), str) and str(source[key]).strip()
        ]
        if len(locations) != 1:
            errors.append(
                f"{job.id}: task binding sources[{index}] must define exactly one of path or config"
            )


def _resolve_command_program(job: Job) -> Path:
    program = Path(job.command[0]).expanduser()
    return program if program.is_absolute() else AGENT_ROOT / program


def _command_project(command: list[str]) -> str | None:
    index = 0
    while index < len(command):
        item = command[index]
        if item == "--project" and index + 1 < len(command):
            return command[index + 1]
        if item.startswith("--project="):
            return item.split("=", 1)[1]
        index += 1
    return None
