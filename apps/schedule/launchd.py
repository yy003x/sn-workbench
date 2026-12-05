from __future__ import annotations

import os
from pathlib import Path
import plistlib
import subprocess
from typing import Any

from .config import SchedulerConfig, display_path
from .registry import Job, job_skip_reason
from .renderer import render_plist


def launchctl_list() -> dict[str, dict[str, str | int | None]]:
    proc = subprocess.run(["launchctl", "list"], text=True, capture_output=True)
    if proc.returncode != 0:
        return {}
    result: dict[str, dict[str, str | int | None]] = {}
    for line in proc.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 3:
            continue
        pid_raw, status_raw, label = parts[0], parts[1], parts[2]
        result[label] = {
            "pid": None if pid_raw == "-" else _to_int(pid_raw),
            "last_status": _to_int(status_raw),
            "label": label,
        }
    return result


def launchctl_domain() -> str:
    return f"gui/{os.getuid()}"


def launchctl(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["launchctl", *args], text=True, capture_output=True, check=False)


def _to_int(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def launch_agent_path(job: Job, dest_dir: Path) -> Path:
    return dest_dir / f"{job.label}.plist"


def launchd_service_name(job: Job) -> str:
    return f"{launchctl_domain()}/{job.label}"


def launchd_loaded(job: Job) -> bool:
    proc = launchctl(["print", launchd_service_name(job)])
    return proc.returncode == 0


def reconcile_orphaned_jobs(
    *,
    config: SchedulerConfig,
    current_labels: set[str],
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    """卸载并移除当前 registry 已不存在的 managed launchd label。"""

    dest_dir = dest_dir or config.launch_agents_dir
    managed: dict[str, Path | None] = {}
    loaded_labels = launchctl_list()
    if dest_dir.is_dir():
        for path in sorted(dest_dir.glob(f"{config.label_prefix}*.plist")):
            try:
                label = _read_label(path)
            except (OSError, plistlib.InvalidFileException):
                label = ""
            if label.startswith(config.label_prefix):
                managed[label] = path
    for label in loaded_labels:
        if label.startswith(config.label_prefix):
            managed.setdefault(label, None)

    results: list[dict[str, Any]] = []
    for label, path in sorted(managed.items()):
        if label in current_labels:
            continue
        job_id = label.removeprefix(config.label_prefix)
        display = path or (dest_dir / f"{label}.plist")
        loaded = label in loaded_labels
        if dry_run:
            action = (
                "would_bootout_and_remove"
                if loaded and path is not None
                else "would_bootout"
                if loaded
                else "would_remove"
                if path is not None
                else "not_loaded"
            )
            results.append(
                {
                    "job": job_id,
                    "path": str(display),
                    "label": label,
                    "action": action,
                    "changed": loaded or path is not None,
                    "orphaned": True,
                }
            )
            continue

        if loaded:
            bootout_args = (
                ["bootout", launchctl_domain(), str(path)]
                if path is not None
                else ["bootout", f"{launchctl_domain()}/{label}"]
            )
            proc = launchctl(bootout_args)
            if proc.returncode != 0:
                results.append(
                    {
                        "job": job_id,
                        "path": str(display),
                        "label": label,
                        "action": "bootout_failed",
                        "changed": False,
                        "returncode": proc.returncode,
                        "stdout": proc.stdout.strip(),
                        "stderr": proc.stderr.strip(),
                        "orphaned": True,
                    }
                )
                continue
        if path is not None and path.exists():
            path.unlink()
        results.append(
            {
                "job": job_id,
                "path": str(display),
                "label": label,
                "action": "bootout_and_remove" if loaded else "remove",
                "changed": loaded or path is not None,
                "orphaned": True,
            }
        )
    return results


def _read_label(path: Path) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as f:
        data = plistlib.load(f)
    if not isinstance(data, dict):
        return ""
    return str(data.get("Label") or "")


def install_job_plist(
    job: Job,
    *,
    config: SchedulerConfig,
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    dest_dir = dest_dir or config.launch_agents_dir
    target = launch_agent_path(job, dest_dir)
    if not job.label.startswith(config.label_prefix):
        return {
            "job": job.id,
            "path": str(target),
            "action": "skip",
            "changed": False,
            "reason": f"label outside managed prefix: {job.label}",
        }
    text = render_plist(job)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    label = _read_label(target) if target.exists() else ""
    if target.exists() and label and label != job.label:
        return {
            "job": job.id,
            "path": str(target),
            "action": "skip",
            "changed": False,
            "reason": f"existing plist label mismatch: {label}",
        }
    if target.exists() and existing == text:
        return {"job": job.id, "path": str(target), "action": "unchanged", "changed": False}
    action = "replace" if target.exists() else "install"
    if dry_run:
        return {"job": job.id, "path": str(target), "action": f"would_{action}", "changed": True}

    dest_dir.mkdir(parents=True, exist_ok=True)
    job.stdout_path.parent.mkdir(parents=True, exist_ok=True)
    job.stderr_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
    return {"job": job.id, "path": str(target), "action": action, "changed": True}


def uninstall_job_plist(
    job: Job,
    *,
    config: SchedulerConfig,
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    dest_dir = dest_dir or config.launch_agents_dir
    target = launch_agent_path(job, dest_dir)
    if not job.label.startswith(config.label_prefix):
        return {
            "job": job.id,
            "path": str(target),
            "action": "skip",
            "changed": False,
            "reason": f"label outside managed prefix: {job.label}",
        }
    if not target.exists():
        return {"job": job.id, "path": str(target), "action": "missing", "changed": False}
    label = _read_label(target)
    if label != job.label:
        return {
            "job": job.id,
            "path": str(target),
            "action": "skip",
            "changed": False,
            "reason": f"existing plist label mismatch: {label or '<missing>'}",
        }
    if dry_run:
        return {"job": job.id, "path": str(target), "action": "would_remove", "changed": True}
    target.unlink()
    return {"job": job.id, "path": str(target), "action": "remove", "changed": True}


def _launchctl_result(job: Job, path: Path, action: str, proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    return {
        "job": job.id,
        "path": str(path),
        "label": job.label,
        "action": action,
        "changed": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
    }


def enable_job(
    job: Job,
    *,
    config: SchedulerConfig,
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    dest_dir = dest_dir or config.launch_agents_dir
    target = launch_agent_path(job, dest_dir)
    reason = job_skip_reason(job, config)
    if reason:
        return {
            "job": job.id,
            "path": str(target),
            "label": job.label,
            "action": "skip",
            "changed": False,
            "reason": reason,
        }
    loaded = launchd_loaded(job)
    install_result = install_job_plist(job, config=config, dest_dir=dest_dir, dry_run=dry_run)
    if dry_run:
        action = "would_reload" if loaded else "would_bootstrap"
        return {"job": job.id, "path": str(target), "label": job.label, "action": action, "install": install_result, "changed": True}
    if loaded and install_result.get("changed"):
        bootout = launchctl(["bootout", launchctl_domain(), str(target)])
        if bootout.returncode != 0:
            return _launchctl_result(job, target, "bootout_failed", bootout)
        loaded = False
    if loaded:
        return {"job": job.id, "path": str(target), "label": job.label, "action": "already_loaded", "install": install_result, "changed": False}
    proc = launchctl(["bootstrap", launchctl_domain(), str(target)])
    result = _launchctl_result(job, target, "bootstrap", proc)
    result["install"] = install_result
    return result


def disable_job(
    job: Job,
    *,
    config: SchedulerConfig,
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    dest_dir = dest_dir or config.launch_agents_dir
    target = launch_agent_path(job, dest_dir)
    loaded = launchd_loaded(job)
    if dry_run:
        action = "would_bootout" if loaded else "not_loaded"
        return {"job": job.id, "path": str(target), "label": job.label, "action": action, "changed": loaded}
    if not loaded:
        return {"job": job.id, "path": str(target), "label": job.label, "action": "not_loaded", "changed": False}
    proc = launchctl(["bootout", launchctl_domain(), str(target)])
    return _launchctl_result(job, target, "bootout", proc)


def run_job_once(
    job: Job,
    *,
    config: SchedulerConfig,
    dest_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    dest_dir = dest_dir or config.launch_agents_dir
    target = launch_agent_path(job, dest_dir)
    reason = job_skip_reason(job, config)
    if reason:
        return {
            "job": job.id,
            "path": str(target),
            "label": job.label,
            "action": "skip",
            "changed": False,
            "reason": reason,
        }
    if dry_run:
        return {"job": job.id, "path": str(target), "label": job.label, "action": "would_kickstart", "changed": True}
    enable_result = enable_job(job, config=config, dest_dir=dest_dir, dry_run=False)
    if enable_result.get("returncode") not in (None, 0):
        return {**enable_result, "action": "enable_failed"}
    proc = launchctl(["kickstart", "-k", launchd_service_name(job)])
    result = _launchctl_result(job, target, "kickstart", proc)
    result["enable"] = enable_result
    return result


def summarize_results(results: list[dict[str, Any]]) -> str:
    lines = []
    for item in results:
        detail = item.get("reason")
        suffix = f" - {detail}" if detail else ""
        lines.append(f"{item['action']} {item['job']} {display_path(Path(item['path']))}{suffix}")
    return "\n".join(lines)
