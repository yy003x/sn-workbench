"""Fixture integrity checks, NOT an evaluation of Agent architecture reasoning."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "structure"


class StructureFixtureTest(unittest.TestCase):
    def check_fixture(self, name, expected_tests):
        # Copy out of the repository to prove fixtures are self-contained; no
        # generated outputs or Python caches may be written into Skill Source.
        with tempfile.TemporaryDirectory(prefix="wb-naming-fixture-") as temp:
            root = Path(temp) / name
            shutil.copytree(FIXTURES / name, root, ignore=shutil.ignore_patterns("__pycache__"))
            result = subprocess.run(
                [sys.executable, "-E", "-s", "-B", "-m", "unittest", "discover", "-s", "tests"],
                cwd=root, text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f"Ran {expected_tests} test", result.stderr)
            self.assertFalse(list(root.rglob("__pycache__")))

    def test_small_cli(self):
        self.check_fixture("small-cli", 1)

    def test_multi_function(self):
        self.check_fixture("multi-function", 2)

    def test_stale_docs_and_generated_source(self):
        self.check_fixture("stale-docs", 2)
