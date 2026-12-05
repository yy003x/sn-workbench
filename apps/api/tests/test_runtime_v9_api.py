"""Product contract regressions; all Runtime I/O is a deterministic fixture."""
import asyncio
import json
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from apps.api import main, workbench, projects
from apps.api.runtime_events import project_stream
from apps.api.tests.runtime_fixture import ProjectWorkbenchFixture
from apps.workspace.sn_cli import SnCLIError


def record(number=1, project="global", **changes):
    value = {
        "run_id": f"run-{number:06d}", "session_id": f"session-{number % 3}", "state": "completed",
        "created_at": "2026-09-08T00:00:00Z", "settled_sequence": 9007199254740993,
        "request": {"kind": "session", "profile_id": "api-cx", "task_id": project,
                    "session_id": f"session-{number % 3}", "input": "fixture"},
    }
    value.update(changes)
    return value


class RuntimeV9ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_project_pagination_uses_correlation_and_preserves_tie_order(self):
        records = [record(i) for i in range(705, 0, -1)]
        queries = []
        def runs(**query):
            queries.append(query)
            self.assertEqual(query["task_id"], "global")
            cursor = query["before_run_id"]
            start = next((i + 1 for i, item in enumerate(records) if item["run_id"] == cursor), 0)
            return records[start:start + query["limit"]]
        with patch.object(workbench.HISTORY_RUNTIME, "list_runs", side_effect=runs):
            cursor, found = "", []
            while True:
                response = self.client.get("/api/runtime/runs", params={"project": "global", "limit": 37, "before_run_id": cursor})
                self.assertEqual(response.status_code, 200, response.text)
                payload = response.json()
                found.extend(item["run_id"] for item in payload["runs"])
                cursor = payload["next_cursor"]
                if not cursor:
                    break
        self.assertEqual(found, [item["run_id"] for item in records])
        self.assertGreater(len(queries), 1)

    def test_sparse_workspace_scan_does_not_skip_prefetched_rows(self):
        cwd = str(projects.project_scope.ROOT)
        rows = [record(i, project="") for i in range(1200)]
        for i in (3, 5, 7, 1107):
            rows[i]["request"]["labels"] = {"workbench_workspace_cwd": cwd}
        def runs(**query):
            cursor = query["before_run_id"]
            start = int(cursor.split("-")[1]) + 1 if cursor else 0
            return rows[start:start + query["limit"]]
        with patch.object(workbench.HISTORY_RUNTIME, "list_runs", side_effect=runs):
            first = workbench.list_runtime_runs("sinan", limit=2)
            self.assertEqual(first["next_cursor"], "run-000005")
            second = workbench.list_runtime_runs("sinan", limit=2, before_run_id=first["next_cursor"])
            self.assertEqual([item["run_id"] for item in second["runs"]], ["run-000007"])
            empty = workbench.list_runtime_runs("sinan", limit=2, before_run_id="run-000007")
            self.assertEqual(empty["runs"], [])
            self.assertIsNotNone(empty["next_cursor"])
            last = workbench.list_runtime_runs("sinan", limit=2, before_run_id=empty["next_cursor"])
            self.assertEqual([item["run_id"] for item in last["runs"]], ["run-001107"])

    def test_scope_conflicts_and_upstream_errors_have_typed_status(self):
        self.enterContext(ProjectWorkbenchFixture())
        response = self.client.get("/api/runtime/runs", params={"project": "sample",
            "workspace_cwd": str(projects.project_scope.ROOT / "global")})
        self.assertEqual(response.status_code, 400)
        for status in (404, 409, 503, 502, 504):
            with self.subTest(status=status), patch.object(workbench.HISTORY_RUNTIME, "list_runs",
                    side_effect=SnCLIError("token=fixture-secret", code="fixture_failure", status=status)):
                response = self.client.get("/api/runtime/runs?project=global")
                self.assertEqual(response.status_code, status)
                self.assertEqual(set(response.json()["detail"]), {"code", "message", "retryable"})
                self.assertNotIn("fixture-secret", response.text)

    def test_scope_checked_for_detail_events_and_cancel_and_no_native_cancel(self):
        self.enterContext(ProjectWorkbenchFixture())
        for suffix, method in (("", "get"), ("/events", "get"), ("/stop", "post")):
            with self.subTest(suffix=suffix), patch.object(workbench.HISTORY_RUNTIME, "get_run", return_value=record()), \
                    patch.object(workbench.HISTORY_RUNTIME, "cancel_run") as cancel:
                response = getattr(self.client, method)(f"/api/runtime/runs/run-000001{suffix}?project=sample")
                self.assertEqual(response.status_code, 404)
                cancel.assert_not_called()
        native = record(state="running")
        native["request"]["kind"] = "native_tui"
        with patch.object(workbench.HISTORY_RUNTIME, "get_run", return_value=native), patch.object(workbench.HISTORY_RUNTIME, "cancel_run") as cancel:
            self.assertEqual(self.client.post("/api/runtime/runs/run-000001/stop?project=global").status_code, 409)
            cancel.assert_not_called()

    def test_events_cursor_priority_validation_and_public_allowlist(self):
        with patch.object(workbench.HISTORY_RUNTIME, "get_run", return_value=record()), patch.object(workbench.HISTORY_RUNTIME,
                "run_events", return_value=[{"sequence": 9007199254740993, "type": "run.settled", "state": "completed",
                                           "data": {"token": "fixture-secret"}, "request": "private"}]) as events:
            for query, header, cursor in (("", "9007199254740993", 9007199254740993), ("?after_seq=0", "9", 0), ("", None, 0)):
                url = "/api/runtime/runs/run-000001/events" + query
                url += "&project=global" if query else "?project=global"
                response = self.client.get(url, headers={"Last-Event-ID": header} if header is not None else {})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(events.call_args.kwargs["after_seq"], cursor)
                self.assertEqual(response.json()["events"][0]["sequence"], "9007199254740993")
                self.assertNotIn("fixture-secret", response.text)
                self.assertNotIn("private", response.text)
            for query in ("after_seq=", "after_seq=-1", "after_seq=18446744073709551616", "after_seq=0&after_seq=1"):
                response = self.client.get("/api/runtime/runs/run-000001/events?project=global&" + query)
                self.assertIn(response.status_code, (400, 422))
            response = self.client.get("/api/runtime/runs/run-000001/events?project=global",
                                       headers=[("Last-Event-ID", "1"), ("Last-Event-ID", "2")])
            self.assertEqual(response.status_code, 400)

    def test_dedup_query_exhaustion_or_failure_does_not_mean_absent(self):
        rows = [record(i) for i in range(650)]
        for row in rows:
            row["session_id"] = "session-1"
        rows[-1]["request"]["labels"] = {"client_request_id": "request-1234"}
        pages = [rows[i:i + 100] for i in range(0, len(rows), 100)]
        with patch.object(workbench.HISTORY_RUNTIME, "list_runs", side_effect=pages):
            match = workbench._matching_request_run(session_id="session-1", request_id="request-1234", content="fixture", project_id="global")
            self.assertEqual(match["run_id"], rows[-1]["run_id"])
        with patch.object(workbench.HISTORY_RUNTIME, "list_runs", return_value=[rows[-1]]):
            for project, content in (("sample", "fixture"), ("global", "changed")):
                with self.assertRaises(SnCLIError) as caught:
                    workbench._matching_request_run(session_id="session-1", request_id="request-1234", content=content, project_id=project)
                self.assertEqual(caught.exception.status, 409)
        with patch.object(workbench.HISTORY_RUNTIME, "list_runs", side_effect=SnCLIError("query failed")):
            with self.assertRaises(SnCLIError):
                workbench._matching_request_run(session_id="session-1", request_id="request-1234", content="fixture", project_id="global")

    def test_lost_submit_lookup_is_read_only_and_preserves_unknown(self):
        row = record()
        row["request"]["labels"] = {"client_request_id": "request-lookup"}
        with patch.object(workbench, "_scoped_session_view"), patch.object(workbench.HISTORY_RUNTIME, "list_runs", return_value=[row]), \
                patch.object(workbench.HISTORY_RUNTIME, "get_run", return_value=row), patch.object(workbench.HISTORY_RUNTIME, "submit_turn") as submit:
            response = self.client.get("/api/chat/sessions/session-1/requests/request-lookup?project=global")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["run_id"], row["run_id"])
            self.assertEqual(self.client.get("/api/chat/sessions/session-1/requests/absent?project=global").status_code, 404)
            submit.assert_not_called()
        with patch.object(workbench, "_scoped_session_view"), patch.object(workbench.HISTORY_RUNTIME, "list_runs",
                side_effect=SnCLIError("query failed", code="query_incomplete", status=503)):
            self.assertEqual(self.client.get("/api/chat/sessions/session-1/requests/request-lookup?project=global").status_code, 503)

    def test_native_session_does_not_submit_managed_turn(self):
        with patch.object(workbench, "_scoped_session_view", return_value=({"session": {"interface": "native_tui"}}, {})), \
                patch.object(workbench.HISTORY_RUNTIME, "submit_turn") as submit:
            response = self.client.post("/api/chat/sessions/session-1/messages", json={"content": "fixture"})
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["detail"]["code"], "action_unsupported")
            submit.assert_not_called()

    def test_openapi_contains_core_response_and_error_contracts(self):
        schema = main.app.openapi()
        for name in ("RunList", "RuntimeRun", "SessionDetail", "ErrorResponse", "WorkspaceView"):
            self.assertIn(name, schema["components"]["schemas"])
        response = self.client.post("/api/chat/sessions", json={"raw_provider_payload": "fixture-secret"})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn("fixture-secret", response.text)


class StreamProjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_settlement_and_owned_close(self):
        closed = []
        async def source():
            try:
                for line in (": heartbeat", "", "id: 9007199254740993", "event: run.settled",
                             'data: {"sequence":9007199254740993,"type":"run.settled","data":{"secret":"fixture"}}', "",
                             "id: 9007199254740994", 'data: {"sequence":9007199254740994,"type":"turn.started"}', ""):
                    yield line
            finally:
                closed.append(True)
        chunks = [part async for part in project_stream(source(), run_id="run-1", close_on_settled=True)]
        self.assertEqual(chunks[0], b": keepalive\n\n")
        self.assertNotIn(b"id:", chunks[0])
        self.assertIn(b"id: 9007199254740993", chunks[1])
        self.assertNotIn(b"secret", b"".join(chunks))
        self.assertNotIn(b"9007199254740994", b"".join(chunks))
        self.assertEqual(closed, [True])
        chunks = [part async for part in project_stream(source(), session_id="session-1")]
        self.assertIn(b"9007199254740994", b"".join(chunks))

    async def test_cancellation_closes_waiting_upstream_without_cancelling_run(self):
        closed = asyncio.Event()
        started = asyncio.Event()
        async def source():
            try:
                started.set()
                await asyncio.Event().wait()
                yield ""
            finally:
                closed.set()
        stream = project_stream(source())
        task = asyncio.create_task(anext(stream))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(closed.wait(), 1)
