from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "memory.py"
SPEC = importlib.util.spec_from_file_location("wb_memory_script", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class MemoryTest(unittest.TestCase):
    def test_preview_apply_and_idempotent_readback(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "memory"
            request = {
                "schema_version": "wb-memory-request/v1",
                "operation": "upsert_memory",
                "entry": {
                    "entry_id": "lc-20260904-abcdef12",
                    "kind": "method",
                    "title": "按事实回读",
                    "summary": "先检查当前事实，再形成长期结论。",
                    "scope": {"kind": "repo", "project_ids": []},
                    "evidence_refs": ["task-20260904-120000-abcdef12"],
                    "source_digest": "sha256:" + "a" * 64,
                },
            }
            preview, _, _ = MODULE.build_preview(root, request)
            result = MODULE.apply(root, request, expected_preview_sha256=preview["preview_sha256"], allow_write=True)
            self.assertEqual("success", result["status"])
            self.assertTrue(result["readback"])
            second, _, _ = MODULE.build_preview(root, request)
            self.assertFalse(second["changed"])

    def test_session_index_merges_by_entry_id(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "memory"
            entry = {
                "entry_id": "task-20260904-120000-abcdef12",
                "cycle_id": "2026-08-29--2026-09-05",
                "task_id": "task-20260904-120000-abcdef12",
                "project_ids": ["baigong"],
                "topic": "周度治理",
                "summary": "完成周度治理设计。",
                "skill_ids": ["wb-plan"],
                "artifact_refs": ["artifact:schedule-policy"],
                "source_ref": "task-record:task-20260904-120000-abcdef12",
                "source_digest": "sha256:" + "b" * 64,
                "finalized_at": "2026-09-04T12:00:00+08:00",
            }
            request = {"schema_version": "wb-memory-request/v1", "operation": "sync_session_index", "entries": [entry]}
            preview, _, _ = MODULE.build_preview(root, request)
            MODULE.apply(root, request, expected_preview_sha256=preview["preview_sha256"], allow_write=True)
            preview2, _, _ = MODULE.build_preview(root, request)
            MODULE.apply(root, request, expected_preview_sha256=preview2["preview_sha256"], allow_write=True)
            payload = json.loads((root / "index" / "session-history.json").read_text())
            self.assertEqual(1, len(payload["entries"]))

    def test_raw_transcript_is_rejected(self) -> None:
        request = {"schema_version": "wb-memory-request/v1", "operation": "sync_session_index", "entries": [], "transcript": "secret"}
        with self.assertRaises(MODULE.MemoryError):
            MODULE.validate_request(request)


if __name__ == "__main__":
    unittest.main()
