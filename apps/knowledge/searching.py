from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import unquote, urlparse

from .config import default_config, effective_model_settings, model_cache_dirs
from .indexing import CATALOG_PATH, CONCEPTS_PATH, DOC_CONCEPTS_PATH, FTS_PATH, GRAPH_PATH, load_catalog, normalize_concept, tokenize_zh
from .paths import display_path
from .reranking import rerank_results, warm_reranker
from .retrieval_defaults import DEFAULT_MODES
from .vectoring import load_embedding_model, vector_index_dir, vector_index_exists


def _matches_filters(row: dict[str, object], *, source: str, domain: str | None, modality: str) -> bool:
    if source != "all" and row.get("source") != source:
        return False
    if domain and row.get("domain") != domain:
        return False
    if modality != "all" and row.get("modality") != modality:
        return False
    if str(row.get("status") or "") in {"deleted", "archived"}:
        return False
    return True


def _catalog_search(query: str, *, source: str, domain: str | None, modality: str, limit: int) -> list[dict[str, object]]:
    needle = query.casefold()
    rows = []
    for row in load_catalog(CATALOG_PATH):
        if not _matches_filters(row, source=source, domain=domain, modality=modality):
            continue
        haystack = " ".join(
            [
                str(row.get("title") or ""),
                str(row.get("source_path") or ""),
                " ".join(str(tag) for tag in row.get("tags", []) if tag),
                str(row.get("slug") or ""),
            ]
        ).casefold()
        if needle and needle in haystack:
            score = 2.0 if needle in str(row.get("title") or "").casefold() else 1.0
            rows.append({**row, "snippet": str(row.get("title") or ""), "_raw_score": score})
    rows.sort(key=lambda item: (-float(item["_raw_score"]), str(item.get("source_path") or "")))
    return rows[:limit]


def _quote_fts_token(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def _fts_expressions(query: str) -> list[str]:
    tokens = tokenize_zh(query, dedupe=True)
    if not tokens:
        return []
    limited = tokens[:16]
    strict = " ".join(_quote_fts_token(token) for token in limited)
    if len(limited) == 1:
        return [strict]
    relaxed = " OR ".join(_quote_fts_token(token) for token in limited)
    return [strict, relaxed]


def _make_snippet(query: str, content: str, *, radius: int = 90) -> str:
    if not content:
        return ""
    lower = content.casefold()
    positions = [lower.find(token) for token in tokenize_zh(query, dedupe=True)]
    positions = [pos for pos in positions if pos >= 0]
    pos = min(positions) if positions else 0
    start = max(0, pos - radius)
    end = min(len(content), pos + radius)
    prefix = "..." if start else ""
    suffix = "..." if end < len(content) else ""
    return f"{prefix}{content[start:end].strip()}{suffix}".replace("\n", " ")


def _matched_tokens(query_tokens: list[str], *values: object) -> list[str]:
    haystack = " ".join(str(value or "") for value in values).casefold()
    return [token for token in query_tokens if token and token in haystack]


def _fts_search(query: str, *, source: str, domain: str | None, modality: str, limit: int) -> list[dict[str, object]]:
    if not FTS_PATH.exists():
        return []
    expressions = _fts_expressions(query)
    if not expressions:
        return []
    query_tokens = tokenize_zh(query, dedupe=True)
    conn = sqlite3.connect(FTS_PATH)
    conn.row_factory = sqlite3.Row
    try:
        for expression in expressions:
            clauses = ["chunks_fts match ?"]
            params: list[object] = [expression]
            if source != "all":
                clauses.append("entries.source = ?")
                params.append(source)
            if domain:
                clauses.append("entries.domain = ?")
                params.append(domain)
            if modality != "all":
                clauses.append("entries.modality = ?")
                params.append(modality)
            clauses.append("entries.status not in ('deleted', 'archived')")
            sql = f"""
                select
                    entries.id,
                    entries.source,
                    entries.domain,
                    entries.modality,
                    entries.source_path,
                    entries.title,
                    entries.tags,
                    entries.status,
                    entries.confidence,
                    entries.file_hash,
                    entries.content_hash,
                    entries.metadata_hash,
                    entries.indexed_at,
                    entries.source_updated_at,
                    entries.source_priority,
                    entries.quality_score,
                    entries.owner,
                    entries.source_version,
                    entries.provider,
                    entries.slug,
                    chunks.id as chunk_id,
                    chunks.chunk_index,
                    chunks.content,
                    bm25(chunks_fts, 1.0, 5.0, 3.0, 2.0) as rank_score
                from chunks_fts
                join chunks on chunks.id = chunks_fts.chunk_id
                join entries on entries.id = chunks.entry_id
                where {' and '.join(clauses)}
                order by rank_score asc
                limit ?
            """
            params.append(limit * 4)
            seen: set[str] = set()
            rows: list[dict[str, object]] = []
            for raw in conn.execute(sql, params):
                row = dict(raw)
                entry_id = str(row["id"])
                if entry_id in seen:
                    continue
                seen.add(entry_id)
                try:
                    row["tags"] = json.loads(str(row.get("tags") or "[]"))
                except json.JSONDecodeError:
                    row["tags"] = []
                content = str(row.pop("content") or "")
                row["snippet"] = _make_snippet(query, content)
                row["_rerank_text"] = content
                row["matched_tokens"] = _matched_tokens(
                    query_tokens,
                    content,
                    row.get("title"),
                    row.get("source_path"),
                    " ".join(str(tag) for tag in row.get("tags", []) if tag),
                )
                row["bm25_score"] = float(row.get("rank_score") or 0.0)
                row["_raw_score"] = abs(float(row.get("rank_score") or 0.0))
                rows.append(row)
                if len(rows) >= limit:
                    break
            if rows:
                return rows
        return []
    finally:
        conn.close()


def _bm25_search(query: str, *, source: str, domain: str | None, modality: str, limit: int) -> list[dict[str, object]]:
    if not FTS_PATH.exists():
        return []
    query_tokens = tokenize_zh(query)
    if not query_tokens:
        return []
    try:
        from rank_bm25 import BM25Okapi
    except Exception:
        return _fts_search(query, source=source, domain=domain, modality=modality, limit=limit)

    conn = sqlite3.connect(FTS_PATH)
    conn.row_factory = sqlite3.Row
    try:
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
                entries.id,
                entries.source,
                entries.domain,
                entries.modality,
                entries.source_path,
                entries.title,
                entries.tags,
                entries.status,
                entries.confidence,
                entries.file_hash,
                entries.content_hash,
                entries.metadata_hash,
                entries.indexed_at,
                entries.source_updated_at,
                entries.source_priority,
                entries.quality_score,
                entries.owner,
                entries.source_version,
                entries.provider,
                entries.slug,
                chunks.id as chunk_id,
                chunks.chunk_index,
                chunks.content
            from chunks
            join entries on entries.id = chunks.entry_id
            where {' and '.join(clauses)}
            limit ?
        """
        params.append(max(limit * 50, 250))
        raw_rows = [dict(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()
    if not raw_rows:
        return []

    corpus = [tokenize_zh(str(row.get("content") or "")) for row in raw_rows]
    bm25 = BM25Okapi(corpus)
    scores = bm25.get_scores(query_tokens)
    query_tokens_unique = tokenize_zh(query, dedupe=True)
    scored = sorted(
        ((float(score), row) for score, row in zip(scores, raw_rows, strict=False) if float(score) > 0.0),
        key=lambda item: (-item[0], str(item[1].get("source_path") or "")),
    )
    seen: set[str] = set()
    rows: list[dict[str, object]] = []
    for score, row in scored:
        entry_id = str(row["id"])
        if entry_id in seen:
            continue
        seen.add(entry_id)
        try:
            row["tags"] = json.loads(str(row.get("tags") or "[]"))
        except json.JSONDecodeError:
            row["tags"] = []
        content = str(row.pop("content") or "")
        row["snippet"] = _make_snippet(query, content)
        row["_rerank_text"] = content
        row["matched_tokens"] = _matched_tokens(
            query_tokens_unique,
            content,
            row.get("title"),
            row.get("source_path"),
            " ".join(str(tag) for tag in row.get("tags", []) if tag),
        )
        row["bm25_score"] = round(score, 6)
        row["_raw_score"] = score
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _display_vector_path(value: object) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme == "file":
        raw = unquote(parsed.path)
    if raw.startswith("/"):
        path = Path(raw)
        return display_path(path).strip().lstrip("./")
    return raw.strip().lstrip("./")


def _catalog_by_source_path(*, source: str, domain: str | None, modality: str) -> dict[str, dict[str, object]]:
    rows = {}
    for row in load_catalog(CATALOG_PATH):
        if _matches_filters(row, source=source, domain=domain, modality=modality):
            rows[str(row.get("source_path") or "")] = row
    return rows


def _load_jsonl(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    rows: list[dict[str, object]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _concept_match_scores(query: str, concepts: list[dict[str, object]]) -> dict[str, float]:
    query_norm = normalize_concept(query)
    query_tokens = set(tokenize_zh(query, dedupe=True))
    scores: dict[str, float] = {}
    for concept in concepts:
        cid = str(concept.get("id") or "")
        normalized = str(concept.get("normalized") or "")
        name = str(concept.get("name") or "").casefold()
        if not cid or not normalized:
            continue
        score = 0.0
        if query_norm and query_norm == normalized:
            score = 3.0
        elif query_norm and (query_norm in normalized or normalized in query_norm):
            score = 2.0
        else:
            concept_tokens = set(normalized.split())
            overlap = query_tokens & concept_tokens
            if overlap:
                score = 1.0 + min(1.0, len(overlap) / max(1, len(concept_tokens)))
            elif any(token and token in name for token in query_tokens):
                score = 0.8
        if score:
            doc_count = int(concept.get("doc_count") or 0)
            if doc_count > 80:
                score *= 0.35
            elif doc_count > 25:
                score *= 0.65
            scores[cid] = round(score, 6)
    return scores


def _graph_search(query: str, *, source: str, domain: str | None, modality: str, limit: int) -> list[dict[str, object]]:
    if not CONCEPTS_PATH.exists() or not DOC_CONCEPTS_PATH.exists():
        return []
    concept_scores = _concept_match_scores(query, _load_jsonl(CONCEPTS_PATH))
    if not concept_scores:
        return []
    catalog_by_id = {
        str(row["id"]): row
        for row in load_catalog(CATALOG_PATH)
        if _matches_filters(row, source=source, domain=domain, modality=modality)
    }
    scored: dict[str, dict[str, object]] = {}
    for row in _load_jsonl(DOC_CONCEPTS_PATH):
        concept_score = concept_scores.get(str(row.get("concept_id") or ""))
        if not concept_score:
            continue
        doc_id = str(row.get("doc_id") or "")
        entry = catalog_by_id.get(doc_id)
        if not entry:
            continue
        item = scored.setdefault(
            doc_id,
            {
                **entry,
                "score_value": 0.0,
                "matched_concepts": [],
            },
        )
        weight = float(row.get("weight") or 1.0)
        item["score_value"] = float(item["score_value"]) + concept_score * weight
        item["matched_concepts"].append(
            {
                "name": row.get("concept"),
                "kind": row.get("concept_kind"),
                "rel": row.get("rel"),
                "weight": weight,
            }
        )
    rows = sorted(
        scored.values(),
        key=lambda item: (-float(item["score_value"]), str(item.get("source_path") or "")),
    )
    for row in rows[:limit]:
        concepts = row.get("matched_concepts", [])[:6]
        concept_text = ", ".join(str(item.get("name") or "") for item in concepts if item.get("name"))
        row["snippet"] = f"graph concepts: {concept_text}" if concept_text else "graph concepts"
        row["_rerank_text"] = f"{row.get('title', '')}\n{concept_text}"
        row["_raw_score"] = float(row.pop("score_value"))
    return rows[:limit]


def _vector_row_to_result(
    raw: dict[str, object],
    *,
    catalog_by_path: dict[str, dict[str, object]],
    query: str,
) -> dict[str, object] | None:
    candidates = []
    for value in [raw.get("source_path"), raw.get("source_id"), raw.get("source_url")]:
        candidate = _display_vector_path(value)
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    entry = None
    for candidate in candidates:
        entry = catalog_by_path.get(candidate)
        if entry:
            break
    if not entry:
        return None
    content = str(raw.get("content") or raw.get("text") or raw.get("caption") or "")
    distance = raw.get("_distance")
    score = 0.0
    if distance is not None:
        score = 1.0 / (1.0 + max(0.0, float(distance)))
    return {
        **entry,
        "chunk_index": raw.get("chunk_index"),
        "snippet": _make_snippet(query, content),
        "_rerank_text": content,
        "_raw_score": score,
        "vector_distance": distance,
    }


def _vector_search(
    query: str,
    *,
    source: str,
    domain: str | None,
    modality: str,
    limit: int,
) -> tuple[list[dict[str, object]], dict[str, object]]:
    status: dict[str, object] = {"enabled": True, "ok": False, "rows": 0, "mapped_rows": 0}
    try:
        cfg = default_config()
        retrieval = cfg.get("retrieval", {}) if isinstance(cfg.get("retrieval"), dict) else {}
        vector_cfg = retrieval.get("vector", {}) if isinstance(retrieval.get("vector"), dict) else {}
        db_dir = vector_index_dir(cfg)
        model_cfg = effective_model_settings(cfg, "embedding")
        model_name = str(model_cfg["version"])
        cache_dir = model_cache_dirs(cfg).get("embedding")
        status.update(
            {
                "db": display_path(db_dir),
                "model": model_name,
                "cache_dir": display_path(cache_dir) if cache_dir else "",
            }
        )
        if not bool(model_cfg["enabled"]):
            status.update({"enabled": False, "ok": True, "error": "embedding model disabled"})
            return [], status
        if not vector_index_exists(cfg):
            status.update({"table": "", "error": "no LanceDB items/chunks table"})
            return [], status
        from lancedb import connect
        db = connect(str(db_dir))
        table_names = set(db.table_names())
        preferences = vector_cfg.get("table_preference") if isinstance(vector_cfg.get("table_preference"), list) else ["chunks", "items"]
        table_name = next((str(name) for name in preferences if str(name) in table_names), "")
        status["table"] = table_name
        if not table_name:
            status["error"] = "no LanceDB items/chunks table"
            return [], status
        local_files_only = bool(model_cfg.get("local_files_only", False))
        model = load_embedding_model(model_name, cache_dir=cache_dir, local_files_only=local_files_only)
        vector = model.encode([query], normalize_embeddings=bool(model_cfg.get("normalize_embeddings", True)))[0].tolist()
        table = db.open_table(table_name)
        raw_rows = table.search(vector).limit(max(limit * 12, 80)).to_list()
        status["rows"] = len(raw_rows)
        catalog_by_path = _catalog_by_source_path(source=source, domain=domain, modality=modality)
        seen: set[str] = set()
        rows: list[dict[str, object]] = []
        for raw in raw_rows:
            row = _vector_row_to_result(raw, catalog_by_path=catalog_by_path, query=query)
            if not row:
                continue
            entry_id = str(row["id"])
            if entry_id in seen:
                continue
            seen.add(entry_id)
            rows.append(row)
            if len(rows) >= limit:
                break
        status["ok"] = True
        status["mapped_rows"] = len(rows)
        return rows, status
    except Exception as exc:
        status["error"] = f"{type(exc).__name__}: {exc}"
        return [], status


def _rrf_merge(result_sets: dict[str, list[dict[str, object]]], *, rrf_k: int, topk: int) -> list[dict[str, object]]:
    merged: dict[str, dict[str, object]] = {}
    for mode, rows in result_sets.items():
        for rank, row in enumerate(rows, start=1):
            entry_id = str(row["id"])
            item = merged.setdefault(
                entry_id,
                {
                    "id": entry_id,
                    "source": row.get("source"),
                    "domain": row.get("domain"),
                    "modality": row.get("modality"),
                    "source_path": row.get("source_path"),
                    "title": row.get("title"),
                    "tags": row.get("tags", []),
                    "status": row.get("status"),
                    "confidence": row.get("confidence"),
                    "file_hash": row.get("file_hash", ""),
                    "content_hash": row.get("content_hash", ""),
                    "metadata_hash": row.get("metadata_hash", ""),
                    "indexed_at": row.get("indexed_at", ""),
                    "source_updated_at": row.get("source_updated_at", ""),
                    "source_priority": row.get("source_priority", 0),
                    "quality_score": row.get("quality_score", 0.0),
                    "owner": row.get("owner", ""),
                    "source_version": row.get("source_version", ""),
                    "provider": row.get("provider", ""),
                    "slug": row.get("slug", ""),
                    "chunk_id": row.get("chunk_id", ""),
                    "chunk_index": row.get("chunk_index"),
                    "matched_tokens": row.get("matched_tokens", []),
                    "matched_concepts": row.get("matched_concepts", []),
                    "bm25_score": row.get("bm25_score"),
                    "score": 0.0,
                    "rank_sources": {},
                    "snippet": row.get("snippet", ""),
                    "_rerank_text": row.get("_rerank_text", row.get("snippet", "")),
                },
            )
            item["score"] = float(item["score"]) + 1.0 / (rrf_k + rank)
            item["rank_sources"][mode] = rank
            if not item.get("snippet") and row.get("snippet"):
                item["snippet"] = row["snippet"]
            if not item.get("matched_tokens") and row.get("matched_tokens"):
                item["matched_tokens"] = row["matched_tokens"]
            if not item.get("matched_concepts") and row.get("matched_concepts"):
                item["matched_concepts"] = row["matched_concepts"]
            if not item.get("chunk_id") and row.get("chunk_id"):
                item["chunk_id"] = row["chunk_id"]
                item["chunk_index"] = row.get("chunk_index")
            if item.get("bm25_score") is None and row.get("bm25_score") is not None:
                item["bm25_score"] = row["bm25_score"]
            rerank_text = str(row.get("_rerank_text") or "")
            if rerank_text and len(rerank_text) > len(str(item.get("_rerank_text") or "")):
                item["_rerank_text"] = rerank_text
    rows = sorted(
        merged.values(),
        key=lambda item: (-float(item["score"]), str(item.get("source_path") or "")),
    )
    for index, row in enumerate(rows, start=1):
        row["rank"] = index
        row["score"] = round(float(row["score"]), 6)
    return rows[:topk]


def _expand_graph(results: list[dict[str, object]], *, source: str, domain: str | None, modality: str, topk: int) -> list[dict[str, object]]:
    if not DOC_CONCEPTS_PATH.exists() or len(results) >= topk:
        return results
    catalog = {
        str(row["id"]): row
        for row in load_catalog(CATALOG_PATH)
        if _matches_filters(row, source=source, domain=domain, modality=modality)
    }
    selected_ids = {str(row["id"]) for row in results}
    existing = set(selected_ids)
    concepts_by_doc: dict[str, set[str]] = {}
    docs_by_concept: dict[str, list[dict[str, object]]] = {}
    for row in _load_jsonl(DOC_CONCEPTS_PATH):
        doc_id = str(row.get("doc_id") or "")
        concept = str(row.get("concept_id") or "")
        if not doc_id or not concept:
            continue
        concepts_by_doc.setdefault(doc_id, set()).add(concept)
        docs_by_concept.setdefault(concept, []).append(row)
    selected_concepts: set[str] = set()
    for doc_id in selected_ids:
        selected_concepts.update(concepts_by_doc.get(doc_id, set()))
    additions: list[dict[str, object]] = []
    for concept in sorted(selected_concepts):
        for edge in docs_by_concept.get(concept, []):
            if len(results) + len(additions) >= topk:
                break
            doc_id = str(edge.get("doc_id") or "")
            if doc_id in existing or doc_id in selected_ids:
                continue
            target = catalog.get(doc_id)
            if not target:
                continue
            existing.add(doc_id)
            additions.append(
                {
                    "id": target["id"],
                    "source": target.get("source"),
                    "domain": target.get("domain"),
                    "modality": target.get("modality"),
                    "source_path": target.get("source_path"),
                    "title": target.get("title"),
                    "tags": target.get("tags", []),
                    "status": target.get("status"),
                    "confidence": target.get("confidence"),
                    "file_hash": target.get("file_hash", ""),
                    "content_hash": target.get("content_hash", ""),
                    "metadata_hash": target.get("metadata_hash", ""),
                    "indexed_at": target.get("indexed_at", ""),
                    "source_updated_at": target.get("source_updated_at", ""),
                    "source_priority": target.get("source_priority", 0),
                    "quality_score": target.get("quality_score", 0.0),
                    "owner": target.get("owner", ""),
                    "source_version": target.get("source_version", ""),
                    "provider": target.get("provider", ""),
                    "slug": target.get("slug", ""),
                    "score": 0.000001,
                    "rank_sources": {"graph": len(additions) + 1},
                    "snippet": f"graph concept: {edge.get('concept')}",
                    "matched_concepts": [
                        {
                            "name": edge.get("concept"),
                            "kind": edge.get("concept_kind"),
                            "rel": edge.get("rel"),
                        }
                    ],
                    "rank": len(results) + len(additions) + 1,
                }
            )
        if len(results) + len(additions) >= topk:
            break
    return [*results, *additions]


def search(
    query: str,
    *,
    source: str = "all",
    domain: str | None = None,
    modes: list[str] | None = None,
    modality: str = "doc",
    topk: int = 10,
    rrf_k: int = 60,
    expand_graph: bool = False,
    reranker: dict[str, object] | None = None,
) -> dict[str, object]:
    selected_modes = list(modes) if modes else list(DEFAULT_MODES)
    limit = max(topk, 1)
    config = default_config()
    retrieval_cfg = config.get("retrieval", {})
    retrieval_cfg = retrieval_cfg if isinstance(retrieval_cfg, dict) else {}
    candidate_limit = max(limit, int(retrieval_cfg.get("candidate_topn") or max(limit * 4, 20)))
    reranker_cfg = effective_model_settings(config, "reranker")
    if reranker is not None:
        reranker_cfg.update(reranker)
    reranker_topn = int(reranker_cfg.get("topn") or limit)
    merge_topk = max(limit, reranker_topn)
    result_sets: dict[str, list[dict[str, object]]] = {}
    retrieval_status: dict[str, object] = {}
    if bool(reranker_cfg.get("enabled", False)):
        retrieval_status["reranker_preload"] = warm_reranker(reranker_cfg)
    if "str" in selected_modes:
        result_sets["str"] = _catalog_search(
            query,
            source=source,
            domain=domain,
            modality=modality,
            limit=candidate_limit,
        )
    if "bm25" in selected_modes:
        result_sets["bm25"] = _bm25_search(
            query,
            source=source,
            domain=domain,
            modality=modality,
            limit=candidate_limit,
        )
    if "fts" in selected_modes:
        result_sets["fts"] = _fts_search(
            query,
            source=source,
            domain=domain,
            modality=modality,
            limit=candidate_limit,
        )
    if "vector" in selected_modes:
        result_sets["vector"], retrieval_status["vector"] = _vector_search(
            query,
            source=source,
            domain=domain,
            modality=modality,
            limit=candidate_limit,
        )
    else:
        retrieval_status["vector"] = {"enabled": False}
    if "graph" in selected_modes:
        result_sets["graph"] = _graph_search(
            query,
            source=source,
            domain=domain,
            modality=modality,
            limit=candidate_limit,
        )
    results = _rrf_merge(result_sets, rrf_k=rrf_k, topk=merge_topk)
    results, reranker_status = rerank_results(query, results, reranker_cfg)
    retrieval_status["reranker"] = reranker_status
    results = results[:topk]
    if expand_graph:
        results = _expand_graph(results, source=source, domain=domain, modality=modality, topk=topk)
    for row in results:
        row.pop("_rerank_text", None)
    return {
        "ok": True,
        "query": query,
        "source": source,
        "domain": domain or "",
        "modes": selected_modes,
        "modality": modality,
        "topk": topk,
        "results": results,
        "expand_graph": expand_graph,
        "retrieval": {
            "rrf_k": rrf_k,
            "candidate_limit": candidate_limit,
            "result_counts": {mode: len(rows) for mode, rows in result_sets.items()},
            **retrieval_status,
        },
        "index": {
            "catalog": display_path(CATALOG_PATH),
            "fts": display_path(FTS_PATH),
            "graph": display_path(GRAPH_PATH),
            "concepts": display_path(CONCEPTS_PATH),
            "document_concepts": display_path(DOC_CONCEPTS_PATH),
        },
    }
