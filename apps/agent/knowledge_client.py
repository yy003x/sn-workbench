"""Lightweight Agent adapter for the knowledge app entrypoint."""
from __future__ import annotations

import subprocess

from apps.workspace.paths import WB_ROOT, agent_python_cmd

ROOT = WB_ROOT


def command(*args: str) -> list[str]:
    return agent_python_cmd("kb-runtime", *args)


def run(*args: str, check: bool = False) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command(*args), cwd=ROOT, text=True, capture_output=True, check=check)
