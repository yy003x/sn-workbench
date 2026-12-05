from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from .config import DEFAULT_MODEL_PROFILE, default_config, effective_model_settings, model_cache_dirs
from .indexing import FTS_PATH
from .paths import KB_ROOT, active_project_id, default_path, display_path, resolve_agent_path
from apps.workspace import run_journal


def _vector_root(cfg: dict[str, object]) -> Path:
    override = os.environ.get("KNOWLEDGE_RUNTIME_VECTOR_DIR", "").strip()
    if override:
        return resolve_agent_path(override)
    if os.environ.get("KNOWLEDGE_RUNTIME_ROOT") or os.environ.get("KNOWLEDGE_RUNTIME_KB_ROOT"):
        return KB_ROOT / "index" / "vector"
    paths = cfg.get("paths", {}) if isinstance(cfg.get("paths"), dict) else {}
    configured = str(paths.get("vector_dir") or "").strip()
    return resolve_agent_path(configured) if configured else default_path("vector_dir")


def vector_index_dir(cfg: dict[str, object]) -> Path:
    root = _vector_root(cfg)
    profile = str(cfg.get("model_profile") or DEFAULT_MODEL_PROFILE).strip()
    if profile == DEFAULT_MODEL_PROFILE or root.name == profile:
        return root
    return root / profile


def _vector_table_preferences(cfg: dict[str, object]) -> list[str]:
    retrieval = cfg.get("retrieval", {}) if isinstance(cfg.get("retrieval"), dict) else {}
    vector_cfg = retrieval.get("vector", {}) if isinstance(retrieval.get("vector"), dict) else {}
    raw = vector_cfg.get("table_preference")
    if isinstance(raw, list):
        names = [str(name).strip() for name in raw if str(name).strip()]
        if names:
            return names
    return ["chunks", "items"]


def _has_vector_table_marker(db_dir: Path, table_names: list[str]) -> bool:
    marker_names = set(table_names)
    marker_names.update(f"{name}.lance" for name in table_names)
    try:
        children = list(db_dir.iterdir())
    except OSError:
        return False
    for child in children:
        name = child.name
        if name in marker_names:
            return True
        if any(name.startswith(f"{table_name}.") for table_name in table_names):
            return True
    return False


def vector_index_exists(config: dict[str, object] | None = None) -> bool:
    cfg = config if config is not None else default_config()
    db_dir = vector_index_dir(cfg)
    if not db_dir.exists() or not db_dir.is_dir():
        return False
    return _has_vector_table_marker(db_dir, _vector_table_preferences(cfg))


def _cached_embedding_model_exists(cache_dir: Path | None, model_name: str) -> bool:
    if cache_dir is None:
        return False
    repo_dir = cache_dir / f"models--{model_name.replace('/', '--')}" / "snapshots"
    return any(path.is_file() for path in repo_dir.glob("*/modules.json"))


def load_embedding_model(
    model_name: str,
    *,
    cache_dir: Path | None,
    local_files_only: bool,
):
    from sentence_transformers import SentenceTransformer

    use_local_cache = local_files_only or _cached_embedding_model_exists(cache_dir, model_name)
    return SentenceTransformer(
        model_name,
        cache_folder=str(cache_dir) if cache_dir else None,
        local_files_only=use_local_cache,
    )


def _record_vector_write(db_dir: Path, *, model: str, row_count: int) -> None:
    project_id = active_project_id()
    if not project_id:
        raise RuntimeError("project is required to record sn-knowledge vector index writes")
    run_journal.record_configured_writes(
        skill="sn-knowledge",
        project_id=project_id,
        targets=[db_dir],
        metadata={"kind": "knowledge_vector_index", "model": model, "row_count": row_count},
    )


def _chunk_rows(*, source: str, domain: str | None, modality: str, limit: int) -> list[dict[str, object]]:
    if not FTS_PATH.exists():
        return []
    clauses = ["entries.status not in ('deleted', 'archived')"]
    params: list[object] = []
    if source != "all":
        clauses.append("entries.source = ?")
        params.append(source)
    if domain:
        clauses.append("entries.domain = ?")
        params.append(domain)
    if modality != "all":
        clauses.append("entries.modality = ?")
        params.append(modality)
    sql = f"""
        select
            chunks.id as id,
            chunks.content as content,
            chunks.chunk_index as chunk_index,
            entries.id as entry_id,
            entries.source as source,
            entries.domain as domain,
            entries.modality as modality,
            entries.source_path as source_path,
            entries.title as title,
            entries.tags as tags
        from chunks
        join entries on entries.id = chunks.entry_id
        where {' and '.join(clauses)}
        order by entries.source_priority desc, entries.source_path asc, chunks.chunk_index asc
    """
    if limit:
        sql += " limit ?"
        params.append(limit)
    conn = sqlite3.connect(FTS_PATH)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def rebuild_vector_index(
    *,
    source: str = "all",
    domain: str | None = None,
    modality: str = "all",
    limit: int = 0,
) -> dict[str, object]:
    cfg = default_config()
    cache_dirs = model_cache_dirs(cfg)
    embedding_cache = cache_dirs.get("embedding")
    embedding = effective_model_settings(cfg, "embedding")
    model_name = str(embedding["version"])
    if not bool(embedding["enabled"]):
        return {
            "ok": True,
            "row_count": 0,
            "skipped": "embedding model disabled",
            "model": model_name,
            "db": display_path(vector_index_dir(cfg)),
            "cache_dir": display_path(embedding_cache) if embedding_cache else "",
        }
    rows = _chunk_rows(source=source, domain=domain, modality=modality, limit=max(0, limit))
    if not rows:
        return {
            "ok": True,
            "row_count": 0,
            "skipped": "no FTS chunks",
            "db": display_path(vector_index_dir(cfg)),
            "cache_dir": display_path(embedding_cache) if embedding_cache else "",
        }
    try:
        import lancedb
    except Exception as exc:
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "row_count": len(rows),
            "db": display_path(vector_index_dir(cfg)),
            "cache_dir": display_path(embedding_cache) if embedding_cache else "",
        }

    model = load_embedding_model(
        model_name,
        cache_dir=embedding_cache,
        local_files_only=bool(embedding.get("local_files_only", False)),
    )
    texts = [f"{row.get('title', '')}\n{row.get('content', '')}" for row in rows]
    vectors = model.encode(texts, normalize_embeddings=bool(embedding.get("normalize_embeddings", True))).tolist()
    payload = []
    for row, vector in zip(rows, vectors, strict=False):
        payload.append(
            {
                "id": str(row.get("id") or ""),
                "entry_id": str(row.get("entry_id") or ""),
                "source": str(row.get("source") or ""),
                "domain": str(row.get("domain") or ""),
                "modality": str(row.get("modality") or ""),
                "source_path": str(row.get("source_path") or ""),
                "title": str(row.get("title") or ""),
                "tags": str(row.get("tags") or "[]"),
                "chunk_index": int(row.get("chunk_index") or 0),
                "content": str(row.get("content") or ""),
                "vector": vector,
            }
        )

    db_dir = vector_index_dir(cfg)
    db_dir.mkdir(parents=True, exist_ok=True)
    db = lancedb.connect(str(db_dir))
    db.create_table("chunks", payload, mode="overwrite")
    _record_vector_write(db_dir, model=model_name, row_count=len(payload))
    return {
        "ok": True,
        "source": source,
        "domain": domain or "",
        "modality": modality,
        "row_count": len(payload),
        "db": display_path(db_dir),
        "table": "chunks",
        "model": model_name,
        "cache_dir": display_path(embedding_cache) if embedding_cache else "",
    }
