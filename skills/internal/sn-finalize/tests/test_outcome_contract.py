from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_ROOT / "scripts" / "validate_outcome.py"
SPEC = importlib.util.spec_from_file_location("validate_outcome", SCRIPT)
assert SPEC and SPEC.loader
VALIDATOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATOR)


def success_outcome() -> dict:
    return {
        "schema_version": "task-outcome/v1",
        "identity": {"task_id": "task-42", "revision": 1},
        "objective": "Make the task outcome portable.",
        "scope": {"kind": "workspace", "refs": ["current-workspace"]},
        "inputs": [
            {
                "kind": "user_text",
                "summary": "The user requested a portable task outcome.",
                "redacted": True,
            }
        ],
        "status": "success",
        "summary": "The requested artifact was produced and validated.",
        "expectation": {
            "source": "explicit",
            "status": "met",
            "summary": "A portable validated artifact was requested.",
            "criteria": ["contract passes"],
        },
        "evidence": [
            {
                "id": "validation-1",
                "source": "validator",
                "maturity": "confirmed",
                "claim": "The local contract validator passed.",
                "ref": "receipts/validation.json",
            }
        ],
        "actions": [
            {
                "owner": "implementation-owner",
                "why": "The requested artifact did not exist.",
                "action": "produce artifact",
                "how": "Create the bounded artifact and run its validator.",
                "status": "completed",
                "result": "Artifact created.",
            }
        ],
        "artifacts": [
            {"type": "document", "ref": "deliverables/result.md", "status": "created"}
        ],
        "side_effects": [],
        "feedback": {
            "status": "not_requested",
            "completion": "unknown",
            "satisfaction": "unknown",
            "routing_quality": "unknown",
        },
        "recovery": {
            "state": "not_required",
            "checkpoint": "",
            "completed_steps": ["produce artifact", "validate artifact"],
            "pending_steps": [],
            "next_action": "",
            "readback_before_retry": False,
        },
        "safety": {
            "redacted": True,
            "contains_secrets": False,
            "contains_transcript": False,
        },
        "receipt": {
            "input_identity": "sha256:" + "1" * 64,
            "outcome_digest": "sha256:" + "2" * 64,
            "validation": {
                "status": "passed",
                "validator": "sn-finalize/validate-outcome-v1",
            },
            "incomplete_items": [],
            "adapter": {"status": "not_requested"},
        },
    }


class OutcomeContractTests(unittest.TestCase):
    def test_success_contract_passes(self) -> None:
        VALIDATOR.validate(success_outcome())

    def test_partial_unknown_effect_requires_readback_checkpoint(self) -> None:
        payload = success_outcome()
        payload["status"] = "partial"
        payload["expectation"]["status"] = "partial"
        payload["actions"][0].update(status="partial", failure_code="write_interrupted")
        payload["side_effects"] = [
            {
                "action": "persist outcome",
                "target": "adapter-owned-record",
                "status": "unknown",
                "idempotency_key": "task-42",
                "readback": {"status": "not_run", "summary": "Process ended before readback."},
            }
        ]
        payload["recovery"] = {
            "state": "unsafe_to_retry",
            "checkpoint": "Outcome was validated before persistence was attempted.",
            "completed_steps": ["validate outcome"],
            "pending_steps": ["read back adapter target"],
            "next_action": "Read back the target before attempting another write.",
            "readback_before_retry": True,
            "retry_identity": "task-42",
        }
        payload["receipt"]["incomplete_items"] = ["adapter readback"]
        VALIDATOR.validate(payload)

    def test_unknown_field_fails_closed(self) -> None:
        payload = success_outcome()
        payload["authorization_granted"] = True
        with self.assertRaisesRegex(VALIDATOR.ContractError, "unknown key"):
            VALIDATOR.validate(payload)

    def test_success_cannot_hide_pending_work(self) -> None:
        payload = success_outcome()
        payload["recovery"]["pending_steps"] = ["publish"]
        with self.assertRaisesRegex(VALIDATOR.ContractError, "success requires"):
            VALIDATOR.validate(payload)

    def test_success_cannot_hide_unknown_adapter_persistence(self) -> None:
        payload = success_outcome()
        payload["receipt"]["adapter"] = {
            "status": "unknown",
            "target": "adapter-owned-record",
            "readback": "unknown",
        }
        with self.assertRaisesRegex(VALIDATOR.ContractError, "success cannot contain unknown"):
            VALIDATOR.validate(payload)

    def test_agent_inference_cannot_be_confirmed(self) -> None:
        payload = success_outcome()
        payload["evidence"][0]["source"] = "agent_inference"
        with self.assertRaisesRegex(VALIDATOR.ContractError, "cannot be confirmed"):
            VALIDATOR.validate(payload)

    def test_copied_skill_runs_without_original_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            copied = temp_root / "portable-finalizer"
            shutil.copytree(SKILL_ROOT, copied)
            input_path = temp_root / "outcome.json"
            input_path.write_text(json.dumps(success_outcome()), encoding="utf-8")
            run_cwd = temp_root / "unrelated-cwd"
            run_cwd.mkdir()
            completed = subprocess.run(
                [
                    sys.executable,
                    str(copied / "scripts" / "validate_outcome.py"),
                    "--input",
                    str(input_path),
                    "--json",
                ],
                cwd=run_cwd,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
            self.assertEqual(json.loads(completed.stdout)["status"], "pass")


if __name__ == "__main__":
    unittest.main()
