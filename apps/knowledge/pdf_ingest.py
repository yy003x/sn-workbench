from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .config import default_config
from .indexing import file_hash
from .paths import display_path, resolve_agent_path
from .processing import configured_path, manifests_root, process_file, runs_tmp_root, utc_now, write_processed_record
from apps.workspace import project_scope, run_journal, runs_layout


PDF_TOOLS = ("pdfimages", "pdftoppm", "pdfinfo", "pdftotext")

TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("公众号", ("公众号", "推文", "订阅号")),
    ("朋友圈", ("朋友圈", "私域")),
    ("企微", ("企微", "企业微信")),
    ("私信", ("私信", "私聊")),
    ("秒杀", ("秒杀", "抢购", "限时")),
    ("抽奖", ("抽奖", "开奖")),
    ("活动", ("活动", "节奏", "排期")),
    ("SOP", ("SOP", "sop", "流程")),
    ("预约", ("预约", "预热")),
    ("截图", ("截图", "海报", "长图")),
    ("二维码", ("二维码", "扫码")),
    ("产品", ("产品", "图书", "书")),
    ("一年级我来啦", ("一年级我来啦", "一年级")),
    ("天天练", ("天天练", "练习")),
    ("家长", ("家长", "父母")),
    ("学前", ("学前", "幼小衔接")),
    ("小学", ("小学", "小学生")),
)


@dataclass(frozen=True)
class PageText:
    page_number: int
    text: str


def pdf_tool_status() -> dict[str, object]:
    return {name: {"available": bool(shutil.which(name)), "path": shutil.which(name) or ""} for name in PDF_TOOLS}


def _slugify(value: str, *, fallback: str = "pdf") -> str:
    text = value.strip().lower()
    text = re.sub(r"[^a-z0-9_.-]+", "-", text)
    text = text.strip(".-_")
    return text[:80] or fallback


def _unique(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        value = str(item).strip()
        if not value or value in seen:
            continue
        out.append(value)
        seen.add(value)
    return out


def _pdf_config(cfg: dict[str, object]) -> dict[str, object]:
    processing = cfg.get("processing", {}) if isinstance(cfg.get("processing"), dict) else {}
    raw = processing.get("pdf", {}) if isinstance(processing.get("pdf"), dict) else {}
    defaults = {
        "extract_text": True,
        "extract_images": True,
        "render_pages_fallback": True,
        "render_dpi": 144,
        "use_ocr": True,
        "include_ocr_markdown": True,
        "ocr_markdown": {
            "include_empty": True,
            "max_chars_per_image": 3000,
            "include_asset_metadata": True,
        },
        "use_vision_caption": False,
    }
    merged = {**defaults, **raw}
    if not isinstance(merged.get("ocr_markdown"), dict):
        merged["ocr_markdown"] = defaults["ocr_markdown"]
    else:
        merged["ocr_markdown"] = {**defaults["ocr_markdown"], **merged["ocr_markdown"]}  # type: ignore[index]
    return merged


def _ocr_markdown_config(pdf_cfg: dict[str, object]) -> dict[str, object]:
    settings = pdf_cfg.get("ocr_markdown", {}) if isinstance(pdf_cfg.get("ocr_markdown"), dict) else {}
    return {**settings, "include": bool(pdf_cfg.get("include_ocr_markdown", True))}


def _image_processing_config(cfg: dict[str, object], pdf_cfg: dict[str, object]) -> dict[str, object]:
    copied = json.loads(json.dumps(cfg, ensure_ascii=False, default=str))
    processing = copied.setdefault("processing", {})
    if not isinstance(processing, dict):
        copied["processing"] = processing = {}
    image_cfg = processing.setdefault("image", {})
    if not isinstance(image_cfg, dict):
        processing["image"] = image_cfg = {}
    image_cfg["use_ocr"] = bool(pdf_cfg.get("use_ocr", True))
    image_cfg["use_vision"] = bool(pdf_cfg.get("use_vision_caption", False))
    return copied


def _run(cmd: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=timeout)


def _pdfinfo_page_count(pdf_path: Path) -> int:
    tool = shutil.which("pdfinfo")
    if not tool:
        return 0
    proc = _run([tool, str(pdf_path)], timeout=30)
    if proc.returncode != 0:
        return 0
    match = re.search(r"^Pages:\s+(\d+)\s*$", proc.stdout or "", re.MULTILINE)
    return int(match.group(1)) if match else 0


def _extract_page_text(pdf_path: Path, errors: list[dict[str, object]]) -> list[PageText]:
    primary_error = ""
    try:
        logging.getLogger("pdfminer").setLevel(logging.ERROR)
        import pdfplumber

        pages: list[PageText] = []
        with pdfplumber.open(pdf_path) as pdf:
            for index, page in enumerate(pdf.pages, start=1):
                try:
                    pages.append(PageText(index, page.extract_text() or ""))
                except Exception as exc:
                    errors.append({"stage": "text_extract", "page": index, "message": f"{type(exc).__name__}: {exc}"})
                    pages.append(PageText(index, ""))
        return pages
    except Exception as exc:
        primary_error = f"{type(exc).__name__}: {exc}"
    tool = shutil.which("pdftotext")
    if not tool:
        if primary_error:
            errors.append({"stage": "text_extract", "message": primary_error})
        errors.append({"stage": "pdftotext", "message": "pdftotext not found"})
        return []
    proc = _run([tool, "-layout", str(pdf_path), "-"], timeout=60)
    if proc.returncode != 0:
        if primary_error:
            errors.append({"stage": "text_extract", "message": primary_error})
        errors.append({"stage": "pdftotext", "message": (proc.stderr or proc.stdout).strip()})
        return []
    raw_pages = (proc.stdout or "").split("\f")
    if raw_pages and not raw_pages[-1].strip():
        raw_pages = raw_pages[:-1]
    page_count = _pdfinfo_page_count(pdf_path) or len(raw_pages)
    pages = [
        PageText(index, raw_pages[index - 1].strip() if index - 1 < len(raw_pages) else "")
        for index in range(1, page_count + 1)
    ]
    if not pages and primary_error:
        errors.append({"stage": "text_extract", "message": primary_error})
    return pages


def _image_rows(pdf_path: Path, errors: list[dict[str, object]]) -> list[dict[str, object]]:
    tool = shutil.which("pdfimages")
    if not tool:
        errors.append({"stage": "pdfimages_list", "message": "pdfimages not found"})
        return []
    proc = _run([tool, "-list", str(pdf_path)], timeout=60)
    if proc.returncode != 0:
        errors.append({"stage": "pdfimages_list", "message": (proc.stderr or proc.stdout).strip()})
        return []
    rows: list[dict[str, object]] = []
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("page") or stripped.startswith("-"):
            continue
        parts = stripped.split()
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        row: dict[str, object] = {
            "page_number": int(parts[0]),
            "image_number": int(parts[1]) if parts[1].isdigit() else len(rows),
            "type": parts[2],
        }
        for key, index in (("width", 3), ("height", 4), ("encoding", 8)):
            if index >= len(parts):
                continue
            value = parts[index]
            if value.isdigit():
                row[key] = int(value)
            else:
                row[key] = value
        rows.append(row)
    return rows


def _openable_image_files(root: Path) -> list[Path]:
    supported = {".jpg", ".jpeg", ".png", ".ppm", ".pbm", ".pgm", ".tif", ".tiff", ".webp", ".jp2"}
    return sorted(path for path in root.iterdir() if path.is_file() and path.suffix.lower() in supported)


def _copy_as_png(src: Path, dest: Path) -> dict[str, int]:
    from PIL import Image, ImageOps

    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as image:
        image = ImageOps.exif_transpose(image)
        if image.mode not in {"RGB", "RGBA"}:
            image = image.convert("RGB")
        image.save(dest, "PNG", optimize=True)
        width, height = image.size
    return {"width": int(width), "height": int(height)}


def _extract_embedded_images(
    pdf_path: Path,
    *,
    batch: str,
    assets_dir: Path,
    tmp_root: Path,
    errors: list[dict[str, object]],
) -> list[dict[str, object]]:
    tool = shutil.which("pdfimages")
    if not tool:
        errors.append({"stage": "pdfimages_extract", "message": "pdfimages not found"})
        return []
    rows = _image_rows(pdf_path, errors)
    extract_dir = Path(tempfile.mkdtemp(prefix=f"pdfimages-{batch}-", dir=str(tmp_root)))
    prefix = extract_dir / "image"
    proc = _run([tool, "-j", str(pdf_path), str(prefix)], timeout=180)
    if proc.returncode != 0:
        errors.append({"stage": "pdfimages_extract", "message": (proc.stderr or proc.stdout).strip()})
        shutil.rmtree(extract_dir, ignore_errors=True)
        return []
    assets: list[dict[str, object]] = []
    page_counts: dict[int, int] = {}
    for index, extracted in enumerate(_openable_image_files(extract_dir)):
        row = rows[index] if index < len(rows) else {}
        page = int(row.get("page_number") or 1)
        page_counts[page] = page_counts.get(page, 0) + 1
        dest = assets_dir / f"{batch}-p{page:03d}-img{page_counts[page]:03d}.png"
        try:
            size = _copy_as_png(extracted, dest)
        except Exception as exc:
            errors.append({"stage": "image_normalize", "source": str(extracted), "message": f"{type(exc).__name__}: {exc}"})
            continue
        assets.append(
            {
                "kind": "embedded-image",
                "page_number": page,
                "path": display_path(dest),
                "relative_path": os.path.relpath(dest, assets_dir.parent),
                "sha256": file_hash(dest),
                "width": size.get("width") or row.get("width"),
                "height": size.get("height") or row.get("height"),
                "source": row,
            }
        )
    shutil.rmtree(extract_dir, ignore_errors=True)
    return assets


def _render_pages(
    pdf_path: Path,
    *,
    batch: str,
    page_count: int,
    assets_dir: Path,
    tmp_root: Path,
    dpi: int,
    errors: list[dict[str, object]],
) -> list[dict[str, object]]:
    tool = shutil.which("pdftoppm")
    if not tool:
        errors.append({"stage": "pdftoppm", "message": "pdftoppm not found"})
        return []
    render_dir = Path(tempfile.mkdtemp(prefix=f"pdftoppm-{batch}-", dir=str(tmp_root)))
    assets: list[dict[str, object]] = []
    for page in range(1, page_count + 1):
        prefix = render_dir / f"page-{page:03d}"
        proc = _run([tool, "-png", "-r", str(max(72, dpi)), "-f", str(page), "-l", str(page), str(pdf_path), str(prefix)], timeout=120)
        if proc.returncode != 0:
            errors.append({"stage": "pdftoppm", "page": page, "message": (proc.stderr or proc.stdout).strip()})
            continue
        rendered = sorted(render_dir.glob(f"{prefix.name}-*.png"))
        if not rendered:
            errors.append({"stage": "pdftoppm", "page": page, "message": "rendered page image not found"})
            continue
        dest = assets_dir / f"{batch}-p{page:03d}-page.png"
        try:
            size = _copy_as_png(rendered[0], dest)
        except Exception as exc:
            errors.append({"stage": "page_render_normalize", "page": page, "message": f"{type(exc).__name__}: {exc}"})
            continue
        assets.append(
            {
                "kind": "page-render",
                "page_number": page,
                "path": display_path(dest),
                "relative_path": os.path.relpath(dest, assets_dir.parent),
                "sha256": file_hash(dest),
                "width": size.get("width"),
                "height": size.get("height"),
                "source": {"render_dpi": dpi},
            }
        )
    shutil.rmtree(render_dir, ignore_errors=True)
    return assets


def _rule_tags(*texts: str) -> list[str]:
    haystack = "\n".join(text for text in texts if text).casefold()
    tags: list[str] = []
    for tag, needles in TAG_RULES:
        if any(needle.casefold() in haystack for needle in needles):
            tags.append(tag)
    return tags


def _frontmatter(payload: dict[str, object]) -> str:
    lines = ["---"]
    for key, value in payload.items():
        if isinstance(value, list):
            rendered = ", ".join(str(item) for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            text = str(value).replace('"', '\\"')
            if any(ch in text for ch in [":", "#", "[", "]"]) or text.startswith("{"):
                lines.append(f'{key}: "{text}"')
            else:
                lines.append(f"{key}: {text}")
    lines.append("---")
    return "\n".join(lines)


def _truncate_text(value: str, limit: int) -> str:
    text = value.strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...[truncated]"


def _asset_ocr_markdown(asset: dict[str, object], *, image_index: int, markdown_cfg: dict[str, object]) -> list[str]:
    if not bool(markdown_cfg.get("include", True)):
        return []
    ocr_text = str(asset.get("ocr_text") or "").strip()
    if not ocr_text and not bool(markdown_cfg.get("include_empty", True)):
        return []
    try:
        max_chars = int(markdown_cfg.get("max_chars_per_image") or 3000)
    except Exception:
        max_chars = 3000
    page = int(asset.get("page_number") or 0)
    rule_tags = asset.get("rule_tags") if isinstance(asset.get("rule_tags"), list) else []
    tags_text = ", ".join(str(tag) for tag in rule_tags if str(tag).strip())
    status = str(asset.get("ocr_status") or "unknown")
    confidence = asset.get("ocr_confidence")
    size = ""
    if asset.get("width") and asset.get("height"):
        size = f"{asset.get('width')}x{asset.get('height')}"
    lines = [f"### Image {page}.{image_index} OCR", ""]
    if bool(markdown_cfg.get("include_asset_metadata", True)):
        lines.extend(
            [
                f"- asset: `{asset.get('relative_path') or asset.get('path') or ''}`",
                f"- kind: `{asset.get('kind') or ''}`",
                f"- ocr_status: `{status}`",
            ]
        )
        if confidence not in ("", None):
            lines.append(f"- ocr_confidence: `{confidence}`")
        if size:
            lines.append(f"- size: `{size}`")
        if tags_text:
            lines.append(f"- tags: {tags_text}")
        lines.append("")
    lines.extend(["```text", _truncate_text(ocr_text, max_chars) if ocr_text else "(empty)", "```", ""])
    return lines


def _write_markdown(
    path: Path,
    *,
    title: str,
    project_id: str,
    domain: str,
    slug: str,
    source_file: Path,
    source_hash: str,
    tags: list[str],
    pages: list[PageText],
    assets: list[dict[str, object]],
    pdf_cfg: dict[str, object],
) -> None:
    assets_by_page: dict[int, list[dict[str, object]]] = {}
    for asset in assets:
        page = int(asset.get("page_number") or 0)
        assets_by_page.setdefault(page, []).append(asset)
    frontmatter = _frontmatter(
        {
            "title": title,
            "domain": domain,
            "slug": slug,
            "status": "active",
            "confidence": "observed",
            "modality": "doc",
            "tags": tags,
            "source": "local-pdf",
            "created": utc_now(),
            "producer": "kb-runtime",
            "project_id": project_id,
            "source_file": str(source_file),
            "source_sha256": source_hash,
        }
    )
    lines = [frontmatter, "", f"# {title}", ""]
    markdown_cfg = _ocr_markdown_config(pdf_cfg)
    page_text_by_number = {page.page_number: page.text for page in pages}
    page_numbers = sorted({*page_text_by_number.keys(), *assets_by_page.keys()})
    for page_number in page_numbers:
        lines.extend([f"## Page {page_number}", ""])
        page_text = page_text_by_number.get(page_number, "")
        if page_text.strip():
            lines.extend([page_text.strip(), ""])
        for index, asset in enumerate(assets_by_page.get(page_number, []), start=1):
            rel = str(asset.get("relative_path") or "")
            alt = f"page {page_number} image {index}"
            lines.extend([f"![{alt}]({rel})", ""])
            lines.extend(_asset_ocr_markdown(asset, image_index=index, markdown_cfg=markdown_cfg))
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def _record_pdf_package_writes(project_id: str, paths: Iterable[Path]) -> None:
    if not project_id:
        raise RuntimeError("project is required to record sn-knowledge PDF writes")
    run_journal.record_configured_writes(
        skill="sn-knowledge",
        project_id=project_id,
        targets=paths,
        metadata={"kind": "pdf_package"},
    )


def _existing_pdf_packages(inbox_root: Path) -> list[dict[str, object]]:
    packages: list[dict[str, object]] = []
    if not inbox_root.exists():
        return packages
    for manifest_path in sorted(inbox_root.glob("*/manifest.json")):
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict) or not str(payload.get("source_sha256") or ""):
            continue
        packages.append(
            {
                "batch": manifest_path.parent.name,
                "package_dir": manifest_path.parent,
                "manifest_path": manifest_path,
                "source_sha256": str(payload.get("source_sha256") or ""),
                "source_file": str(payload.get("source_file") or payload.get("source_path") or ""),
            }
        )
    return packages


def _same_source_name(left: str, right: Path) -> bool:
    return bool(left) and Path(left).name.casefold() == right.name.casefold()


def _process_assets(
    assets: list[dict[str, object]],
    *,
    pages: list[PageText],
    cfg: dict[str, object],
    pdf_cfg: dict[str, object],
    title: str,
    domain: str,
    batch: str,
    markdown_path: Path,
    source_pdf: Path,
    source_hash: str,
    base_tags: list[str],
) -> list[dict[str, object]]:
    page_text = {page.page_number: page.text for page in pages}
    image_cfg = _image_processing_config(cfg, pdf_cfg)
    processed: list[dict[str, object]] = []
    for asset in assets:
        asset_path = resolve_agent_path(str(asset["path"]))
        page_number = int(asset.get("page_number") or 0)
        nearby_text = page_text.get(page_number, "")
        tags = _unique([*base_tags, "image", "pdf", str(asset.get("kind") or ""), *_rule_tags(title, nearby_text)])
        record = process_file(asset_path, modality="image", write=False, cfg=image_cfg)
        metadata = record.setdefault("metadata", {})
        content = record.setdefault("content", {})
        if isinstance(metadata, dict):
            metadata.update(
                {
                    "title": f"{title} page {page_number} image",
                    "domain": domain,
                    "tags": tags,
                    "parent_pdf": display_path(source_pdf),
                    "parent_pdf_hash": source_hash,
                    "page_number": page_number,
                    "markdown_path": display_path(markdown_path),
                    "batch": batch,
                }
            )
        merged = content.get("merged_json") if isinstance(content, dict) else {}
        if not isinstance(merged, dict):
            merged = {}
        merged.update(
            {
                "rule_tags": tags,
                "nearby_text": nearby_text[:2000],
                "parent_pdf": display_path(source_pdf),
                "asset_path": display_path(asset_path),
                "page_number": page_number,
                "batch": batch,
            }
        )
        if isinstance(content, dict):
            content["merged_json"] = merged
            content["summary"] = "\n".join(
                item
                for item in [
                    "tags: " + ", ".join(tags),
                    nearby_text[:800],
                    str(content.get("ocr_text") or "").strip(),
                ]
                if item
            )
        output = write_processed_record(record, image_cfg, name_hint=asset_path.stem)
        ocr_text = str(content.get("ocr_text") or "").strip() if isinstance(content, dict) else ""
        ocr_errors = [
            error
            for error in record.get("errors", []) or []
            if isinstance(error, dict) and str(error.get("stage") or "") == "ocr"
        ]
        if not bool(pdf_cfg.get("use_ocr", True)):
            ocr_status = "disabled"
        elif ocr_text:
            ocr_status = "ok"
        elif ocr_errors:
            ocr_status = "unavailable"
        else:
            ocr_status = "empty"
        asset["processed_path"] = display_path(output)
        asset["rule_tags"] = tags
        asset["ocr_status"] = ocr_status
        asset["ocr_text"] = ocr_text
        asset["ocr_text_chars"] = len(ocr_text)
        if isinstance(metadata, dict) and metadata.get("ocr_confidence") not in ("", None):
            asset["ocr_confidence"] = metadata.get("ocr_confidence")
        if record.get("errors"):
            asset["errors"] = record.get("errors")
        processed.append(record)
    return processed


def prepare_pdf(
    file: str | Path,
    *,
    batch: str,
    title: str = "",
    domain: str = "book",
    tags: list[str] | None = None,
    write: bool = False,
    cfg: dict[str, object] | None = None,
) -> dict[str, object]:
    config = cfg or default_config()
    pdf_cfg = _pdf_config(config)
    source = resolve_agent_path(file).resolve(strict=False)
    errors: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    if not source.exists() or not source.is_file():
        return {"ok": False, "error": f"source PDF not found: {display_path(source)}"}
    if source.suffix.lower() != ".pdf":
        return {"ok": False, "error": f"source file is not a PDF: {display_path(source)}"}
    batch_slug = _slugify(batch, fallback="pdf-batch")
    if batch_slug != batch:
        return {"ok": False, "error": f"batch must be a safe slug, suggested: {batch_slug}"}

    project_id = project_scope.active_project_id() or ""
    source_hash = file_hash(source)
    title_value = title.strip() or source.stem

    inbox_root = configured_path(config, "media_inbox")
    existing_packages = _existing_pdf_packages(inbox_root)
    hash_matches = [item for item in existing_packages if item["source_sha256"] == source_hash]
    if hash_matches:
        existing = hash_matches[0]
        return {
            "ok": True,
            "write": write,
            "action": "skipped",
            "reason": "source_sha256_exists",
            "batch": existing["batch"],
            "requested_batch": batch_slug,
            "source_path": display_path(source),
            "source_sha256": source_hash,
            "existing_package": display_path(existing["package_dir"]),
            "duplicate_packages": [display_path(item["package_dir"]) for item in hash_matches[1:]],
        }

    name_matches = [item for item in existing_packages if _same_source_name(str(item["source_file"]), source)]
    if len(name_matches) > 1:
        return {
            "ok": False,
            "error": "multiple existing PDF packages have the same source filename",
            "source_path": display_path(source),
            "matches": [display_path(item["package_dir"]) for item in name_matches],
        }
    existing_by_name = name_matches[0] if name_matches else None
    if existing_by_name:
        batch_slug = str(existing_by_name["batch"])

    package_dir = inbox_root / batch_slug
    assets_dir = package_dir / "assets"
    markdown_path = package_dir / "index.md"
    package_manifest_path = package_dir / "manifest.json"
    runtime_manifest_path = manifests_root(config) / runs_layout.today() / f"{batch_slug}.json"
    target_manifest = next((item for item in existing_packages if item["package_dir"] == package_dir), None)
    if package_dir.exists() and not existing_by_name:
        return {
            "ok": False,
            "error": f"target batch belongs to another source: {display_path(package_dir)}",
            "target": display_path(package_dir),
            "existing_source": str((target_manifest or {}).get("source_file") or ""),
        }

    page_texts = _extract_page_text(source, errors) if bool(pdf_cfg.get("extract_text", True)) else []
    page_count = len(page_texts)
    text_blob = "\n".join(page.text for page in page_texts)
    base_tags = _unique([*(tags or []), "pdf", *_rule_tags(title_value, text_blob)])
    action = "updated" if existing_by_name else "created"
    payload: dict[str, object] = {
        "ok": True,
        "write": write,
        "action": action,
        "project_id": project_id,
        "batch": batch_slug,
        "title": title_value,
        "domain": domain,
        "source_file": str(source),
        "source_path": display_path(source),
        "source_sha256": source_hash,
        "tool_status": pdf_tool_status(),
        "target": {
            "package_dir": display_path(package_dir),
            "markdown_path": display_path(markdown_path),
            "assets_dir": display_path(assets_dir),
            "package_manifest_path": display_path(package_manifest_path),
            "runtime_manifest_path": display_path(runtime_manifest_path),
        },
        "page_count": page_count,
        "tags": base_tags,
        "assets": [],
        "processed_count": 0,
        "errors": errors,
        "warnings": warnings,
    }
    if not write:
        # 整页图型 PDF 没有可独立提取的嵌入图，但会走 render_pages_fallback 每页渲染一张；
        # dry-run 预估要反映这条路径，否则 planned_image_count 恒为 0 产生误导。
        image_rows_preview: list[dict[str, object]] = []
        if bool(pdf_cfg.get("extract_images", True)):
            image_rows_preview = _image_rows(source, errors)
        if image_rows_preview:
            planned_image_count = len(image_rows_preview)
        elif bool(pdf_cfg.get("render_pages_fallback", True)) and page_count:
            planned_image_count = page_count
        else:
            planned_image_count = 0
        payload["planned_image_count"] = planned_image_count
        payload["ok"] = not any(error.get("stage") == "text_extract" and not page_texts for error in errors)
        return payload
    if not project_id:
        return {"ok": False, "error": "project is required to prepare PDF package"}

    tmp_root = runs_tmp_root(config)
    tmp_root.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if package_dir.exists():
        backup_dir = tmp_root / f"{batch_slug}.backup-{uuid.uuid4().hex}"
        package_dir.replace(backup_dir)
    package_dir.mkdir(parents=True, exist_ok=False)
    assets_dir.mkdir(parents=True, exist_ok=True)

    try:
        assets: list[dict[str, object]] = []
        if bool(pdf_cfg.get("extract_images", True)):
            assets.extend(_extract_embedded_images(source, batch=batch_slug, assets_dir=assets_dir, tmp_root=tmp_root, errors=errors))
        if not assets and bool(pdf_cfg.get("render_pages_fallback", True)) and page_count:
            assets.extend(
                _render_pages(
                    source,
                    batch=batch_slug,
                    page_count=page_count,
                    assets_dir=assets_dir,
                    tmp_root=tmp_root,
                    dpi=int(pdf_cfg.get("render_dpi") or 144),
                    errors=errors,
                )
            )

        if not page_texts and page_count == 0:
            warnings.append({"stage": "text_extract", "message": "no page text extracted"})
        if not assets:
            warnings.append({"stage": "image_extract", "message": "no images extracted or rendered"})

        processed = _process_assets(
        assets,
        pages=page_texts,
        cfg=config,
        pdf_cfg=pdf_cfg,
        title=title_value,
        domain=domain,
        batch=batch_slug,
        markdown_path=markdown_path,
        source_pdf=source,
        source_hash=source_hash,
        base_tags=base_tags,
        )
        _write_markdown(
        markdown_path,
        title=title_value,
        project_id=project_id,
        domain=domain,
        slug=batch_slug,
        source_file=source,
        source_hash=source_hash,
        tags=base_tags,
        pages=page_texts,
        assets=assets,
        pdf_cfg=pdf_cfg,
        )
        pages_payload = [
        {
            "page_number": page.page_number,
            "text_chars": len(page.text),
            "asset_count": len([asset for asset in assets if int(asset.get("page_number") or 0) == page.page_number]),
        }
        for page in page_texts
        ]
        manifest = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "producer": "kb-runtime",
        "project_id": project_id,
        "batch": batch_slug,
        "title": title_value,
        "domain": domain,
        "source_file": str(source),
        "source_path": display_path(source),
        "source_sha256": source_hash,
        "markdown_path": display_path(markdown_path),
        "pages": pages_payload,
        "assets": assets,
        "processed_count": len(processed),
        "errors": errors,
        "warnings": warnings,
        }
        _write_json(package_manifest_path, manifest)
        _write_json(runtime_manifest_path, manifest)
        asset_paths = [resolve_agent_path(str(asset["path"])) for asset in assets if asset.get("path")]
        _record_pdf_package_writes(
        project_id,
        [
            markdown_path,
            package_manifest_path,
            runtime_manifest_path,
            *asset_paths,
        ],
        )
    except Exception:
        shutil.rmtree(package_dir, ignore_errors=True)
        if backup_dir and backup_dir.exists():
            backup_dir.replace(package_dir)
        raise
    if backup_dir:
        shutil.rmtree(backup_dir, ignore_errors=True)
    payload.update(
        {
            "assets": assets,
            "processed_count": len(processed),
            "package_manifest_path": display_path(package_manifest_path),
            "runtime_manifest_path": display_path(runtime_manifest_path),
            "ok": True,
        }
    )
    return payload


def prepare_pdf_batch(
    manifest_path: str | Path,
    *,
    write: bool = False,
    cfg: dict[str, object] | None = None,
    default_domain: str = "book",
) -> dict[str, object]:
    """按 manifest 批量解析 PDF。

    manifest YAML 结构::

        domain: book          # 顶层默认 domain，被单项 domain 覆盖
        files:
          - file: /abs/path.pdf
            batch: safe-slug   # 必填，须为 _slugify 安全 slug
            title: 显示标题    # 可选，缺省用文件名
            tags: [团购]       # 可选
            domain: book       # 可选，覆盖顶层

    逐项调用 prepare_pdf，靠 source_sha256 幂等天然支持 resume：已入库的源文件
    会返回 action=skipped，不重复处理。
    """
    import yaml

    source = resolve_agent_path(manifest_path).resolve(strict=False)
    if not source.exists() or not source.is_file():
        return {"ok": False, "error": f"manifest not found: {display_path(source)}"}
    try:
        data = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return {"ok": False, "error": f"manifest yaml parse failed: {exc}"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "manifest top-level must be a mapping"}
    manifest_domain = str(data.get("domain") or default_domain) or "book"
    files = data.get("files")
    if not isinstance(files, list) or not files:
        return {"ok": False, "error": "manifest must contain a non-empty 'files' list"}

    config = cfg or default_config()
    results: list[dict[str, object]] = []
    summary: dict[str, int] = {"created": 0, "updated": 0, "skipped": 0, "failed": 0}
    for index, entry in enumerate(files, start=1):
        base: dict[str, object] = {"index": index}
        if not isinstance(entry, dict):
            base.update({"ok": False, "error": "manifest entry must be a mapping"})
            results.append(base)
            summary["failed"] += 1
            continue
        file_value = entry.get("file")
        batch = str(entry.get("batch") or "").strip()
        title = str(entry.get("title") or "").strip()
        domain = str(entry.get("domain") or manifest_domain) or "book"
        raw_tags = entry.get("tags") or []
        if not isinstance(raw_tags, list):
            raw_tags = [raw_tags]
        tags = [str(tag).strip() for tag in raw_tags if str(tag).strip()]
        base.update({"file": file_value, "batch": batch, "title": title})
        if not file_value or not batch:
            base.update({"ok": False, "error": "manifest entry requires 'file' and 'batch'"})
            results.append(base)
            summary["failed"] += 1
            continue
        result = prepare_pdf(
            file_value,
            batch=batch,
            title=title,
            domain=domain,
            tags=tags,
            write=write,
            cfg=config,
        )
        action = str(result.get("action") or "")
        base.update(result)
        if result.get("ok"):
            if action in summary:
                summary[action] += 1
            else:
                summary["created"] += 1
        else:
            summary["failed"] += 1
        results.append(base)

    return {
        "ok": summary["failed"] == 0,
        "write": write,
        "manifest": display_path(source),
        "total": len(results),
        "summary": summary,
        "results": results,
    }
