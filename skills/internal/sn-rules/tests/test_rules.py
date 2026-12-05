#!/usr/bin/env python3

from __future__ import annotations

import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "rules.py"


def run_rule(script: Path, root: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], dict[str, object]]:
    process = subprocess.run(
        [sys.executable, str(script), "--root", str(root), *args],
        text=True,
        capture_output=True,
        env={"PATH": ""},
    )
    return process, json.loads(process.stdout)


class RuleManagerTest(unittest.TestCase):
    def test_apply_requires_matching_preview_and_reads_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "policy"
            root.mkdir()
            source = base / "candidate.md"
            source.write_text("# Safe policy\n", encoding="utf-8")
            process, preview = run_rule(
                SCRIPT, root, "apply", "--source", str(source), "--target", "team/policy.md"
            )
            self.assertEqual(0, process.returncode)
            self.assertEqual("preview", preview["status"])
            self.assertFalse((root / "team/policy.md").exists())

            process, result = run_rule(
                SCRIPT,
                root,
                "apply",
                "--source",
                str(source),
                "--target",
                "team/policy.md",
                "--allow-write",
                "--expected-preview-sha256",
                str(preview["preview_sha256"]),
            )
            self.assertEqual(0, process.returncode, process.stderr)
            self.assertEqual("completed", result["status"])
            self.assertEqual("# Safe policy\n", (root / "team/policy.md").read_text())

    def test_apply_preview_binds_target_pre_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "policy"
            root.mkdir()
            source = base / "candidate.md"
            source.write_text("candidate\n", encoding="utf-8")
            _, preview = run_rule(
                SCRIPT, root, "apply", "--source", str(source), "--target", "policy.md"
            )
            (root / "policy.md").write_text("concurrent\n", encoding="utf-8")
            process, result = run_rule(
                SCRIPT,
                root,
                "apply",
                "--source",
                str(source),
                "--target",
                "policy.md",
                "--allow-write",
                "--expected-preview-sha256",
                str(preview["preview_sha256"]),
            )
            self.assertEqual(2, process.returncode)
            self.assertIn("preview", str(result["findings"]))
            self.assertEqual("concurrent\n", (root / "policy.md").read_text())

    def test_remove_is_recoverable_and_restore_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "policy"
            archive = base / "archive"
            root.mkdir()
            target = root / "policy.md"
            target.write_text("stable\n", encoding="utf-8")
            _, preview = run_rule(
                SCRIPT, root, "remove", "--target", "policy.md", "--archive-root", str(archive)
            )
            process, removed = run_rule(
                SCRIPT,
                root,
                "remove",
                "--target",
                "policy.md",
                "--archive-root",
                str(archive),
                "--allow-write",
                "--expected-preview-sha256",
                str(preview["preview_sha256"]),
            )
            self.assertEqual(0, process.returncode)
            archived = Path(str(removed["archive"]))
            self.assertTrue(archived.is_file())
            self.assertFalse(target.exists())

            _, restore_preview = run_rule(
                SCRIPT, root, "restore", "--source", str(archived), "--target", "policy.md"
            )
            process, restored = run_rule(
                SCRIPT,
                root,
                "restore",
                "--source",
                str(archived),
                "--target",
                "policy.md",
                "--allow-write",
                "--expected-preview-sha256",
                str(restore_preview["preview_sha256"]),
            )
            self.assertEqual(0, process.returncode)
            self.assertEqual("completed", restored["status"])
            process, failed = run_rule(
                SCRIPT,
                root,
                "restore",
                "--source",
                str(archived),
                "--target",
                "policy.md",
                "--allow-write",
                "--expected-preview-sha256",
                str(restore_preview["preview_sha256"]),
            )
            self.assertEqual(2, process.returncode)
            self.assertEqual("fail", failed["status"])

    def test_rejects_escape_and_secret_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "policy"
            root.mkdir()
            source = base / "candidate.md"
            source.write_text("api_" + "key = super-secret-value\n", encoding="utf-8")
            process, result = run_rule(
                SCRIPT, root, "apply", "--source", str(source), "--target", "../escape.md"
            )
            self.assertEqual(2, process.returncode)
            self.assertEqual("fail", result["status"])
            process, result = run_rule(
                SCRIPT, root, "apply", "--source", str(source), "--target", "policy.md"
            )
            self.assertEqual(2, process.returncode)
            self.assertIn("secret", str(result["findings"]))

            safe = base / "safe.md"
            safe.write_text("safe\n", encoding="utf-8")
            linked = base / "linked.md"
            linked.symlink_to(safe)
            process, result = run_rule(
                SCRIPT, root, "apply", "--source", str(linked), "--target", "policy.md"
            )
            self.assertEqual(2, process.returncode)
            self.assertIn("regular file", str(result["findings"]))

    def test_remove_rejects_symlink_inside_archive_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "policy"
            archive = base / "archive"
            outside = base / "outside"
            root.mkdir()
            archive.mkdir()
            outside.mkdir()
            content = b"stable\n"
            (root / "policy.md").write_bytes(content)
            digest_prefix = hashlib.sha256(content).hexdigest()[:16]
            (archive / digest_prefix).symlink_to(outside, target_is_directory=True)

            process, result = run_rule(
                SCRIPT, root, "remove", "--target", "policy.md", "--archive-root", str(archive)
            )

            self.assertEqual(2, process.returncode)
            self.assertIn("symlink", str(result["findings"]))
            self.assertTrue((root / "policy.md").is_file())
            self.assertEqual([], list(outside.iterdir()))

    def test_copied_skill_runs_outside_source_project(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            copied = base / "sn-rules"
            root = base / "policy"
            root.mkdir()
            shutil.copytree(SKILL_DIR, copied)
            process, result = run_rule(copied / "scripts" / "rules.py", root, "check")
            self.assertEqual(0, process.returncode, process.stderr)
            self.assertEqual("pass", result["status"])


if __name__ == "__main__":
    unittest.main()
