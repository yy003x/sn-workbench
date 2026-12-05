from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import yaml

from apps.workspace.jsonio import read_json

from .config import SchedulerConfig, display_path
from .doctor import run_doctor
from .launchd import (
    disable_job,
    enable_job,
    install_job_plist,
    reconcile_orphaned_jobs,
    run_job_once,
    summarize_results,
    uninstall_job_plist,
)
from .logs import render_logs
from .registry import (
    Job,
    active_project_ids,
    get_job,
    job_is_active,
    job_is_runnable,
    load_jobs,
    validate_jobs,
)
from .renderer import render_plist


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _job_summary(job: Job) -> dict[str, object]:
    return {
        "id": job.id,
        "name": job.name,
        "description": job.description,
        "project": job.project,
        "owner": job.owner,
        "scope": job.scope,
        "owner_project": job.owner_project,
        "owner_app": job.owner_app,
        "skill_id": job.skill_id,
        "workflow_id": job.workflow_id,
        "execution_owner": job.execution_owner,
        "skill_ref": job.skill_ref,
        "apps_script": job.apps_script,
        "stages": list(job.stages),
        "data_contract": job.data_contract,
        "task_type": job.task_type,
        "enabled": job.enabled,
        "status": job.status,
        "active": job_is_active(job),
        "label": job.label,
        "schedule": job.schedule_desc,
        "action": job.action,
        "sources": job.sources,
        "stdout": display_path(job.stdout_path),
        "stderr": display_path(job.stderr_path),
    }


def _job_payload(job: Job) -> dict[str, object]:
    """跨 app JSON 消费面：字段集与 API `_normalize_job` 契约一致（绝对路径）。"""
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
        "owner_app": job.owner_app,
        "skill_id": job.skill_id,
        "workflow_id": job.workflow_id,
        "execution_owner": job.execution_owner,
        "skill_ref": job.skill_ref,
        "apps_script": job.apps_script,
        "stages": list(job.stages),
        "data_contract": job.data_contract,
        "label": job.label,
        "schedule_desc": job.schedule_desc,
        "frequency": job.frequency,
        "schedule": job.schedule,
        "trigger": job.trigger,
        "action": job.action,
        "data_sources": job.sources,
        "command": job.command,
        "binding": job.binding,
        "workdir": str(job.workdir),
        "stdout_path": str(job.stdout_path),
        "stderr_path": str(job.stderr_path),
        "timeout_seconds": job.task.get("timeout_seconds"),
        "run_at_load": job.run_at_load,
        "keep_alive": job.keep_alive,
        "source": job.source,
        "active": job_is_active(job),
    }


def cmd_list(args: argparse.Namespace) -> int:
    catalog = getattr(args, "catalog_root", None)
    if catalog:
        if not args.json:
            raise ValueError("资料仓调度目录使用 --json 输出")
        _print_json(catalog_jobs(Path(catalog)))
        return 0
    jobs = load_jobs(active_only=not args.all_projects)
    rows = [_job_summary(job) for job in jobs]
    if args.json:
        config = SchedulerConfig.load()
        errors, warnings = validate_jobs(config)
        _print_json(
            {
                "enabled": config.enabled,
                "active_projects": list(active_project_ids(config)),
                "job_sources": [source.as_dict() for source in config.job_sources],
                "bindings_path": str(config.bindings_path),
                "binding_source": config.binding_source.as_dict(),
                "jobs": [_job_payload(job) for job in jobs],
                "errors": errors,
                "warnings": warnings,
            }
        )
        return 0
    widths = {
        "id": max([2, *[len(str(row["id"])) for row in rows]]),
        "enabled": max([7, *[len(str(row["enabled"]).lower()) for row in rows]]),
        "owner": max([5, *[len(str(row["owner"])) for row in rows]]),
    }
    print(
        f"{'id'.ljust(widths['id'])}  "
        f"{'enabled'.ljust(widths['enabled'])}  "
        f"{'owner'.ljust(widths['owner'])}  schedule"
    )
    for row in rows:
        print(
            f"{str(row['id']).ljust(widths['id'])}  "
            f"{str(row['enabled']).lower().ljust(widths['enabled'])}  "
            f"{str(row['owner']).ljust(widths['owner'])}  "
            f"{row['schedule']}"
        )
    return 0


def catalog_jobs(owner: Path) -> dict:
    # 资料仓只提供声明，启用状态在该仓的项目集合内计算。
    path = owner / "configs" / "schedule.yaml"
    if not path.is_file():
        return {"jobs": []}
    catalog = yaml.safe_load(path.read_text(encoding="utf-8"))
    bindings = read_json(owner / "apps/schedule/conf/task-bindings.json", {})
    jobs = []
    for spec in catalog["jobs"]:
        job = Job(spec, bindings.get(spec["id"], {}))
        enabled = catalog["enabled"] and job.enabled and (not job.owner_project or job.owner_project in catalog["enabled_projects"])
        jobs.append({"id": job.id, "name": job.name, "owner_project": job.owner_project, "owner_app": job.owner_app,
                     "skill_id": job.skill_id, "schedule_desc": job.schedule_desc, "enabled": enabled,
                     "status": "enabled" if enabled else "disabled"})
    return {"jobs": jobs, "job_sources": [str(path)]}


def cmd_show(args: argparse.Namespace) -> int:
    job = get_job(args.id)
    data = {
        key: value
        for key, value in job.data.items()
        if not str(key).startswith("_")
    }
    data["resolved"] = {
        "project": job.project,
        "owner": job.owner,
        "scope": job.scope,
        "owner_project": job.owner_project,
        "owner_app": job.owner_app,
        "skill_id": job.skill_id,
        "workflow_id": job.workflow_id,
        "execution_owner": job.execution_owner,
        "skill_ref": job.skill_ref,
        "apps_script": job.apps_script,
        "stages": list(job.stages),
        "data_contract": job.data_contract,
        "label": job.label,
        "task_type": job.task_type,
        "task": job.task,
        "enabled": job.enabled,
        "frequency": job.frequency,
        "schedule": job.schedule,
        "trigger": job.trigger,
        "action": job.action,
        "sources": job.sources,
        "command": job.command,
        "binding": job.binding,
        "workdir": str(job.workdir),
        "stdout": str(job.stdout_path),
        "stderr": str(job.stderr_path),
        "runner_command": job.runner_command,
    }
    if args.json:
        _print_json(data)
        return 0
    print(f"id: {job.id}")
    print(f"name: {job.name}")
    print(f"description: {job.description}")
    print(f"enabled: {str(job.enabled).lower()}")
    print(f"project: {job.project}")
    print(f"owner: {job.owner}")
    print(f"scope: {job.scope}")
    print(f"owner_project: {job.owner_project}")
    print(f"owner_app: {job.owner_app}")
    print(f"skill_id: {job.skill_id}")
    if job.skill_ref:
        print(f"apps_script: {job.apps_script}")
        print(f"stages: {', '.join(job.stages)}")
        print(f"data_contract: {job.data_contract}")
        print(f"skill_ref: {job.skill_ref}")
    print(f"active: {str(job_is_active(job)).lower()}")
    print(f"label: {job.label}")
    print(f"schedule: {job.schedule_desc}")
    print(f"action: {job.action.get('target')}.{job.action.get('operation')}")
    print(f"task_type: {job.task_type}")
    if job.command:
        print(f"task_command: {' '.join(job.command)}")
    print(f"runner_command: {' '.join(job.runner_command)}")
    print(f"stdout: {display_path(job.stdout_path)}")
    print(f"stderr: {display_path(job.stderr_path)}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    result = run_doctor()
    if args.json:
        _print_json(result)
    else:
        print(f"app: {result['app']}")
        print(f"jobs: {result['job_count']}")
        print(f"runs root: {result['runs_root']}")
        print(f"ok: {str(result['ok']).lower()}")
        if result["errors"]:
            print("errors:")
            for error in result["errors"]:
                print(f"- {error}")
        if result["warnings"]:
            print("warnings:")
            for warning in result["warnings"]:
                print(f"- {warning}")
    return 0 if result["ok"] else 1


def _render_jobs(target: str) -> list[tuple[Job, str]]:
    config = SchedulerConfig.load()
    jobs = load_jobs(config, active_only=True)
    selected = jobs if target == "all" else [get_job(target, config, active_only=True)]
    return [(job, render_plist(job)) for job in selected]


def _select_jobs(target: str, config: SchedulerConfig, *, all_projects: bool = False) -> list[Job]:
    if target == "all":
        return load_jobs(config, active_only=not all_projects)
    job = get_job(target, config)
    if all_projects or job_is_active(job, config):
        return [job]
    raise KeyError(f"inactive job for current scheduler config: {job.id}")


def _dest_dir(raw: str | None, config: SchedulerConfig) -> Path:
    return Path(raw).expanduser() if raw else config.launch_agents_dir


def cmd_install(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    jobs = _select_jobs(args.id, config, all_projects=args.all_projects)
    dest_dir = _dest_dir(args.dest_dir, config)
    results = [install_job_plist(job, config=config, dest_dir=dest_dir, dry_run=args.dry_run) for job in jobs]
    if args.json:
        _print_json({"dry_run": args.dry_run, "dest_dir": str(dest_dir), "results": results})
    else:
        print(summarize_results(results))
    return 0 if not any(item.get("action") == "skip" for item in results) else 1


def cmd_uninstall(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    jobs = _select_jobs(args.id, config, all_projects=args.all_projects)
    dest_dir = _dest_dir(args.dest_dir, config)
    results = [uninstall_job_plist(job, config=config, dest_dir=dest_dir, dry_run=args.dry_run) for job in jobs]
    if args.json:
        _print_json({"dry_run": args.dry_run, "dest_dir": str(dest_dir), "results": results})
    else:
        print(summarize_results(results))
    return 0 if not any(item.get("action") == "skip" for item in results) else 1


def cmd_enable(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    jobs = _select_jobs(args.id, config, all_projects=args.all_projects)
    dest_dir = _dest_dir(args.dest_dir, config)
    results = [enable_job(job, config=config, dest_dir=dest_dir, dry_run=args.dry_run) for job in jobs]
    if args.json:
        _print_json({"dry_run": args.dry_run, "dest_dir": str(dest_dir), "results": results})
    else:
        print(summarize_results(results))
    return 0 if not any(item.get("returncode") not in (None, 0) or item.get("action") == "skip" for item in results) else 1


def cmd_disable(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    jobs = _select_jobs(args.id, config, all_projects=args.all_projects)
    dest_dir = _dest_dir(args.dest_dir, config)
    results = [disable_job(job, config=config, dest_dir=dest_dir, dry_run=args.dry_run) for job in jobs]
    if args.json:
        _print_json({"dry_run": args.dry_run, "dest_dir": str(dest_dir), "results": results})
    else:
        print(summarize_results(results))
    return 0 if not any(item.get("returncode") not in (None, 0) or item.get("action") == "skip" for item in results) else 1


def cmd_reconcile(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    dest_dir = _dest_dir(args.dest_dir, config)
    dry_run = not args.apply
    active = active_project_ids(config)
    runnable_jobs: list[Job] = []
    non_runnable_jobs: list[Job] = []
    for job in load_jobs(config):
        if job_is_runnable(job, config):
            runnable_jobs.append(job)
        else:
            non_runnable_jobs.append(job)
    results = reconcile_orphaned_jobs(
        config=config,
        current_labels={job.label for job in load_jobs(config)},
        dest_dir=dest_dir,
        dry_run=dry_run,
    )
    orphan_failed = any(
        item.get("returncode") not in (None, 0)
        or item.get("action") == "skip"
        for item in results
    )
    if args.apply and orphan_failed:
        payload = {
            "apply": args.apply,
            "active_projects": sorted(active),
            "dest_dir": str(dest_dir),
            "results": results,
            "blocked": "orphaned launchd labels were not fully unloaded",
        }
        if args.json:
            _print_json(payload)
        else:
            print(summarize_results(results))
        return 1
    results.extend(
        enable_job(job, config=config, dest_dir=dest_dir, dry_run=dry_run)
        for job in runnable_jobs
    )
    results.extend(
        disable_job(job, config=config, dest_dir=dest_dir, dry_run=dry_run)
        for job in non_runnable_jobs
    )
    payload = {
        "apply": args.apply,
        "active_projects": sorted(active),
        "dest_dir": str(dest_dir),
        "results": results,
    }
    if args.json:
        _print_json(payload)
    else:
        print(summarize_results(results))
    return 0 if not any(item.get("returncode") not in (None, 0) or item.get("action") == "skip" for item in results) else 1


def cmd_run(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    errors, _ = validate_jobs(config)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    job = get_job(args.id, config)
    dest_dir = _dest_dir(args.dest_dir, config)
    result = run_job_once(job, config=config, dest_dir=dest_dir, dry_run=args.dry_run)
    if args.json:
        _print_json({"dry_run": args.dry_run, "dest_dir": str(dest_dir), "result": result})
    else:
        print(summarize_results([result]))
    return 0 if result.get("returncode") in (None, 0) else 1


def cmd_render(args: argparse.Namespace) -> int:
    config = SchedulerConfig.load()
    rendered = _render_jobs(args.id)
    if args.output:
        config.tmp_dir.mkdir(parents=True, exist_ok=True)
        written: list[str] = []
        for job, text in rendered:
            path = config.tmp_dir / f"rendered-{job.id}.plist"
            path.write_text(text, encoding="utf-8")
            written.append(display_path(path))
        for path in written:
            print(path)
        return 0
    for index, (job, text) in enumerate(rendered):
        if index:
            print()
        if len(rendered) > 1:
            print(f"<!-- {job.id} -->")
        print(text, end="" if text.endswith("\n") else "\n")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    job = get_job(args.id)
    print(render_logs(job, args.tail))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workbench-scheduler")
    sub = parser.add_subparsers(dest="command", required=True)

    list_cmd = sub.add_parser("list", help="列出定时任务注册表")
    list_cmd.add_argument("--catalog-root", type=Path, help="只读展示指定资料仓的调度声明")
    list_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    list_cmd.add_argument("--all-projects", action="store_true", help="忽略 enabled_projects，显示全部项目任务")
    list_cmd.set_defaults(func=cmd_list)

    show_cmd = sub.add_parser("show", help="查看单个任务")
    show_cmd.add_argument("id", help="任务 ID")
    show_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    show_cmd.set_defaults(func=cmd_show)

    doctor_cmd = sub.add_parser("doctor", help="只读诊断注册表和 launchctl 状态")
    doctor_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    doctor_cmd.set_defaults(func=cmd_doctor)

    render_cmd = sub.add_parser("render", help="渲染 launchd plist 预览")
    render_cmd.add_argument("id", help="任务 ID 或 all")
    render_cmd.add_argument("--output", action="store_true", help="写入 runs/global/schedule/state/current/tmp/")
    render_cmd.set_defaults(func=cmd_render)

    install_cmd = sub.add_parser("install", help="写入新前缀 launchd plist，不加载任务")
    install_cmd.add_argument("id", help="任务 ID 或 all")
    install_cmd.add_argument("--dry-run", action="store_true", help="只预览，不写入")
    install_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    install_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    install_cmd.add_argument("--all-projects", action="store_true", help="忽略 enabled_projects，操作全部项目任务")
    install_cmd.set_defaults(func=cmd_install)

    uninstall_cmd = sub.add_parser("uninstall", help="移除新前缀 launchd plist，不删除日志")
    uninstall_cmd.add_argument("id", help="任务 ID 或 all")
    uninstall_cmd.add_argument("--dry-run", action="store_true", help="只预览，不删除")
    uninstall_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    uninstall_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    uninstall_cmd.add_argument("--all-projects", action="store_true", help="忽略 enabled_projects，操作全部项目任务")
    uninstall_cmd.set_defaults(func=cmd_uninstall)

    enable_cmd = sub.add_parser("enable", help="安装并加载 launchd 任务")
    enable_cmd.add_argument("id", help="任务 ID 或 all")
    enable_cmd.add_argument("--dry-run", action="store_true", help="只预览，不加载")
    enable_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    enable_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    enable_cmd.add_argument("--all-projects", action="store_true", help="选择全部项目任务；scheduler.enabled、job.enabled 和 enabled_projects 门禁仍生效")
    enable_cmd.set_defaults(func=cmd_enable)

    disable_cmd = sub.add_parser("disable", help="卸载 launchd 加载态，不删除 plist")
    disable_cmd.add_argument("id", help="任务 ID 或 all")
    disable_cmd.add_argument("--dry-run", action="store_true", help="只预览，不卸载加载态")
    disable_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    disable_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    disable_cmd.add_argument("--all-projects", action="store_true", help="忽略 enabled_projects，操作全部项目任务")
    disable_cmd.set_defaults(func=cmd_disable)

    reconcile_cmd = sub.add_parser("reconcile", help="按 scheduler.enabled、enabled_projects 和 job.enabled 启用或卸载任务")
    reconcile_cmd.add_argument("--apply", action="store_true", help="真正执行；默认只预览")
    reconcile_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    reconcile_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    reconcile_cmd.set_defaults(func=cmd_reconcile)

    run_cmd = sub.add_parser("run", help="加载任务并立即执行一次")
    run_cmd.add_argument("id", help="任务 ID")
    run_cmd.add_argument("--dry-run", action="store_true", help="只预览，不执行")
    run_cmd.add_argument("--dest-dir", help="LaunchAgents 目标目录，默认 ~/Library/LaunchAgents")
    run_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    run_cmd.set_defaults(func=cmd_run)

    logs_cmd = sub.add_parser("logs", help="查看任务日志")
    logs_cmd.add_argument("id", help="任务 ID")
    logs_cmd.add_argument("--tail", type=int, default=100, help="读取末尾行数，0 表示全部")
    logs_cmd.set_defaults(func=cmd_logs)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
