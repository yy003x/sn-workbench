from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .paths import display_path, resolve_agent_path
from apps.workspace.paths import wb_model_cache_path


RERANKER_CACHE_DIR = wb_model_cache_path("reranker")
_MODELS: dict[tuple[str, str, str, bool], "CrossEncoderReranker"] = {}


def _default_cache_dir() -> Path:
    cache_root = os.environ.get("KNOWLEDGE_RUNTIME_CACHE_DIR", "").strip()
    if cache_root:
        return resolve_agent_path(cache_root) / "reranker"
    return RERANKER_CACHE_DIR


def _configured_cache_dir(cfg: dict[str, Any]) -> Path:
    raw = cfg.get("cache_dir")
    if raw:
        return resolve_agent_path(str(raw)).expanduser()
    return _default_cache_dir()


def _resolve_device(value: str) -> str:
    if value != "auto":
        return value
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _prepare_cache_env(cfg: dict[str, Any]) -> Path:
    cache_dir = _configured_cache_dir(cfg)
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(cache_dir / "hf-home")
    os.environ["HF_HUB_CACHE"] = str(cache_dir / "hf")
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(cache_dir / "hf")
    os.environ["SENTENCE_TRANSFORMERS_HOME"] = str(cache_dir / "sentence-transformers")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    os.environ["HF_HUB_DISABLE_XET"] = "1" if bool(cfg.get("disable_xet", True)) else "0"
    hf_endpoint = str(cfg.get("hf_endpoint") or "https://hf-mirror.com").strip()
    if hf_endpoint:
        os.environ["HF_ENDPOINT"] = hf_endpoint
    offline = bool(cfg.get("offline") or cfg.get("local_files_only"))
    os.environ["TRANSFORMERS_OFFLINE"] = "1" if offline else "0"
    os.environ["HF_HUB_OFFLINE"] = "1" if offline else "0"
    return cache_dir


def _model_version(cfg: dict[str, Any], *, required: bool = True) -> str:
    version = str(cfg.get("version") or "").strip()
    if required and not version:
        raise ValueError("reranker version is required")
    return version


class CrossEncoderReranker:
    def __init__(self, cfg: dict[str, Any]):
        self.model_name = _model_version(cfg)
        self.cache_dir = _prepare_cache_env(cfg)
        from sentence_transformers import CrossEncoder

        self.device = _resolve_device(str(cfg.get("device") or "auto"))
        self.batch_size = int(cfg.get("batch_size") or 16)
        self.model = CrossEncoder(
            self.model_name,
            device=self.device,
            cache_folder=str(self.cache_dir / "sentence-transformers"),
            local_files_only=bool(cfg.get("local_files_only") or cfg.get("offline")),
            max_length=int(cfg.get("max_seq_len") or 512),
        )

    def score(self, query: str, documents: list[str]) -> list[float]:
        pairs = [(query, doc) for doc in documents]
        raw_scores = self.model.predict(pairs, batch_size=self.batch_size, show_progress_bar=False)
        scores: list[float] = []
        for value in raw_scores:
            if hasattr(value, "tolist"):
                value = value.tolist()
            if isinstance(value, list):
                value = value[0] if value else 0.0
            scores.append(float(value))
        return scores


def _model_for(cfg: dict[str, Any]) -> CrossEncoderReranker:
    model = _model_version(cfg)
    cache_dir = str(_configured_cache_dir(cfg))
    device = str(cfg.get("device") or "auto")
    local_files_only = bool(cfg.get("local_files_only") or cfg.get("offline"))
    key = (model, cache_dir, device, local_files_only)
    if key not in _MODELS:
        _MODELS[key] = CrossEncoderReranker(cfg)
    return _MODELS[key]


def warm_reranker(cfg: dict[str, Any]) -> dict[str, object]:
    enabled = bool(cfg.get("enabled", False))
    status: dict[str, object] = {
        "enabled": enabled,
        "available": False,
        "model": _model_version(cfg, required=enabled),
        "type": str(cfg.get("type") or ""),
        "cache_dir": display_path(_configured_cache_dir(cfg)),
    }
    if not enabled:
        return status
    try:
        reranker = _model_for(cfg)
    except Exception as exc:
        status["error"] = f"{type(exc).__name__}: {exc}"
        return status
    status.update(
        {
            "available": True,
            "device": reranker.device,
            "batch_size": reranker.batch_size,
        }
    )
    return status


def _rerank_text(row: dict[str, object]) -> str:
    parts = [
        str(row.get("title") or ""),
        str(row.get("source_path") or ""),
        str(row.get("snippet") or ""),
        str(row.get("_rerank_text") or ""),
    ]
    return "\n".join(part for part in parts if part).strip()


def rerank_results(
    query: str,
    results: list[dict[str, object]],
    cfg: dict[str, Any],
) -> tuple[list[dict[str, object]], dict[str, object]]:
    enabled = bool(cfg.get("enabled", False))
    status: dict[str, object] = {
        "enabled": enabled,
        "applied": False,
        "model": _model_version(cfg, required=enabled),
        "type": str(cfg.get("type") or ""),
        "cache_dir": display_path(_configured_cache_dir(cfg)),
    }
    if not enabled or not results:
        return results, status

    topn = max(1, int(cfg.get("topn") or len(results)))
    candidates = [dict(row) for row in results[:topn]]
    tail = [dict(row) for row in results[topn:]]
    documents = [_rerank_text(row) for row in candidates]
    try:
        reranker = _model_for(cfg)
        scores = reranker.score(query, documents)
    except Exception as exc:
        status["error"] = f"{type(exc).__name__}: {exc}"
        return results, status

    for row, score in zip(candidates, scores):
        row["hybrid_score"] = row.get("score", 0.0)
        row["rerank_score"] = round(float(score), 6)
        row["score"] = row["rerank_score"]
    candidates.sort(
        key=lambda item: (
            -float(item.get("rerank_score") or 0.0),
            str(item.get("source_path") or ""),
        )
    )
    merged = [*candidates, *tail]
    for rank, row in enumerate(merged, start=1):
        row["rank"] = rank
        row.pop("_rerank_text", None)

    status.update(
        {
            "applied": True,
            "topn": len(candidates),
            "device": reranker.device,
            "batch_size": reranker.batch_size,
        }
    )
    return merged, status
