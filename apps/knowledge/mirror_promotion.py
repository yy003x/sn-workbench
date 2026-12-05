from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from apps.workspace.atomic_fs import display_name, ensure_clean_dir, publish_temp_tree, remove_tree, write_text_file
from apps.workspace.mirror_content import assess_docx_markdown


MIRROR_SCHEMA_VERSION = 1
FORBIDDEN_MIRROR_NAMES = {
    "children.json",
    "content.md",
    "document.json",
    "node-tree.json",
    "node.json",
    "sync-manifest.json",
    "sync-summary.md",
}


class MirrorPromotionError(ValueError):
    pass


@dataclass(frozen=True)
class PlannedDocument:
    source_dir: Path
    relative_dir: Path
    target_name: str
    title: str
    node_token: str
    document_id: str
    revision_id: str
    source_url: str
    synced_at: str
    content: str
    content_sha256: str


def _load_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MirrorPromotionError(f"invalid JSON source package file: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise MirrorPromotionError(f"JSON source package root must be object: {path}")
    return payload


def _safe_relative_dir(value: object) -> Path:
    text = str(value or ".").strip() or "."
    path = Path(text)
    if path.is_absolute() or ".." in path.parts:
        raise MirrorPromotionError(f"unsafe source package relative_path: {text}")
    return Path() if text == "." else path


def _token_suffix(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", value)[:12]
    if cleaned:
        return cleaned
    return hashlib.sha256(fallback.encode("utf-8")).hexdigest()[:12]


def _target_name(title: str, node_token: str, fallback: str) -> str:
    name = display_name(title or "untitled")
    return f"{name}__{_token_suffix(node_token, fallback)}.md"


def _yaml_string(value: object) -> str:
    return json.dumps(str(value or ""), ensure_ascii=False)


def _render_document(document: PlannedDocument) -> str:
    lines = [
        "---",
        f"mirror_schema: {MIRROR_SCHEMA_VERSION}",
        "source_provider: lark",
        "source_type: wiki-docx",
        f"title: {_yaml_string(document.title)}",
        f"node_token: {_yaml_string(document.node_token)}",
        f"document_id: {_yaml_string(document.document_id)}",
        f"revision_id: {_yaml_string(document.revision_id)}",
        f"source_url: {_yaml_string(document.source_url)}",
        f"synced_at: {_yaml_string(document.synced_at)}",
        f"content_sha256: {_yaml_string(document.content_sha256)}",
        "content_kind: full",
        "indexable: true",
        "---",
    ]
    return "\n".join(lines) + "\n" + document.content


def _plan_package(source_root: Path) -> tuple[list[PlannedDocument], dict[str, int]]:
    manifest = _load_json(source_root / "sync-manifest.json")
    nodes = manifest.get("nodes")
    if not isinstance(nodes, list):
        raise MirrorPromotionError(f"sync-manifest nodes must be array: {source_root}")
    synced_at = str(manifest.get("synced_at") or "")
    documents: list[PlannedDocument] = []
    stats = {
        "node_count": 0,
        "full_count": 0,
        "empty_count": 0,
        "unsupported_count": 0,
        "asset_file_count": 0,
    }
    for record in nodes:
        if not isinstance(record, dict):
            continue
        stats["node_count"] += 1
        relative_dir = _safe_relative_dir(record.get("relative_path"))
        source_dir = source_root / relative_dir
        obj_type = str(record.get("obj_type") or "")
        if obj_type != "docx":
            stats["unsupported_count"] += 1
            continue
        content_path = source_dir / "content.md"
        if not content_path.is_file():
            stats["unsupported_count"] += 1
            continue
        content = content_path.read_text(encoding="utf-8", errors="replace")
        title = str(record.get("title") or "untitled")
        assessment = assess_docx_markdown(content, title)
        if not assessment.indexable:
            stats["empty_count" if assessment.kind == "empty" else "unsupported_count"] += 1
            continue
        node_token = str(record.get("node_token") or "")
        document_payload = _load_json(source_dir / "document.json") if (source_dir / "document.json").is_file() else {}
        node_payload = _load_json(source_dir / "node.json") if (source_dir / "node.json").is_file() else {}
        content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        documents.append(
            PlannedDocument(
                source_dir=source_dir,
                relative_dir=relative_dir,
                target_name=_target_name(title, node_token, str(relative_dir)),
                title=title,
                node_token=node_token,
                document_id=str(document_payload.get("document_id") or record.get("obj_token") or ""),
                revision_id=str(document_payload.get("revision_id") or record.get("revision_id") or ""),
                source_url=str(node_payload.get("url") or manifest.get("root_url") or ""),
                synced_at=synced_at,
                content=content,
                content_sha256=content_sha256,
            )
        )
        stats["full_count"] += 1
        assets_dir = source_dir / "assets"
        if assets_dir.is_dir():
            stats["asset_file_count"] += sum(1 for item in assets_dir.rglob("*") if item.is_file())
    return documents, stats


def _write_package(source_root: Path, target_root: Path) -> dict[str, object]:
    documents, stats = _plan_package(source_root)
    for document in documents:
        target_dir = target_root / document.relative_dir
        target_path = target_dir / document.target_name
        write_text_file(target_path, _render_document(document))
        assets_dir = document.source_dir / "assets"
        if assets_dir.is_dir():
            shutil.copytree(assets_dir, target_dir / "assets", dirs_exist_ok=True)
    return {
        **stats,
        "source_root": str(source_root),
        "target_root": str(target_root),
        "document_count": len(documents),
    }


def discover_package_roots(source_root: Path) -> list[tuple[str, Path]]:
    if (source_root / "sync-manifest.json").is_file():
        return [(source_root.name, source_root)]
    packages = []
    for child in sorted(source_root.iterdir() if source_root.exists() else []):
        if child.is_dir() and (child / "sync-manifest.json").is_file():
            packages.append((child.name, child))
    if not packages:
        raise MirrorPromotionError(f"no Lark source packages found under: {source_root}")
    return packages


def validate_clean_mirror(root: Path, *, expected_documents: int | None = None) -> dict[str, object]:
    markdown_files = [path for path in root.rglob("*.md") if path.is_file()]
    forbidden = []
    json_files = []
    invalid_frontmatter = []
    hash_mismatches = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.name in FORBIDDEN_MIRROR_NAMES:
            forbidden.append(str(path))
        if path.suffix.lower() == ".json":
            json_files.append(str(path))
    for path in markdown_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if not text.startswith("---\n") or "\nmirror_schema: 1\n" not in text[:1000]:
            invalid_frontmatter.append(str(path))
            continue
        end = text.find("\n---\n", 4)
        match = re.search(r'^content_sha256:\s*("[0-9a-f]{64}")\s*$', text[:end], re.MULTILINE)
        if end < 0 or not match:
            hash_mismatches.append(str(path))
            continue
        expected_hash = json.loads(match.group(1))
        actual_hash = hashlib.sha256(text[end + 5 :].encode("utf-8")).hexdigest()
        if actual_hash != expected_hash:
            hash_mismatches.append(str(path))
    ok = not forbidden and not json_files and not invalid_frontmatter and not hash_mismatches
    if expected_documents is not None and len(markdown_files) != expected_documents:
        ok = False
    return {
        "ok": ok,
        "root": str(root),
        "markdown_count": len(markdown_files),
        "expected_documents": expected_documents,
        "forbidden_files": forbidden,
        "json_files": json_files,
        "invalid_frontmatter": invalid_frontmatter,
        "hash_mismatches": hash_mismatches,
    }


def promote_package(source_root: Path, target_root: Path, *, write: bool) -> dict[str, object]:
    source = source_root.expanduser().resolve()
    target = target_root.expanduser().resolve()
    documents, stats = _plan_package(source)
    if not write:
        return {"ok": True, "write": False, "source_root": str(source), "target_root": str(target), **stats}
    temp_root = target.parent / f".{target.name}.promote.tmp"
    ensure_clean_dir(temp_root)
    try:
        result = _write_package(source, temp_root)
        validation = validate_clean_mirror(temp_root, expected_documents=len(documents))
        if not validation["ok"]:
            raise MirrorPromotionError(f"clean mirror validation failed: {validation}")
        backup_root = publish_temp_tree(temp_root, target)
        remove_tree(backup_root)
        validation["root"] = str(target)
        return {
            "ok": True,
            "write": True,
            **result,
            "source_root": str(source),
            "target_root": str(target),
            "validation": validation,
        }
    finally:
        remove_tree(temp_root)


def normalize_collection(source_root: Path, target_root: Path, *, write: bool) -> dict[str, object]:
    source = source_root.expanduser().resolve()
    target = target_root.expanduser().resolve()
    packages = discover_package_roots(source)
    plans = [(name, package, *_plan_package(package)) for name, package in packages]
    totals = {
        "package_count": len(plans),
        "node_count": sum(stats["node_count"] for _, _, _, stats in plans),
        "full_count": sum(stats["full_count"] for _, _, _, stats in plans),
        "empty_count": sum(stats["empty_count"] for _, _, _, stats in plans),
        "unsupported_count": sum(stats["unsupported_count"] for _, _, _, stats in plans),
        "asset_file_count": sum(stats["asset_file_count"] for _, _, _, stats in plans),
    }
    if not write:
        return {"ok": True, "write": False, "source_root": str(source), "target_root": str(target), **totals}
    temp_root = target.parent / f".{target.name}.normalize.tmp"
    ensure_clean_dir(temp_root)
    package_results = []
    try:
        for name, package, _, _ in plans:
            result = _write_package(package, temp_root / name)
            package_results.append(
                {
                    "namespace": name,
                    "source_root": str(package),
                    "target_root": str(target / name),
                    "node_count": result["node_count"],
                    "document_count": result["document_count"],
                    "empty_count": result["empty_count"],
                    "unsupported_count": result["unsupported_count"],
                    "asset_file_count": result["asset_file_count"],
                }
            )
        validation = validate_clean_mirror(temp_root, expected_documents=totals["full_count"])
        if not validation["ok"]:
            raise MirrorPromotionError(f"clean mirror validation failed: {validation}")
        backup_root = publish_temp_tree(temp_root, target)
        remove_tree(backup_root)
        validation["root"] = str(target)
        return {
            "ok": True,
            "write": True,
            "source_root": str(source),
            "target_root": str(target),
            **totals,
            "packages": package_results,
            "validation": validation,
        }
    finally:
        remove_tree(temp_root)
