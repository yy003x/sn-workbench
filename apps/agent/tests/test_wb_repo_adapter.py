#!/usr/bin/env python3
"""Workbench integration tests for the portable wb-repo command adapter."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import unittest

from apps.agent import wb_repo_adapter


class WbRepoAdapterTest(unittest.TestCase):
    def test_repo_help_routes_to_skill_local_cli(self) -> None:
        with redirect_stdout(io.StringIO()) as stdout:
            returncode = wb_repo_adapter.main(["repo", "--help"])

        self.assertEqual(0, returncode)
        self.assertIn("scripts/repo.py", stdout.getvalue())

    def test_unknown_entry_is_rejected(self) -> None:
        with redirect_stderr(io.StringIO()):
            self.assertEqual(2, wb_repo_adapter.main(["missing"]))


if __name__ == "__main__":
    unittest.main()
