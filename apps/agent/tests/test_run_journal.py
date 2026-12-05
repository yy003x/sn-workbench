#!/usr/bin/env python3
"""Active-only run_journal contract tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

from apps.workspace import run_journal


class TestRunJournal(unittest.TestCase):
    def test_active_transaction_is_removed_on_finish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "outputs" / "report.md"
            target.parent.mkdir(parents=True)
            target.write_text("hello\n", encoding="utf-8")

            journal = run_journal.begin_run(
                skill="wb-repo",
                manager="wb-repo",
                project_id=None,
                root=root,
            )
            event = journal.record_write(target)

            self.assertTrue(journal.meta_file.is_file())
            self.assertTrue(journal.events_file.is_file())
            self.assertIn("/active/", journal.events_file.as_posix())
            self.assertEqual(event["target"], "outputs/report.md")
            self.assertEqual(event["sha256"], sha256(b"hello\n").hexdigest())

            journal.finish("success")
            self.assertFalse(journal.date_dir.exists())

    def test_concurrent_transactions_have_separate_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            first = run_journal.begin_run(
                skill="sn-learning",
                manager="sn-learning",
                project_id=None,
                run_id="run-first",
                root=root,
            )
            second = run_journal.begin_run(
                skill="sn-learning",
                manager="sn-learning",
                project_id=None,
                run_id="run-second",
                root=root,
            )
            self.assertNotEqual(first.date_dir, second.date_dir)
            first.finish("success")
            self.assertTrue(second.date_dir.exists())
            second.finish("failed")

    def test_journal_files_are_not_recorded_recursively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            journal = run_journal.begin_run(
                skill="sn-learning",
                manager="sn-learning",
                project_id=None,
                root=Path(tmp).resolve(),
            )
            self.assertIsNone(journal.record_write(journal.meta_file))
            self.assertFalse(journal.events_file.exists())
            journal.finish("success")

    def test_write_event_requires_file_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            journal = run_journal.begin_run(
                skill="wb-repo",
                manager="wb-repo",
                project_id=None,
                root=Path(tmp).resolve(),
            )
            with self.assertRaisesRegex(run_journal.RunJournalError, "requires non-negative integer bytes"):
                journal.record_event(action="write", target="outputs/missing.txt")
            journal.finish("failed")

    def test_active_event_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "outputs" / "payload.json"
            journal = run_journal.begin_run(
                skill="wb-repo",
                manager="wb-repo",
                project_id=None,
                root=root,
            )
            run_journal.write_json(journal, target, {"value": 1})
            payload = run_journal.validate_event_targets(root=root)
            self.assertTrue(payload["ok"], json.dumps(payload, ensure_ascii=False))
            journal.finish("success")
            self.assertEqual(list((root / "runs").rglob("events.jsonl")), [])

    def test_finish_cleans_active_directories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "outputs" / "text.txt"
            target.parent.mkdir(parents=True)
            target.write_text("x", encoding="utf-8")
            journal = run_journal.begin_run(
                skill="wb-content",
                manager="wb-content",
                project_id=None,
                run_id="run-cleanup",
                root=root,
            )
            journal.record_write(target)
            journal.finish("success", summary="ok")

            self.assertFalse((root / "runs" / "global" / "wb-content" / "active" / "run-cleanup").exists())
            self.assertFalse((root / "runs" / "global" / "wb-content" / "active").exists())
            self.assertFalse((root / "runs" / "global" / "wb-content").exists())

    def test_resume_reopens_only_the_exact_active_configured_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            original = run_journal.begin_run(
                skill="wb-git",
                manager="wb-git",
                project_id=None,
                scope_project_id=None,
                run_id="run-host-continuation",
                root=root,
            )

            resumed = run_journal.resume_configured_run(
                skill="wb-git",
                manager="wb-git",
                run_id=original.run_id,
                root=root,
            )

            self.assertEqual(original.current_dir, resumed.current_dir)
            self.assertEqual(original.started_at, resumed.started_at)
            resumed.finish("success")
            with self.assertRaisesRegex(run_journal.RunJournalError, "not found"):
                run_journal.resume_configured_run(
                    skill="wb-git",
                    manager="wb-git",
                    run_id=original.run_id,
                    root=root,
                )


if __name__ == "__main__":
    unittest.main()
