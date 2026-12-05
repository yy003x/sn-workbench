"""Build bounded project context for API-only runtime calls."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DEFAULT_MAX_CONTEXT_BYTES = 60_000
PER_FILE_BYTES = 10_000

ROOT_FILES = (
    "AGENTS.md",
    "README.md",
    "Makefile",
    "requirements.txt",
    "apps/workspace/conf/workspace.yaml",
    "memory/summary.md",
    "documents/designs/INDEX.md",
    "documents/designs/contracts/ai-workbench-architecture.md",
)
APP_FACT_FILES = ("README.md", "app.json", "pyproject.toml", "package.json")
DOMAIN_APP_DIRS = (
    "apps/api",
    "apps/content",
    "apps/schedule",
    "apps/workspace",
    "ui",
    "apps/agent",
)
EXCLUDED_DIRS = {".git", ".venv", "__pycache__", "node_modules", "runs", "outputs", ".cache"}


def build_project_summary_prompt(
    root: Path,
    question: str,
    *,
    max_context_bytes: int = DEFAULT_MAX_CONTEXT_BYTES,
) -> dict[str, Any]:
    project_root = root.expanduser().resolve()
    clean_question = str(question or "").strip() or "看下当前项目实现了什么"
    max_bytes = max(8_000, int(max_context_bytes or DEFAULT_MAX_CONTEXT_BYTES))
    builder = _ContextBuilder(project_root, max_bytes=max_bytes)

    builder.add_text("项目根目录", _root_inventory(project_root))
    for rel in ROOT_FILES:
        builder.add_file(rel)
    for rel in _app_fact_files(project_root):
        builder.add_file(rel)
    builder.add_text("scripts 清单", _file_inventory(project_root / "scripts", project_root, max_depth=2))
    builder.add_text("wb Python 清单", _file_inventory(project_root / "wb", project_root, max_depth=3))
    builder.add_text("skills 清单", _skill_inventory(project_root))

    context = builder.text()
    prompt = f"""你是通过本地 sn-cli API profile 调用的模型。

你不能直接访问本地文件系统。下面的“项目上下文”是 FastAPI 服务端在调用你之前，从当前项目只读采集出来的事实源。请只基于这些上下文回答，不要说自己无法访问项目。

用户问题：
{clean_question}

回答要求：
- 用中文回答。
- 先给已实现能力清单，再给主要模块和运行边界。
- 区分“上下文可见的事实”和“仍需运行验证的事项”。
- 不要编造上下文里没有的外部依赖、业务能力或测试结果。

项目上下文：
{context}
"""
    return {
        "prompt": prompt,
        "question": clean_question,
        "context_bytes": len(context.encode("utf-8")),
        "max_context_bytes": max_bytes,
        "truncated": builder.truncated,
        "sources": builder.sources,
    }


class _ContextBuilder:
    def __init__(self, root: Path, *, max_bytes: int) -> None:
        self.root = root
        self.max_bytes = max_bytes
        self.parts: list[str] = []
        self.sources: list[str] = []
        self.used_bytes = 0
        self.truncated = False

    def add_file(self, rel_path: str) -> None:
        path = (self.root / rel_path).resolve()
        if not path.is_file() or not _is_safe_path(self.root, path):
            return
        text = _read_text(path, max_bytes=PER_FILE_BYTES)
        if not text.strip():
            return
        self.add_text(f"文件 {rel_path}", text)
        self.sources.append(rel_path)

    def add_text(self, title: str, text: str) -> None:
        if self.truncated:
            return
        content = str(text or "").strip()
        if not content:
            return
        section = f"\n\n## {title}\n\n{content}\n"
        data = section.encode("utf-8")
        remaining = self.max_bytes - self.used_bytes
        if remaining <= 0:
            self.truncated = True
            return
        if len(data) > remaining:
            suffix = "\n\n[上下文因大小限制被截断]\n"
            keep = max(0, remaining - len(suffix.encode("utf-8")))
            clipped = data[:keep].decode("utf-8", errors="ignore")
            section = clipped + suffix
            data = section.encode("utf-8")
            self.truncated = True
        self.parts.append(section)
        self.used_bytes += len(data)

    def text(self) -> str:
        return "".join(self.parts).strip()


def _root_inventory(root: Path) -> str:
    names = []
    for path in sorted(root.iterdir(), key=lambda item: item.name):
        if path.name in EXCLUDED_DIRS:
            continue
        suffix = "/" if path.is_dir() else ""
        names.append(f"- {path.name}{suffix}")
    return "\n".join(names)


def _app_fact_files(root: Path) -> list[str]:
    files: list[str] = []
    for rel_dir in DOMAIN_APP_DIRS:
        app_dir = root / rel_dir
        if not app_dir.is_dir():
            continue
        for name in APP_FACT_FILES:
            path = app_dir / name
            if path.is_file():
                files.append(path.relative_to(root).as_posix())
    return files


def _file_inventory(directory: Path, root: Path, *, max_depth: int) -> str:
    if not directory.is_dir():
        return ""
    items: list[str] = []
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or not _is_safe_path(root, path):
            continue
        rel = path.relative_to(directory)
        if len(rel.parts) > max_depth:
            continue
        items.append(f"- {path.relative_to(root).as_posix()}")
    return "\n".join(items)


def _skill_inventory(root: Path) -> str:
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return ""
    items: list[str] = []
    for skill_file in sorted(skills_dir.rglob("SKILL.md")):
        title = _first_heading(skill_file)
        rel = skill_file.relative_to(root).as_posix()
        items.append(f"- {rel}: {title}" if title else f"- {rel}")
    return "\n".join(items)


def _first_heading(path: Path) -> str:
    for line in _read_text(path, max_bytes=2_000).splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return ""


def _read_text(path: Path, *, max_bytes: int) -> str:
    data = path.read_bytes()
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    text = data.decode("utf-8", errors="replace")
    return text + "\n[文件内容已截断]" if truncated else text


def _is_safe_path(root: Path, path: Path) -> bool:
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return not any(part in EXCLUDED_DIRS for part in rel.parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build bounded project context summary prompt")
    parser.add_argument("--root", default=".", help="project root")
    parser.add_argument("--question", default="看下当前项目实现了什么")
    parser.add_argument("--max-context-bytes", type=int, default=DEFAULT_MAX_CONTEXT_BYTES)
    parser.add_argument("--json", action="store_true", help="print full payload as JSON")
    parser.add_argument("--prompt", action="store_true", help="print prompt text only")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    payload = build_project_summary_prompt(
        Path(args.root),
        args.question,
        max_context_bytes=args.max_context_bytes,
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.prompt:
        print(payload["prompt"])
        return 0
    print(json.dumps({key: payload[key] for key in ("question", "context_bytes", "max_context_bytes", "truncated", "sources")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
