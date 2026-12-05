from __future__ import annotations

from datetime import datetime
import subprocess
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from apps.agent.session_history import (
    CodexAppServerClient,
    collect_session_digests,
    digest_thread,
)


TZ = ZoneInfo("Asia/Shanghai")


def thread(*, status: str = "notLoaded") -> dict:
    return {
        "id": "01990000-0000-7000-8000-000000000001",
        "projectId": "baigong",
        "name": "每周治理",
        "preview": "分析本周记录",
        "createdAt": 1788523200,
        "updatedAt": 1788526800,
        "status": {"type": status},
        "turns": [
            {
                "id": "turn-1",
                "status": "completed",
                "items": [
                    {"id": "u1", "type": "userMessage", "content": [{"type": "text", "text": "请用 sn-learning 分析 password=fixture-secret-value"}]},
                    {
                        "id": "a1",
                        "type": "agentMessage",
                        "text": (
                            "已生成候选，并调用 sn-training。详情 https://example.test/private "
                            "联系 owner@example.test 或 13800138000。"
                        ),
                    },
                    {"id": "t1", "type": "dynamicToolCall", "name": "exec_command"},
                ],
            }
        ],
    }


class FakeClient:
    def __init__(self) -> None:
        self.archived = False

    def list_threads(self, *, archived: bool):
        if archived:
            return [thread()] if self.archived else []
        return [] if self.archived else [thread()]

    def read_thread(self, _thread_id: str):
        return thread()

    def archived_readback(self, _thread_id: str) -> bool:
        return self.archived


class SessionHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        # Archive transport fixtures are isolated from the production grant store.
        gate = patch("apps.agent.session_history.owner_write_grant")
        self.gate = gate.start()
        self.addCleanup(gate.stop)

    def test_digest_is_redacted_and_does_not_persist_messages(self) -> None:
        value = digest_thread(thread(), cycle_id="2026-08-29--2026-09-05", archived=False)
        self.assertNotIn("fixture-secret-value", str(value))
        self.assertNotIn("https://", str(value))
        self.assertNotIn("owner@example.test", str(value))
        self.assertNotIn("13800138000", str(value))
        self.assertFalse(value["contains_raw_transcript"])
        self.assertNotIn("messages", value)
        self.assertIn("sn-training", value["skill_ids"])
        self.assertLessEqual(len(value["summary"]), 1200)

    def test_public_reader_uses_bounded_paginated_turns(self) -> None:
        client = CodexAppServerClient.__new__(CodexAppServerClient)
        calls = []

        def request(method, params):
            calls.append((method, params))
            if method == "thread/read":
                return {"thread": {**thread(), "turns": []}}
            return {"data": thread()["turns"], "nextCursor": "ignored"}

        client._request = request
        value = client.read_thread(thread()["id"])

        self.assertEqual(1, len(value["turns"]))
        self.assertEqual(False, calls[0][1]["includeTurns"])
        self.assertEqual("thread/turns/list", calls[1][0])
        self.assertEqual(12, calls[1][1]["limit"])
        self.assertEqual("full", calls[1][1]["itemsView"])

    def test_closed_thread_archive_requires_readback(self) -> None:
        client = FakeClient()

        def archive(*_args, **_kwargs):
            client.archived = True
            return subprocess.CompletedProcess([], 0, "", "")

        result = collect_session_digests(
            cycle_id="2026-08-29--2026-09-05",
            start=datetime.fromtimestamp(1788520000, tz=TZ),
            end=datetime.fromtimestamp(1788530000, tz=TZ),
            allow_archive=True,
            client=client,
            archive_runner=archive,
        )
        self.assertEqual([], result["errors"])
        self.assertTrue(result["archive_receipts"][0]["readback"])
        self.assertIn("archived=true", result["entries"][0]["archive_ref"])

    def test_active_thread_is_never_archived(self) -> None:
        active = thread(status="active")

        class ActiveClient(FakeClient):
            def list_threads(self, *, archived: bool):
                return [] if archived else [active]

            def read_thread(self, _thread_id: str):
                return active

        called = False

        def archive(*_args, **_kwargs):
            nonlocal called
            called = True
            return subprocess.CompletedProcess([], 0, "", "")

        result = collect_session_digests(
            cycle_id="cycle",
            start=datetime.fromtimestamp(1788520000, tz=TZ),
            end=datetime.fromtimestamp(1788530000, tz=TZ),
            allow_archive=True,
            client=ActiveClient(),
            archive_runner=archive,
        )
        self.assertFalse(called)
        self.assertEqual("", result["entries"][0]["archive_ref"])

    def test_archive_readback_failure_keeps_digest(self) -> None:
        client = FakeClient()

        def archive(*_args, **_kwargs):
            return subprocess.CompletedProcess([], 0, "", "")

        result = collect_session_digests(
            cycle_id="2026-08-29--2026-09-05",
            start=datetime.fromtimestamp(1788520000, tz=TZ),
            end=datetime.fromtimestamp(1788530000, tz=TZ),
            allow_archive=True,
            client=client,
            archive_runner=archive,
        )
        self.assertEqual(1, len(result["errors"]))
        self.assertIn("readback_failed", result["errors"][0])
        self.assertEqual("failed", result["archive_receipts"][0]["status"])
        self.assertEqual(1, len(result["entries"]))
        self.assertEqual("notLoaded", result["entries"][0]["source_status"])

    def test_retry_does_not_archive_already_confirmed_sessions(self) -> None:
        client = FakeClient()
        client.archived = True
        with patch("subprocess.run") as archive:
            result = collect_session_digests(
                cycle_id="cycle", start=datetime.fromtimestamp(1788520000, tz=TZ),
                end=datetime.fromtimestamp(1788530000, tz=TZ), allow_archive=True,
                client=client, archive_runner=archive,
            )
            archive.assert_not_called()
        self.assertEqual([], result["errors"])
        self.assertIn("archived=true", result["entries"][0]["archive_ref"])

    def test_missing_grant_stops_archive_before_subprocess(self) -> None:
        from apps.workspace.execution_grant import ExecutionGrantError
        self.gate.side_effect = ExecutionGrantError("missing intent")
        with patch("subprocess.run") as archive:
            result = collect_session_digests(
                cycle_id="cycle", start=datetime.fromtimestamp(1788520000, tz=TZ),
                end=datetime.fromtimestamp(1788530000, tz=TZ), allow_archive=True,
                client=FakeClient(), archive_runner=archive,
            )
            archive.assert_not_called()
        self.assertEqual(1, len(result["errors"]))


if __name__ == "__main__":
    unittest.main()
