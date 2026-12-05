from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

from .indexing import parse_frontmatter
from .paths import KB_ROOT, active_project_id, display_path
from apps.workspace import run_journal


FRONTMATTER_RE = re.compile(r"\A---\n(?P<body>.*?)\n---\n?", re.DOTALL)


def _frontmatter_lines(data: dict[str, object]) -> list[str]:
    lines = ["---"]
    for key, value in data.items():
        if isinstance(value, list):
            rendered = ", ".join(str(item) for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            lines.append(f"{key}: {value}")
    lines.append("---")
    return lines


def _replace_frontmatter(text: str, data: dict[str, object]) -> str:
    body = FRONTMATTER_RE.sub("", text, count=1).lstrip("\n")
    return "\n".join(_frontmatter_lines(data)) + "\n\n" + body


def _read_with_frontmatter(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    data, _ = parse_frontmatter(text)
    return data, text


def _find_by_slug(root: Path, slug: str) -> Path | None:
    direct = root / f"{slug}.md"
    if direct.exists():
        return direct
    for path in sorted(root.rglob("*.md")):
        data, _ = _read_with_frontmatter(path)
        if str(data.get("slug") or path.stem) == slug:
            return path
    return None


def _is_source_package_index(path: Path) -> bool:
    if path.name != "index.md":
        return False
    return (path.parent / "assets").exists() or (path.parent / "manifest.json").exists()


def _record_lifecycle_events(target: Path, source: Path, *, action: str) -> None:
    project_id = active_project_id()
    if not project_id:
        raise RuntimeError("project is required to record sn-knowledge lifecycle writes")
    journal = run_journal.begin_configured_run(
        skill="sn-knowledge",
        project_id=project_id,
        trigger=f"knowledge-{action}",
    )
    try:
        journal.record_write(target, metadata={"kind": "knowledge_lifecycle", "action": action})
        journal.record_event(
            action="delete",
            target=source,
            metadata={"kind": "knowledge_lifecycle", "action": action},
        )
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success")


def promote(slug: str, to_domain: str) -> dict[str, object]:
    source = _find_by_slug(KB_ROOT / "inbox", slug)
    if source is None:
        return {"ok": False, "error": f"inbox entry not found: {slug}"}
    if _is_source_package_index(source):
        return {
            "ok": False,
            "error": (
                "source package cannot be promoted as a single markdown file; "
                "use the curation workflow to preserve assets and manifest"
            ),
            "reason": "source_package_requires_curation",
            "source": display_path(source),
            "package_dir": display_path(source.parent),
        }
    data, text = _read_with_frontmatter(source)
    data = {
        "title": data.get("title") or source.stem,
        "domain": to_domain,
        "slug": data.get("slug") or slug,
        "status": "active",
        "confidence": data.get("confidence") or "observed",
        "modality": data.get("modality") or "doc",
        "tags": data.get("tags") or [],
        "aliases": data.get("aliases") or [],
        "related": data.get("related") or [],
        "source": data.get("source") or "kb-runtime promote",
        "created": data.get("created") or date.today().isoformat(),
        "review_after": data.get("review_after") or "",
    }
    target = KB_ROOT / "domains" / to_domain / f"{slug}.md"
    if target.exists():
        return {"ok": False, "error": f"target already exists: {display_path(target)}"}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_replace_frontmatter(text, data), encoding="utf-8")
    source.unlink()
    _record_lifecycle_events(target, source, action="promote")
    return {"ok": True, "source": display_path(source), "target": display_path(target)}


def archive(slug: str) -> dict[str, object]:
    source = _find_by_slug(KB_ROOT / "domains", slug)
    if source is None:
        return {"ok": False, "error": f"domain entry not found: {slug}"}
    data, text = _read_with_frontmatter(source)
    domain = str(data.get("domain") or source.parent.name)
    data["status"] = "archived"
    data["archived_at"] = date.today().isoformat()
    target = KB_ROOT / "archive" / domain / source.name
    if target.exists():
        return {"ok": False, "error": f"archive target already exists: {display_path(target)}"}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_replace_frontmatter(text, data), encoding="utf-8")
    source.unlink()
    _record_lifecycle_events(target, source, action="archive")
    return {"ok": True, "source": display_path(source), "target": display_path(target), "index_stale": True}
