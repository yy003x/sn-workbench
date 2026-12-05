from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from apps.content.shared.image_quality import ImageQualityError
from apps.content import content_runtime
from apps.content.shared.artifact import artifact_payload, version_matrix


class ContentRuntimeDraftTest(unittest.TestCase):
    def test_text_draft_writes_state_contract(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            out = Path(raw_dir) / "draft.json"
            args = SimpleNamespace(
                brief="数学启蒙书单",
                platform="moments",
                style="知识科普",
                sources=None,
                out=str(out),
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_write"):
                self.assertEqual(0, content_runtime.cmd_text_draft(args))

            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual("drafted", payload["data_status"])
            self.assertEqual("pending", payload["review_status"])
            self.assertEqual("content-artifact.v1", payload["artifact_schema"])
            self.assertEqual({"preschool", "primary"}, set(payload["content_versions"]))
            self.assertEqual("blocking", payload["pending_items"][0]["severity"])

    def test_text_platforms_cover_private_message_and_official_account(self) -> None:
        parser = content_runtime.build_parser()
        for platform in ("private_message", "official_account"):
            with self.subTest(platform=platform):
                args = parser.parse_args([
                    "--project", "baigong", "text", "draft",
                    "--brief", "数学启蒙书单", "--platform", platform,
                ])
                self.assertEqual(platform, args.platform)

    def test_text_only_platform_cannot_build_media_plan(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            draft = root / "draft.json"
            draft.write_text(json.dumps({"platform": "private_message"}), encoding="utf-8")
            args = SimpleNamespace(
                draft=str(draft),
                sources=None,
                platform=None,
                out=str(root / "plan.json"),
                allow_write=False,
            )
            with self.assertRaisesRegex(ImageQualityError, "文本渠道"):
                content_runtime.cmd_plan_build(args)


class ContentRuntimeCardTest(unittest.TestCase):
    def test_render_card_command_writes_sanitized_deduplicated_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            cover = root / "cover.png"
            spec = root / "plan.json"
            out = root / "out"
            Image.new("RGB", (700, 1100), "#6F9D88").save(cover)
            spec.write_text(json.dumps({
                "type": "moments",
                "template": "moments-square-v1",
                "title": "命令集成测试",
                "body_text": "只使用计划内事实。",
                "cover": {"src": str(cover), "role": "book_cover"},
            }, ensure_ascii=False), encoding="utf-8")
            args = SimpleNamespace(
                spec=str(spec),
                out=str(out),
                template=None,
                name="card_01",
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_tree"):
                self.assertEqual(0, content_runtime.cmd_render_card(args))
                self.assertEqual(0, content_runtime.cmd_render_card(args))

            manifest = json.loads((out / "render-manifest.json").read_text(encoding="utf-8"))

        self.assertEqual("deterministic-card", manifest["kind"])
        self.assertEqual("moments", manifest["type"])
        self.assertEqual("moments/card_01.png", manifest["final"]["file"])
        self.assertEqual(1, len(manifest["assets"]))
        self.assertEqual(1, len(manifest["sources"]))
        self.assertEqual("cover.png", manifest["sources"][0]["from"])
        self.assertNotIn(raw_dir, json.dumps(manifest, ensure_ascii=False))


class ContentRuntimePackageTest(unittest.TestCase):
    @staticmethod
    def _content_artifact(*, kind: str = "content-draft", platform: str = "moments", **extra) -> dict:
        return artifact_payload(
            producer_skill="content-generate",
            kind=kind,
            data_status="drafted",
            review_status="pending",
            sources=[{"path": "fixtures/source.md"}],
            pending_items=[],
            versions=version_matrix(),
            platform=platform,
            title=extra.pop("title", "已审核内容"),
            body_text=extra.pop("body_text", "已审核正文"),
            content_versions=extra.pop(
                "content_versions",
                {
                    "preschool": {"title": "学前版", "body_text": "学前正文", "status": "ready"},
                    "primary": {"title": "小学版", "body_text": "小学正文", "status": "ready"},
                },
            ),
            **extra,
        )

    @staticmethod
    def _write_pass_review(target: Path, out: Path, *, project_id: str | None = None) -> Path:
        digest = content_runtime._target_digest(target)
        report = out.with_name(f"{out.stem}-report.md")
        report.write_text("# 审核报告\n\npass\n", encoding="utf-8")
        payload = artifact_payload(
            project_id=project_id,
            producer_skill="content-compliance-review",
            kind="content-review",
            data_status="checked",
            review_status="pass",
            sources=[{"path": "fixtures/source.md"}],
            pending_items=[],
            versions=version_matrix(),
            status="pass",
            target={"path": str(target.resolve()), **digest},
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

    def test_package_prefers_manifest_assets_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "card"
            work.mkdir()
            cover = work / "cover.png"
            extra = work / "other.png"
            Image.new("RGB", (700, 1100), "#6F9D88").save(cover)
            Image.new("RGB", (400, 400), "#111111").save(extra)
            manifest = self._content_artifact(
                kind="assembled-media",
                assets=[
                    {"out": "cover.png", "role": "book_cover", "status": "ok"},
                ],
            )
            (work / "render-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            review = self._write_pass_review(work, root / "review.json")
            args = SimpleNamespace(
                in_dir=str(work),
                platform="moments",
                review=str(review),
                out=None,
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_tree"):
                self.assertEqual(0, content_runtime.cmd_package(args))

            package = json.loads((work / "moments" / "package-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(1, len(package["assets"]))
            self.assertEqual("cover.png", package["assets"][0]["file"])
            self.assertFalse((work / "moments" / "other.png").exists())

    def test_package_rejects_deterministic_unreferenced_images(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "card"
            work.mkdir()
            final = work / "moments" / "final.png"
            final.parent.mkdir(parents=True)
            sub_dir = work / "moments" / "sub"
            sub_dir.mkdir(parents=True)
            manifest_refer = sub_dir / "cover.png"
            Image.new("RGB", (1080, 1080), "#6F9D88").save(final)
            Image.new("RGB", (200, 200), "#999999").save(manifest_refer)
            Image.new("RGB", (200, 200), "#222222").save(work / "moments" / "cover.png")
            manifest = self._content_artifact(
                kind="deterministic-card",
                final={"file": "moments/final.png"},
                assets=[
                    {"out": "moments/final.png", "role": "card", "status": "ok"},
                    {"out": "sub/cover.png", "role": "book_cover", "status": "ok"},
                ],
            )
            (work / "render-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            review = self._write_pass_review(work, root / "review.json")
            args = SimpleNamespace(
                in_dir=str(work),
                platform="moments",
                review=str(review),
                out=None,
                allow_write=True,
            )
            with self.assertRaisesRegex(ImageQualityError, "平台目录含 manifest 未声明图片：cover.png"):
                content_runtime.cmd_package(args)

    def test_package_rejects_draft_changed_after_review(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "draft"
            work.mkdir()
            (work / "_meta.json").write_text(
                json.dumps(self._content_artifact(), ensure_ascii=False),
                encoding="utf-8",
            )
            review = self._write_pass_review(work, root / "review.json")
            (work / "copy.md").write_text("审核后新增", encoding="utf-8")
            args = SimpleNamespace(
                in_dir=str(work),
                platform="moments",
                review=str(review),
                out=None,
                allow_write=True,
            )

            with self.assertRaisesRegex(ImageQualityError, "草稿在审核后发生变化"):
                content_runtime.cmd_package(args)

    def test_package_rejects_non_pass_review(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "draft"
            work.mkdir()
            (work / "_meta.json").write_text(json.dumps(self._content_artifact()), encoding="utf-8")
            review = self._write_pass_review(work, root / "review.json")
            payload = json.loads(review.read_text(encoding="utf-8"))
            payload["status"] = "revise"
            payload["review_status"] = "revise"
            review.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            args = SimpleNamespace(
                in_dir=str(work),
                platform="moments",
                review=str(review),
                out=None,
                allow_write=True,
            )

            with self.assertRaisesRegex(ImageQualityError, "审核状态为 revise"):
                content_runtime.cmd_package(args)

    def test_review_record_creates_structured_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            target = root / "draft"
            target.mkdir()
            (target / "copy.md").write_text("已审核正文", encoding="utf-8")
            (target / "draft.json").write_text(
                json.dumps(self._content_artifact(), ensure_ascii=False),
                encoding="utf-8",
            )
            report = root / "review.md"
            report.write_text("# 审核结论\npass\n", encoding="utf-8")
            out = root / "checked" / "review.json"
            args = SimpleNamespace(
                target=str(target),
                status="pass",
                report=str(report),
                out=str(out),
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_write"):
                self.assertEqual(0, content_runtime.cmd_review_record(args))

            payload = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual("checked", payload["data_status"])
            self.assertEqual("pass", payload["status"])
            self.assertEqual(2, payload["target"]["file_count"])
            self.assertTrue(all(payload["checks"].values()))

    def test_review_pass_rejects_open_blocking_item(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            target = root / "draft"
            target.mkdir()
            artifact = self._content_artifact()
            artifact["pending_items"] = [
                {
                    "id": "price",
                    "summary": "价格待确认",
                    "severity": "blocking",
                    "status": "open",
                }
            ]
            (target / "draft.json").write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
            report = root / "review.md"
            report.write_text("# 审核报告\n", encoding="utf-8")
            with self.assertRaisesRegex(ImageQualityError, "blocking pending item"):
                content_runtime.cmd_review_record(
                    SimpleNamespace(
                        target=str(target),
                        status="pass",
                        report=str(report),
                        out=str(root / "review.json"),
                        allow_write=True,
                    )
                )

    def test_review_pass_redacts_credential_url_in_error(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            target = root / "draft"
            target.mkdir()
            artifact = self._content_artifact()
            artifact["body_text"] = "https://example.com/page?token=do-not-print-this"
            (target / "draft.json").write_text(json.dumps(artifact, ensure_ascii=False), encoding="utf-8")
            report = root / "review.md"
            report.write_text("# 审核报告\n", encoding="utf-8")
            with self.assertRaises(ImageQualityError) as caught:
                content_runtime.cmd_review_record(
                    SimpleNamespace(
                        target=str(target),
                        status="pass",
                        report=str(report),
                        out=str(root / "review.json"),
                        allow_write=True,
                    )
                )
            self.assertIn("<redacted>", str(caught.exception))
            self.assertNotIn("do-not-print-this", str(caught.exception))

    def test_private_message_package_copies_approved_draft(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "draft"
            work.mkdir()
            draft = self._content_artifact(
                platform="private_message",
                title="私信提醒",
                body_text="这是已经审核通过的私信正文。",
                content_versions={
                    "preschool": {"title": "学前私信", "body_text": "这是已经审核通过的私信正文。", "status": "ready"},
                    "primary": {"title": "小学私信", "body_text": "这是已经审核通过的小学私信正文。", "status": "ready"},
                },
            )
            (work / "draft.json").write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
            review = self._write_pass_review(work, root / "review.json")
            out = root / "package"
            args = SimpleNamespace(
                in_dir=str(work),
                platform="private_message",
                review=str(review),
                out=str(out),
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_tree"):
                self.assertEqual(0, content_runtime.cmd_package(args))

            self.assertEqual(
                (work / "draft.json").read_bytes(),
                (out / "draft.json").read_bytes(),
            )
            checklist = (out / "publish-checklist.md").read_text(encoding="utf-8")
            self.assertIn("企微私信", checklist)
            self.assertIn("这是已经审核通过的私信正文", checklist)

    def test_official_account_package_preserves_nested_article_assets(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            work = root / "article"
            assets = work / "assets"
            assets.mkdir(parents=True)
            (work / "main.md").write_text("# 已审核公众号正文\n", encoding="utf-8")
            (work / "_meta.json").write_text(
                json.dumps(self._content_artifact(platform="official_account"), ensure_ascii=False),
                encoding="utf-8",
            )
            Image.new("RGB", (320, 180), "#123456").save(assets / "hero.png")
            review = self._write_pass_review(work, root / "review.json")
            out = root / "package"
            args = SimpleNamespace(
                in_dir=str(work),
                platform="official_account",
                review=str(review),
                out=str(out),
                allow_write=True,
            )

            with patch.object(content_runtime, "record_skill_tree"):
                self.assertEqual(0, content_runtime.cmd_package(args))

            self.assertEqual((work / "main.md").read_bytes(), (out / "main.md").read_bytes())
            self.assertEqual(
                (assets / "hero.png").read_bytes(),
                (out / "assets" / "hero.png").read_bytes(),
            )
            manifest = json.loads((out / "package-manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {"assets/hero.png", "main.md"},
                {item["file"] for item in manifest["assets"]},
            )

    def test_project_package_defaults_to_checked_content(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            root = Path(raw_dir)
            project_root = root / "baigong"
            outputs_root = root / "outputs" / "baigong"
            work = outputs_root / "drafted" / "content" / "2026-07-27-demo"
            work.mkdir(parents=True)
            Image.new("RGB", (1080, 1080), "#6F9D88").save(work / "cover.png")
            (work / "_meta.json").write_text(
                json.dumps(self._content_artifact(), ensure_ascii=False),
                encoding="utf-8",
            )
            review = self._write_pass_review(work, root / "review.json", project_id="baigong")
            args = SimpleNamespace(
                in_dir=str(work),
                platform="moments",
                review=str(review),
                out=None,
                allow_write=True,
            )

            with (
                patch.object(
                    content_runtime,
                    "ACTIVE_PROJECT",
                    SimpleNamespace(id="baigong", root=project_root, outputs_root=outputs_root),
                ),
                patch.object(
                    content_runtime.project_scope,
                    "resolve_skill_target",
                    side_effect=lambda _project, skill, _key: outputs_root
                    / ("drafted" if skill == "content-generate" else "checked")
                    / "content",
                ),
                patch.object(content_runtime, "record_skill_tree"),
            ):
                self.assertEqual(0, content_runtime.cmd_package(args))

            package = (
                outputs_root
                / "checked"
                / "content"
                / "2026-07-27-demo"
                / "moments"
                / "package-manifest.json"
            )
            payload = json.loads(package.read_text(encoding="utf-8"))
            self.assertEqual("checked", payload["data_status"])
            self.assertEqual("pass", payload["review_status"])

    def test_resolve_content_path_uses_repo_outputs_root(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            repo = Path(raw_dir)
            active = SimpleNamespace(
                id="baigong",
                root=repo / "baigong",
                outputs_root=repo / "outputs" / "baigong",
            )
            with (
                patch.object(content_runtime, "ROOT", repo),
                patch.object(content_runtime, "ACTIVE_PROJECT", active),
                patch.object(content_runtime.project_scope, "project_ids", return_value=("baigong",)),
            ):
                canonical = content_runtime.resolve_content_path("outputs/baigong/drafted/content/demo/draft.json")
                shorthand = content_runtime.resolve_content_path("outputs/drafted/content/demo/draft.json")

            expected = repo / "outputs" / "baigong" / "drafted" / "content" / "demo" / "draft.json"
            self.assertEqual(expected, canonical)
            self.assertEqual(expected, shorthand)


if __name__ == "__main__":
    unittest.main()
