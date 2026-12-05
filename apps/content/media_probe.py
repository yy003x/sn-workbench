"""图片、视频与文档类型识别及视频元数据探测。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any


DOC_EXTENSIONS = {".md", ".txt", ".pdf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm"}


def detect_modality(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in DOC_EXTENSIONS:
        return "doc"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    return None


def probe_video(path: Path) -> tuple[float, int, int]:
    """返回视频时长、宽、高；失败时保留 ffprobe 原始错误。"""

    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height:format=duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(result.stdout)
    stream = payload["streams"][0]
    return float(payload["format"]["duration"]), int(stream["width"]), int(stream["height"])


def inspect_video(path: Path) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"status": "not_checked", "reason": "ffprobe_unavailable"}
    try:
        duration, width, height = probe_video(path)
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, json.JSONDecodeError) as exc:
        return {"status": "failed", "reason": str(exc)[:300]}
    return {
        "status": "passed",
        "width": width,
        "height": height,
        "duration_s": duration,
    }
