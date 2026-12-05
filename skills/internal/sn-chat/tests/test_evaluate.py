from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wb_chat_evaluate", ROOT / "scripts" / "evaluate.py")
assert SPEC and SPEC.loader
evaluate_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(evaluate_module)


class EvaluateTests(unittest.TestCase):
    def test_committed_predictions_pass_deterministically(self) -> None:
        cases = evaluate_module.load_cases(ROOT / "references" / "cases.json")
        predictions = evaluate_module.load_predictions(ROOT / "references" / "predictions.json")
        first = evaluate_module.evaluate(cases, predictions)
        second = evaluate_module.evaluate(cases, predictions)

        self.assertEqual(first, second)
        self.assertTrue(first["complete"])
        self.assertTrue(first["passed"])
        self.assertEqual(first["accuracy"], 1.0)
        self.assertEqual(first["accepted_precision"], 1.0)
        self.assertEqual(first["case_count"], 21)
        self.assertAlmostEqual(first["coverage"], 17 / 21)

    def test_missing_prediction_is_incomplete(self) -> None:
        cases = evaluate_module.load_cases(ROOT / "references" / "cases.json")
        predictions = evaluate_module.load_predictions(ROOT / "references" / "predictions.json")
        predictions.pop("ambiguous")
        result = evaluate_module.evaluate(cases, predictions)
        self.assertFalse(result["complete"])
        self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
