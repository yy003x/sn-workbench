#!/usr/bin/env python3
"""Codex history backfill and historical TaskRecord migration tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from apps.agent.finalize import TaskHistoryStore
from apps.agent.task_history import TaskHistoryError
from apps.agent.finalize_backfill import backfill_codex_history


STEP = {
    "skill": "codex",
    "why": "用户明确要求",
    "what": "执行历史任务",
    "how": "读取输入并执行",
    "status": "completed",
    "result": "任务完成",
}


class TestFinalizeBackfill(unittest.TestCase):
    def _historical_record(self, root: Path):
        return TaskHistoryStore(root).record(
            project_id="global",
            task_id="task-20260726-230133-11111111",
            title="历史任务",
            goal="回填历史任务",
            original_inputs=["请执行历史任务"],
            steps=[STEP],
            assessment="success",
            assessment_summary="历史任务已完成",
            result_summary="历史任务已完成",
            feedback_mode="not-needed",
            feedback_reason="历史回填不追补反馈",
            tags=["historical-backfill"],
            extensions={
                "historical_backfill": {
                    "source_kind": "codex_rollout",
                    "source_fingerprint": "a" * 64,
                    "observed_at": "2026-07-03T23:06:58+08:00",
                    "migration_window": "2026-06-26..2026-07-26",
                }
            },
            evidence_source="derived",
            input_completeness="partial",
        )

    @staticmethod
    def _write_session(home: Path, *, extra_event: bool = False) -> None:
        path = (
            home
            / "sessions"
            / "2026"
            / "07"
            / "20"
            / "rollout-2026-07-20T00-31-12-session-1.jsonl"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "type": "session_meta",
                "timestamp": "2026-07-19T16:31:12.844Z",
                "payload": {
                    "id": "session-1",
                    "timestamp": "2026-07-19T16:31:12.599Z",
                    "cwd": "/Users/test/ai-workbench",
                },
            },
            {
                "type": "event_msg",
                "timestamp": "2026-07-19T16:31:13.277Z",
                "payload": {
                    "type": "user_message",
                    "message": (
                        "你是通用本地 Git 提交执行器。\n"
                        "目标仓库：/Users/test/ai-workbench\n"
                        "AGENTRUN_RESULT_FILE=/tmp/result.json\n"
                        "run_id: task-20260720-003110-d2ab22"
                    ),
                },
            },
        ]
        if extra_event:
            rows.append(
                {
                    "type": "event_msg",
                    "timestamp": "2026-07-19T16:32:17.511Z",
                    "payload": {
                        "type": "agent_message",
                        "message": "历史执行已完成。",
                    },
                }
            )
        path.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
            encoding="utf-8",
        )

    @staticmethod
    def _write_result(root: Path) -> None:
        run_id = "task-20260720-003110-d2ab22"
        path = root / "2026-07-20" / run_id / "result.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "run_id": run_id,
                    "outcome": "succeeded",
                    "summary": "已完成本地提交，未执行 push。",
                    "artifacts": [],
                    "errors": [],
                    "validation": {"commands": ["git status --short"], "passed": True},
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def test_dry_run_apply_alias_lookup_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            history_root = base / "history"
            first_home = base / ".codex"
            second_home = base / ".codex-aip"
            runs_root = base / ".sn" / "runs" / "task"
            old_write = self._historical_record(history_root)
            self._write_session(first_home)
            self._write_session(second_home, extra_event=True)
            self._write_result(runs_root)
            store = TaskHistoryStore(history_root)

            preview = backfill_codex_history(
                store,
                from_date="2026-06-26",
                to_date="2026-07-26",
                codex_homes=[first_home, second_home],
                sn_runs_root=runs_root,
                write=False,
            )

            self.assertEqual(preview["counts"], {"migrate": 1, "recover": 1, "total": 2})
            self.assertEqual(preview["duplicate_session_count"], 1)
            self.assertTrue(old_write.path.is_file())

            applied = backfill_codex_history(
                store,
                from_date="2026-06-26",
                to_date="2026-07-26",
                codex_homes=[first_home, second_home],
                sn_runs_root=runs_root,
                write=True,
            )

            self.assertEqual(applied["counts"]["total"], 2)
            self.assertFalse(old_write.path.exists())
            migrated = store.show("task-20260726-230133-11111111")
            self.assertEqual(migrated["task_id"], "task-20260703-230658-aaaaaaaa")
            self.assertEqual(migrated["created_at"], "2026-07-03T23:06:58+08:00")
            recovered = next(
                store.show(item["task_id"])
                for item in applied["actions"]
                if item["kind"] == "recover"
            )
            self.assertEqual(
                recovered["extensions"]["historical_backfill"]["source_run_id"],
                "task-20260720-003110-d2ab22",
            )
            self.assertEqual(recovered["created_at"], "2026-07-20T00:31:10+08:00")
            self.assertTrue(store.doctor()["ok"])

            repeated = backfill_codex_history(
                store,
                from_date="2026-06-26",
                to_date="2026-07-26",
                codex_homes=[first_home, second_home],
                sn_runs_root=runs_root,
                write=False,
            )
            self.assertEqual(repeated["counts"], {"migrate": 0, "recover": 0, "total": 0})

    def test_divergent_duplicate_sessions_require_explicit_merge_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            first_home = base / ".codex"
            second_home = base / ".codex-aip"
            self._write_session(first_home)
            self._write_session(second_home)
            for home, message in ((first_home, "branch-a"), (second_home, "branch-b")):
                path = next((home / "sessions").rglob("*.jsonl"))
                row = {
                    "type": "event_msg",
                    "timestamp": "2026-07-19T16:32:17.511Z",
                    "payload": {"type": "agent_message", "message": message},
                }
                path.write_text(
                    path.read_text(encoding="utf-8")
                    + json.dumps(row, ensure_ascii=False)
                    + "\n",
                    encoding="utf-8",
                )
            store = TaskHistoryStore(base / "history")
            with self.assertRaisesRegex(TaskHistoryError, "diverges across homes"):
                backfill_codex_history(
                    store,
                    from_date="2026-07-20",
                    to_date="2026-07-20",
                    codex_homes=[first_home, second_home],
                    sn_runs_root=base / "runs",
                )
            merged = backfill_codex_history(
                store,
                from_date="2026-07-20",
                to_date="2026-07-20",
                codex_homes=[first_home, second_home],
                sn_runs_root=base / "runs",
                duplicate_policy="merge-messages",
            )
            self.assertEqual("merge-messages", merged["duplicate_policy"])
            self.assertEqual(1, len(merged["warnings"]))


if __name__ == "__main__":
    unittest.main()
