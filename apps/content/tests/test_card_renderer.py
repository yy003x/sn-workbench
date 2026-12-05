from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from copy import deepcopy

from apps.content.shared.card_renderer import load_template, render_card
from apps.content.shared import card_renderer
from apps.content.shared.image_quality import ImageQualityError


class CardRendererTest(unittest.TestCase):
    def test_templates_use_two_x_master(self) -> None:
        for template_id in ("moments-square-v1", "xiaohongshu-portrait-v1"):
            template = load_template(template_id)
            self.assertEqual(template["canvas"][0], template["final"][0] * 2)
            self.assertEqual(template["canvas"][1], template["final"][1] * 2)

    def test_render_moments_card_and_decode_qr(self) -> None:
        try:
            import cv2  # type: ignore[unused-import]
        except ModuleNotFoundError:
            self.skipTest("cv2 is unavailable in this environment")
        import cv2

        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "book-cover.png"
            qr_path = root / "qr.png"
            Image.new("RGB", (700, 1100), "#D88965").save(cover)
            qr = cv2.QRCodeEncoder_create().encode("https://example.com/shuheng")
            qr = cv2.copyMakeBorder(qr, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
            qr = cv2.resize(qr, (444, 444), interpolation=cv2.INTER_NEAREST)
            cv2.imwrite(str(qr_path), qr)

            result = render_card(
                {
                    "type": "moments",
                    "title": "陪孩子读懂一本好书",
                    "body_text": "从真实内容出发，先看孩子是否感兴趣，再安排轻松的亲子共读。",
                    "tags": ["亲子阅读", "图书推荐"],
                    "cover": {"src": str(cover), "role": "book_cover"},
                    "qr": {"src": str(qr_path), "role": "qr"},
                },
                template_id="moments-square-v1",
                out_dir=root / "out",
                resolve_asset=Path,
            )

            with Image.open(root / "out/master/card_01@2x.png") as master:
                self.assertEqual((2160, 2160), master.size)
            with Image.open(root / "out/moments/card_01.png") as final:
                self.assertEqual((1080, 1080), final.size)

        self.assertEqual(1, result["final"]["downsample_count"])
        self.assertEqual("passed", result["qa"]["qr_decode"]["status"])
        self.assertTrue(result["qa"]["qr_decode"]["payload_present"])

    def test_render_xiaohongshu_card_and_truncate_long_text(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "book-cover.png"
            Image.new("RGB", (700, 1100), "#6F9D88").save(cover)

            result = render_card(
                {
                    "type": "xiaohongshu",
                    "title": "这是一个用于验证标题区域不会越界的很长很长的图书推荐标题" * 2,
                    "body_text": "正文保持在模板规定区域内。" * 30,
                    "tags": ["超长标签" * 40],
                    "cover": {"src": str(cover), "role": "book_cover"},
                },
                template_id="xiaohongshu-portrait-v1",
                out_dir=root / "out",
                resolve_asset=Path,
            )

            with Image.open(root / "out/xiaohongshu/card_01.png") as final:
                self.assertEqual((1080, 1440), final.size)

        self.assertTrue(result["text"]["title"]["truncated"])
        self.assertTrue(result["text"]["body"]["truncated"])
        self.assertTrue(result["text"]["tags"]["truncated"])

    def test_low_resolution_book_cover_is_blocked_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "tiny.png"
            out = root / "out"
            Image.new("RGB", (100, 100), "red").save(cover)

            with self.assertRaises(ImageQualityError):
                render_card(
                    {
                        "type": "moments",
                        "title": "质量门禁",
                        "cover": {"src": str(cover), "role": "book_cover"},
                    },
                    template_id="moments-square-v1",
                    out_dir=out,
                    resolve_asset=Path,
                )

            self.assertFalse(out.exists())

    def test_qr_requires_explicit_template_region(self) -> None:
        try:
            import cv2  # type: ignore[unused-import]
        except ModuleNotFoundError:
            self.skipTest("cv2 is unavailable in this environment")
        import cv2

        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            qr_path = root / "qr.png"
            qr = cv2.QRCodeEncoder_create().encode("https://example.com/shuheng")
            cv2.imwrite(str(qr_path), qr)
            template = load_template("moments-square-v1")
            template["layout"].pop("qr")

            with (
                patch("apps.content.shared.card_renderer.load_template", return_value=template),
                self.assertRaisesRegex(ImageQualityError, "layout.qr"),
            ):
                render_card(
                    {"type": "moments", "title": "二维码", "qr": {"src": str(qr_path), "role": "qr"}},
                    template_id="moments-square-v1",
                    out_dir=root / "out",
                    resolve_asset=Path,
                )

    def test_render_qr_not_checked_is_tolerated_when_qr_strict_false(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "book-cover.png"
            Image.new("RGB", (700, 1100), "#D88965").save(cover)

            with patch("apps.content.shared.card_renderer._validate_qr", return_value={"status": "not_checked", "reason": "opencv_unavailable"}):
                result = render_card(
                    {
                        "type": "moments",
                        "title": "质量门禁",
                        "cover": {"src": str(cover), "role": "book_cover"},
                        "qr": {"src": str(cover), "role": "qr"},
                    },
                    template_id="moments-square-v1",
                    out_dir=root / "out",
                    resolve_asset=Path,
                )

        self.assertEqual("not_checked", result["qa"]["qr_decode"]["status"])

    def test_render_qr_not_checked_blocks_when_qr_strict_true(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "book-cover.png"
            Image.new("RGB", (700, 1100), "#D88965").save(cover)
            strict_config = deepcopy(card_renderer.load_quality_config())
            strict_config["qr"]["strict"] = True

            with (
                patch("apps.content.shared.card_renderer.load_quality_config", return_value=strict_config),
                patch("apps.content.shared.card_renderer._validate_qr", return_value={"status": "not_checked", "reason": "opencv_unavailable"}),
            ):
                with self.assertRaisesRegex(ImageQualityError, "二维码解码环境不可用"):
                    render_card(
                        {
                            "type": "moments",
                            "title": "质量门禁",
                            "cover": {"src": str(cover), "role": "book_cover"},
                            "qr": {"src": str(cover), "role": "qr"},
                        },
                        template_id="moments-square-v1",
                        out_dir=root / "out",
                        resolve_asset=Path,
                    )


if __name__ == "__main__":
    unittest.main()
