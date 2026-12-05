"""Shared helpers for workbench API services."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from apps.workspace.paths import WB_ROOT

ROOT = WB_ROOT
API_RUNS_DIR = ROOT / "runs" / "global" / "api"
API_STATE_DIR = API_RUNS_DIR / "state" / "current"
CONFIG_PATH = API_STATE_DIR / "config.json"
KB_RUNTIME = ROOT / "apps" / "knowledge" / "cmd" / "kb-runtime"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(value, fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def elapsed_seconds(value: str | None) -> int | None:
    parsed = parse_ts(value)
    if not parsed:
        return None
    return max(0, int((datetime.now(parsed.tzinfo) - parsed).total_seconds()))


def write_json(path: Path, data: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def append_jsonl(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False) + "\n")
