"""Normalize user phrases for deterministic Workbench routing."""

from __future__ import annotations

import re
import unicodedata


TERMINAL_PUNCTUATION_RE = re.compile(r"[。！？!?；;，,、.]+$")


def normalize_phrase(value: str) -> str:
    """Return the canonical complete-phrase form used by every router layer."""

    normalized = unicodedata.normalize("NFKC", value).casefold().strip()
    normalized = re.sub(r"\s+", " ", normalized)
    return TERMINAL_PUNCTUATION_RE.sub("", normalized).strip()
