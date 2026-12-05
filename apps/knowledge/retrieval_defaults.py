from __future__ import annotations

DEFAULT_MODES: tuple[str, ...] = ("str", "bm25", "vector")
ALLOWED_MODES: frozenset[str] = frozenset({"str", "fts", "bm25", "vector", "graph"})


def normalize_modes(raw: object | None) -> list[str]:
    if raw is None:
        modes: list[str] = []
    elif isinstance(raw, str):
        modes = [item.strip() for item in raw.split(",") if item.strip()]
    elif isinstance(raw, (list, tuple)):
        modes = [str(item).strip() for item in raw if str(item).strip()]
    else:
        modes = [str(raw).strip()] if str(raw).strip() else []

    invalid = [mode for mode in modes if mode not in ALLOWED_MODES]
    if invalid:
        raise ValueError(f"unsupported retrieval mode: {', '.join(invalid)}")
    return modes or list(DEFAULT_MODES)
