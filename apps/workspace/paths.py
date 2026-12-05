"""Canonical Workbench path helpers."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path


_ROOT_MARKERS = (
    "apps/workspace/conf/workspace.yaml",
    "AGENTS.md",
    "Makefile",
)


def _is_wb_root(candidate: Path) -> bool:
    return all((candidate / marker).is_file() for marker in _ROOT_MARKERS)


def _candidate_roots(start: Path) -> list[Path]:
    resolved = start.expanduser().resolve(strict=False)
    if resolved.exists():
        if resolved.is_file():
            resolved = resolved.parent
    elif resolved.suffix:
        resolved = resolved.parent
    return [resolved, *resolved.parents]


def _discover_wb_root() -> Path:
    env_root = os.environ.get("WB_ROOT")
    if env_root:
        root = Path(os.path.expandvars(env_root)).expanduser().resolve(strict=False)
        if _is_wb_root(root):
            return root
        raise RuntimeError(f"WB_ROOT does not point to a valid Workbench root: {root}")
    # Compatibility fallback for direct Python invocations. The canonical
    # language-neutral bootstrap is .bin/agent_python, which exports WB_ROOT.
    for root in _candidate_roots(Path(__file__)):
        if _is_wb_root(root):
            return root
    for root in _candidate_roots(Path.cwd()):
        if _is_wb_root(root):
            return root
    markers = ", ".join(_ROOT_MARKERS)
    raise RuntimeError(f"Unable to discover Workbench root; missing markers: {markers}")


WB_ROOT = _discover_wb_root()


def wb_root() -> Path:
    return WB_ROOT


def _relative_parts(parts: tuple[object, ...]) -> list[str]:
    return [str(part).strip("/") for part in parts if str(part)]


def wb_path(*parts: object) -> Path:
    return WB_ROOT.joinpath(*_relative_parts(parts))


def resolve_wb_path(value: str | Path) -> Path:
    raw = Path(os.path.expandvars(str(value))).expanduser()
    path = raw if raw.is_absolute() else WB_ROOT / raw
    return path.resolve(strict=False)


def display_path(path: str | Path) -> str:
    resolved = resolve_wb_path(path)
    root = WB_ROOT.resolve(strict=False)
    if resolved == root:
        return "."
    try:
        return str(resolved.relative_to(root))
    except ValueError:
        return str(resolved)


def wb_cache_root() -> Path:
    return WB_ROOT / ".cache"


def is_wb_cache_child(path: str | Path) -> bool:
    root = wb_cache_root().resolve(strict=False)
    resolved = resolve_wb_path(path)
    return resolved == root or root in resolved.parents


def wb_cache_path(*parts: object, create: bool = False) -> Path:
    path = wb_cache_root().joinpath(*_relative_parts(parts)).resolve(strict=False)
    if not is_wb_cache_child(path):
        raise ValueError(f"Workbench cache path must stay under {wb_cache_root()}: {path}")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def wb_model_cache_root() -> Path:
    return wb_cache_path("knowledge", "models")


def wb_model_cache_path(kind: str, *, create: bool = False) -> Path:
    return wb_cache_path("knowledge", "models", kind, create=create)


def wb_venv_bin() -> Path:
    return WB_ROOT / ".venv" / "bin"


def agent_python_bin() -> Path:
    """统一执行入口的绝对路径（跨 app 子进程构造持久化/瞬态命令时使用）。"""
    return WB_ROOT / ".bin" / "agent_python"


def agent_python_cmd(*command_ids: str) -> list[str]:
    """构造 `.bin/agent_python <command-id>...` 命令行（设计允许清单的跨 app 通道）。"""
    return [str(agent_python_bin()), *command_ids]


_NODE_VERSION_RE = re.compile(
    r"^v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?(?P<suffix>.*)$"
)


def _node_version_key(path: Path) -> tuple[int, int, int, int, str]:
    name = path.parent.name
    match = _NODE_VERSION_RE.fullmatch(name)
    if match is None:
        return (-1, -1, -1, -1, name)
    suffix = match.group("suffix")
    return (
        int(match.group("major")),
        int(match.group("minor") or 0),
        int(match.group("patch") or 0),
        1 if not suffix else 0,
        name,
    )


def wb_runtime_bin_dirs() -> list[Path]:
    """Stable executable search roots for non-interactive Workbench tasks."""

    home = Path.home()
    node_bins = sorted(
        (home / ".nvm" / "versions" / "node").glob("*/bin"),
        key=_node_version_key,
        reverse=True,
    )
    return [
        wb_venv_bin(),
        WB_ROOT / ".bin",
        home / ".local" / "bin",
        home / ".sn" / "bin",
        *node_bins,
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/usr/bin"),
        Path("/bin"),
        Path("/usr/sbin"),
        Path("/sbin"),
    ]


def wb_runtime_path(existing_path: str | None = None) -> str:
    candidates = [
        *(str(path) for path in wb_runtime_bin_dirs()),
        *(
            part
            for part in (existing_path or "").split(os.pathsep)
            if part
        ),
    ]
    seen: set[str] = set()
    return os.pathsep.join(
        path for path in candidates if not (path in seen or seen.add(path))
    )


