#!/usr/bin/env python3
"""定时任务主程序（P4），基于 APScheduler。

启动：python3 -m apps.schedule.scheduler
配置：configs/schedule.yaml、apps/schedule/conf/task-bindings.json

设计依据：documents/designs/INDEX.md。
- BackgroundScheduler 注册 job，command 用 subprocess 执行
- 失败记录到 runs/global/schedule/state/current/logs/YYYY-MM-DD.log
- 启动时打印所有 job 及下次执行时间
"""

from __future__ import annotations

import sys
import time
import argparse
from datetime import datetime
from pathlib import Path
from apps.workspace.paths import WB_ROOT

from apps.schedule.config import SchedulerConfig
from apps.schedule.registry import (
    Job,
    active_project_ids,
    apscheduler_weekday,
    get_job,
    load_jobs,
    validate_jobs,
)
from apps.schedule.runner import run_job

ROOT = WB_ROOT


def _log(msg: str) -> None:
    config = SchedulerConfig.load()
    LOG_DIR = config.runs_root / "state" / "current" / "logs"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now().isoformat()} {msg}\n"
    (LOG_DIR / f"{datetime.now().strftime('%Y-%m-%d')}.log").open("a", encoding="utf-8").write(line)
    print(line, end="")


def run_scheduled_task(job: Job) -> None:
    _log(f"[{job.id}] start task={job.task_type}")
    try:
        current = get_job(job.id, SchedulerConfig.load())
        result = run_job(current, triggered_at=datetime.now().astimezone())
        if result.get("status") == "success":
            _log(f"[{job.id}] ok task_run={result.get('run_id')}")
        elif result.get("status") == "skipped":
            _log(f"[{job.id}] skipped reason={result.get('reason')}")
        else:
            _log(f"[{job.id}] FAIL task_run={result.get('run_id')}: {str(result.get('errors') or result)[:500]}")
    except Exception as e:  # noqa: BLE001
        _log(f"[{job.id}] ERROR: {e}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the local workbench scheduler daemon.")
    parser.parse_args(argv)

    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    jobs = load_jobs(config, runnable_only=True)
    sched = BackgroundScheduler(timezone="Asia/Shanghai")

    for job in jobs:
        schedule = job.schedule
        entries = schedule.get("entries", [])
        if schedule.get("type") != "calendar" or not entries:
            continue
        for index, entry in enumerate(entries):
            trigger = CronTrigger(
                minute=entry.get("minute", 0),
                hour=entry.get("hour", "*"),
                day=entry.get("day", "*"),
                month=entry.get("month", "*"),
                day_of_week=(
                    apscheduler_weekday(entry["weekday"])
                    if "weekday" in entry
                    else "*"
                ),
            )
            job_id = job.id if len(entries) == 1 else f"{job.id}-{index + 1}"
            sched.add_job(run_scheduled_task, trigger, args=[job], id=job_id)

    sched.start()
    print("=== Scheduler 已启动 ===")
    print(
        "schedule.enabled: "
        f"{str(config.enabled).lower()}"
    )
    print(
        "schedule.enabled_projects: "
        f"{','.join(sorted(active_project_ids(config))) or '(none)'} "
        f"source={config.active_projects_source}"
    )
    for j in sched.get_jobs():
        print(f"  · {j.id}: 下次执行 {j.next_run_time}")
    print("Ctrl+C 退出。")

    try:
        while True:
            time.sleep(60)
    except (KeyboardInterrupt, SystemExit):
        sched.shutdown()
        print("\n=== Scheduler 已停止 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
