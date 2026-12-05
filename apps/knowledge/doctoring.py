from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path

from .config import default_config, mapping_rules, model_cache_dirs, validate_configuration
from .curation import validate_curated_tree
from .indexing import CATALOG_PATH, CONCEPTS_PATH, DOC_CONCEPTS_PATH, FTS_PATH, GRAPH_PATH, MANIFEST_PATH, load_catalog, parse_frontmatter
from .paths import AGENT_ROOT, APP_DIR, CONF_DIR, KB_ROOT, display_path
from .vectoring import vector_index_dir


CORE_REQUIRED_KB_DIRS = [
    KB_ROOT,
    KB_ROOT / "domains",
    KB_ROOT / "index",
]

LOCAL_KB_DIRS = [
    KB_ROOT / "inbox",
    KB_ROOT / "archive",
    KB_ROOT / "mirror",
    KB_ROOT / "index" / "vector",
]

REQUIRED_FILES = [
    AGENT_ROOT / ".gitignore",
    KB_ROOT / "INDEX.md",
    KB_ROOT / "taxonomy.md",
    KB_ROOT / "domains" / "_index.md",
    APP_DIR / "app.json",
    AGENT_ROOT / "configs" / "knowledge.yaml",
    AGENT_ROOT / "configs" / "knowledge-models.yaml",
    CONF_DIR / "jieba-domain-terms.txt",
    CONF_DIR / "fts-stopwords.txt",
]

REQUIRED_FRONTMATTER = [
    "title",
    "domain",
    "slug",
    "status",
    "confidence",
    "modality",
    "tags",
    "source",
    "created",
]

SECRET_VALUE_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\b")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(token|secret|api[_-]?key|password|cookie|authorization|bearer|webhook)\b"
            r"\s*[:=]\s*['\"]?[A-Za-z0-9_./~+:-]{12,}"
        ),
    ),
    ("assigned_lark_id", re.compile(r"(?i)\b(open_id|chat_id)\b\s*[:=]\s*['\"]?[A-Za-z0-9_-]{10,}")),
]

PDF_TOOLS = ["pdfimages", "pdftoppm", "pdfinfo", "pdftotext"]


def _sqlite_counts() -> dict[str, int]:
    if not FTS_PATH.exists():
        return {}
    conn = sqlite3.connect(FTS_PATH)
    try:
        return {
            "entries": int(conn.execute("select count(*) from entries").fetchone()[0]),
            "chunks": int(conn.execute("select count(*) from chunks").fetchone()[0]),
        }
    finally:
        conn.close()


def _domain_frontmatter_errors() -> list[str]:
    errors: list[str] = []
    for root in [KB_ROOT / "domains", KB_ROOT / "inbox", KB_ROOT / "archive"]:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.md")):
            if path.name.startswith("_"):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            frontmatter, _ = parse_frontmatter(text)
            missing = []
            for key in REQUIRED_FRONTMATTER:
                value = frontmatter.get(key)
                if key not in frontmatter or value == "" or value == [] or value is None:
                    missing.append(key)
            if missing:
                errors.append(f"{display_path(path)} missing {', '.join(missing)}")
    return errors


def _source_drift(entries: list[dict[str, object]]) -> list[str]:
    missing: list[str] = []
    for row in entries:
        source_path = AGENT_ROOT / str(row.get("source_path") or "")
        if not source_path.exists():
            missing.append(str(row.get("source_path") or ""))
            if len(missing) >= 20:
                break
    return missing


def _sensitive_hits() -> list[str]:
    hits: list[str] = []
    roots = [KB_ROOT / "domains", KB_ROOT / "inbox", KB_ROOT / "archive"]
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.md")):
            text = path.read_text(encoding="utf-8", errors="replace")
            for name, pattern in SECRET_VALUE_PATTERNS:
                if pattern.search(text):
                    hits.append(f"{display_path(path)}:{name}")
                    break
            if len(hits) >= 20:
                return hits
    return hits


def _graph_count() -> int:
    if not GRAPH_PATH.exists():
        return 0
    return sum(1 for line in GRAPH_PATH.read_text(encoding="utf-8").splitlines() if line.strip())


def _jsonl_count(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _cache_path_errors(cache_paths: dict[str, Path]) -> list[str]:
    errors: list[str] = []
    for name, path in sorted(cache_paths.items()):
        if _is_under(path, KB_ROOT):
            errors.append(f"{name}: {display_path(path)}")
    return errors


def _domain_dirs(rules: list[object]) -> list[Path]:
    domain_root = KB_ROOT / "domains"
    domains = {rule.domain for rule in rules if getattr(rule, "domain", "")}
    if domain_root.exists():
        domains.update(path.name for path in domain_root.iterdir() if path.is_dir() and not path.name.startswith("."))
    return [domain_root / domain for domain in sorted(domains)]


def run_doctor() -> dict[str, object]:
    entries = load_catalog(CATALOG_PATH)
    sqlite_counts = _sqlite_counts()
    config_errors: list[str] = []
    cfg: dict[str, object] = {}
    rules: list[object] = []
    try:
        validate_configuration()
        cfg = default_config()
        rules = list(mapping_rules())
    except (OSError, ValueError, KeyError, json.JSONDecodeError, re.error) as exc:
        config_errors.append(f"{type(exc).__name__}: {exc}")
    cache_paths = model_cache_dirs(cfg)
    cache_errors = _cache_path_errors(cache_paths)
    domain_dirs = _domain_dirs(rules)
    core_dirs = {display_path(path): path.exists() and path.is_dir() for path in CORE_REQUIRED_KB_DIRS}
    local_dirs = {display_path(path): path.exists() and path.is_dir() for path in [*LOCAL_KB_DIRS, *domain_dirs]}
    dirs = {**core_dirs, **local_dirs}
    files = {display_path(path): path.exists() and path.is_file() for path in REQUIRED_FILES}
    index_files = {
        display_path(CATALOG_PATH): CATALOG_PATH.exists(),
        display_path(MANIFEST_PATH): MANIFEST_PATH.exists(),
        display_path(FTS_PATH): FTS_PATH.exists(),
        display_path(GRAPH_PATH): GRAPH_PATH.exists(),
        display_path(CONCEPTS_PATH): CONCEPTS_PATH.exists(),
        display_path(DOC_CONCEPTS_PATH): DOC_CONCEPTS_PATH.exists(),
    }
    pdf_tools = {name: bool(shutil.which(name)) for name in PDF_TOOLS}
    frontmatter_errors = _domain_frontmatter_errors()
    curation = validate_curated_tree()
    drift = _source_drift(entries)
    sensitive_hits = _sensitive_hits()
    count_mismatch = bool(sqlite_counts) and sqlite_counts.get("entries") != len(entries)
    checks = {
        "agent_root": AGENT_ROOT.exists(),
        "kb_dirs": all(core_dirs.values()),
        "kb_local_dirs": all(local_dirs.values()),
        "kb_files": all(files.values()),
        "index_files": all(index_files.values()) if entries else CATALOG_PATH.exists(),
        "catalog_fts_counts": not count_mismatch,
        "source_drift": not drift,
        "frontmatter": not frontmatter_errors,
        "curated_docs": bool(curation.get("ok")),
        "sensitive_scan": not sensitive_hits,
        "model_cache_outside_kb": not cache_errors,
        "configuration": not config_errors,
    }
    errors: list[str] = []
    warnings: list[str] = []
    if not checks["kb_dirs"]:
        errors.append("missing required KB core directories")
    if not checks["kb_local_dirs"]:
        warnings.append("missing local or derived KB directories")
    if not checks["kb_files"]:
        errors.append("missing required KB files")
    errors.extend(f"configuration: {item}" for item in config_errors)
    if count_mismatch:
        errors.append(f"catalog/fts count mismatch: catalog={len(entries)} fts={sqlite_counts.get('entries')}")
    if not all(pdf_tools.values()):
        missing = ", ".join(name for name, ok in pdf_tools.items() if not ok)
        warnings.append(f"missing PDF tool(s): {missing}")
    errors.extend(f"source missing: {item}" for item in drift)
    errors.extend(frontmatter_errors)
    errors.extend(f"curated doc: {item}" for item in curation.get("errors", []) or [])
    warnings.extend(f"curated doc: {item}" for item in curation.get("warnings", []) or [])
    errors.extend(f"sensitive value: {item}" for item in sensitive_hits)
    errors.extend(f"model cache must be runtime data, not knowledge data: {item}" for item in cache_errors)
    return {
        "app": "kb-runtime",
        "ok": not errors,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
        "dirs": dirs,
        "files": files,
        "index_files": index_files,
        "pdf_tools": pdf_tools,
        "curation": curation,
        "derived_paths": {
            "catalog": display_path(CATALOG_PATH),
            "manifest": display_path(MANIFEST_PATH),
            "fts_db": display_path(FTS_PATH),
            "graph": display_path(GRAPH_PATH),
            "concepts": display_path(CONCEPTS_PATH),
            "document_concepts": display_path(DOC_CONCEPTS_PATH),
            "vector": display_path(vector_index_dir(default_config())),
        },
        "cache_paths": {name: display_path(path) for name, path in sorted(cache_paths.items())},
        "catalog_entries": len(entries),
        "sqlite_counts": sqlite_counts,
        "graph_edges": _graph_count(),
        "concepts": _jsonl_count(CONCEPTS_PATH),
        "document_concepts": _jsonl_count(DOC_CONCEPTS_PATH),
    }
