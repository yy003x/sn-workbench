from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from apps.knowledge.pdf_ingest import prepare_pdf, prepare_pdf_batch
from apps.knowledge.processing import process_file


class PdfIngestIdempotencyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inbox = self.root / "knowledge" / "inbox"
        self.runs = self.root / "runs"
        self.cfg = {
            "paths": {
                "media_inbox": str(self.inbox),
                "manifests_root": str(self.runs / "manifests"),
                "processed_root": str(self.runs / "processed"),
                "tmp_root": str(self.runs / "tmp"),
            },
            "processing": {"pdf": {"extract_text": False, "extract_images": False, "render_pages_fallback": False}},
        }
        self.pdf = self.root / "资料.pdf"
        self.pdf.write_bytes(b"%PDF-test-v1")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _manifest(self, batch: str, source: Path, content: bytes) -> None:
        target = self.inbox / batch
        target.mkdir(parents=True)
        target.joinpath("manifest.json").write_text(
            json.dumps(
                {
                    "source_file": str(source),
                    "source_sha256": hashlib.sha256(content).hexdigest(),
                }
            ),
            encoding="utf-8",
        )

    def test_same_hash_is_skipped_even_with_different_batch(self) -> None:
        self._manifest("existing", self.root / "旧名字.pdf", self.pdf.read_bytes())
        result = prepare_pdf(self.pdf, batch="new-batch", write=True, cfg=self.cfg)
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "skipped")
        self.assertEqual(result["batch"], "existing")
        self.assertFalse((self.inbox / "new-batch").exists())

    @patch("apps.knowledge.pdf_ingest._record_pdf_package_writes")
    @patch("apps.knowledge.pdf_ingest.project_scope.active_project_id", return_value="baigong")
    def test_same_filename_with_new_hash_updates_existing_batch(self, _project, _record) -> None:
        self._manifest("existing", self.pdf, b"%PDF-old")
        result = prepare_pdf(self.pdf, batch="requested-new", write=True, cfg=self.cfg)
        self.assertTrue(result["ok"])
        self.assertEqual(result["action"], "updated")
        self.assertEqual(result["batch"], "existing")
        manifest = json.loads((self.inbox / "existing" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_sha256"], hashlib.sha256(self.pdf.read_bytes()).hexdigest())
        self.assertFalse((self.inbox / "requested-new").exists())

    def test_occupied_batch_from_another_source_is_rejected(self) -> None:
        other = self.root / "other.pdf"
        self._manifest("occupied", other, b"other-content")
        result = prepare_pdf(self.pdf, batch="occupied", write=True, cfg=self.cfg)
        self.assertFalse(result["ok"])
        self.assertIn("another source", result["error"])

    def test_processed_markdown_uses_frontmatter_metadata(self) -> None:
        document = self.root / "index.md"
        document.write_text(
            "---\ntitle: 真实标题\ndomain: book\ntags: [SOP, 秒杀]\n---\n\n正文",
            encoding="utf-8",
        )
        result = process_file(document, modality="doc", cfg={})
        self.assertEqual(result["metadata"]["title"], "真实标题")
        self.assertEqual(result["metadata"]["domain"], "book")
        self.assertEqual(result["metadata"]["tags"], ["SOP", "秒杀"])


class PreparePdfBatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manifest = self.root / "manifest.yaml"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_manifest(self, files: list[dict[str, object]], *, domain: str = "book") -> None:
        import yaml

        self.manifest.write_text(
            yaml.safe_dump({"domain": domain, "files": files}, allow_unicode=True),
            encoding="utf-8",
        )

    @patch("apps.knowledge.pdf_ingest.prepare_pdf")
    def test_batch_loops_and_aggregates_counts(self, mock_prepare: MagicMock) -> None:
        mock_prepare.side_effect = [
            {"ok": True, "action": "created", "batch": "a"},
            {"ok": True, "action": "skipped", "batch": "b"},
            {"ok": True, "action": "updated", "batch": "c"},
        ]
        self._write_manifest(
            [
                {"file": "a.pdf", "batch": "a"},
                {"file": "b.pdf", "batch": "b"},
                {"file": "c.pdf", "batch": "c"},
            ]
        )
        result = prepare_pdf_batch(self.manifest, write=True, cfg={})
        self.assertTrue(result["ok"])
        self.assertEqual(mock_prepare.call_count, 3)
        self.assertEqual(
            result["summary"], {"created": 1, "updated": 1, "skipped": 1, "failed": 0}
        )

    @patch("apps.knowledge.pdf_ingest.prepare_pdf")
    def test_entry_missing_file_or_batch_is_failed(self, mock_prepare: MagicMock) -> None:
        mock_prepare.return_value = {"ok": True, "action": "created", "batch": "ok"}
        self._write_manifest(
            [
                {"file": "ok.pdf", "batch": "ok"},
                {"file": "no-batch.pdf"},
            ]
        )
        result = prepare_pdf_batch(self.manifest, write=False, cfg={})
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"]["failed"], 1)
        self.assertEqual(mock_prepare.call_count, 1)

    def test_missing_manifest_returns_error(self) -> None:
        result = prepare_pdf_batch(self.root / "nope.yaml")
        self.assertFalse(result["ok"])
        self.assertIn("manifest not found", result["error"])

    @patch("apps.knowledge.pdf_ingest.prepare_pdf")
    def test_entry_domain_overrides_manifest_default(self, mock_prepare: MagicMock) -> None:
        mock_prepare.return_value = {"ok": True, "action": "created", "batch": "x"}
        self._write_manifest(
            [{"file": "x.pdf", "batch": "x", "domain": "campaign"}], domain="book"
        )
        prepare_pdf_batch(self.manifest, write=False, cfg={})
        self.assertEqual(mock_prepare.call_args.kwargs["domain"], "campaign")


if __name__ == "__main__":
    unittest.main()
