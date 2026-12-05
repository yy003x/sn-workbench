from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "wb_lifecycle_validate_contract",
    SKILL_ROOT / "scripts" / "validate_contract.py",
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64


def make_roots(base: Path) -> list[dict]:
    definitions = [
        ("source", "source", ["inventory", "preview", "archive", "restore", "doctor"]),
        ("archive", "archive", ["inventory", "preview", "archive", "restore", "doctor"]),
        ("quarantine", "quarantine", ["inventory", "preview", "restore", "doctor", "cleanup"]),
        ("state", "state", ["inventory", "preview", "doctor", "state_write"]),
    ]
    roots = []
    for root_id, role, actions in definitions:
        path = base / root_id
        path.mkdir(parents=True, exist_ok=True)
        roots.append(
            {
                "root_id": root_id,
                "path": str(path),
                "role": role,
                "owner": f"owner:{root_id}",
                "allowed_actions": actions,
            }
        )
    return roots


def request(base: Path) -> dict:
    return {
        "schema_version": "wb-lifecycle-request/v1",
        "transaction_id": "lifecycle-001",
        "operation": "archive",
        "registered_roots": make_roots(base),
        "selection": {
            "root_ids": ["source"],
            "relative_paths": ["completed/run-001"],
            "archive_id": None,
            "period": "2026-09",
        },
        "plan_digest": DIGEST_C,
        "authorization_ref": "user-execution-grant-001",
        "options": {
            "archive_format": "tar.gz",
            "source_disposition": "quarantine",
            "max_entries": 10000,
            "restore_test": True,
            "follow_symlinks": False,
        },
    }


def archive_receipt() -> dict:
    return {
        "schema_version": "wb-lifecycle-receipt/v1",
        "transaction_id": "lifecycle-001",
        "operation": "archive",
        "status": "success",
        "registry_digest": DIGEST_B,
        "plan_digest": DIGEST_C,
        "targets": [
            {
                "root_id": "source",
                "relative_path": "completed/run-001",
                "action": "archive",
                "outcome": "applied",
                "before": {"entries": 3, "size_bytes": 120, "sha256": DIGEST_A},
                "after": None,
                "archive_id": "A1",
                "error": None,
            }
        ],
        "archives": [
            {
                "archive_id": "A1",
                "archive_root_id": "archive",
                "relative_path": "2026-09/A1/archive.tar.gz",
                "manifest_sha256": DIGEST_B,
                "payload_sha256": DIGEST_C,
                "health": "healthy",
                "restore_test": {
                    "status": "passed",
                    "restored_sha256": DIGEST_A,
                    "error": None,
                },
                "reconcile": {
                    "status": "matched",
                    "observed_sha256": DIGEST_C,
                    "action": None,
                    "error": None,
                },
            }
        ],
        "validation": [
            {"check": "checksum", "status": "pass", "evidence": DIGEST_C},
            {"check": "manifest", "status": "pass", "evidence": DIGEST_B},
            {"check": "archive-readback", "status": "pass", "evidence": "matched"},
        ],
        "checkpoints": ["archive-published", "archive-readback"],
        "unresolved": [],
    }


class LifecycleContractTests(unittest.TestCase):
    def test_schemas_are_valid_json(self) -> None:
        for path in sorted((SKILL_ROOT / "schemas").glob("*.json")):
            self.assertIsInstance(json.loads(path.read_text(encoding="utf-8")), dict)

    def test_archive_request_and_receipt_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                MODULE.validate_request(request(Path(directory)))["status"],
                "pass",
            )
        self.assertEqual(MODULE.validate_receipt(archive_receipt())["status"], "pass")

    def test_registry_rejects_overlap_and_unregistered_selection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            payload = request(base)
            payload["registered_roots"][1]["path"] = str(base / "source" / "nested")
            payload["selection"]["root_ids"].append("unknown")
            checked = MODULE.validate_request(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("overlap" in item for item in checked["errors"]))
        self.assertTrue(any("unregistered" in item for item in checked["errors"]))

    def test_write_request_requires_plan_authorization_and_exact_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            payload = request(Path(directory))
            payload["plan_digest"] = None
            payload["authorization_ref"] = None
            payload["selection"]["relative_paths"] = ["../outside"]
            checked = MODULE.validate_request(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("plan_digest" in item for item in checked["errors"]))
        self.assertTrue(any("authorization_ref" in item for item in checked["errors"]))
        self.assertTrue(any("registered root" in item for item in checked["errors"]))

    def test_healthy_archive_requires_checksum_and_restore_consistency(self) -> None:
        payload = archive_receipt()
        payload["archives"][0]["manifest_sha256"] = None
        payload["archives"][0]["restore_test"]["restored_sha256"] = DIGEST_B
        checked = MODULE.validate_receipt(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("healthy archive" in item for item in checked["errors"]))
        self.assertTrue(any("differs from source snapshot" in item for item in checked["errors"]))

    def test_cleanup_requires_restore_test_reconcile_and_named_checks(self) -> None:
        payload = archive_receipt()
        payload["operation"] = "cleanup"
        payload["targets"][0]["root_id"] = "quarantine"
        payload["targets"][0]["action"] = "cleanup"
        payload["archives"][0]["restore_test"] = {
            "status": "not_run",
            "restored_sha256": None,
            "error": None,
        }
        payload["archives"][0]["reconcile"] = {
            "status": "not_run",
            "observed_sha256": None,
            "action": None,
            "error": None,
        }
        checked = MODULE.validate_receipt(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("cleanup success missing" in item for item in checked["errors"]))
        self.assertTrue(any("passed restore-test" in item for item in checked["errors"]))
        self.assertTrue(any("matched reconcile" in item for item in checked["errors"]))

    def test_unknown_contract_field_fails_closed(self) -> None:
        payload = archive_receipt()
        payload["delete_anyway"] = True
        checked = MODULE.validate_receipt(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("unknown field" in item for item in checked["errors"]))

    def test_validator_runs_from_copied_skill_and_foreign_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            copied = sandbox / "copied-skill"
            foreign = sandbox / "foreign-project"
            roots_base = sandbox / "registered"
            shutil.copytree(SKILL_ROOT, copied)
            foreign.mkdir()
            request_path = sandbox / "request.json"
            request_path.write_text(json.dumps(request(roots_base)), encoding="utf-8")
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(sandbox / "home"),
                "PYTHONPATH": "",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            completed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(copied / "scripts" / "validate_contract.py"),
                    str(request_path),
                    "--kind",
                    "request",
                    "--json",
                ],
                cwd=foreign,
                env=env,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["status"], "pass")


if __name__ == "__main__":
    unittest.main()
