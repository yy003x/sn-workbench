"""基于 Pillow 和 JSON 模板生成可追溯的 2x 图书内容卡。"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from apps.content.shared.image_quality import (
    ImageQualityError,
    load_quality_config,
    normalize_role,
    render_image_layer,
)
from apps.workspace.paths import WB_ROOT


TEMPLATE_DIR = WB_ROOT / "apps" / "content" / "conf" / "templates"
DEFAULT_TEMPLATE_BY_PLATFORM = {
    "moments": "moments-square-v1",
    "wechat_group": "moments-square-v1",
    "xiaohongshu": "xiaohongshu-portrait-v1",
}
FONT_CANDIDATES = (
    Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
    Path("/System/Library/Fonts/STHeiti Medium.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def default_template_id(platform: str) -> str:
    try:
        return DEFAULT_TEMPLATE_BY_PLATFORM[platform]
    except KeyError as exc:
        raise ImageQualityError(f"平台没有默认图片卡模板：{platform}") from exc


def load_template(template_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", template_id):
        raise ImageQualityError(f"模板 id 无效：{template_id}")
    path = TEMPLATE_DIR / f"{template_id}.json"
    if not path.exists():
        raise ImageQualityError(f"图片卡模板不存在：{template_id}")
    template = json.loads(path.read_text(encoding="utf-8"))
    if template.get("schema_version") != 1 or template.get("id") != template_id:
        raise ImageQualityError(f"图片卡模板契约无效：{template_id}")
    canvas = _size(template.get("canvas"), "canvas")
    final = _size(template.get("final"), "final")
    if canvas != (final[0] * 2, final[1] * 2):
        raise ImageQualityError(f"模板必须使用 2x master：{template_id}")
    for name, item in template.get("layout", {}).items():
        box = _box(item.get("box"), f"layout.{name}.box")
        if box[0] < 0 or box[1] < 0 or box[2] > canvas[0] or box[3] > canvas[1]:
            raise ImageQualityError(f"模板区域超出画布：layout.{name}.box")
    return template


def _size(value, field: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ImageQualityError(f"{field} 必须是 [width, height]")
    result = int(value[0]), int(value[1])
    if min(result) <= 0:
        raise ImageQualityError(f"{field} 必须为正整数")
    return result


def _box(value, field: str) -> tuple[int, int, int, int]:
    if not isinstance(value, list) or len(value) != 4:
        raise ImageQualityError(f"{field} 必须是 [left, top, right, bottom]")
    result = tuple(int(item) for item in value)
    if result[2] <= result[0] or result[3] <= result[1]:
        raise ImageQualityError(f"{field} 不是有效区域")
    return result


def _color(template: dict[str, Any], value: str | None, default: str = "#000000") -> str:
    if not value:
        return default
    return template.get("palette", {}).get(value, value)


def _font(size: int):
    from PIL import ImageFont

    for path in FONT_CANDIDATES:
        if not path.exists():
            continue
        try:
            return ImageFont.truetype(str(path), size=size), path.name
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size), "Pillow-default"
    except TypeError:
        return ImageFont.load_default(), "Pillow-default"


def _fits(draw, text: str, font, width: int) -> bool:
    return draw.textlength(text, font=font) <= width


def _wrap_text(draw, text: str, font, width: int, max_lines: int) -> tuple[list[str], bool]:
    source = str(text or "").replace("\r", "")
    lines: list[str] = []
    truncated = False
    for paragraph_index, paragraph in enumerate(source.split("\n")):
        if len(lines) >= max_lines:
            truncated = True
            break
        if not paragraph:
            if lines:
                lines.append("")
            continue
        current = ""
        for char_index, char in enumerate(paragraph):
            candidate = current + char
            if current and not _fits(draw, candidate, font, width):
                lines.append(current.rstrip())
                current = char.lstrip()
                if len(lines) >= max_lines:
                    truncated = char_index < len(paragraph) or paragraph_index < len(source.split("\n")) - 1
                    break
            else:
                current = candidate
        if len(lines) >= max_lines:
            break
        if current or not lines:
            lines.append(current.rstrip())

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    if truncated and lines:
        ellipsis = "…"
        last = lines[-1].rstrip()
        while last and not _fits(draw, last + ellipsis, font, width):
            last = last[:-1]
        lines[-1] = last + ellipsis
    return lines, truncated


def _draw_text_box(draw, template: dict[str, Any], item: dict[str, Any], text: str) -> dict[str, Any]:
    box = _box(item["box"], "text.box")
    font_size = int(item["font_size"])
    font, font_name = _font(font_size)
    line_spacing = int(item.get("line_spacing", max(8, font_size // 5)))
    line_height = int(font_size * 1.25) + line_spacing
    height_lines = max(1, (box[3] - box[1] + line_spacing) // line_height)
    max_lines = min(int(item.get("max_lines", height_lines)), height_lines)
    lines, truncated = _wrap_text(draw, text, font, box[2] - box[0], max_lines)
    y = box[1]
    fill = _color(template, item.get("color"), "#202923")
    stroke_width = int(item.get("stroke_width", 0))
    for line in lines:
        draw.text(
            (box[0], y),
            line,
            font=font,
            fill=fill,
            stroke_width=stroke_width,
            stroke_fill=fill,
        )
        y += line_height
    return {"lines": lines, "truncated": truncated, "font": font_name, "font_size": font_size}


def _draw_tags(draw, template: dict[str, Any], item: dict[str, Any], tags: list[str]) -> dict[str, Any]:
    box = _box(item["box"], "tags.box")
    font_size = int(item["font_size"])
    font, font_name = _font(font_size)
    x, y = box[0], box[1]
    row_height = int(font_size * 1.8)
    gap = 18
    displayed: list[str] = []
    rows = 1
    max_rows = int(item.get("max_rows", 2))
    normalized_tags = [str(raw).strip().lstrip("#") for raw in tags if str(raw).strip().lstrip("#")]
    clipped = False
    for tag in normalized_tags:
        label = f"#{tag}"
        max_label_width = max(1, box[2] - box[0] - 48)
        if not _fits(draw, label, font, max_label_width):
            clipped = True
            label = label.rstrip()
            while len(label) > 1 and not _fits(draw, label + "…", font, max_label_width):
                label = label[:-1]
            label += "…"
        width = int(draw.textlength(label, font=font)) + 48
        if x + width > box[2]:
            next_y = y + row_height + gap
            if rows >= max_rows or next_y + row_height > box[3]:
                break
            rows += 1
            x = box[0]
            y = next_y
        draw.rounded_rectangle(
            (x, y, x + width, y + row_height),
            radius=row_height // 2,
            fill=_color(template, item.get("chip_fill"), "#E4EEE8"),
        )
        draw.text(
            (x + 24, y + int(font_size * 0.18)),
            label,
            font=font,
            fill=_color(template, item.get("color"), "#315B4C"),
        )
        displayed.append(tag)
        x += width + gap
    return {
        "displayed": displayed,
        "truncated": clipped or len(displayed) < len(normalized_tags),
        "font": font_name,
    }


def _draw_decorations(draw, template: dict[str, Any]) -> None:
    for item in template.get("decorations", []):
        box = _box(item.get("box"), "decorations.box")
        fill = _color(template, item.get("fill"))
        if item.get("shape") == "ellipse":
            draw.ellipse(box, fill=fill)
        elif item.get("shape") == "rounded_rectangle":
            draw.rounded_rectangle(box, radius=int(item.get("radius", 0)), fill=fill)
        else:
            raise ImageQualityError(f"不支持的模板装饰形状：{item.get('shape')}")


def _as_asset(value, default_role: str) -> dict[str, Any] | None:
    if not value:
        return None
    item = dict(value) if isinstance(value, dict) else {"src": value}
    item.setdefault("role", default_role)
    return item


def _find_asset(spec: dict[str, Any], role: str) -> dict[str, Any] | None:
    direct = _as_asset(spec.get(role), role)
    if direct:
        return direct
    for raw in spec.get("images", []):
        item = _as_asset(raw, "content")
        if item and normalize_role(item.get("role")) == role:
            return item
    return None


def _draw_asset_frame(draw, template: dict[str, Any], item: dict[str, Any]) -> tuple[int, int, int, int]:
    box = _box(item["box"], "asset.box")
    radius = int(item.get("radius", 0))
    if item.get("shadow"):
        offset = 18
        draw.rounded_rectangle(
            (box[0] + offset, box[1] + offset, box[2] + offset, box[3] + offset),
            radius=radius,
            fill=_color(template, item.get("shadow")),
        )
    if item.get("surface"):
        draw.rounded_rectangle(box, radius=radius, fill=_color(template, item.get("surface")))
    padding = int(item.get("padding", 0))
    return box[0] + padding, box[1] + padding, box[2] - padding, box[3] - padding


def _paste_asset(
    canvas,
    draw,
    template: dict[str, Any],
    layout_name: str,
    asset: dict[str, Any],
    resolve_asset: Callable[[str | Path], Path],
    quality_config: dict[str, Any],
) -> dict[str, Any]:
    layout = template["layout"][layout_name]
    inner = _draw_asset_frame(draw, template, layout)
    target = inner[2] - inner[0], inner[3] - inner[1]
    source_value = asset.get("src")
    if not source_value:
        raise ImageQualityError(f"{layout_name} 素材缺少 src")
    source = resolve_asset(source_value)
    if not source.exists():
        raise ImageQualityError(f"{layout_name} 素材不存在：{Path(source_value).name}")
    role = normalize_role(asset.get("role") or layout_name)
    layer, report = render_image_layer(
        source,
        target,
        role=role,
        mode=asset.get("mode", "pad"),
        output_format="png",
        crop=asset.get("crop"),
        padding_color=(0, 0, 0, 0),
        config=quality_config,
    )
    if layer.mode != "RGBA":
        layer = layer.convert("RGBA")
    canvas.paste(layer, (inner[0], inner[1]), layer)
    return {
        "role": role,
        "from": Path(source_value).name,
        "box": list(inner),
        **report,
    }


def _validate_qr(final_image, qr_box: tuple[int, int, int, int], scale: tuple[float, float]) -> dict[str, Any]:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return {"status": "not_checked", "reason": "opencv_unavailable"}

    scaled = (
        int(qr_box[0] * scale[0]),
        int(qr_box[1] * scale[1]),
        int(qr_box[2] * scale[0]),
        int(qr_box[3] * scale[1]),
    )
    crop = final_image.crop(scaled).convert("RGB")
    pixels = cv2.cvtColor(np.array(crop), cv2.COLOR_RGB2BGR)
    value, points, _ = cv2.QRCodeDetector().detectAndDecode(pixels)
    return {"status": "passed" if value and points is not None else "failed", "payload_present": bool(value)}


def render_card(
    spec: dict[str, Any],
    *,
    template_id: str,
    out_dir: Path,
    resolve_asset: Callable[[str | Path], Path],
    name: str = "card_01",
) -> dict[str, Any]:
    from PIL import Image, ImageDraw

    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", name):
        raise ImageQualityError(f"输出名称无效：{name}")
    template = load_template(template_id)
    platform = str(spec.get("type") or template["platforms"][0])
    if platform not in template["platforms"]:
        raise ImageQualityError(f"模板 {template_id} 不支持平台 {platform}")

    canvas_size = _size(template["canvas"], "canvas")
    final_size = _size(template["final"], "final")
    canvas = Image.new("RGB", canvas_size, _color(template, "background", "#F6F1E8"))
    draw = ImageDraw.Draw(canvas)
    _draw_decorations(draw, template)

    text_report: dict[str, Any] = {}
    text_values = {
        "eyebrow": spec.get("eyebrow") or spec.get("segment") or "",
        "title": spec.get("title") or "",
        "body": spec.get("body_text") or "",
        "footer": spec.get("footer_text") or "",
    }
    for field, value in text_values.items():
        if value and field in template["layout"]:
            text_report[field] = _draw_text_box(draw, template, template["layout"][field], str(value))
    if spec.get("tags") and "tags" in template["layout"]:
        text_report["tags"] = _draw_tags(draw, template, template["layout"]["tags"], list(spec["tags"]))

    quality_config = load_quality_config()
    assets: list[dict[str, Any]] = []
    cover = _as_asset(spec.get("book_cover") or spec.get("cover"), "book_cover")
    logo = _find_asset(spec, "logo")
    qr = _find_asset(spec, "qr")
    if qr and "qr" not in template["layout"]:
        raise ImageQualityError(f"模板 {template_id} 未定义二维码区域 layout.qr")
    for layout_name, asset in (("cover", cover), ("logo", logo), ("qr", qr)):
        if asset and layout_name in template["layout"]:
            assets.append(_paste_asset(
                canvas,
                draw,
                template,
                layout_name,
                asset,
                resolve_asset,
                quality_config,
            ))

    final_image = canvas.resize(final_size, Image.Resampling.LANCZOS)
    qr_validation = {"status": "not_applicable"}
    if qr:
        qr_box = _box(template["layout"]["qr"]["box"], "layout.qr.box")
        qr_validation = _validate_qr(
            final_image,
            qr_box,
            (final_size[0] / canvas_size[0], final_size[1] / canvas_size[1]),
        )
        if qr_validation["status"] == "failed":
            raise ImageQualityError("二维码在最终 1x 成品中无法识别，请更换更清晰且保留静区的二维码")
        if qr_validation["status"] == "not_checked":
            strict_qr = bool(quality_config.get("qr", {}).get("strict", False))
            if strict_qr:
                reason = str(qr_validation.get("reason") or "二维码解码不可用")
                raise ImageQualityError(f"二维码解码环境不可用，无法校验二维码：{reason}")

    master_path = out_dir / "master" / f"{name}@2x.png"
    final_path = out_dir / platform / f"{name}.png"
    master_path.parent.mkdir(parents=True, exist_ok=True)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(master_path, format="PNG", optimize=True)
    final_image.save(final_path, format="PNG", optimize=True)

    warnings = [asset for asset in assets if asset.get("status") == "warning"]
    return {
        "schema_version": 1,
        "kind": "deterministic-card",
        "template": template_id,
        "platform": platform,
        "generated_at": now_iso(),
        "master": {
            "file": f"master/{master_path.name}",
            "size": list(canvas_size),
            "sha256": _sha256(master_path),
        },
        "final": {
            "file": f"{platform}/{final_path.name}",
            "size": list(final_size),
            "sha256": _sha256(final_path),
            "downsample_count": 1,
        },
        "text": text_report,
        "assets": assets,
        "qa": {
            "master_scale": 2,
            "quality_warnings": len(warnings),
            "qr_decode": qr_validation,
        },
    }
