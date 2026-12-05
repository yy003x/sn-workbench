import unittest

from report import count_by


class ReportTest(unittest.TestCase):
    def test_count_and_missing_field(self):
        self.assertEqual(count_by([{"status": "done"}, {}], "status"), {"done": 1, "unknown": 1})
