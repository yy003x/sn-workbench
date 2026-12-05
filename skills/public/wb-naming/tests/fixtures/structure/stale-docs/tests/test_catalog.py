import json
from pathlib import Path
import unittest

from service import count_enabled
from tools.generate import render


ROOT = Path(__file__).resolve().parents[1]


class CatalogTest(unittest.TestCase):
    def test_enabled_count(self):
        self.assertEqual(count_enabled(), 1)

    def test_generated_copy_matches_source(self):
        spec = json.loads((ROOT / "spec/catalog.json").read_text())
        self.assertEqual((ROOT / "generated/client.py").read_text(), render(spec))
