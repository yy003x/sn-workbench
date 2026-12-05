from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .config import default_config, mapping_rules, tokenizer_settings
from apps.workspace.mirror_content import assess_mirror_path
from .paths import KB_ROOT, active_project_id, default_path, display_path, resolve_agent_path
from apps.workspace import run_journal


CATALOG_DIR = KB_ROOT / "index" / "catalog"
FTS_DIR = KB_ROOT / "index" / "fts"
GRAPH_DIR = KB_ROOT / "index" / "graph"
RETRIEVAL_DIR = KB_ROOT / "index" / "retrieval"
CATALOG_PATH = CATALOG_DIR / "entries.jsonl"
MANIFEST_PATH = CATALOG_DIR / "manifest.jsonl"
FTS_PATH = FTS_DIR / "kb-fts.sqlite"
GRAPH_PATH = GRAPH_DIR / "edges.jsonl"
CONCEPTS_PATH = GRAPH_DIR / "concepts.jsonl"
DOC_CONCEPTS_PATH = GRAPH_DIR / "document-concepts.jsonl"
TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")
CONCEPT_SPLIT_RE = re.compile(r"[\\/\s#|:：,，.。()\[\]{}<>《》\"'`]+")
SOURCE_PRIORITY = {
    "domains": 100,
    "reference": 70,
    "processed": 65,
    "mirror": 50,
}
CONFIDENCE_QUALITY = {
    "verified": 1.0,
    "observed": 0.7,
    "inferred": 0.45,
    "unknown": 0.2,
}
LOW_VALUE_CONCEPTS = {
    "content",
    "index",
    "readme",
    "md",
    "txt",
    "doc",
    "docs",
    "draft",
    "output",
    "outputs",
}
_JIEBA = None
_STOPWORDS: set[str] | None = None
_TOKENIZER_SETTINGS: dict[str, object] | None = None


def _read_word_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    words: list[str] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            value = line.strip()
            if not value or value.startswith("#"):
                continue
            words.append(value)
    return words


def _configured_tokenizer() -> dict[str, object]:
    global _TOKENIZER_SETTINGS
    if _TOKENIZER_SETTINGS is None:
        _TOKENIZER_SETTINGS = tokenizer_settings()
    return _TOKENIZER_SETTINGS


@dataclass(frozen=True)
class SourceSpec:
    root: Path
    source: str
    domain: str
    provider: str = ""
    readonly: bool = True


@dataclass
class Entry:
    id: str
    source: str
    domain: str
    modality: str
    source_path: str
    title: str
    tags: list[str]
    status: str
    confidence: str
    file_hash: str
    content_hash: str
    metadata_hash: str
    ingest_at: str
    indexed_at: str
    source_updated_at: str
    source_priority: int
    quality_score: float
    owner: str = ""
    source_version: str = ""
    provider: str = ""
    slug: str = ""
    aliases: list[str] | None = None
    related: list[str] | None = None
    content_kind: str = "full"
    indexable: bool = True

    def asdict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "source": self.source,
            "domain": self.domain,
            "modality": self.modality,
            "source_path": self.source_path,
            "title": self.title,
            "tags": self.tags,
            "status": self.status,
            "confidence": self.confidence,
            "file_hash": self.file_hash,
            "content_hash": self.content_hash,
            "metadata_hash": self.metadata_hash,
            "ingest_at": self.ingest_at,
            "indexed_at": self.indexed_at,
            "source_updated_at": self.source_updated_at,
            "source_priority": self.source_priority,
            "quality_score": self.quality_score,
            "owner": self.owner,
            "source_version": self.source_version,
            "provider": self.provider,
            "slug": self.slug,
            "aliases": self.aliases or [],
            "related": self.related or [],
            "content_kind": self.content_kind,
            "indexable": self.indexable,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def text_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_source_path(source_path: str) -> str:
    return source_path.strip().lstrip("./")


def stable_id(source: str, source_path: str) -> str:
    canonical = canonical_source_path(source_path)
    return hashlib.sha256(f"{source}\x1f{canonical}".encode("utf-8")).hexdigest()[:16]


def source_updated_at(path: Path) -> str:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")


def metadata_hash(frontmatter: dict[str, object]) -> str:
    return text_hash(json.dumps(frontmatter, ensure_ascii=False, sort_keys=True, default=str))


def quality_score(source: str, confidence: str, status: str) -> float:
    score = CONFIDENCE_QUALITY.get(confidence, CONFIDENCE_QUALITY["unknown"])
    if source == "domains":
        score += 0.1
    if status == "needs-review":
        score -= 0.2
    if status in {"deleted", "archived"}:
        score = 0.0
    return round(max(0.0, min(1.0, score)), 3)


def _jieba():
    global _JIEBA
    if _JIEBA is None:
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="pkg_resources is " + "deprec" + "ated as an API.*")
            try:
                import jieba
            except ModuleNotFoundError:
                _JIEBA = False
                return None

        FTS_DIR.mkdir(parents=True, exist_ok=True)
        jieba.dt.cache_file = str(FTS_DIR / "jieba.cache")
        jieba.setLogLevel(logging.WARNING)
        user_dict = _configured_tokenizer().get("user_dict")
        for term in _read_word_list(user_dict) if isinstance(user_dict, Path) else []:
            jieba.add_word(term)
        _JIEBA = jieba
    if _JIEBA is False:
        return None
    return _JIEBA


def stopwords() -> set[str]:
    global _STOPWORDS
    if _STOPWORDS is None:
        stopword_path = _configured_tokenizer().get("stopwords")
        words = _read_word_list(stopword_path) if isinstance(stopword_path, Path) else []
        _STOPWORDS = {word.casefold() for word in words}
    return _STOPWORDS


def tokenize_zh(text: str, *, dedupe: bool = False) -> list[str]:
    tokens: list[str] = []
    seen: set[str] = set()
    ignored = stopwords()
    segmenter = _jieba()
    mode = str(_configured_tokenizer().get("mode") or "search")
    if segmenter:
        words = segmenter.cut_for_search(text or "") if mode == "search" else segmenter.cut(text or "")
    else:
        words = TOKEN_RE.findall((text or "").casefold())
    for word in words:
        for token in TOKEN_RE.findall(word.casefold()):
            if not token or token in ignored:
                continue
            if len(token) == 1 and not token.isascii():
                continue
            if dedupe:
                if token in seen:
                    continue
                seen.add(token)
            tokens.append(token)
    return tokens


def tokenized_text(text: str) -> str:
    return " ".join(tokenize_zh(text))


def normalize_concept(value: object) -> str:
    raw = str(value or "").strip().casefold()
    if not raw:
        return ""
    tokens: list[str] = []
    for part in CONCEPT_SPLIT_RE.split(raw):
        if not part:
            continue
        tokens.extend(TOKEN_RE.findall(part))
    if not tokens:
        return ""
    return " ".join(token for token in tokens if token)


def concept_id(kind: str, normalized: str) -> str:
    return "concept:" + hashlib.sha1(f"{kind}\x1f{normalized}".encode("utf-8")).hexdigest()[:16]


def _path_concept_parts(source_path: str) -> list[str]:
    parts: list[str] = []
    path = Path(source_path)
    for part in [*path.parts[-5:-1], path.stem]:
        for item in re.split(r"[-_~]+", part):
            value = item.strip()
            if value:
                parts.append(value)
    return parts


def _concept_candidate(kind: str, name: object, rel: str, weight: float, evidence: str) -> dict[str, object] | None:
    display = str(name or "").strip()
    normalized = normalize_concept(display)
    if not normalized or normalized in LOW_VALUE_CONCEPTS:
        return None
    if len(normalized) < 2 and not normalized.isascii():
        return None
    return {
        "kind": kind,
        "name": display,
        "normalized": normalized,
        "rel": rel,
        "weight": weight,
        "evidence": evidence,
    }


def concept_candidates(entry: dict[str, object]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []

    def add(kind: str, name: object, rel: str, weight: float, evidence: str) -> None:
        candidate = _concept_candidate(kind, name, rel, weight, evidence)
        if candidate:
            rows.append(candidate)

    add("domain", entry.get("domain"), "in_domain", 1.0, "domain")
    add("source", entry.get("source"), "from_source", 0.45, "source")
    add("provider", entry.get("provider") or entry.get("owner"), "from_provider", 0.55, "provider")
    add("slug", entry.get("slug"), "has_slug", 0.8, "slug")
    for tag in entry.get("tags", []) or []:
        add("tag", tag, "has_tag", 1.8, "tags")
    for alias in entry.get("aliases", []) or []:
        add("alias", alias, "has_alias", 1.25, "aliases")
    for related in entry.get("related", []) or []:
        add("related", related, "related_to", 1.0, "related")
    for token in tokenize_zh(str(entry.get("title") or ""), dedupe=True)[:12]:
        add("title_token", token, "mentions_title_token", 1.1, "title")
    for part in _path_concept_parts(str(entry.get("source_path") or ""))[:10]:
        add("path", part, "mentions_path", 0.75, "source_path")
    return rows


def ensure_index_dirs() -> None:
    for path in [CATALOG_DIR, FTS_DIR, GRAPH_DIR, RETRIEVAL_DIR]:
        path.mkdir(parents=True, exist_ok=True)


def parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    raw = text[4:end].strip()
    body = text[end + 4 :].lstrip("\n")
    data: dict[str, object] = {}
    for line in raw.splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value.startswith("[") and value.endswith("]"):
            data[key] = [item.strip().strip("\"'") for item in value[1:-1].split(",") if item.strip()]
        else:
            data[key] = value.strip("\"'")
    return data, body


def title_from_markdown(path: Path, text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return path.stem


def tags_from_frontmatter(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if isinstance(value, str) and value:
        return [item.strip() for item in value.split(",") if item.strip()]
    return []


def _processed_payload(path: Path) -> dict[str, object] | None:
    if path.suffix.lower() != ".json":
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or "content" not in payload:
        return None
    return payload


def _processed_content(payload: dict[str, object]) -> str:
    content = payload.get("content") if isinstance(payload.get("content"), dict) else {}
    assert isinstance(content, dict)
    pieces: list[str] = []
    for key in ["text", "ocr_text", "visual_summary", "transcript", "summary"]:
        value = str(content.get(key) or "").strip()
        if value:
            pieces.append(value)
    merged = content.get("merged_json")
    if merged:
        pieces.append(json.dumps(merged, ensure_ascii=False, sort_keys=True))
    timeline = content.get("timeline")
    if isinstance(timeline, list):
        for item in timeline:
            if not isinstance(item, dict):
                continue
            text = " ".join(
                str(item.get(key) or "").strip()
                for key in ["ocr_text", "visual_summary"]
                if str(item.get(key) or "").strip()
            )
            if text:
                pieces.append(f"{item.get('time_s', 0)}s {text}")
    return "\n\n".join(pieces).strip()


def _build_processed_entry(path: Path, spec: SourceSpec, ingest_at: str, payload: dict[str, object]) -> tuple[Entry, str]:
    digest = file_hash(path)
    metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    assert isinstance(metadata, dict)
    original_source = str(payload.get("source_path") or "")
    source_path = canonical_source_path(display_path(path))
    modality = str(payload.get("modality") or metadata.get("modality") or "doc")
    title = str(metadata.get("title") or Path(original_source).stem or path.stem)
    domain = str(metadata.get("domain") or spec.domain)
    status = "active" if bool(payload.get("ok", True)) else "needs-review"
    confidence = str(payload.get("confidence") or "observed")
    tags = tags_from_frontmatter(metadata.get("tags"))
    if modality not in tags:
        tags.append(modality)
    body = _processed_content(payload) or path.read_text(encoding="utf-8", errors="ignore")
    meta_for_hash = {
        "metadata": metadata,
        "modality": modality,
        "original_source_path": original_source,
        "source_hash": payload.get("source_hash", ""),
        "processor_versions": payload.get("processor_versions", {}),
    }
    entry = Entry(
        id=stable_id(spec.source, source_path),
        source=spec.source,
        domain=domain,
        modality=modality,
        source_path=source_path,
        title=title,
        tags=tags,
        status=status,
        confidence=confidence,
        file_hash=digest,
        content_hash=text_hash(body),
        metadata_hash=metadata_hash(meta_for_hash),
        ingest_at=ingest_at,
        indexed_at=ingest_at,
        source_updated_at=source_updated_at(path),
        source_priority=SOURCE_PRIORITY.get(spec.source, 10),
        quality_score=quality_score(spec.source, confidence, status),
        owner=spec.provider or "kb-runtime",
        source_version=str(payload.get("source_hash") or digest)[:12],
        provider=spec.provider,
        slug=Path(original_source).stem or path.stem,
        aliases=[original_source] if original_source else [],
        related=[],
    )
    return entry, body


def source_specs(source: str = "all", domain: str | None = None, path: str | None = None) -> list[SourceSpec]:
    specs: list[SourceSpec] = []
    if source in {"all", "processed"}:
        configured_paths = default_config().get("paths", {})
        configured_paths = configured_paths if isinstance(configured_paths, dict) else {}
        has_runtime_root = bool(os.environ.get("KNOWLEDGE_RUNTIME_ROOT") or os.environ.get("KNOWLEDGE_RUNTIME_KB_ROOT"))
        runs_root = os.environ.get("KNOWLEDGE_RUNTIME_RUNS_ROOT", "").strip()
        if has_runtime_root and runs_root:
            processed_root = resolve_agent_path(runs_root) / "processed"
        else:
            configured_processed = str(configured_paths.get("processed_root") or "").strip()
            processed_root = resolve_agent_path(configured_processed) if configured_processed else default_path("processed_root")
        if path:
            processed_root = resolve_agent_path(path)
        specs.append(SourceSpec(processed_root, "processed", domain or "ai-agent", "kb-runtime", False))
    if source in {"all", "domains"}:
        domain_root = KB_ROOT / "domains"
        if path:
            domain_root = resolve_agent_path(path)
        if domain:
            specs.append(SourceSpec(domain_root / domain if domain_root.name == "domains" else domain_root, "domains", domain, "kb-runtime", False))
        else:
            for child in sorted(domain_root.iterdir()) if domain_root.exists() else []:
                if child.is_dir() and not child.name.startswith("."):
                    specs.append(SourceSpec(child, "domains", child.name, "kb-runtime", False))
    if source in {"all", "mirror"}:
        mirror_root = KB_ROOT / "mirror"
        if path:
            mirror_root = resolve_agent_path(path)
        if domain:
            specs.append(SourceSpec(mirror_root, "mirror", domain, "kb-runtime", True))
        else:
            for child in sorted(mirror_root.iterdir()) if mirror_root.exists() else []:
                if child.is_dir() and not child.name.startswith("."):
                    specs.append(SourceSpec(child, "mirror", domain_from_mirror(child.name), "kb-runtime", True))
    if source in {"all", "reference"}:
        for rule in mapping_rules():
            if rule.source != "reference":
                continue
            if domain and rule.domain != domain:
                continue
            if path and rule.path != resolve_agent_path(path):
                continue
            specs.append(SourceSpec(rule.path, "reference", rule.domain, rule.provider, True))
    return specs


def is_project_knowledge_path(path: Path) -> bool:
    try:
        path.resolve().relative_to(KB_ROOT.resolve())
    except ValueError:
        return False
    return True


def is_reference_excluded_path(path: Path) -> bool:
    if is_project_knowledge_path(path):
        return True
    source_package_root = KB_ROOT.parent / "outputs" / "lark-knowledge"
    try:
        path.resolve().relative_to(source_package_root.resolve())
    except ValueError:
        return False
    return True


def domain_from_mirror(name: str) -> str:
    if name in {"internal-alignment", "rd-infrastructure", "server-side", "team-learning", "team-weekly-reports"}:
        return "engineering"
    return "ai-agent"


def iter_markdown_files(spec: SourceSpec, max_file_mb: int, include_ext: Iterable[str], limit: int = 0) -> Iterable[Path]:
    include = {ext.lower() for ext in include_ext}
    max_bytes = max_file_mb * 1024 * 1024
    count = 0
    if not spec.root.exists():
        return
    for dirpath, dirnames, filenames in os.walk(spec.root):
        dirnames[:] = sorted(
            name for name in dirnames if not name.startswith(".") and name not in {"raw", "__pycache__", "node_modules"}
        )
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() not in include:
                continue
            if path.suffix.lower() == ".json" and spec.source != "processed":
                continue
            try:
                if path.stat().st_size > max_bytes:
                    continue
            except OSError:
                continue
            yield path
            count += 1
            if limit and count >= limit:
                return


def build_entry(path: Path, spec: SourceSpec, ingest_at: str) -> tuple[Entry, str]:
    processed = _processed_payload(path) if spec.source == "processed" else None
    if processed:
        return _build_processed_entry(path, spec, ingest_at, processed)
    text = path.read_text(encoding="utf-8", errors="ignore")
    frontmatter, body = parse_frontmatter(text)
    digest = file_hash(path)
    source_path = canonical_source_path(display_path(path))
    title = str(frontmatter.get("title") or title_from_markdown(path, body or text))
    domain = str(frontmatter.get("domain") or spec.domain)
    status = str(frontmatter.get("status") or "active")
    confidence = str(frontmatter.get("confidence") or ("verified" if spec.source == "domains" else "observed"))
    tags = tags_from_frontmatter(frontmatter.get("tags"))
    slug = str(frontmatter.get("slug") or path.stem)
    aliases = tags_from_frontmatter(frontmatter.get("aliases"))
    related = tags_from_frontmatter(frontmatter.get("related"))
    content = body or text
    owner = spec.provider or spec.source
    entry = Entry(
        id=stable_id(spec.source, source_path),
        source=spec.source,
        domain=domain,
        modality=str(frontmatter.get("modality") or "doc"),
        source_path=source_path,
        title=title,
        tags=tags,
        status=status,
        confidence=confidence,
        file_hash=digest,
        content_hash=text_hash(content),
        metadata_hash=metadata_hash(frontmatter),
        ingest_at=ingest_at,
        indexed_at=ingest_at,
        source_updated_at=source_updated_at(path),
        source_priority=SOURCE_PRIORITY.get(spec.source, 10),
        quality_score=quality_score(spec.source, confidence, status),
        owner=owner,
        source_version=digest[:12],
        provider=spec.provider,
        slug=slug,
        aliases=aliases,
        related=related,
    )
    return entry, content


def write_jsonl(path: Path, rows: Iterable[dict[str, object]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    count = 0
    with tmp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
            count += 1
    tmp.replace(path)
    return count


def _record_index_writes(paths: Iterable[Path]) -> None:
    project_id = active_project_id()
    if not project_id:
        raise RuntimeError("project is required to record sn-knowledge index writes")
    run_journal.record_configured_writes(
        skill="sn-knowledge",
        project_id=project_id,
        targets=paths,
        metadata={"kind": "knowledge_index"},
    )


def build_concept_graph(entries: list[dict[str, object]]) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    concepts: dict[str, dict[str, object]] = {}
    doc_concepts: list[dict[str, object]] = []
    for entry in entries:
        entry_id = str(entry["id"])
        seen_for_doc: dict[str, dict[str, object]] = {}
        for candidate in concept_candidates(entry):
            cid = concept_id(str(candidate["kind"]), str(candidate["normalized"]))
            concept = concepts.setdefault(
                cid,
                {
                    "id": cid,
                    "kind": candidate["kind"],
                    "name": candidate["name"],
                    "normalized": candidate["normalized"],
                    "doc_count": 0,
                },
            )
            existing = seen_for_doc.get(cid)
            if existing:
                if float(candidate["weight"]) > float(existing["weight"]):
                    existing.update(candidate)
                continue
            row = {
                "doc_id": entry_id,
                "concept_id": cid,
                "source_path": entry["source_path"],
                "rel": candidate["rel"],
                "weight": candidate["weight"],
                "evidence": candidate["evidence"],
                "concept": candidate["name"],
                "concept_kind": candidate["kind"],
                "concept_normalized": candidate["normalized"],
            }
            seen_for_doc[cid] = row
            doc_concepts.append(row)
            concept["doc_count"] = int(concept["doc_count"]) + 1
    edges = [
        {
            "src": row["doc_id"],
            "dst": row["concept_id"],
            "rel": row["rel"],
            "source_path": row["source_path"],
            "concept": row["concept"],
            "concept_kind": row["concept_kind"],
            "weight": row["weight"],
        }
        for row in doc_concepts
    ]
    concept_rows = sorted(concepts.values(), key=lambda item: (str(item["kind"]), str(item["normalized"])))
    doc_concepts.sort(key=lambda item: (str(item["doc_id"]), str(item["concept_kind"]), str(item["concept_normalized"])))
    edges.sort(key=lambda item: (str(item["src"]), str(item["dst"]), str(item["rel"])))
    return concept_rows, doc_concepts, edges


def load_catalog(path: Path = CATALOG_PATH) -> list[dict[str, object]]:
    if not path.exists():
        return []
    rows: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def init_fts(conn: sqlite3.Connection) -> None:
    conn.execute("drop table if exists entries")
    conn.execute("drop table if exists chunks")
    conn.execute("drop table if exists chunks_fts")
    conn.execute(
        """
        create table entries (
            id text primary key,
            source text not null,
            domain text not null,
            modality text not null,
            source_path text not null,
            title text not null,
            tags text not null,
            status text not null,
            confidence text not null,
            file_hash text not null,
            content_hash text,
            metadata_hash text,
            indexed_at text,
            source_updated_at text,
            source_priority integer,
            quality_score real,
            owner text,
            source_version text,
            provider text,
            slug text
        )
        """
    )
    conn.execute(
        """
        create table chunks (
            id text primary key,
            entry_id text not null,
            chunk_index integer not null,
            content text not null
        )
        """
    )
    conn.execute(
        """
        create virtual table chunks_fts using fts5(
            content_tokens,
            title_tokens,
            tags_tokens,
            path_tokens,
            entry_id unindexed,
            chunk_id unindexed,
            tokenize='unicode61'
        )
        """
    )


def chunk_text(text: str, size: int, overlap: int, min_chars: int) -> list[str]:
    text = text.replace("\r\n", "\n").strip()
    if len(text) < min_chars:
        return []
    if len(text) <= size:
        return [text]
    step = max(1, size - overlap)
    chunks: list[str] = []
    for start in range(0, len(text), step):
        piece = text[start : start + size].strip()
        if len(piece) >= min_chars:
            chunks.append(piece)
    return chunks


def rebuild_index(
    *,
    source: str = "all",
    domain: str | None = None,
    path: str | None = None,
    limit: int = 0,
    include_ext: Iterable[str] = (".md", ".txt"),
    max_file_mb: int = 2,
    chunk_chars: int = 900,
    chunk_overlap: int = 120,
    min_chunk_chars: int = 40,
) -> dict[str, object]:
    ensure_index_dirs()
    specs = source_specs(source, domain, path)
    ingest_at = utc_now()
    entries: list[dict[str, object]] = []
    manifest: list[dict[str, object]] = []
    chunk_rows: list[tuple[str, str, int, str, str, str, str, str]] = []
    seen_source_paths: set[str] = set()
    seen_processed_versions: set[str] = set()
    file_count = 0
    chunk_count = 0
    for spec in specs:
        for file_path in iter_markdown_files(spec, max_file_mb, include_ext, limit):
            if spec.source == "reference" and is_reference_excluded_path(file_path):
                continue
            entry, body = build_entry(file_path, spec, ingest_at)
            if spec.source == "mirror":
                decision = assess_mirror_path(file_path, body)
                if not decision.include_catalog:
                    continue
                entry.content_kind = decision.assessment.kind
                entry.indexable = decision.assessment.indexable
                if not entry.indexable:
                    body = ""
            if domain and entry.domain != domain:
                continue
            if spec.source == "processed" and entry.source_version:
                if entry.source_version in seen_processed_versions:
                    continue
                seen_processed_versions.add(entry.source_version)
            if entry.source_path in seen_source_paths:
                continue
            seen_source_paths.add(entry.source_path)
            entry_dict = entry.asdict()
            entries.append(entry_dict)
            chunks = chunk_text(body, chunk_chars, chunk_overlap, min_chunk_chars) if entry.indexable else []
            manifest.append(
                {
                    "id": entry.id,
                    "source_path": entry.source_path,
                    "file_hash": entry.file_hash,
                    "content_hash": entry.content_hash,
                    "metadata_hash": entry.metadata_hash,
                    "source": entry.source,
                    "domain": entry.domain,
                    "chunk_count": len(chunks),
                    "indexed": entry.indexable,
                    "content_kind": entry.content_kind,
                    "indexed_at": ingest_at,
                    "source_updated_at": entry.source_updated_at,
                    "source_version": entry.source_version,
                }
            )
            for index, chunk in enumerate(chunks):
                chunk_id = f"{entry.id}:{index}"
                chunk_rows.append(
                    (
                        chunk_id,
                        entry.id,
                        index,
                        chunk,
                        tokenized_text(chunk),
                        tokenized_text(entry.title),
                        tokenized_text(" ".join(entry.tags)),
                        tokenized_text(entry.source_path),
                    )
                )
                chunk_count += 1
            file_count += 1
    write_jsonl(CATALOG_PATH, entries)
    write_jsonl(MANIFEST_PATH, manifest)
    concepts, doc_concepts, graph_edges = build_concept_graph(entries)
    write_jsonl(CONCEPTS_PATH, concepts)
    write_jsonl(DOC_CONCEPTS_PATH, doc_concepts)
    write_jsonl(GRAPH_PATH, graph_edges)
    conn = sqlite3.connect(FTS_PATH)
    try:
        init_fts(conn)
        for row in entries:
            conn.execute(
                """
                insert into entries (
                    id, source, domain, modality, source_path, title, tags, status,
                    confidence, file_hash, content_hash, metadata_hash, indexed_at,
                    source_updated_at, source_priority, quality_score, owner,
                    source_version, provider, slug
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["source"],
                    row["domain"],
                    row["modality"],
                    row["source_path"],
                    row["title"],
                    json.dumps(row.get("tags", []), ensure_ascii=False),
                    row["status"],
                    row["confidence"],
                    row["file_hash"],
                    row.get("content_hash", ""),
                    row.get("metadata_hash", ""),
                    row.get("indexed_at", ""),
                    row.get("source_updated_at", ""),
                    row.get("source_priority", 0),
                    row.get("quality_score", 0.0),
                    row.get("owner", ""),
                    row.get("source_version", ""),
                    row.get("provider", ""),
                    row.get("slug", ""),
                ),
            )
        for chunk_id, entry_id, chunk_index, content, content_tokens, title_tokens, tags_tokens, path_tokens in chunk_rows:
            conn.execute("insert into chunks values (?, ?, ?, ?)", (chunk_id, entry_id, chunk_index, content))
            conn.execute(
                """
                insert into chunks_fts(
                    content_tokens, title_tokens, tags_tokens, path_tokens, entry_id, chunk_id
                ) values (?, ?, ?, ?, ?, ?)
                """,
                (content_tokens, title_tokens, tags_tokens, path_tokens, entry_id, chunk_id),
            )
        conn.commit()
    finally:
        conn.close()
    _record_index_writes(
        [
            CATALOG_PATH,
            MANIFEST_PATH,
            CONCEPTS_PATH,
            DOC_CONCEPTS_PATH,
            GRAPH_PATH,
            FTS_PATH,
        ]
    )
    return {
        "ok": True,
        "source": source,
        "domain": domain or "",
        "path": path or "",
        "spec_count": len(specs),
        "file_count": file_count,
        "entry_count": len(entries),
        "chunk_count": chunk_count,
        "catalog": display_path(CATALOG_PATH),
        "manifest": display_path(MANIFEST_PATH),
        "fts": display_path(FTS_PATH),
        "graph": display_path(GRAPH_PATH),
        "concepts": display_path(CONCEPTS_PATH),
        "document_concepts": display_path(DOC_CONCEPTS_PATH),
        "concept_count": len(concepts),
        "document_concepts_count": len(doc_concepts),
        "graph_edges": len(graph_edges),
    }
