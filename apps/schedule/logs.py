from __future__ import annotations

from pathlib import Path

from .config import display_path
from .registry import Job


def tail_file(path: Path, lines: int) -> str:
    if not path.exists() or not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    if lines <= 0:
        return text
    return "\n".join(text.splitlines()[-lines:])


def log_sources(job: Job) -> list[tuple[str, Path]]:
    return [("stdout", job.stdout_path), ("stderr", job.stderr_path)]


def render_logs(job: Job, lines: int) -> str:
    chunks: list[str] = []
    for name, path in log_sources(job):
        chunks.append(f"== {name}: {display_path(path)} ==")
        text = tail_file(path, lines)
        chunks.append(text if text else "<missing or empty>")
    return "\n".join(chunks)
