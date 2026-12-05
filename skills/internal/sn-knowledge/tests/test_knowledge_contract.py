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
    "wb_knowledge_validate_contract",
    SKILL_ROOT / "scripts" / "validate_contract.py",
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64


def source(source_id: str, digest: str = DIGEST_A) -> dict:
    return {
        "contract_version": "SourceIdentity/v1",
        "source_id": source_id,
        "locator": f"file:///evidence/{source_id}.md",
        "media_type": "text/markdown",
        "content_sha256": digest,
        "revision": None,
        "observed_at": "2026-09-03T10:00:00+08:00",
    }


def request() -> dict:
    return {
        "schema_version": "wb-knowledge-request/v1",
        "request_id": "knowledge-001",
        "operation": "ingest",
        "processing_mode": "batch",
        "sources": [source("S1"), source("S2", DIGEST_B)],
        "query": None,
        "target_root": "/tmp/knowledge-target",
        "authorization_ref": "user-execution-grant-001",
        "options": {
            "deduplicate": True,
            "conflict_policy": "preserve",
            "index_kind": "text",
            "limit": None,
        },
    }


def result() -> dict:
    return {
        "schema_version": "wb-knowledge-result/v1",
        "request_id": "knowledge-001",
        "operation": "ingest",
        "processing_mode": "batch",
        "status": "success",
        "target_root": "/tmp/knowledge-target",
        "sources": [source("S1"), source("S2", DIGEST_B)],
        "items": [
            {
                "source_id": "S1",
                "status": "success",
                "artifacts": [
                    {
                        "relative_path": "sources/S1/content.md",
                        "sha256": DIGEST_A,
                        "media_type": "text/markdown",
                    }
                ],
                "error": None,
            },
            {
                "source_id": "S2",
                "status": "success",
                "artifacts": [
                    {
                        "relative_path": "sources/S2/content.md",
                        "sha256": DIGEST_B,
                        "media_type": "text/markdown",
                    }
                ],
                "error": None,
            },
        ],
        "matches": [],
        "fusion_records": [],
        "writes": [
            {
                "action": "create",
                "relative_path": "manifest.json",
                "sha256": DIGEST_C,
                "readback": "match",
            }
        ],
        "validation": [
            {"check": "manifest-hash", "status": "pass", "evidence": DIGEST_C}
        ],
        "receipt": {
            "input_digest": DIGEST_C,
            "actions": ["materialize", "package", "write", "readback"],
            "checkpoints": ["sources-identified", "target-verified"],
            "incomplete": [],
        },
        "unresolved": [],
    }


class KnowledgeContractTests(unittest.TestCase):
    def test_schemas_are_valid_json(self) -> None:
        for path in sorted((SKILL_ROOT / "schemas").glob("*.json")):
            self.assertIsInstance(json.loads(path.read_text(encoding="utf-8")), dict)

    def test_batch_request_and_result_pass(self) -> None:
        self.assertEqual(MODULE.validate_request(request())["status"], "pass")
        self.assertEqual(MODULE.validate_result(result())["status"], "pass")

    def test_write_request_requires_explicit_root_and_authorization(self) -> None:
        payload = request()
        payload["target_root"] = "relative/knowledge"
        payload["authorization_ref"] = None
        checked = MODULE.validate_request(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("explicit absolute" in item for item in checked["errors"]))
        self.assertTrue(any("authorization_ref" in item for item in checked["errors"]))

    def test_unknown_contract_field_fails_closed(self) -> None:
        payload = request()
        payload["force_write"] = True
        checked = MODULE.validate_request(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("unknown field" in item for item in checked["errors"]))

    def test_result_rejects_target_escape_and_missing_readback(self) -> None:
        payload = result()
        payload["writes"][0]["relative_path"] = "../outside.md"
        payload["writes"][0]["readback"] = "mismatch"
        checked = MODULE.validate_result(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("target_root" in item for item in checked["errors"]))
        self.assertTrue(any("matching readback" in item for item in checked["errors"]))

    def test_fusion_requires_known_sources_and_provenance(self) -> None:
        payload = result()
        payload["operation"] = "read"
        payload["processing_mode"] = "fusion"
        payload["writes"] = []
        payload["fusion_records"] = [
            {
                "record_id": "F1",
                "source_ids": ["S1", "S9"],
                "statement": "Conflicting values remain unresolved.",
                "provenance": [],
                "conflict_status": "conflicting",
            }
        ]
        checked = MODULE.validate_result(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("unknown source" in item for item in checked["errors"]))
        self.assertTrue(any("provenance" in item for item in checked["errors"]))

    def test_validator_runs_from_copied_skill_and_foreign_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            copied = sandbox / "copied-skill"
            foreign = sandbox / "foreign-project"
            shutil.copytree(SKILL_ROOT, copied)
            foreign.mkdir()
            request_path = sandbox / "request.json"
            request_path.write_text(json.dumps(request()), encoding="utf-8")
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

    def test_training_knowledge_handoff_plan_and_receipt_pass(self) -> None:
        binding = {
            "candidate_id": "lc-20260905-abcdef12",
            "revision": 1,
            "candidate_digest": DIGEST_A,
        }
        knowledge_request = request()
        knowledge_request["target_root"] = "/repo/baigong/knowledge"
        plan = {
            "schema_version": "KnowledgeChangePlan/v1",
            "candidate": binding,
            "project_id": "baigong",
            "knowledge_request": knowledge_request,
            "target_refs": ["baigong/knowledge/manifest.json"],
            "validation_refs": ["positive", "boundary", "regression"],
            "preview_sha256": DIGEST_B,
        }
        receipt = {
            "schema_version": "KnowledgeChangeReceipt/v1",
            "candidate": binding,
            "project_id": "baigong",
            "status": "success",
            "knowledge_result_ref": "outputs/baigong/knowledge/result.json",
            "knowledge_result_digest": DIGEST_C,
            "target_results": [{
                "ref": "baigong/knowledge/manifest.json",
                "before_sha256": None,
                "after_sha256": DIGEST_B,
                "changed": True,
                "readback": True,
            }],
            "index_readback": True,
            "errors": [],
        }

        self.assertEqual(MODULE.validate_knowledge_plan(plan)["status"], "pass")
        self.assertEqual(MODULE.validate_knowledge_receipt(receipt)["status"], "pass")


if __name__ == "__main__":
    unittest.main()
