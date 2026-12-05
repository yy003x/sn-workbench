"""内容成品图片的确定性质量门禁、等比适配与编码。"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from apps.workspace.config_store import load_config
from apps.workspace.paths import WB_ROOT


QUALITY_CONFIG_PATH = WB_ROOT / "configs" / "content.yaml"
SUPPORTED_MODES = {"fit", "pad"}
SUPPORTED_FORMATS = {"jpeg", "png"}


class ImageQualityError(ValueError):
    """图片不满足质量门禁或渲染参数无效。"""


def load_quality_config(path: Path | None = None) -> dict[str, Any]:
    config_path = path or QUALITY_CONFIG_PATH
    config = (
        load_config("content").data
        if config_path == QUALITY_CONFIG_PATH
        else json.loads(config_path.read_text(encoding="utf-8"))
    )
    return config


def normalize_role(role: str | None) -> str:
    return (role or "content").strip().lower().replace("-", "_")


def role_policy(role: str | None, config: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_role(role)
    defaults = dict(config.get("defaults", {}))
    defaults.update(config.get("roles", {}).get(normalized, {}))
    defaults["role"] = normalized
    return defaults


def output_extension(output_format: str) -> str:
    normalized = output_format.lower()
    if normalized == "jpeg":
        return ".jpg"
    if normalized == "png":
        return ".png"
    raise ImageQualityError(f"不支持的图片格式：{output_format}")


def image_format(path: Path) -> str:
    from PIL import Image

    with Image.open(path) as image:
        value = (image.format or "").lower()
    return "jpeg" if value in {"jpg", "jpeg"} else value


def image_size(path: Path) -> tuple[int, int]:
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        transposed = ImageOps.exif_transpose(image)
        return transposed.size


def _effective_size(source_size: tuple[int, int], crop: list[int] | tuple[int, ...] | None) -> tuple[int, int]:
    if not crop:
        return source_size
    if len(crop) != 4:
        raise ImageQualityError("crop 必须是 [left, top, right, bottom]")
    left, top, right, bottom = (int(value) for value in crop)
    width, height = source_size
    if left < 0 or top < 0 or right > width or bottom > height or right <= left or bottom <= top:
        raise ImageQualityError(f"crop 超出图片范围：crop={list(crop)} source={width}x{height}")
    return right - left, bottom - top


def required_scale(source_size: tuple[int, int], target_size: tuple[int, int], mode: str) -> float:
    source_width, source_height = source_size
    target_width, target_height = target_size
    if min(source_width, source_height, target_width, target_height) <= 0:
        raise ImageQualityError("图片尺寸必须为正整数")
    ratios = target_width / source_width, target_height / source_height
    if mode == "fit":
        return max(ratios)
    if mode == "pad":
        return min(ratios)
    raise ImageQualityError(f"不支持的适配模式：{mode}")


def assess_image(
    src: Path,
    target_size: tuple[int, int],
    *,
    role: str | None = None,
    mode: str | None = None,
    output_format: str | None = None,
    crop: list[int] | tuple[int, ...] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    policy_config = config or load_quality_config()
    policy = role_policy(role, policy_config)
    selected_mode = (mode or policy.get("mode") or "pad").lower()
    selected_format = (output_format or policy.get("format") or "png").lower()
    if selected_mode not in SUPPORTED_MODES:
        raise ImageQualityError(f"不支持的适配模式：{selected_mode}")
    if selected_format not in SUPPORTED_FORMATS:
        raise ImageQualityError(f"不支持的图片格式：{selected_format}")

    source_size = image_size(src)
    effective_size = _effective_size(source_size, crop)
    scale = required_scale(effective_size, target_size, selected_mode)
    normalized_role = policy["role"]
    protected = normalized_role in {normalize_role(item) for item in policy_config.get("protected_roles", [])}
    upscale = policy_config.get("upscale", {})
    warn_ratio = float(upscale.get("warn_ratio", 1.0))
    block_ratio = float(
        upscale.get("protected_block_ratio", 1.1) if protected else upscale.get("block_ratio", 1.25)
    )

    issues: list[dict[str, Any]] = []
    status = "ok"
    if scale > block_ratio:
        status = "blocked"
        issues.append({
            "code": "upscale_blocked",
            "message": f"所需放大 {scale:.3f}x，超过 {normalized_role} 角色上限 {block_ratio:.3f}x",
        })
    elif scale > warn_ratio:
        status = "warning"
        issues.append({
            "code": "upscale_warning",
            "message": f"所需放大 {scale:.3f}x，可能降低清晰度",
        })

    return {
        "status": status,
        "role": normalized_role,
        "protected": protected,
        "source_size": list(source_size),
        "effective_size": list(effective_size),
        "target_size": [int(target_size[0]), int(target_size[1])],
        "mode": selected_mode,
        "format": selected_format,
        "required_scale": round(scale, 4),
        "warn_ratio": warn_ratio,
        "block_ratio": block_ratio,
        "issues": issues,
    }


def _open_prepared_image(src: Path, crop: list[int] | tuple[int, ...] | None):
    from PIL import Image, ImageOps

    with Image.open(src) as image:
        prepared = ImageOps.exif_transpose(image)
        if crop:
            _effective_size(prepared.size, crop)
            prepared = prepared.crop(tuple(int(value) for value in crop))
        return prepared.copy()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render_image_layer(
    src: Path,
    target_size: tuple[int, int],
    *,
    role: str | None = None,
    mode: str | None = None,
    output_format: str | None = None,
    crop: list[int] | tuple[int, ...] | None = None,
    padding_color: str | tuple[int, ...] | None = None,
    config: dict[str, Any] | None = None,
):
    """返回未编码的等比适配图层和质量报告，供卡片合成复用。"""

    from PIL import Image, ImageOps

    policy_config = config or load_quality_config()
    report = assess_image(
        src,
        target_size,
        role=role,
        mode=mode,
        output_format=output_format,
        crop=crop,
        config=policy_config,
    )
    if report["status"] == "blocked":
        raise ImageQualityError(report["issues"][0]["message"])

    prepared = _open_prepared_image(src, crop)
    resampling = Image.Resampling.NEAREST if report["role"] == "qr" else Image.Resampling.LANCZOS
    if report["mode"] == "fit":
        rendered = ImageOps.fit(prepared, target_size, method=resampling, centering=(0.5, 0.5))
    else:
        color = padding_color
        if color is None:
            color = policy_config.get("defaults", {}).get("padding_color", "#F6F1E8")
        if isinstance(color, tuple) and len(color) == 4 and prepared.mode != "RGBA":
            prepared = prepared.convert("RGBA")
        rendered = ImageOps.pad(prepared, target_size, method=resampling, color=color, centering=(0.5, 0.5))
    return rendered, report


def render_image(
    src: Path,
    out: Path,
    target_size: tuple[int, int],
    *,
    role: str | None = None,
    mode: str | None = None,
    output_format: str | None = None,
    crop: list[int] | tuple[int, ...] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from PIL import Image

    policy_config = config or load_quality_config()
    rendered, report = render_image_layer(
        src,
        target_size,
        role=role,
        mode=mode,
        output_format=output_format,
        crop=crop,
        config=policy_config,
    )

    out.parent.mkdir(parents=True, exist_ok=True)
    encoding = policy_config.get("encoding", {})
    if report["format"] == "jpeg":
        if rendered.mode in {"RGBA", "LA"}:
            background = Image.new(
                "RGB",
                rendered.size,
                policy_config.get("defaults", {}).get("padding_color", "#F6F1E8"),
            )
            alpha = rendered.getchannel("A")
            background.paste(rendered.convert("RGB"), mask=alpha)
            rendered = background
        elif rendered.mode != "RGB":
            rendered = rendered.convert("RGB")
        rendered.save(
            out,
            format="JPEG",
            quality=int(encoding.get("jpeg_quality", 95)),
            subsampling=int(encoding.get("jpeg_subsampling", 0)),
            progressive=bool(encoding.get("jpeg_progressive", True)),
            optimize=True,
        )
    else:
        rendered.save(out, format="PNG", optimize=bool(encoding.get("png_optimize", True)))

    report.update({
        "operation": "rendered",
        "output_size": list(image_size(out)),
        "sha256": _sha256(out),
    })
    return report


def copy_or_render_image(
    src: Path,
    out: Path,
    target_size: tuple[int, int],
    *,
    role: str | None = None,
    mode: str | None = None,
    output_format: str | None = None,
    crop: list[int] | tuple[int, ...] | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """尺寸与格式已合规时原样复制，否则只执行一次渲染编码。"""

    selected_format = (output_format or image_format(src)).lower()
    same_path = src.resolve() == out.resolve()
    if not crop and image_size(src) == target_size and image_format(src) == selected_format:
        if not same_path:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, out)
        return {
            "status": "ok",
            "role": normalize_role(role),
            "source_size": list(target_size),
            "target_size": list(target_size),
            "format": selected_format,
            "operation": "kept" if same_path else "copied",
            "sha256": _sha256(out if not same_path else src),
            "issues": [],
        }
    return render_image(
        src,
        out,
        target_size,
        role=role,
        mode=mode,
        output_format=selected_format,
        crop=crop,
        config=config,
    )
