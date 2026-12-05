from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from apps.content import content_runtime
from apps.content.shared.image_quality import ImageQualityError, assess_image, copy_or_render_image, render_image
from apps.content.shared.artifact import artifact_payload, version_matrix


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_pass_review(target: Path, out: Path) -> Path:
    report = out.with_suffix(".md")
    report.write_text("# 审核报告\n\npass\n", encoding="utf-8")
    payload = artifact_payload(
        producer_skill="content-compliance-review",
        kind="content-review",
        data_status="checked",
        review_status="pass",
        sources=[{"path": "fixtures/source.md"}],
        pending_items=[],
        versions=version_matrix(),
        status="pass",
        target={"path": str(target.resolve()), **content_runtime._target_digest(target)},
        report=str(report.resolve()),
        checks={
            "report_present": True,
            "artifact_contract": True,
            "sources_present": True,
            "blocking_pending_clear": True,
            "version_matrix_valid": True,
            "credential_urls_clear": True,
        },
        reviewed_at="2026-07-27T00:00:00+00:00",
    )
    out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return out


def _card_manifest(platform: str, final: str, size: list[int]) -> dict:
    return artifact_payload(
        producer_skill="content-generate",
        kind="deterministic-card",
        data_status="drafted",
        review_status="pending",
        sources=[{"path": "fixtures/source.md"}],
        pending_items=[],
        versions=version_matrix(),
        platform=platform,
        type=platform,
        title="测试",
        body_text="",
        tags=[],
        content_versions={
            "preschool": {"title": "学前", "body_text": "学前正文", "status": "ready"},
            "primary": {"title": "小学", "body_text": "小学正文", "status": "ready"},
        },
        final={"file": final, "size": size},
    )


class ImageQualityTest(unittest.TestCase):
    def test_protected_asset_uses_stricter_upscale_gate(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            src = Path(raw_dir) / "cover.png"
            Image.new("RGB", (940, 940), "red").save(src)

            protected = assess_image(src, (1080, 1080), role="book_cover")
            content = assess_image(src, (1080, 1080), role="content")

        self.assertEqual("blocked", protected["status"])
        self.assertEqual(1.1, protected["block_ratio"])
        self.assertEqual("warning", content["status"])
        self.assertEqual(1.25, content["block_ratio"])

    def test_pad_preserves_aspect_ratio_without_stretching(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            src = root / "portrait.png"
            out = root / "square.png"
            Image.new("RGB", (60, 120), "#FF0000").save(src)

            report = render_image(src, out, (108, 108), role="content", mode="pad", output_format="png")
            with Image.open(out) as rendered:
                self.assertEqual((108, 108), rendered.size)
                self.assertEqual((255, 0, 0), rendered.convert("RGB").getpixel((54, 54)))
                self.assertEqual((246, 241, 232), rendered.convert("RGB").getpixel((0, 0)))

        self.assertEqual("rendered", report["operation"])
        self.assertEqual("ok", report["status"])

    def test_conforming_image_is_copied_without_reencoding(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            src = root / "source.png"
            out = root / "package" / "source.png"
            Image.new("RGB", (108, 108), "#123456").save(src, optimize=True)
            source_hash = _sha256(src)

            report = copy_or_render_image(
                src,
                out,
                (108, 108),
                role="content",
                output_format="png",
            )

            self.assertEqual("copied", report["operation"])
            self.assertEqual(source_hash, _sha256(out))
            self.assertEqual(source_hash, report["sha256"])

    def test_transparent_image_uses_configured_background_in_jpeg(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            src = root / "transparent.png"
            out = root / "photo.jpg"
            image = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
            image.paste((255, 0, 0, 255), (25, 25, 75, 75))
            image.save(src)

            render_image(src, out, (100, 100), role="photo", mode="pad", output_format="jpeg")
            with Image.open(out) as rendered:
                corner = rendered.convert("RGB").getpixel((0, 0))

        self.assertGreater(corner[0], 220)
        self.assertGreater(corner[1], 220)
        self.assertGreater(corner[2], 210)

    def test_package_keeps_rendered_platform_card_without_reencoding(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            card_dir = root / "moments"
            card_dir.mkdir()
            card = card_dir / "card_01.png"
            Image.new("RGB", (1080, 1080), "#123456").save(card, optimize=True)
            source_hash = _sha256(card)
            (root / "render-manifest.json").write_text(
                json.dumps(_card_manifest("moments", "moments/card_01.png", [1080, 1080]), ensure_ascii=False),
                encoding="utf-8",
            )
            review = _write_pass_review(root, Path(raw_dir).parent / f"{Path(raw_dir).name}-review.json")

            try:
                with patch.object(content_runtime, "record_skill_tree"):
                    result = content_runtime.cmd_package(SimpleNamespace(
                        in_dir=str(root),
                        platform="moments",
                        review=str(review),
                        out=None,
                        allow_write=True,
                    ))
            finally:
                review.unlink(missing_ok=True)
                review.with_suffix(".md").unlink(missing_ok=True)

            package_manifest = json.loads((card_dir / "package-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(0, result)
            self.assertEqual("kept", package_manifest["assets"][0]["operation"])
            self.assertEqual(source_hash, _sha256(card))

    def test_package_rejects_deterministic_card_for_other_platform(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            card_dir = root / "xiaohongshu"
            card_dir.mkdir()
            Image.new("RGB", (1080, 1440), "#123456").save(card_dir / "card_01.png")
            (root / "render-manifest.json").write_text(
                json.dumps(_card_manifest("xiaohongshu", "xiaohongshu/card_01.png", [1080, 1440]), ensure_ascii=False),
                encoding="utf-8",
            )
            review = _write_pass_review(root, Path(raw_dir).parent / f"{Path(raw_dir).name}-review.json")

            try:
                with self.assertRaisesRegex(ImageQualityError, "不能按 moments 打包"):
                    content_runtime.cmd_package(SimpleNamespace(
                        in_dir=str(root),
                        platform="moments",
                        review=str(review),
                        out=None,
                        allow_write=True,
                    ))
            finally:
                review.unlink(missing_ok=True)
                review.with_suffix(".md").unlink(missing_ok=True)
            self.assertFalse((root / "moments").exists())

    def test_package_rejects_unlisted_image_next_to_deterministic_card(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            card_dir = root / "moments"
            card_dir.mkdir()
            Image.new("RGB", (1080, 1080), "#123456").save(card_dir / "card_01.png")
            Image.new("RGB", (1080, 1080), "#654321").save(card_dir / "stale.png")
            (root / "render-manifest.json").write_text(
                json.dumps(_card_manifest("moments", "moments/card_01.png", [1080, 1080]), ensure_ascii=False),
                encoding="utf-8",
            )
            review = _write_pass_review(root, Path(raw_dir).parent / f"{Path(raw_dir).name}-review.json")

            try:
                with self.assertRaisesRegex(ImageQualityError, "manifest 未声明图片"):
                    content_runtime.cmd_package(SimpleNamespace(
                        in_dir=str(root),
                        platform="moments",
                        review=str(review),
                        out=None,
                        allow_write=False,
                    ))
            finally:
                review.unlink(missing_ok=True)
                review.with_suffix(".md").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
