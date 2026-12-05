from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable


def compile_sensitive_patterns(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(pattern, re.IGNORECASE) for pattern in patterns]


def scan_text(text: str, patterns: list[re.Pattern[str]]) -> list[str]:
    return sorted({pattern.pattern for pattern in patterns if pattern.search(text)})


def scan_file(path: Path, patterns: list[re.Pattern[str]], max_bytes: int = 1024 * 1024) -> list[str]:
    try:
        if path.stat().st_size > max_bytes:
            return []
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return scan_text(text, patterns)
