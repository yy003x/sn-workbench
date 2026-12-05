from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "wb_work_validate_progress",
    ROOT / "scripts" / "validate_progress.py",
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def progress() -> dict:
    return {
        "schema_version": "wb-work-progress/v1",
        "plan_digest": "sha256:" + "a" * 64,
        "status": "success",
        "tasks": [
            {
                "task_id": "T1",
                "status": "completed",
                "dependencies": [],
                "changed_paths": ["src/main.py"],
                "validation": [{"command": "python -m unittest", "status": "pass"}],
                "blockers": [],
            },
            {
                "task_id": "T2",
                "status": "completed",
                "dependencies": ["T1"],
                "changed_paths": ["tests/test_main.py"],
                "validation": [{"command": "python -m unittest", "status": "pass"}],
                "blockers": [],
            },
        ],
    }


class ExecutionProgressTests(unittest.TestCase):
    def test_valid_progress_passes(self) -> None:
        self.assertEqual(MODULE.validate(progress())["status"], "pass")

    def test_completed_task_requires_validation(self) -> None:
        payload = progress()
        payload["tasks"][0]["validation"] = []
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("passing validation" in item for item in checked["errors"]))

    def test_path_escape_is_rejected(self) -> None:
        payload = progress()
        payload["tasks"][0]["changed_paths"] = ["../outside"]
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("target root" in item for item in checked["errors"]))

    def test_failed_dependency_blocks_started_downstream_task(self) -> None:
        payload = progress()
        payload["status"] = "partial"
        payload["tasks"][0]["status"] = "failed"
        payload["tasks"][0]["blockers"] = ["test failed"]
        payload["tasks"][1]["status"] = "running"
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("before dependencies" in item for item in checked["errors"]))


if __name__ == "__main__":
    unittest.main()
