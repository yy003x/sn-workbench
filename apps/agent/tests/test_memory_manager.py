from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from apps.agent.memory_manager import _candidate_request, _apply_request, sync_index, MemoryManagerError
from apps.workspace.execution_grant import ExecutionGrantError


class MemoryManagerTest(unittest.TestCase):
    def test_missing_grant_blocks_memory_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {"WB_EXECUTION_INTENT_REF": ""}):
            root = Path(directory) / "memory"
            with patch("apps.agent.memory_manager.memory_root", return_value=root):
                with self.assertRaises(ExecutionGrantError):
                    _apply_request({"schema_version": "wb-memory-request/v1", "operation": "sync_session_index", "entries": []},
                                   project_id=None, allow_write=True)
            self.assertFalse(root.exists())

    def test_failed_archive_receipt_blocks_index_even_when_errors_are_empty(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "index.json"
            source.write_text(json.dumps({"schema_version": "SessionDigestIndex/v1", "cycle_id": "test", "window": {},
                                          "entries": [], "errors": [], "archive_receipts": [
                                              {"status": "failed", "returncode": 0, "readback": False}]}))
            with patch("apps.agent.memory_manager._apply_request") as apply:
                with self.assertRaisesRegex(MemoryManagerError, "failed archive receipts"):
                    sync_index(source, project_id=None, allow_write=True)
                apply.assert_not_called()
    def test_candidate_becomes_compact_memory_request(self) -> None:
        candidate = {
            "candidate_id": "lc-20260904-abcdef12",
            "candidate_digest": "sha256:" + "a" * 64,
            "target": {"type": "memory"},
            "signals": ["stable_preference"],
            "topic_key": "current-facts-first",
            "scope": {"kind": "repo", "project_ids": []},
            "evidence": [{"ref": "history/tasks/global/task.json"}],
            "proposal": {"desired_behavior": "先回读当前事实。"},
            "lifecycle": {"status": "in_training"},
        }
        request = _candidate_request(candidate)
        self.assertEqual("upsert_memory", request["operation"])
        self.assertEqual("preference", request["entry"]["kind"])
        self.assertNotIn("transcript", request["entry"])

    def test_candidate_must_be_frozen_by_training(self) -> None:
        candidate = {
            "candidate_id": "lc-20260904-abcdef12",
            "candidate_digest": "sha256:" + "a" * 64,
            "target": {"type": "memory"},
            "signals": ["stable_method"],
            "topic_key": "method",
            "scope": {"kind": "repo", "project_ids": []},
            "evidence": [{"ref": "history/tasks/global/task.json"}],
            "proposal": {"desired_behavior": "保持方法。"},
            "lifecycle": {"status": "ready_for_training"},
        }
        with self.assertRaisesRegex(ValueError, "frozen"):
            _candidate_request(candidate)


if __name__ == "__main__":
    unittest.main()
