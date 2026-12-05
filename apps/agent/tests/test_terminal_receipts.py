from __future__ import annotations

from datetime import datetime, timezone
import json
import unittest

from apps.agent.terminal_receipts import project_terminal_receipts
from apps.workspace.route_envelope import ROUTED_CONTENT_PREFIX, ROUTED_CONTENT_SEPARATOR


def _input(routing: dict) -> str:
    return (
        ROUTED_CONTENT_PREFIX
        + json.dumps(routing, ensure_ascii=False)
        + ROUTED_CONTENT_SEPARATOR
        + "visible input"
    )


class TerminalReceiptTests(unittest.TestCase):
    def test_projects_only_terminal_direct_workbench_requests(self) -> None:
        routing = {
            "decision": "direct",
            "skill": "wb-work",
            "intent_family": "work",
            "project_id": "baigong",
            "client_request_id": "request_12345678",
        }
        runs = [
            {
                "run_id": "run-1",
                "session_id": "session-1",
                "state": "completed",
                "updated_at": "2026-08-20T10:00:00+00:00",
                "request": {"input": _input(routing)},
            },
            {
                "run_id": "run-2",
                "state": "running",
                "updated_at": "2026-08-20T11:00:00+00:00",
                "request": {
                    "input": _input(
                        {**routing, "client_request_id": "request_running1"}
                    )
                },
            },
            {
                "run_id": "run-3",
                "state": "completed",
                "updated_at": "2026-08-20T12:00:00+00:00",
                "request": {"input": "plain input"},
            },
        ]

        result = project_terminal_receipts(
            runs,
            days=30,
            project_id="baigong",
            now=datetime(2026, 8, 21, tzinfo=timezone.utc),
        )

        self.assertEqual(result["eligible_terminal_count"], 1)
        self.assertEqual(result["receipts"][0]["client_request_id"], "request_12345678")
        self.assertEqual(result["receipts"][0]["skill"], "wb-work")
        self.assertNotIn("input", result["receipts"][0])

    def test_retry_receipts_are_deduplicated_by_client_request(self) -> None:
        routing = {
            "decision": "direct",
            "skill": "wb-repo",
            "project_id": "baigong",
            "client_request_id": "request_abcdefgh",
        }
        runs = [
            {
                "run_id": "run-old",
                "state": "failed",
                "updated_at": "2026-08-20T10:00:00+00:00",
                "request": {"input": _input(routing)},
            },
            {
                "run_id": "run-new",
                "state": "completed",
                "updated_at": "2026-08-20T11:00:00+00:00",
                "request": {"input": _input(routing)},
            },
        ]

        result = project_terminal_receipts(
            runs,
            days=30,
            now=datetime(2026, 8, 21, tzinfo=timezone.utc),
        )

        self.assertEqual(result["eligible_terminal_count"], 1)
        self.assertEqual(result["receipts"][0]["run_id"], "run-new")
