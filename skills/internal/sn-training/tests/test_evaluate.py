from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).parents[1] / "scripts" / "evaluate.py"
SPEC = importlib.util.spec_from_file_location("wb_training", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def request(*, regression: bool = False, omit_boundary: bool = False) -> dict:
    cases = []
    for case_id, kind, expected, outcome in (
        ("positive", "positive", "pass", "pass"),
        ("boundary", "boundary", "reject", "reject"),
        ("regression", "regression", "pass", "reject" if regression else "pass"),
    ):
        if omit_boundary and kind == "boundary":
            continue
        cases.append(
            {
                "case_id": case_id,
                "kind": kind,
                "description": f"{kind} case",
                "expected": expected,
                "observation": {
                    "outcome": outcome,
                    "runner": "command",
                    "evidence_ref": f"run:case:{case_id}",
                    "evidence_digest": "sha256:" + case_id.encode().hex().ljust(64, "0")[:64],
                    "returncode": 0,
                },
            }
        )
    return {
        "schema_version": "TrainingRequest/v2",
        "run_id": "tr-test",
        "phase": "post_change",
        "candidate": {
            "candidate_id": "lc-20260904-abcdef12",
            "revision": 1,
            "candidate_digest": "sha256:" + "a" * 64,
            "target_type": "code",
            "scope": {"kind": "repo", "project_ids": []},
        },
        "cases": cases,
    }


class EvaluateTest(unittest.TestCase):
    def test_pass_is_deterministic(self) -> None:
        first = MODULE.evaluate(request())
        second = MODULE.evaluate(request())
        self.assertEqual("pass", first["status"])
        self.assertEqual(first["input_digest"], second["input_digest"])

    def test_regression_blocks_resolution(self) -> None:
        self.assertEqual("regression", MODULE.evaluate(request(regression=True))["status"])

    def test_missing_case_class_is_insufficient(self) -> None:
        self.assertEqual("insufficient", MODULE.evaluate(request(omit_boundary=True))["status"])

    def test_unknown_field_fails_closed(self) -> None:
        payload = request()
        payload["candidate"]["extra"] = True
        with self.assertRaises(MODULE.TrainingError):
            MODULE.evaluate(payload)


if __name__ == "__main__":
    unittest.main()
