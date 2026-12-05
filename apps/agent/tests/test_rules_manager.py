#!/usr/bin/env python3
"""sn-rules manager contract tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from apps.agent.rules_manager import RulesManager, RulesManagerError


class TestRulesManager(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.repo_rules = self.root / "rules"
        self.project_rules = self.root / "shuheng" / "rules"
        self.repo_rules.mkdir(parents=True)
        self.project_rules.mkdir(parents=True)
        (self.repo_rules / "core.md").write_text("# Core\n", encoding="utf-8")
        (self.project_rules / "content.yaml").write_text("version: 1\n", encoding="utf-8")
        self.manager = RulesManager(
            root=self.root,
            repo_rules_root=self.repo_rules,
            project_rule_roots={"shuheng": self.project_rules},
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_list_partitions_repo_and_project_rules(self) -> None:
        records = self.manager.list_rules()
        self.assertEqual([item.id for item in records], ["repo:core.md", "project:shuheng:content.yaml"])

    def test_ambiguous_relative_rule_requires_scope(self) -> None:
        (self.project_rules / "core.md").write_text("# Project Core\n", encoding="utf-8")
        with self.assertRaisesRegex(RulesManagerError, "ambiguous"):
            self.manager.resolve("core.md")
        location, path = self.manager.resolve("core.md", scope="project", project_id="shuheng")
        self.assertEqual(location.project_id, "shuheng")
        self.assertEqual(path, self.project_rules / "core.md")

    def test_qualified_rule_id_selects_exact_scope(self) -> None:
        (self.project_rules / "core.md").write_text("# Project Core\n", encoding="utf-8")
        location, path = self.manager.resolve("repo:core.md")
        self.assertEqual(location.scope, "repo")
        self.assertEqual(path, self.repo_rules / "core.md")

    def test_apply_validates_and_cleans_active_journal(self) -> None:
        source = self.root / "candidate.json"
        source.write_text('{"schema_version": 1}\n', encoding="utf-8")
        record = self.manager.apply(
            source=source,
            target="nested/new.json",
            scope="project",
            project_id="shuheng",
        )
        self.assertEqual(record.id, "project:shuheng:nested/new.json")
        self.assertTrue((self.project_rules / "nested" / "new.json").is_file())
        self.assertEqual(list((self.root / "runs" / "global" / "wb-rules").rglob("meta.json")), [])

    def test_apply_rejects_invalid_json_without_writing(self) -> None:
        source = self.root / "bad.json"
        source.write_text("{bad}\n", encoding="utf-8")
        with self.assertRaisesRegex(RulesManagerError, "invalid JSON"):
            self.manager.apply(source=source, target=None, scope="repo", project_id=None)
        self.assertFalse((self.repo_rules / "bad.json").exists())

    def test_remove_exact_rule_and_cleans_active_journal(self) -> None:
        record = self.manager.remove(rule="content.yaml", scope="project", project_id="shuheng")
        self.assertEqual(record.id, "project:shuheng:content.yaml")
        self.assertFalse((self.project_rules / "content.yaml").exists())
        self.assertEqual(list((self.root / "runs" / "global" / "wb-rules").rglob("meta.json")), [])

    def test_check_reports_secret_like_content(self) -> None:
        (self.repo_rules / "unsafe.md").write_text(
            "-----BEGIN PRIVATE KEY-----\nnot-a-real-key\n",
            encoding="utf-8",
        )
        result = self.manager.check(scope="repo")
        self.assertFalse(result["ok"])
        self.assertTrue(any("secret or private key" in item for item in result["errors"]))


if __name__ == "__main__":
    unittest.main()
