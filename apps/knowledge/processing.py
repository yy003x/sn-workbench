from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from importlib.util import find_spec
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import configured_model, default_config, effective_model_settings, model_cache_dirs
from .indexing import file_hash, parse_frontmatter, tags_from_frontmatter
from .paths import KB_ROOT, default_path, display_path, resolve_agent_path
from apps.workspace import project_scope, run_journal, runs_layout


DOC_EXTS = {".md", ".txt", ".pdf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def configured_path(cfg: dict[str, object], key: str, default: str = "") -> Path:
    env_overrides = {
        "processed_root": "KNOWLEDGE_RUNTIME_PROCESSED_ROOT",
        "manifests_root": "KNOWLEDGE_RUNTIME_MANIFESTS_ROOT",
        "media_inbox": "KNOWLEDGE_RUNTIME_MEDIA_INBOX",
        "media_store": "KNOWLEDGE_RUNTIME_MEDIA_STORE",
        "runs_root": "KNOWLEDGE_RUNTIME_RUNS_ROOT",
        "log_dir": "KNOWLEDGE_RUNTIME_LOG_DIR",
        "tmp_dir": "KNOWLEDGE_RUNTIME_TMP_DIR",
        "vector_dir": "KNOWLEDGE_RUNTIME_VECTOR_DIR",
    }
    override = os.environ.get(env_overrides.get(key, ""), "").strip()
    if override:
        return resolve_agent_path(override)
    has_runtime_root = bool(os.environ.get("KNOWLEDGE_RUNTIME_ROOT") or os.environ.get("KNOWLEDGE_RUNTIME_KB_ROOT"))
    runs_root = os.environ.get("KNOWLEDGE_RUNTIME_RUNS_ROOT", "").strip()
    resolved_runs_root = resolve_agent_path(runs_root) if runs_root else None
    if key == "processed_root" and has_runtime_root:
        return (resolved_runs_root or (KB_ROOT / "index")) / "processed"
    if key == "manifests_root" and has_runtime_root:
        return (resolved_runs_root or (KB_ROOT / "index")) / "manifests"
    if key in {"media_inbox", "media_store"} and has_runtime_root:
        return KB_ROOT / "inbox"
    if key == "vector_dir" and has_runtime_root:
        return KB_ROOT / "index" / "vector"
    paths = cfg.get("paths", {}) if isinstance(cfg.get("paths"), dict) else {}
    configured = str(paths.get(key) or "").strip()
    if configured:
        return resolve_agent_path(configured)
    if default:
        return resolve_agent_path(default)
    return default_path(key)


def processed_root(cfg: dict[str, object] | None = None) -> Path:
    return configured_path(cfg or default_config(), "processed_root")


def media_store_root(cfg: dict[str, object] | None = None) -> Path:
    return configured_path(cfg or default_config(), "media_store")


def runs_tmp_root(cfg: dict[str, object] | None = None) -> Path:
    return configured_path(cfg or default_config(), "tmp_dir") / runs_layout.today()


def manifests_root(cfg: dict[str, object] | None = None) -> Path:
    return configured_path(cfg or default_config(), "manifests_root")


def detect_modality(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in IMAGE_EXTS:
        return "image"
    if suffix in VIDEO_EXTS:
        return "video"
    return "doc"


def supported_exts(modality: str = "auto") -> set[str]:
    if modality == "image":
        return IMAGE_EXTS
    if modality == "video":
        return VIDEO_EXTS
    if modality == "doc":
        return DOC_EXTS
    return DOC_EXTS | IMAGE_EXTS | VIDEO_EXTS


def _as_dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _ocr_config(cfg: dict[str, object]) -> dict[str, object]:
    processing = _as_dict(cfg.get("processing"))
    return _as_dict(processing.get("ocr"))


def _compact_ocr_config(cfg: dict[str, object]) -> dict[str, object]:
    ocr_cfg = _ocr_config(cfg)
    keys = ["engine", "language", "min_confidence", "allow_onnxruntime_fallback"]
    compact = {key: ocr_cfg[key] for key in keys if key in ocr_cfg}
    compact["stages"] = {
        name: configured_model(cfg, f"ocr_{name}")
        for name in ("det", "rec", "cls")
    }
    return compact


def processor_versions(cfg: dict[str, object]) -> dict[str, object]:
    models = cfg.get("models", {}) if isinstance(cfg.get("models"), dict) else {}
    retrieval = _as_dict(cfg.get("retrieval"))
    tokenizer_cfg = _as_dict(retrieval.get("tokenizer"))
    return {
        "model_profile": str(cfg.get("model_profile") or ""),
        "models": {name: dict(spec) for name, spec in models.items() if isinstance(spec, dict)},
        "ocr_runtime": _compact_ocr_config(cfg),
        "tokenizer": {
            "library": "jieba",
            "mode": tokenizer_cfg.get("mode", "search"),
        },
        "keyword_recall": {
            "library": "rank-bm25",
            "algorithm": "BM25Okapi",
        },
        "fusion": f"RRF k={(cfg.get('retrieval') or {}).get('rrf_k', 60) if isinstance(cfg.get('retrieval'), dict) else 60}",
        "video_frames": "ffmpeg",
    }


def _import_available(module: str) -> bool:
    return find_spec(module) is not None


def model_status(cfg: dict[str, object] | None = None) -> dict[str, object]:
    payload = cfg or default_config()
    cache_paths = model_cache_dirs(payload)
    processors = processor_versions(payload)
    processors.pop("models", None)
    try:
        from .pdf_ingest import pdf_tool_status

        pdf_tools = pdf_tool_status()
    except Exception:
        pdf_tools = {}
    return {
        "model_profile": payload.get("model_profile", ""),
        "models": payload.get("models", {}),
        "processors": processors,
        "cache_paths": {name: display_path(path) for name, path in sorted(cache_paths.items())},
        "runtime": {
            "jieba": _import_available("jieba"),
            "rank_bm25": _import_available("rank_bm25"),
            "sentence_transformers": _import_available("sentence_transformers"),
            "transformers": _import_available("transformers"),
            "qwen_vl_utils": _import_available("qwen_vl_utils"),
            "lancedb": _import_available("lancedb"),
            "onnxruntime": _import_available("onnxruntime"),
            "rapidocr_onnxruntime": _import_available("rapidocr_onnxruntime"),
            "rapidocr": _import_available("rapidocr"),
            "faster_whisper": _import_available("faster_whisper"),
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "ffprobe": bool(shutil.which("ffprobe")),
        },
        "pdf_tools": pdf_tools,
    }


def _compile_sensitive_patterns(cfg: dict[str, object]) -> list[re.Pattern[str]]:
    security = cfg.get("security", {}) if isinstance(cfg.get("security"), dict) else {}
    patterns = security.get("sensitive_patterns", []) if isinstance(security, dict) else []
    compiled: list[re.Pattern[str]] = []
    for raw in patterns:
        try:
            compiled.append(re.compile(str(raw), re.IGNORECASE))
        except re.error:
            continue
    return compiled


def _sensitive_hits(text: str, cfg: dict[str, object]) -> list[str]:
    hits: list[str] = []
    for pattern in _compile_sensitive_patterns(cfg):
        if pattern.search(text):
            hits.append(pattern.pattern)
    return hits


def _read_text(path: Path, errors: list[dict[str, object]]) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        primary_error = ""
        try:
            logging.getLogger("pdfminer").setLevel(logging.ERROR)
            import pdfplumber

            pages: list[str] = []
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    pages.append(page.extract_text() or "")
            return "\n\n".join(page for page in pages if page).strip()
        except Exception as exc:
            primary_error = f"{type(exc).__name__}: {exc}"
        tool = shutil.which("pdftotext")
        if tool:
            proc = subprocess.run([tool, "-layout", str(path), "-"], text=True, capture_output=True, check=False, timeout=60)
            if proc.returncode == 0:
                return (proc.stdout or "").strip()
            if primary_error:
                errors.append({"stage": "text_extract", "message": primary_error})
            errors.append({"stage": "pdftotext", "message": (proc.stderr or proc.stdout).strip()})
        else:
            if primary_error:
                errors.append({"stage": "text_extract", "message": primary_error})
            errors.append({"stage": "pdftotext", "message": "pdftotext not found"})
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        errors.append({"stage": "text_extract", "message": f"{type(exc).__name__}: {exc}"})
        return ""


def _image_size(path: Path) -> dict[str, int]:
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
        return {"width": int(width), "height": int(height)}
    except Exception:
        return {}


def _normalize_enum_name(value: object) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "", str(value or "")).upper()


def _rapidocr_enum(enum_cls: Any, value: object) -> object:
    target = _normalize_enum_name(value)
    if not target:
        return value
    members = getattr(enum_cls, "__members__", {})
    for name, member in members.items():
        if _normalize_enum_name(name) == target or _normalize_enum_name(getattr(member, "value", "")) == target:
            return member
    return value


def _rapidocr_stage_params(
    stage_name: str,
    runtime_cfg: dict[str, object],
    model_cfg: dict[str, object],
    *,
    lang_enum: Any,
    enums: dict[str, Any],
) -> dict[str, object]:
    stage_cfg = {
        "engine": runtime_cfg.get("engine"),
        "lang": runtime_cfg.get("language"),
        "model_type": model_cfg.get("type"),
        "ocr_version": model_cfg.get("version"),
    }
    params: dict[str, object] = {}
    field_map = {
        "engine": ("engine_type", enums["EngineType"]),
        "lang": ("lang_type", lang_enum),
        "model_type": ("model_type", enums["ModelType"]),
        "ocr_version": ("ocr_version", enums["OCRVersion"]),
    }
    for config_key, (param_key, enum_cls) in field_map.items():
        raw = stage_cfg.get(config_key)
        if raw in ("", None):
            continue
        params[f"{stage_name}.{param_key}"] = _rapidocr_enum(enum_cls, raw)
    return params


def _prepare_ocr_environment(cfg: dict[str, object], errors: list[dict[str, object]]) -> None:
    cache_path = model_cache_dirs(cfg).get("ocr")
    if cache_path is None:
        return
    try:
        cache_path.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        errors.append({"stage": "ocr_cache", "message": f"{type(exc).__name__}: {exc}"})
        return
    os.environ.setdefault("MODELSCOPE_CACHE", str(cache_path))


def _rapidocr_engine(cfg: dict[str, object], errors: list[dict[str, object]]) -> tuple[object | None, bool]:
    ocr_cfg = _ocr_config(cfg)
    _prepare_ocr_environment(cfg, errors)
    det_cfg = configured_model(cfg, "ocr_det")
    rec_cfg = configured_model(cfg, "ocr_rec")
    cls_cfg = configured_model(cfg, "ocr_cls")
    if not bool(det_cfg.get("enabled")) or not bool(rec_cfg.get("enabled")):
        errors.append({"stage": "ocr", "message": "OCR det and rec models must both be enabled"})
        return None, False
    use_cls = bool(cls_cfg.get("enabled"))
    try:
        from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR  # type: ignore

        enums = {
            "EngineType": EngineType,
            "ModelType": ModelType,
            "OCRVersion": OCRVersion,
        }
        params: dict[str, object] = {}
        params.update(_rapidocr_stage_params("Det", ocr_cfg, det_cfg, lang_enum=LangDet, enums=enums))
        params.update(_rapidocr_stage_params("Rec", ocr_cfg, rec_cfg, lang_enum=LangRec, enums=enums))
        if use_cls:
            params.update(_rapidocr_stage_params("Cls", ocr_cfg, cls_cfg, lang_enum=LangDet, enums=enums))
        extra_params = ocr_cfg.get("params")
        if isinstance(extra_params, dict):
            params.update(extra_params)
        return RapidOCR(params=params), use_cls
    except Exception as primary_exc:
        if not bool(ocr_cfg.get("allow_onnxruntime_fallback", False)):
            errors.append({"stage": "ocr", "message": f"{type(primary_exc).__name__}: {primary_exc}"})
            return None, use_cls
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            errors.append(
                {
                    "stage": "ocr",
                    "message": "rapidocr package unavailable; using rapidocr_onnxruntime fallback",
                }
            )
            return RapidOCR(), use_cls
        except Exception as fallback_exc:
            errors.append(
                {
                    "stage": "ocr",
                    "message": (
                        f"{type(primary_exc).__name__}: {primary_exc}; "
                        f"rapidocr_onnxruntime fallback {type(fallback_exc).__name__}: {fallback_exc}"
                    ),
                }
            )
            return None, use_cls


def _score_allowed(score: float | None, min_confidence: float) -> bool:
    return score is None or score >= min_confidence


def _rapidocr_result_text(result: object, *, min_confidence: float) -> tuple[str, float]:
    texts: list[str] = []
    scores: list[float] = []
    if hasattr(result, "txts"):
        raw_texts = getattr(result, "txts") or []
        raw_scores = getattr(result, "scores", None) or []
        for index, raw_text in enumerate(raw_texts):
            text = str(raw_text or "").strip()
            if not text:
                continue
            score: float | None = None
            if index < len(raw_scores):
                try:
                    score = float(raw_scores[index])
                except Exception:
                    score = None
            if not _score_allowed(score, min_confidence):
                continue
            texts.append(text)
            if score is not None:
                scores.append(score)
    else:
        rows = result[0] if isinstance(result, tuple) else result
        for row in rows or []:
            text = ""
            score: float | None = None
            if isinstance(row, (list, tuple)):
                if len(row) >= 2 and isinstance(row[1], str):
                    text = row[1]
                    if len(row) >= 3:
                        try:
                            score = float(row[2])
                        except Exception:
                            score = None
                elif row and isinstance(row[0], str):
                    text = row[0]
                    if len(row) >= 2:
                        try:
                            score = float(row[1])
                        except Exception:
                            score = None
            if not text.strip() or not _score_allowed(score, min_confidence):
                continue
            texts.append(text.strip())
            if score is not None:
                scores.append(score)
    confidence = round(sum(scores) / len(scores), 4) if scores else 0.0
    return "\n".join(texts).strip(), confidence


def _rapidocr_text(path: Path, cfg: dict[str, object], errors: list[dict[str, object]]) -> tuple[str, float]:
    engine, use_cls = _rapidocr_engine(cfg, errors)
    if engine is None:
        return "", 0.0
    try:
        min_confidence = float(_ocr_config(cfg).get("min_confidence") or 0.0)
    except Exception:
        min_confidence = 0.0
    try:
        kwargs = {} if use_cls else {"use_cls": False}
        try:
            result = engine(str(path), **kwargs)  # type: ignore[misc]
        except TypeError:
            result = engine(str(path))  # type: ignore[misc]
        return _rapidocr_result_text(result, min_confidence=min_confidence)
    except Exception as exc:
        errors.append({"stage": "ocr", "message": f"{type(exc).__name__}: {exc}"})
        return "", 0.0


def _vision_summary(path: Path, cfg: dict[str, object], errors: list[dict[str, object]]) -> str:
    model_cfg = effective_model_settings(cfg, "vision")
    if not bool(model_cfg.get("enabled")):
        return ""
    model_version = str(model_cfg["version"])
    if not bool(model_cfg.get("local_inference", False)):
        errors.append({"stage": "vision", "message": f"{model_version} local inference disabled by config"})
        return ""
    if not _import_available("transformers"):
        errors.append({"stage": "vision", "message": f"transformers unavailable; skip {model_version} image understanding"})
        return ""
    errors.append({"stage": "vision", "message": f"{model_version} adapter is configured but not loaded during lightweight processing"})
    return ""


def _ffprobe(path: Path, errors: list[dict[str, object]]) -> dict[str, object]:
    if not shutil.which("ffprobe"):
        errors.append({"stage": "ffprobe", "message": "ffprobe not found"})
        return {}
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=width,height",
        "-of",
        "json",
        str(path),
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=30)
    if proc.returncode != 0:
        errors.append({"stage": "ffprobe", "message": (proc.stderr or proc.stdout).strip()})
        return {}
    try:
        payload = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        errors.append({"stage": "ffprobe", "message": f"JSONDecodeError: {exc}"})
        return {}
    metadata: dict[str, object] = {}
    duration = (payload.get("format") or {}).get("duration") if isinstance(payload.get("format"), dict) else None
    if duration is not None:
        try:
            metadata["duration_s"] = round(float(duration), 3)
        except Exception:
            pass
    for stream in payload.get("streams", []) or []:
        if isinstance(stream, dict) and stream.get("width") and stream.get("height"):
            metadata["width"] = int(stream["width"])
            metadata["height"] = int(stream["height"])
            break
    return metadata


def _extract_keyframes(path: Path, cfg: dict[str, object], errors: list[dict[str, object]]) -> list[Path]:
    processing = cfg.get("processing", {}) if isinstance(cfg.get("processing"), dict) else {}
    video_cfg = processing.get("video", {}) if isinstance(processing.get("video"), dict) else {}
    if not bool(video_cfg.get("extract_frames", True)):
        return []
    if not shutil.which("ffmpeg"):
        errors.append({"stage": "ffmpeg", "message": "ffmpeg not found"})
        return []
    interval = max(1, int(video_cfg.get("frame_interval_seconds") or 5))
    max_frames = max(1, int(video_cfg.get("max_frames") or 12))
    tmp_root = runs_tmp_root(cfg)
    tmp_root.mkdir(parents=True, exist_ok=True)
    frame_dir = Path(tempfile.mkdtemp(prefix="video-frames-", dir=str(tmp_root)))
    pattern = frame_dir / "frame-%04d.jpg"
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vf",
        f"fps=1/{interval}",
        "-frames:v",
        str(max_frames),
        str(pattern),
    ]
    proc = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=120)
    if proc.returncode != 0:
        errors.append({"stage": "ffmpeg", "message": (proc.stderr or proc.stdout).strip()})
        shutil.rmtree(frame_dir, ignore_errors=True)
        return []
    return sorted(frame_dir.glob("frame-*.jpg"))


def _transcribe_audio(path: Path, cfg: dict[str, object], errors: list[dict[str, object]]) -> str:
    model_cfg = effective_model_settings(cfg, "audio_transcript")
    if not bool(model_cfg.get("enabled")):
        return ""
    try:
        from faster_whisper import WhisperModel

        model_name = str(model_cfg["version"])
        device = str(model_cfg.get("device") or "auto")
        model = WhisperModel(model_name, device=device)
        segments, _info = model.transcribe(str(path), language=str(model_cfg.get("language") or "zh"))
        return "\n".join(segment.text.strip() for segment in segments if segment.text).strip()
    except Exception as exc:
        errors.append({"stage": "audio_transcript", "message": f"{type(exc).__name__}: {exc}"})
        return ""


def _base_record(path: Path, modality: str, cfg: dict[str, object]) -> dict[str, object]:
    digest = file_hash(path)
    return {
        "ok": True,
        "schema_version": 1,
        "source_path": display_path(path),
        "source_hash": digest,
        "modality": modality,
        "generated_at": utc_now(),
        "processor_versions": processor_versions(cfg),
        "metadata": {
            "title": path.stem,
            "domain": "ai-agent",
            "tags": [modality],
            "original_suffix": path.suffix.lower(),
        },
        "content": {},
        "errors": [],
        "confidence": "observed",
    }


def process_file(path: Path | str, *, modality: str = "auto", write: bool = False, cfg: dict[str, object] | None = None) -> dict[str, object]:
    config = cfg or default_config()
    target = resolve_agent_path(path).resolve(strict=False)
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"source file not found: {display_path(target)}"}
    detected = detect_modality(target)
    selected = detected if modality == "auto" else modality
    if modality != "auto" and selected != detected:
        return {"ok": False, "error": f"modality mismatch: expected {selected}, detected {detected}", "source_path": display_path(target)}

    record = _base_record(target, selected, config)
    errors: list[dict[str, object]] = record["errors"]  # type: ignore[assignment]
    content: dict[str, object] = record["content"]  # type: ignore[assignment]
    metadata: dict[str, object] = record["metadata"]  # type: ignore[assignment]

    if selected == "doc":
        text = _read_text(target, errors)
        content["text"] = text
        frontmatter, _body = parse_frontmatter(text)
        if frontmatter:
            metadata["title"] = str(frontmatter.get("title") or metadata["title"])
            metadata["domain"] = str(frontmatter.get("domain") or metadata["domain"])
            metadata["tags"] = tags_from_frontmatter(frontmatter.get("tags")) or metadata["tags"]
        hits = _sensitive_hits(text, config)
        if hits:
            record["ok"] = False
            record["confidence"] = "unknown"
            errors.append({"stage": "sensitive_scan", "message": "sensitive pattern matched; record not indexed", "patterns": hits})
    elif selected == "image":
        metadata.update(_image_size(target))
        processing_cfg = config.get("processing", {}) if isinstance(config.get("processing"), dict) else {}
        image_cfg = processing_cfg.get("image", {}) if isinstance(processing_cfg.get("image"), dict) else {}
        if bool(image_cfg.get("use_ocr", True)):
            ocr_text, ocr_confidence = _rapidocr_text(target, config, errors)
        else:
            ocr_text, ocr_confidence = "", 0.0
        content["ocr_text"] = ocr_text
        content["visual_summary"] = _vision_summary(target, config, errors) if bool(image_cfg.get("use_vision", True)) else ""
        content["merged_json"] = {
            "ocr_text": ocr_text,
            "visual_summary": content["visual_summary"],
            "detected_objects": [],
        }
        if ocr_confidence:
            metadata["ocr_confidence"] = ocr_confidence
    elif selected == "video":
        metadata.update(_ffprobe(target, errors))
        frames = _extract_keyframes(target, config, errors)
        timeline: list[dict[str, object]] = []
        interval = int(((config.get("processing") or {}).get("video") or {}).get("frame_interval_seconds", 5)) if isinstance(config.get("processing"), dict) else 5
        video_cfg = ((config.get("processing") or {}).get("video") or {}) if isinstance(config.get("processing"), dict) else {}
        for index, frame in enumerate(frames):
            frame_errors: list[dict[str, object]] = []
            if bool(video_cfg.get("use_ocr_keyframes", True)):
                ocr_text, ocr_confidence = _rapidocr_text(frame, config, frame_errors)
            else:
                ocr_text, ocr_confidence = "", 0.0
            summary = _vision_summary(frame, config, frame_errors) if bool(video_cfg.get("use_vision_keyframes", True)) else ""
            timeline.append(
                {
                    "time_s": index * max(1, interval),
                    "frame_path": display_path(frame),
                    "ocr_text": ocr_text,
                    "visual_summary": summary,
                    "ocr_confidence": ocr_confidence,
                    "errors": frame_errors,
                }
            )
        content["timeline"] = timeline
        content["transcript"] = _transcribe_audio(target, config, errors)
        content["summary"] = (
            _timeline_summary(timeline, str(content.get("transcript") or ""))
            if bool(video_cfg.get("build_timeline_summary", True))
            else ""
        )
        if not bool(video_cfg.get("keep_frames", False)):
            frame_parents = {frame.parent for frame in frames}
            for frame_parent in frame_parents:
                shutil.rmtree(frame_parent, ignore_errors=True)
    else:
        record["ok"] = False
        record["error"] = f"unsupported modality: {selected}"

    if write and record.get("ok"):
        output = write_processed_record(record, config)
        record["processed_path"] = display_path(output)
    return record


def _timeline_summary(timeline: list[dict[str, object]], transcript: str) -> str:
    pieces: list[str] = []
    for item in timeline:
        text = str(item.get("ocr_text") or item.get("visual_summary") or "").strip()
        if text:
            pieces.append(f"{item.get('time_s', 0)}s: {text}")
    if transcript:
        pieces.append("audio: " + transcript[:600])
    return "\n".join(pieces).strip()


def _safe_name_part(value: str) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip(".-")
    return text[:80] or "record"


def write_processed_record(record: dict[str, object], cfg: dict[str, object] | None = None, *, name_hint: str = "") -> Path:
    config = cfg or default_config()
    root = processed_root(config) / runs_layout.today()
    root.mkdir(parents=True, exist_ok=True)
    digest = str(record.get("source_hash") or "")
    stem = digest[:16] or "record"
    if name_hint:
        stem = f"{stem}-{_safe_name_part(name_hint)}"
    name = f"{stem}.json"
    path = root / name
    payload = dict(record)
    payload["processed_path"] = display_path(path)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    _record_knowledge_write(path, metadata={"kind": "processed_record"})
    return path


def iter_input_files(root: Path | str, *, modality: str = "auto", limit: int = 0) -> Iterable[Path]:
    base = resolve_agent_path(root).resolve(strict=False)
    include = supported_exts(modality)
    count = 0
    if base.is_file():
        if base.suffix.lower() in include:
            yield base
        return
    if not base.exists():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(name for name in dirnames if not name.startswith(".") and name not in {"__pycache__", "node_modules"})
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() not in include:
                continue
            yield path
            count += 1
            if limit and count >= limit:
                return


def ingest_files(
    src: str | Path,
    *,
    modality: str = "auto",
    limit: int = 0,
    resume: bool = False,
    write: bool = False,
    cfg: dict[str, object] | None = None,
) -> dict[str, object]:
    config = cfg or default_config()
    output_root = processed_root(config) / runs_layout.today()
    processed: list[dict[str, object]] = []
    skipped = 0
    failed: list[dict[str, object]] = []
    for path in iter_input_files(src, modality=modality, limit=limit):
        digest = file_hash(path)
        expected = output_root / f"{digest[:16]}.json"
        if resume and expected.exists():
            skipped += 1
            continue
        record = process_file(path, modality=modality, write=write, cfg=config)
        if record.get("ok"):
            processed.append(record)
        else:
            failed.append(record)

    index_payload: dict[str, object] = {"ok": False, "skipped": True}
    if write and processed:
        from .indexing import rebuild_index

        index_cfg = config.get("index", {}) if isinstance(config.get("index"), dict) else {}
        index_payload = rebuild_index(
            source="all",
            include_ext=index_cfg.get("include_ext", [".md", ".txt", ".json"]),
            max_file_mb=int(index_cfg.get("max_file_mb", 4)),
            chunk_chars=int(index_cfg.get("chunk_chars", 900)),
            chunk_overlap=int(index_cfg.get("chunk_overlap", 120)),
            min_chunk_chars=int(index_cfg.get("min_chunk_chars", 40)),
        )
        _write_ingest_manifest(processed, failed, config)

    return {
        "ok": not failed,
        "src": display_path(resolve_agent_path(src)),
        "modality": modality,
        "write": write,
        "processed_count": len(processed),
        "skipped_count": skipped,
        "failed_count": len(failed),
        "processed": processed,
        "failed": failed,
        "index": index_payload,
    }


def _write_ingest_manifest(processed: list[dict[str, object]], failed: list[dict[str, object]], cfg: dict[str, object]) -> Path:
    root = manifests_root(cfg) / runs_layout.today()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
    payload = {"generated_at": utc_now(), "processed_count": len(processed), "failed_count": len(failed), "processed": processed, "failed": failed}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    _record_knowledge_write(path, metadata={"kind": "ingest_manifest"})
    return path


def _record_knowledge_write(path: Path, *, metadata: dict[str, object]) -> None:
    project_id = project_scope.resolve_project(require=True, use_dotenv=False)
    run_journal.record_configured_write(
        skill="sn-knowledge",
        target=path,
        project_id=project_id,
        metadata=metadata,
    )
