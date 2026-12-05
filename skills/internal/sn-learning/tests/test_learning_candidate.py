from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_candidate.py"
SPEC = importlib.util.spec_from_file_location("wb_learning_validator", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def candidate() -> dict:
    payload = {
        "schema_version": "LearningCandidate/v2",
        "candidate_id": "lc-20260905-abcdef12",
        "topic_key": "bound-owner-readback",
        "revision": 1,
        "candidate_digest": "sha256:" + "0" * 64,
        "cycle_id": "2026-08-29--2026-09-05",
        "semantic_class": "failure_prevention",
        "scope": {"kind": "repo", "project_ids": []},
        "target": {"type": "rule"},
        "signals": ["repeated_friction"],
        "evidence": [
            {
                "ref": "history/tasks/a.json",
                "fingerprint": "sha256:" + "a" * 64,
                "independence_key": "task-a",
                "signal": "repeated_friction",
                "source": "task_record",
                "maturity": "corroborated",
                "current": True,
                "claim": "owner readback was missing",
            },
            {
                "ref": "history/tasks/b.json",
                "fingerprint": "sha256:" + "b" * 64,
                "independence_key": "task-b",
                "signal": "repeated_friction",
                "source": "task_record",
                "maturity": "validated",
                "current": True,
                "claim": "the same missing readback recurred",
                "validation_ref": "validation/task-b.json",
            },
        ],
        "gate": {
            "status": "passed",
            "checks": [
                {
                    "signal": "repeated_friction",
                    "required_maturity": "corroborated",
                    "min_independent_evidence": 2,
                    "evidence_fingerprints": ["sha256:" + "a" * 64, "sha256:" + "b" * 64],
                    "status": "passed",
                }
            ],
        },
        "proposal": {
            "problem": "Target writes can complete without durable readback.",
            "desired_behavior": "Every mutation produces a matching owner receipt and readback.",
            "change_outline": ["Bind exact previews before apply."],
            "constraints": ["Do not broaden target scope."],
            "exclusions": ["Do not copy raw transcripts."],
            "acceptance_cases": [
                {"case_id": "positive", "kind": "positive", "objective": "valid apply", "oracle": "receipt matches"},
                {"case_id": "boundary", "kind": "boundary", "objective": "wrong scope", "oracle": "rejected before write"},
                {"case_id": "regression", "kind": "regression", "objective": "existing validation", "oracle": "still passes"},
            ],
            "recovery_expectations": ["Unknown writes require readback before retry."],
        },
        "safety": {
            "risk_class": "medium",
            "required_owner": "sn-rules",
            "forbidden_changes": ["raw transcript persistence"],
            "redacted": True,
            "contains_raw_transcript": False,
            "contains_secrets": False,
            "contains_personal_identity": False,
        },
        "lifecycle": {
            "status": "ready_for_training",
            "created_at": "2026-09-05T00:00:00+08:00",
            "updated_at": "2026-09-05T00:00:00+08:00",
        },
    }
    payload["candidate_digest"] = MODULE.candidate_digest(payload)
    return payload


class CandidateContractTest(unittest.TestCase):
    def test_valid_candidate(self) -> None:
        MODULE.validate(candidate())

    def test_digest_detects_revision_drift(self) -> None:
        payload = candidate()
        payload["revision"] = 2
        with self.assertRaisesRegex(MODULE.ContractError, "candidate_digest"):
            MODULE.validate(payload)

    def test_authorization_and_promotion_are_rejected(self) -> None:
        payload = candidate()
        payload["authorization"] = {"status": "approved"}
        payload["promotion"] = {"state": "promoted"}
        payload["candidate_digest"] = MODULE.candidate_digest(payload)
        with self.assertRaisesRegex(MODULE.ContractError, "unknown key"):
            MODULE.validate(payload)

    def test_gate_requires_independent_evidence(self) -> None:
        payload = candidate()
        payload["evidence"][1]["independence_key"] = "task-a"
        payload["candidate_digest"] = MODULE.candidate_digest(payload)
        with self.assertRaisesRegex(MODULE.ContractError, "independent"):
            MODULE.validate(payload)

    def test_acceptance_requires_all_three_kinds(self) -> None:
        payload = candidate()
        payload["proposal"]["acceptance_cases"][2]["kind"] = "positive"
        payload["candidate_digest"] = MODULE.candidate_digest(payload)
        with self.assertRaisesRegex(MODULE.ContractError, "positive, boundary, and regression"):
            MODULE.validate(payload)

    def test_knowledge_requires_one_project(self) -> None:
        payload = candidate()
        payload["target"] = {"type": "knowledge"}
        payload["candidate_digest"] = MODULE.candidate_digest(payload)
        with self.assertRaisesRegex(MODULE.ContractError, "knowledge target"):
            MODULE.validate(payload)


if __name__ == "__main__":
    unittest.main()
