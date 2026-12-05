from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from apps.knowledge import curation


class CurationContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.kb_root = self.root / "knowledge"
        self.original_agent_root = curation.AGENT_ROOT
        self.original_kb_root = curation.KB_ROOT
        self.original_env = {
            "WB_PROJECT": os.environ.get("WB_PROJECT"),
            "KNOWLEDGE_RUNTIME_RUNS_ROOT": os.environ.get("KNOWLEDGE_RUNTIME_RUNS_ROOT"),
        }
        for key in self.original_env:
            os.environ.pop(key, None)
        curation.AGENT_ROOT = self.root
        curation.KB_ROOT = self.kb_root
        self.source_dir = self.kb_root / "inbox" / "batch-1"
        self.source_dir.mkdir(parents=True)
        (self.source_dir / "assets").mkdir()
        (self.source_dir / "assets" / "page-1.png").write_text("image", encoding="utf-8")
        (self.source_dir / "index.md").write_text(
            "\n".join(
                [
                    "---",
                    "title: Source Package",
                    "slug: batch-1",
                    "tags: [pdf, activity]",
                    "---",
                    "",
                    "# Source Package",
                    "",
                ]
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        curation.AGENT_ROOT = self.original_agent_root
        curation.KB_ROOT = self.original_kb_root
        for key, value in self.original_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _write_doc(self, path: Path, *, source: str | None = None, extra: str = "") -> None:
        source_value = source or str(self.source_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(
                [
                    "---",
                    "title: Curated Activity",
                    "domain: book",
                    "slug: curated-activity",
                    "status: active",
                    "confidence: observed",
                    "modality: doc",
                    "tags: [activity]",
                    f"source: [{source_value}]",
                    "provenance:",
                    "  - claim: \"活动事实\"",
                    f"    asset: \"{self.source_dir / 'assets' / 'page-1.png'}\"",
                    "    page: 1",
                    "related: []",
                    "created: 2026-07-07",
                    "review_after: 2026-12-31",
                    extra,
                    "---",
                    "",
                    "# Curated Activity",
                    "",
                    *[f"## {title}\n（无 / 待确认）\n" for title in curation.SECTION_TITLES],
                ]
            ),
            encoding="utf-8",
        )

    def test_validate_accepts_valid_curated_doc(self) -> None:
        doc = self.root / "draft.md"
        self._write_doc(doc)

        result = curation.validate_curated_doc(doc)

        self.assertTrue(result["ok"])
        self.assertEqual(result["domain"], "book")
        self.assertEqual(result["slug"], "curated-activity")

    def test_validate_reports_contract_errors(self) -> None:
        missing = self.root / "missing.md"
        missing.write_text("---\ntitle: Missing\n---\n\nbody\n", encoding="utf-8")
        result = curation.validate_curated_doc(missing)
        self.assertFalse(result["ok"])
        self.assertIn("missing required field: domain", result["errors"])

        invalid = self.root / "invalid.md"
        self._write_doc(invalid, extra="status: draft")
        result = curation.validate_curated_doc(invalid)
        self.assertFalse(result["ok"])
        self.assertIn("invalid status: draft", result["errors"])

        bad_source = self.root / "bad-source.md"
        self._write_doc(bad_source, source=str(self.kb_root / "inbox" / "missing"))
        result = curation.validate_curated_doc(bad_source)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any(
                str(error).startswith("source path does not exist: ")
                and str(error).endswith("/knowledge/inbox/missing")
                for error in result["errors"]
            )
        )

        bad_domain = self.root / "bad-domain.md"
        self._write_doc(bad_domain, extra="domain: ../bad")
        result = curation.validate_curated_doc(bad_domain)
        self.assertFalse(result["ok"])
        self.assertIn("domain must be kebab-case lowercase ASCII: ../bad", result["errors"])

    def test_scaffold_writes_draft_without_touching_domains(self) -> None:
        out = self.root / "drafts" / "curated-activity.md"

        result = curation.scaffold_curated_doc(
            from_ref="batch-1",
            domain="book",
            slug="curated-activity",
            out=str(out),
            write=True,
        )

        self.assertTrue(result["ok"])
        self.assertTrue(out.exists())
        self.assertFalse((self.kb_root / "domains" / "book" / "curated-activity.md").exists())
        self.assertIn("## 背景与目标", out.read_text(encoding="utf-8"))

    def test_scaffold_default_draft_path_uses_project_runs_root(self) -> None:
        runs_root = self.root / "runs" / "sample" / "knowledge"
        os.environ["WB_PROJECT"] = "sample"
        os.environ["KNOWLEDGE_RUNTIME_RUNS_ROOT"] = str(runs_root)

        result = curation.scaffold_curated_doc(
            from_ref="batch-1",
            domain="book",
            slug="curated-activity",
            write=True,
        )

        self.assertTrue(result["ok"])
        self.assertTrue(Path(str(result["draft_path"])).resolve().is_relative_to(runs_root.resolve()))
        self.assertTrue((runs_root / "curation").exists())
        self.assertFalse((self.root / "runs" / "baigong" / "knowledge").exists())

    def test_scaffold_rejects_source_outside_kb(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()

        result = curation.scaffold_curated_doc(
            from_ref=str(outside),
            domain="book",
            slug="curated-activity",
            write=False,
        )

        self.assertFalse(result["ok"])
        self.assertIn("source package must be under inbox/ or mirror/", result["error"])

    def test_commit_writes_canonical_domain_doc(self) -> None:
        draft = self.root / "draft.md"
        self._write_doc(draft)

        result = curation.commit_curated_doc(draft)

        target = self.kb_root / "domains" / "book" / "curated-activity.md"
        self.assertTrue(result["ok"])
        self.assertTrue(target.exists())
        text = target.read_text(encoding="utf-8")
        self.assertIn("curation_schema: 1", text)
        self.assertIn(f"source: [\"{self.source_dir}\"]", text)

    def test_tree_validation_rejects_docs_without_current_schema(self) -> None:
        unversioned = self.kb_root / "domains" / "book" / "unversioned.md"
        unversioned.parent.mkdir(parents=True, exist_ok=True)
        unversioned.write_text("---\ntitle: Unversioned\n---\n\nbody\n", encoding="utf-8")
        marked = self.kb_root / "domains" / "book" / "marked.md"
        self._write_doc(marked, extra="curation_schema: 1")

        result = curation.validate_curated_tree()

        self.assertFalse(result["ok"])
        self.assertEqual(result["checked_count"], 2)
        self.assertEqual(result["invalid_schema_count"], 1)


if __name__ == "__main__":
    unittest.main()
