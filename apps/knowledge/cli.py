from __future__ import annotations

from apps.workspace.skill_stage_binding import business_entry

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from .config import (
    MODEL_PROFILE_ENV,
    REQUIRED_MODEL_PROFILES,
    default_config,
    effective_model_settings,
    mapping_rules,
    layered_runtime_config,
    model_cache_dirs,
    model_config_path,
)
from .curation import commit_curated_doc, scaffold_curated_doc, validate_curated_doc
from .doctoring import run_doctor
from .indexing import CATALOG_PATH, DOC_CONCEPTS_PATH, FTS_PATH, GRAPH_PATH, load_catalog, rebuild_index
from .lifecycle import archive as archive_entry
from .lifecycle import promote as promote_entry
from .mirror_promotion import normalize_collection, promote_package
from .paths import AGENT_ROOT, APP_DIR, KB_ROOT, display_path, resolve_agent_path
from .pdf_ingest import prepare_pdf, prepare_pdf_batch
from .processing import ingest_files, model_status, process_file
from .processing import configured_path
from .searching import search as kb_search
from .retrieval_defaults import normalize_modes
from .vectoring import rebuild_vector_index, vector_index_dir, vector_index_exists
from apps.workspace import project_scope, run_journal, runs_layout


REQUIRED_KB_DIRS = [
    KB_ROOT,
    KB_ROOT / "domains",
    KB_ROOT / "domains" / "ai-agent",
    KB_ROOT / "domains" / "engineering",
    KB_ROOT / "inbox",
    KB_ROOT / "archive",
    KB_ROOT / "mirror",
    KB_ROOT / "index",
    KB_ROOT / "index" / "vector",
]


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def build_status() -> dict[str, object]:
    rules = mapping_rules()
    cfg = default_config()
    paths = cfg.get("paths", {}) if isinstance(cfg.get("paths"), dict) else {}
    project_id = project_scope.active_project_id()
    cache_dirs = model_cache_dirs(cfg)
    layered = layered_runtime_config()
    effective_paths = {
        "kb_root": display_path(KB_ROOT),
        "inbox_root": display_path(configured_path(cfg, "media_inbox")),
        "media_inbox": display_path(configured_path(cfg, "media_inbox")),
        "media_store": display_path(configured_path(cfg, "media_store")),
        "mirror_root": display_path(KB_ROOT / "mirror"),
        "domains_root": display_path(KB_ROOT / "domains"),
        "archive_root": display_path(KB_ROOT / "archive"),
        "processed_root": display_path(configured_path(cfg, "processed_root")),
        "manifests_root": display_path(configured_path(cfg, "manifests_root")),
        "index_root": display_path(KB_ROOT / "index"),
        "catalog_path": display_path(CATALOG_PATH),
        "fts_db": display_path(FTS_PATH),
        "graph_path": display_path(GRAPH_PATH),
        "vector_dir": display_path(vector_index_dir(cfg)),
        "embedding_cache_dir": display_path(cache_dirs["embedding"]) if "embedding" in cache_dirs else "",
        "reranker_cache_dir": display_path(cache_dirs["reranker"]) if "reranker" in cache_dirs else "",
        "runs_root": display_path(configured_path(cfg, "runs_root")),
        "log_dir": display_path(configured_path(cfg, "log_dir")),
        "tmp_dir": display_path(configured_path(cfg, "tmp_dir")),
    }
    return {
        "app": "kb-runtime",
        "project_id": project_id,
        "project_source": project_scope.active_project_source(),
        "model_profile": cfg.get("model_profile", ""),
        "app_dir": display_path(APP_DIR),
        "kb_root": display_path(KB_ROOT),
        "paths": effective_paths if project_id else paths,
        "effective_paths": effective_paths,
        "models": cfg.get("models", {}),
        "model_config": display_path(model_config_path()),
        "config_sources": [source.as_dict() for source in layered.sources],
        "mapping_count": len(rules),
        "mappings": [
            {
                "path": display_path(rule.path),
                "source": rule.source,
                "domain": rule.domain,
                "provider": rule.provider,
                "readonly": rule.readonly,
                "exists": rule.path.exists(),
            }
            for rule in rules
        ],
    }


@business_entry("sn-knowledge", "status")
def cmd_status(args: argparse.Namespace) -> int:
    status = build_status()
    if args.json:
        _print_json(status)
        return 0
    print(f"app: {status['app']}")
    print(f"kb root: {status['kb_root']}")
    print(f"mappings: {status['mapping_count']}")
    return 0


@business_entry("sn-knowledge", "validate-config")
def cmd_validate_config(args: argparse.Namespace) -> int:
    from apps.knowledge.config import validate_configuration

    try:
        validate_configuration()
    except Exception as exc:  # noqa: BLE001 - 聚合方只消费结构化错误
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True}, ensure_ascii=False))
    return 0


@business_entry("sn-knowledge", "doctor")
def cmd_doctor(args: argparse.Namespace) -> int:
    payload = run_doctor()
    if getattr(args, "models", False):
        payload["model_status"] = model_status(default_config())
    if args.json:
        _print_json(payload)
    else:
        for name, ok in payload["checks"].items():
            print(f"{name}: {'ok' if ok else 'fail'}")
        if payload["errors"]:
            print("errors:")
            for error in payload["errors"]:
                print(f"- {error}")
        if payload.get("warnings"):
            print("warnings:")
            for warning in payload["warnings"]:
                print(f"- {warning}")
    return 0 if payload["ok"] else 1


def _require_write(args: argparse.Namespace) -> bool:
    if not getattr(args, "allow_write", False):
        print("write command requires --allow-write")
        return False
    return True


def _index_config() -> dict[str, object]:
    cfg = default_config()
    return cfg.get("index", {})


@business_entry("sn-knowledge", "ingest")
def cmd_ingest(args: argparse.Namespace) -> int:
    if not _require_write(args):
        return 2
    if getattr(args, "src", ""):
        payload = ingest_files(
            args.src,
            modality=args.modality,
            limit=max(0, int(args.limit or 0)),
            resume=bool(args.resume),
            write=True,
        )
    else:
        payload = _run_rebuild(args)
    _print_json(payload)
    return 0 if payload.get("ok") else 1


def _run_rebuild(args: argparse.Namespace) -> dict[str, object]:
    cfg = _index_config()
    return rebuild_index(
        source=args.source,
        domain=args.domain,
        path=args.path,
        limit=max(0, int(args.limit or 0)),
        include_ext=cfg.get("include_ext", [".md", ".txt", ".json"]),
        max_file_mb=int(cfg.get("max_file_mb", 2)),
        chunk_chars=int(cfg.get("chunk_chars", 900)),
        chunk_overlap=int(cfg.get("chunk_overlap", 120)),
        min_chunk_chars=int(cfg.get("min_chunk_chars", 40)),
    )


def _all_sources_rebuild_args() -> argparse.Namespace:
    return argparse.Namespace(source="all", domain=None, path=None, limit=0)


def _rebuild_existing_vector_index() -> dict[str, object]:
    if not vector_index_exists():
        return {"ok": True, "skipped": "vector index not present"}
    return rebuild_vector_index(source="all", domain=None, modality="all", limit=0)


def _refresh_indexes_after_source_change() -> dict[str, object]:
    rebuild = _run_rebuild(_all_sources_rebuild_args())
    vector = _rebuild_existing_vector_index()
    index_stale = not bool(rebuild.get("ok")) or not bool(vector.get("ok"))
    return {
        "rebuild": rebuild,
        "vector": vector,
        "index_stale": index_stale,
    }


@business_entry("sn-knowledge", "index")
def cmd_index(args: argparse.Namespace) -> int:
    if not _require_write(args):
        return 2
    if args.rebuild not in {"str", "fts", "graph", "all", "catalog"}:
        if args.rebuild == "vector":
            payload = rebuild_vector_index(
                source=args.source,
                domain=args.domain,
                modality=getattr(args, "modality", "all"),
                limit=max(0, int(args.limit or 0)),
            )
            payload["rebuild"] = args.rebuild
            _print_json(payload)
            return 0 if payload.get("ok") else 1
        _print_json({"ok": False, "error": f"unsupported rebuild mode in kb-runtime index: {args.rebuild}"})
        return 2
    payload = _run_rebuild(args)
    payload["rebuild"] = args.rebuild
    if args.rebuild == "all":
        payload["vector"] = {"skipped": "use --rebuild vector to build LanceDB embeddings"}
    _print_json(payload)
    return 0 if payload.get("ok") else 1


def _parse_modes(raw: object | None) -> list[str]:
    try:
        return normalize_modes(raw)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


@business_entry("sn-knowledge", "search")
def cmd_search(args: argparse.Namespace) -> int:
    cfg = default_config()
    retrieval = cfg.get("retrieval", {}) if isinstance(cfg.get("retrieval"), dict) else {}
    modes = _parse_modes(args.modes or retrieval.get("modes"))
    reranker = effective_model_settings(cfg, "reranker")
    if args.rerank is not None:
        reranker["enabled"] = bool(args.rerank)
    if args.rerank_topn:
        reranker["topn"] = max(1, int(args.rerank_topn))
    payload = kb_search(
        args.query,
        source=args.source,
        domain=args.domain,
        modes=modes,
        modality=args.modality,
        topk=max(1, args.topk),
        rrf_k=int(retrieval.get("rrf_k", 60)),
        expand_graph=args.expand_graph,
        reranker=reranker,
    )
    if args.json:
        _print_json(payload)
        return 0
    for item in payload["results"]:
        print(
            f"[{item['score']:.6f}] [{item['source']}/{item['domain']}] "
            f"{item['source_path']} :: {item['title']}"
        )
        snippet = str(item.get("snippet") or "").replace("\n", " ").strip()
        if snippet:
            print(f"  {snippet[:180]}")
    return 0


@business_entry("sn-knowledge", "process")
def cmd_process(args: argparse.Namespace) -> int:
    payload = process_file(args.file, modality=args.modality, write=bool(args.allow_write))
    if args.json:
        _print_json(payload)
        return 0 if payload.get("ok") else 1
    print(f"ok: {payload.get('ok')}")
    print(f"source: {payload.get('source_path')}")
    print(f"modality: {payload.get('modality')}")
    if payload.get("processed_path"):
        print(f"processed: {payload.get('processed_path')}")
    for error in payload.get("errors", []) or []:
        print(f"- {error}")
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "prepare-pdf")
def cmd_prepare_pdf(args: argparse.Namespace) -> int:
    payload = prepare_pdf(
        args.file,
        batch=args.batch,
        title=args.title or "",
        domain=args.domain or "book",
        tags=args.tag or [],
        write=bool(args.allow_write),
    )
    if args.json:
        _print_json(payload)
        return 0 if payload.get("ok") else 1
    print(f"ok: {payload.get('ok')}")
    print(f"write: {payload.get('write')}")
    print(f"batch: {payload.get('batch')}")
    print(f"source: {payload.get('source_path')}")
    target = payload.get("target") if isinstance(payload.get("target"), dict) else {}
    if target:
        print(f"package: {target.get('package_dir')}")
        print(f"markdown: {target.get('markdown_path')}")
    print(f"pages: {payload.get('page_count')}")
    print(f"assets: {len(payload.get('assets') or [])}")
    print(f"processed: {payload.get('processed_count')}")
    for warning in payload.get("warnings", []) or []:
        print(f"- warning: {warning}")
    for error in payload.get("errors", []) or []:
        print(f"- error: {error}")
    if payload.get("error"):
        print(f"error: {payload.get('error')}")
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "prepare-pdf-batch")
def cmd_prepare_pdf_batch(args: argparse.Namespace) -> int:
    payload = prepare_pdf_batch(
        args.manifest,
        write=bool(args.allow_write),
        default_domain=args.domain or "book",
    )
    if args.json:
        _print_json(payload)
        return 0 if payload.get("ok") else 1
    summary = payload.get("summary") or {}
    print(f"ok: {payload.get('ok')}")
    print(f"write: {payload.get('write')}")
    print(f"manifest: {payload.get('manifest')}")
    print(f"total: {payload.get('total')}")
    print(
        "created: {created} updated: {updated} skipped: {skipped} failed: {failed}".format(
            created=summary.get("created", 0),
            updated=summary.get("updated", 0),
            skipped=summary.get("skipped", 0),
            failed=summary.get("failed", 0),
        )
    )
    for item in payload.get("results", []):
        if item.get("ok"):
            print(f"- [{item.get('action')}] {item.get('file')} -> {item.get('batch')}")
        else:
            print(f"- [error] {item.get('file')} -> {item.get('batch')}: {item.get('error')}")
    return 0 if payload.get("ok") else 1


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _readable_roots() -> list[Path]:
    cfg = default_config()
    roots = [
        KB_ROOT,
        configured_path(cfg, "processed_root"),
        configured_path(cfg, "manifests_root"),
    ]
    for rule in mapping_rules():
        roots.append(rule.path)
    return roots


@business_entry("sn-knowledge", "read")
def cmd_read(args: argparse.Namespace) -> int:
    target = resolve_agent_path(args.path).resolve(strict=False)
    allowed = any(_is_under(target, root) for root in _readable_roots())
    if not allowed:
        payload = {"ok": False, "error": f"path outside KB readable roots: {args.path}"}
        if args.json:
            _print_json(payload)
        else:
            print(payload["error"])
        return 2
    if not target.exists() or not target.is_file():
        payload = {"ok": False, "error": f"source file not found: {display_path(target)}"}
        if args.json:
            _print_json(payload)
        else:
            print(payload["error"])
        return 1

    text = target.read_text(encoding="utf-8", errors="replace")
    max_chars = max(0, int(args.max_chars or 0))
    content = text[:max_chars] if max_chars else text
    payload = {
        "ok": True,
        "source_path": display_path(target),
        "size_bytes": target.stat().st_size,
        "max_chars": max_chars,
        "truncated": bool(max_chars and len(text) > max_chars),
        "content": content,
    }
    if args.json:
        _print_json(payload)
    else:
        print(content, end="" if content.endswith("\n") else "\n")
    return 0


@business_entry("sn-knowledge", "promote")
def cmd_promote(args: argparse.Namespace) -> int:
    if not _require_write(args):
        return 2
    payload = promote_entry(args.slug, args.to_domain)
    _print_json(payload)
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "archive")
def cmd_archive(args: argparse.Namespace) -> int:
    if not _require_write(args):
        return 2
    payload = archive_entry(args.slug)
    if payload.get("ok"):
        payload.update(_refresh_indexes_after_source_change())
    _print_json(payload)
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "curate.scaffold")
def cmd_curate_scaffold(args: argparse.Namespace) -> int:
    payload = scaffold_curated_doc(
        from_ref=args.from_ref,
        domain=args.domain,
        slug=args.slug,
        out=args.out,
        write=bool(args.allow_write),
    )
    if args.json:
        _print_json(payload)
    elif payload.get("ok"):
        if payload.get("write"):
            print(f"draft: {payload.get('draft_path')}")
        else:
            print(str(payload.get("content") or ""), end="")
    else:
        print(payload.get("error") or "curate scaffold failed", file=sys.stderr)
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "curate.validate")
def cmd_curate_validate(args: argparse.Namespace) -> int:
    payload = validate_curated_doc(args.path)
    if args.json:
        _print_json(payload)
    elif payload.get("ok"):
        print(f"ok: {payload.get('path')}")
        for warning in payload.get("warnings", []) or []:
            print(f"- warning: {warning}")
    else:
        print(f"invalid: {payload.get('path')}")
        for error in payload.get("errors", []) or []:
            print(f"- error: {error}")
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "curate.commit")
def cmd_curate_commit(args: argparse.Namespace) -> int:
    if not _require_write(args):
        return 2
    payload = commit_curated_doc(args.path)
    if payload.get("ok"):
        payload.update(_refresh_indexes_after_source_change())
    _print_json(payload)
    return 0 if payload.get("ok") else 1


def _mirror_namespace(value: str) -> str:
    namespace = str(value or "").strip()
    if not namespace or namespace in {".", ".."} or "/" in namespace or "\\" in namespace:
        raise SystemExit("mirror namespace must be one path segment")
    return namespace


def _record_mirror_promotion(payload: dict[str, object], target: Path, operation: str) -> Path:
    project_id = project_scope.active_project_id()
    if not project_id or project_id == "all":
        raise RuntimeError("project is required to record mirror promotion")
    cfg = default_config()
    manifest_root = configured_path(cfg, "manifests_root") / runs_layout.today()
    manifest_path = manifest_root / f"mirror-{operation}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    journal = run_journal.begin_configured_run(
        skill="sn-knowledge",
        project_id=project_id,
        trigger=f"mirror-{operation}",
    )
    try:
        journal.record_write(
            target,
            metadata={
                "kind": "clean_lark_mirror",
                "operation": operation,
                "document_count": int(payload.get("full_count") or 0),
            },
        )
        run_journal.write_json(
            journal,
            manifest_path,
            payload,
            metadata={"kind": "mirror_promotion_manifest", "operation": operation},
        )
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish("success")
    return manifest_path


def _finish_mirror_write(payload: dict[str, object], target: Path, operation: str) -> dict[str, object]:
    manifest_path = _record_mirror_promotion(payload, target, operation)
    payload["manifest_path"] = display_path(manifest_path)
    payload.update(_refresh_indexes_after_source_change())
    payload["ok"] = bool(payload.get("ok")) and not bool(payload.get("index_stale"))
    return payload


@business_entry("sn-knowledge", "mirror.promote")
def cmd_mirror_promote(args: argparse.Namespace) -> int:
    if not args.dry_run and not _require_write(args):
        return 2
    namespace = _mirror_namespace(args.namespace)
    target = KB_ROOT / "mirror" / namespace
    payload = promote_package(resolve_agent_path(args.src), target, write=not args.dry_run)
    if not args.dry_run:
        payload = _finish_mirror_write(payload, target, "promote")
    _print_json(payload)
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "mirror.normalize")
def cmd_mirror_normalize(args: argparse.Namespace) -> int:
    if not args.dry_run and not _require_write(args):
        return 2
    target = KB_ROOT / "mirror"
    payload = normalize_collection(resolve_agent_path(args.src_root), target, write=not args.dry_run)
    if not args.dry_run:
        payload = _finish_mirror_write(payload, target, "normalize")
    _print_json(payload)
    return 0 if payload.get("ok") else 1


@business_entry("sn-knowledge", "gc")
def cmd_gc(args: argparse.Namespace) -> int:
    if not args.dry_run and not _require_write(args):
        return 2
    entries = load_catalog()
    candidates = [
        item
        for item in entries
        if str(item.get("status") or "") in {"archived", "deleted"}
    ]
    payload = {
        "ok": True,
        "dry_run": args.dry_run,
        "older_than": args.older_than,
        "candidate_count": len(candidates),
        "candidates": [
            {
                "id": item.get("id"),
                "status": item.get("status"),
                "source_path": item.get("source_path"),
            }
            for item in candidates[:20]
        ],
    }
    if not args.dry_run:
        payload.update(_refresh_indexes_after_source_change())
        payload["ok"] = not bool(payload.get("index_stale"))
    _print_json(payload)
    return 0 if payload.get("ok") else 1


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


@business_entry("sn-knowledge", "related")
def cmd_related(args: argparse.Namespace) -> int:
    entries = {str(item.get("id") or ""): item for item in load_catalog()}
    target = entries.get(args.id)
    if not target:
        for item in entries.values():
            if args.id in {str(item.get("source_path") or ""), str(item.get("slug") or "")}:
                target = item
                break
    if not target:
        payload = {"ok": False, "error": f"entry not found: {args.id}", "results": []}
        if args.json:
            _print_json(payload)
        else:
            print(payload["error"])
        return 1
    target_id = str(target.get("id") or "")
    edges = _load_jsonl(DOC_CONCEPTS_PATH)
    target_concepts = {
        str(edge.get("concept_id") or "")
        for edge in edges
        if str(edge.get("doc_id") or "") == target_id
    }
    scored: dict[str, dict[str, object]] = {}
    for edge in edges:
        concept_id = str(edge.get("concept_id") or "")
        doc_id = str(edge.get("doc_id") or "")
        if not concept_id or concept_id not in target_concepts or not doc_id or doc_id == target_id:
            continue
        entry = entries.get(doc_id)
        if not entry or str(entry.get("status") or "") in {"deleted", "archived"}:
            continue
        row = scored.setdefault(doc_id, {**entry, "shared_score": 0.0, "shared_concepts": []})
        weight = float(edge.get("weight") or 1.0)
        row["shared_score"] = float(row["shared_score"]) + weight
        row["shared_concepts"].append(
            {
                "name": edge.get("concept"),
                "kind": edge.get("concept_kind"),
                "rel": edge.get("rel"),
                "weight": weight,
            }
        )
    results = sorted(
        scored.values(),
        key=lambda item: (-float(item.get("shared_score") or 0.0), str(item.get("source_path") or "")),
    )[: max(1, int(args.topk or 10))]
    payload = {
        "ok": True,
        "id": target_id,
        "source_path": target.get("source_path"),
        "topk": max(1, int(args.topk or 10)),
        "results": results,
    }
    if args.json:
        _print_json(payload)
    else:
        for index, item in enumerate(results, start=1):
            print(
                f"{index:>2} | {item.get('modality', ''):<5} | "
                f"{str(item.get('title') or '')[:24]:<24} | "
                f"shared={float(item.get('shared_score') or 0.0):.2f} | {item.get('id')}"
            )
    return 0


def _not_implemented(name: str):
    def _handler(args: argparse.Namespace) -> int:
        print(f"{name}: not implemented")
        return 2

    return _handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kb-runtime")
    parser.add_argument(
        "--model-profile",
        choices=sorted(REQUIRED_MODEL_PROFILES),
        default=None,
        help="选择 medium（Mac M1 Pro 16G）或 high（Mac M4 Pro 24G）模型档位",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status = sub.add_parser("status", help="查看 KB runtime 状态")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    doctor = sub.add_parser("doctor", help="只读诊断 KB runtime 骨架")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--models", action="store_true", help="附带模型和本地依赖可用性诊断")
    doctor.set_defaults(func=cmd_doctor)

    validate_config = sub.add_parser(
        "validate-config", help="校验 KB 配置（config-doctor 聚合用，跨 app 通道）"
    )
    validate_config.set_defaults(func=cmd_validate_config)

    process = sub.add_parser("process", help="处理单个图片、视频或文本文件并输出标准 JSON")
    process.add_argument("--file", required=True)
    process.add_argument("--modality", choices=["auto", "doc", "image", "video"], default="auto")
    process.add_argument("--json", action="store_true")
    process.add_argument("--allow-write", action="store_true", help="写入 runs/<project>/knowledge/processed/<date>/")
    process.set_defaults(func=cmd_process)

    prepare_pdf_cmd = sub.add_parser("prepare-pdf", help="将 PDF 解析为 Markdown + 本地图片 + image records")
    prepare_pdf_cmd.add_argument("--file", required=True, help="待入库 PDF 文件路径")
    prepare_pdf_cmd.add_argument("--batch", required=True, help="写入 knowledge/inbox/<batch> 的安全 slug")
    prepare_pdf_cmd.add_argument("--title", default="", help="覆盖 Markdown 标题；默认使用 PDF 文件名")
    prepare_pdf_cmd.add_argument("--domain", default="book", help="知识库 domain，默认 book")
    prepare_pdf_cmd.add_argument("--tag", action="append", default=[], help="附加标签，可重复")
    prepare_pdf_cmd.add_argument("--json", action="store_true")
    prepare_pdf_cmd.add_argument("--allow-write", action="store_true", help="写入 source package 与 processed records")
    prepare_pdf_cmd.set_defaults(func=cmd_prepare_pdf)

    prepare_pdf_batch_cmd = sub.add_parser(
        "prepare-pdf-batch", help="按 manifest 批量解析 PDF 为 Markdown + 本地图片 + image records"
    )
    prepare_pdf_batch_cmd.add_argument("--manifest", required=True, help="批量入库 manifest YAML 路径")
    prepare_pdf_batch_cmd.add_argument("--domain", default="book", help="顶层默认 domain 兜底；manifest 顶层/单项 domain 优先")
    prepare_pdf_batch_cmd.add_argument("--json", action="store_true")
    prepare_pdf_batch_cmd.add_argument("--allow-write", action="store_true", help="写入 source package 与 processed records")
    prepare_pdf_batch_cmd.set_defaults(func=cmd_prepare_pdf_batch)

    ingest = sub.add_parser("ingest", help="处理输入目录或从事实源生成 catalog/fts 索引")
    ingest.add_argument("--src", help="待处理的新输入目录或文件；指定后写入 processed 并重建 processed 索引")
    ingest.add_argument("--modality", choices=["auto", "doc", "image", "video"], default="auto")
    ingest.add_argument("--source", choices=["all", "mirror", "domains", "reference", "processed"], default="all")
    ingest.add_argument("--path")
    ingest.add_argument("--domain")
    ingest.add_argument("--limit", type=int, default=0)
    ingest.add_argument("--resume", action="store_true")
    ingest.add_argument("--allow-write", action="store_true")
    ingest.set_defaults(func=cmd_ingest)

    index = sub.add_parser("index", help="重建统一索引")
    index.add_argument("--rebuild", choices=["str", "catalog", "fts", "vector", "graph", "all"], default="all")
    index.add_argument("--source", choices=["all", "mirror", "domains", "reference", "processed"], default="all")
    index.add_argument("--domain")
    index.add_argument("--modality", choices=["doc", "image", "video", "all"], default="all")
    index.add_argument("--path")
    index.add_argument("--limit", type=int, default=0)
    index.add_argument("--allow-write", action="store_true")
    index.set_defaults(func=cmd_index)

    search = sub.add_parser("search", help="统一检索 catalog/fts/vector/graph")
    search.add_argument("--query", required=True)
    search.add_argument("--source", choices=["all", "mirror", "domains", "reference", "processed"], default="all")
    search.add_argument("--domain")
    search.add_argument("--modes", default="")
    search.add_argument("--modality", choices=["doc", "image", "video", "all"], default="doc")
    search.add_argument("--topk", type=int, default=10)
    search.add_argument("--rerank", action=argparse.BooleanOptionalAction, default=None, help="启用或关闭 reranker")
    search.add_argument("--rerank-topn", type=int, default=0, help="覆盖 reranker 参与重排的候选数")
    search.add_argument("--json", action="store_true")
    search.add_argument("--expand-graph", action="store_true")
    search.set_defaults(func=cmd_search)

    read = sub.add_parser("read", help="只读回读检索结果 source_path")
    read.add_argument("--path", required=True)
    read.add_argument("--max-chars", type=int, default=20000)
    read.add_argument("--json", action="store_true")
    read.set_defaults(func=cmd_read)

    promote = sub.add_parser("promote", help="将 inbox 条目晋升到 domains")
    promote.add_argument("--slug", required=True)
    promote.add_argument("--to-domain", required=True)
    promote.add_argument("--allow-write", action="store_true")
    promote.set_defaults(func=cmd_promote)

    archive = sub.add_parser("archive", help="软归档 domains 条目")
    archive.add_argument("--slug", required=True)
    archive.add_argument("--allow-write", action="store_true")
    archive.set_defaults(func=cmd_archive)

    curate = sub.add_parser("curate", help="校验、生成和提交 curated domain docs")
    curate_sub = curate.add_subparsers(dest="curate_command", required=True)

    curate_scaffold = curate_sub.add_parser("scaffold", help="从 source package 生成 curated doc 草稿骨架")
    curate_scaffold.add_argument("--from", dest="from_ref", required=True, help="inbox batch 或 slug")
    curate_scaffold.add_argument("--domain", required=True)
    curate_scaffold.add_argument("--slug", required=True)
    curate_scaffold.add_argument("--out", help="草稿输出路径；默认写 runs/<project>/knowledge/curation/<date>/")
    curate_scaffold.add_argument("--allow-write", action="store_true", help="写入草稿文件；不带时仅输出草稿内容")
    curate_scaffold.add_argument("--json", action="store_true")
    curate_scaffold.set_defaults(func=cmd_curate_scaffold)

    curate_validate = curate_sub.add_parser("validate", help="只读校验 curated doc schema 与溯源")
    curate_validate.add_argument("--path", required=True)
    curate_validate.add_argument("--json", action="store_true")
    curate_validate.set_defaults(func=cmd_curate_validate)

    curate_commit = curate_sub.add_parser("commit", help="校验通过后写入 domains 并刷新索引")
    curate_commit.add_argument("--path", required=True)
    curate_commit.add_argument("--allow-write", action="store_true")
    curate_commit.set_defaults(func=cmd_curate_commit)

    mirror = sub.add_parser("mirror", help="将 Lark raw source package 晋升为 clean Markdown mirror")
    mirror_sub = mirror.add_subparsers(dest="mirror_command", required=True)

    mirror_promote = mirror_sub.add_parser("promote", help="晋升一个 Lark source package 到指定 mirror namespace")
    mirror_promote.add_argument("--src", required=True, help="包含 sync-manifest.json 的 raw source package")
    mirror_promote.add_argument("--namespace", required=True, help="clean mirror 顶层 namespace")
    mirror_promote.add_argument("--dry-run", action="store_true")
    mirror_promote.add_argument("--allow-write", action="store_true")
    mirror_promote.set_defaults(func=cmd_mirror_promote)

    mirror_normalize = mirror_sub.add_parser("normalize", help="将多个旧 mirror source package 原子转换为 clean mirror")
    mirror_normalize.add_argument("--src-root", required=True, help="包含多个 sync-manifest package 的目录")
    mirror_normalize.add_argument("--dry-run", action="store_true")
    mirror_normalize.add_argument("--allow-write", action="store_true")
    mirror_normalize.set_defaults(func=cmd_mirror_normalize)

    gc = sub.add_parser("gc", help="清理索引中的归档候选；事实源不物理删除")
    gc.add_argument("--older-than", default="180d")
    gc.add_argument("--dry-run", action="store_true")
    gc.add_argument("--allow-write", action="store_true")
    gc.set_defaults(func=cmd_gc)

    related = sub.add_parser("related", help="按 graph concept 查找相邻条目")
    related.add_argument("--id", required=True)
    related.add_argument("--topk", type=int, default=10)
    related.add_argument("--json", action="store_true")
    related.set_defaults(func=cmd_related)

    return parser


def _has_help(argv: list[str]) -> bool:
    return any(arg in {"-h", "--help"} for arg in argv)


def _ensure_project_scope(argv: list[str]) -> int:
    if not argv or _has_help(argv) or project_scope.active_project_id():
        return 0
    try:
        resolution = project_scope.resolve_project_detail(None, require=True)
        project_id = resolution.project_id
    except project_scope.ProjectScopeError:
        allowed = ", ".join(project_scope.project_ids())
        print(
            "project is required for kb-runtime; "
            f"use --project one of: {allowed} through .bin/agent_python kb-runtime, "
            "or run from a project directory",
            file=sys.stderr,
        )
        return 2
    project_scope.apply_knowledge_env(project_id, source=resolution.source or "active")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    scope_error = _ensure_project_scope(argv)
    if scope_error:
        return scope_error
    parser = build_parser()
    args = parser.parse_args(argv)
    from apps.workspace.skill_stage_binding import enter_cli
    enter_cli("sn-knowledge", args)
    if args.model_profile:
        os.environ[MODEL_PROFILE_ENV] = args.model_profile
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
