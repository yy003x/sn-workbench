from __future__ import annotations

from io import BytesIO
import plistlib
from pathlib import Path
import shlex
from typing import Any

from .registry import Job, launchd_weekday
from apps.workspace.paths import WB_ROOT


def _program_arguments(job: Job) -> list[str]:
    return ["/bin/sh", "-c", _shell_command(job)]


def _root_relative(path: Path, *, field: str) -> str:
    resolved = path.resolve(strict=False)
    root = WB_ROOT.resolve(strict=False)
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(f"launchd {field} must stay under WB_ROOT: {resolved}") from exc


def _agent_python_shell_path() -> str:
    root = WB_ROOT.resolve(strict=False)
    home = Path.home().resolve(strict=False)
    try:
        relative = root.relative_to(home)
    except ValueError as exc:
        raise ValueError(f"launchd WB_ROOT must stay under HOME: {root}") from exc
    return '"$HOME"/' + shlex.quote((relative / ".bin" / "agent_python").as_posix())


def _shell_command(job: Job) -> str:
    stdout_rel = _root_relative(job.stdout_path, field="stdout")
    stderr_rel = _root_relative(job.stderr_path, field="stderr")
    runner = job.runner_command
    if not runner or runner[0] != "./.bin/agent_python":
        raise ValueError("launchd runner must use ./.bin/agent_python")
    return " ".join(
        [
            "exec",
            _agent_python_shell_path(),
            "--launchd-run",
            shlex.quote(stdout_rel),
            shlex.quote(stderr_rel),
            "--",
            shlex.join(runner[1:]),
        ]
    )


def _calendar_entry(raw: dict[str, Any]) -> dict[str, int]:
    entry: dict[str, int] = {}
    mapping = {
        "minute": "Minute",
        "hour": "Hour",
        "day": "Day",
        "month": "Month",
        "weekday": "Weekday",
    }
    for source, target in mapping.items():
        if source in raw:
            entry[target] = (
                launchd_weekday(raw[source])
                if source == "weekday"
                else int(raw[source])
            )
    return entry


def build_plist(job: Job) -> dict[str, Any]:
    plist: dict[str, Any] = {
        "Label": job.label,
        "ProgramArguments": _program_arguments(job),
        "RunAtLoad": job.run_at_load,
        "KeepAlive": job.keep_alive,
    }
    environment = {
        key: value
        for key, value in job.runtime_env.items()
        if key not in {"PATH", "SN_CLI_BIN"}
    }
    if environment:
        plist["EnvironmentVariables"] = environment

    entries = job.schedule.get("entries", [])
    calendars = [_calendar_entry(item) for item in entries if isinstance(item, dict)]
    plist["StartCalendarInterval"] = calendars[0] if len(calendars) == 1 else calendars
    return plist


def render_plist(job: Job) -> str:
    buffer = BytesIO()
    plistlib.dump(build_plist(job), buffer, sort_keys=False)
    return buffer.getvalue().decode("utf-8")
