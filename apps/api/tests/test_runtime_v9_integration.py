"""Real process integration. Set explicit SN_CLI_BIN; never auto-installs Runtime."""
import asyncio
import json
import os
import unittest
from fastapi.testclient import TestClient

from apps.api import main, workbench
from apps.api.tests.runtime_fixture import RealRuntimeFixture


@unittest.skipUnless(os.environ.get("SN_CLI_BIN"), "explicit isolated SN_CLI_BIN required")
class RuntimeV9IntegrationTests(unittest.TestCase):
    def test_real_api_failed_cancelled_and_public_settlement_events(self):
        import time
        with RealRuntimeFixture(os.environ["SN_CLI_BIN"]) as fixture, TestClient(main.app) as http:
            fixture.provider.mode = "failed"
            failed = http.post("/api/runtime/runs", json={"project": "global", "profile": "api-cx", "prompt": "fixture API failure"})
            self.assertEqual(failed.status_code, 200, failed.text)
            failed_id = failed.json()["run_id"]
            fixture.settle(failed_id, "failed")

            fixture.provider.mode = "hold"
            request_count = len(fixture.provider.requests)
            held = http.post("/api/runtime/runs", json={"project": "sample", "profile": "api-cx", "prompt": "fixture API cancellation"})
            self.assertEqual(held.status_code, 200, held.text)
            held_id = held.json()["run_id"]
            deadline = time.monotonic() + 5
            while len(fixture.provider.requests) == request_count and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertGreater(len(fixture.provider.requests), request_count)
            self.assertEqual(fixture.client.get_run(held_id)["state"], "running")
            stopped = http.post(f"/api/runtime/runs/{held_id}/stop", params={"project": "sample"})
            self.assertEqual(stopped.status_code, 200, stopped.text)
            fixture.settle(held_id, "cancelled")
            fixture.provider.release.set()
            for run_id, project, state in ((failed_id, "global", "failed"), (held_id, "sample", "cancelled")):
                detail = http.get(f"/api/runtime/runs/{run_id}", params={"project": project})
                self.assertEqual(detail.status_code, 200, detail.text)
                self.assertEqual(detail.json()["state"], state)
                with http.stream("GET", f"/api/runtime/runs/{run_id}/events", params={"project": project},
                                 headers={"Accept": "text/event-stream"}) as stream:
                    events = "\n".join(stream.iter_lines())
                self.assertIn("run.settled", events)
                self.assertNotIn("fixture-only-token", events)
            print("API_FAILURE_CANCEL_RECEIPTS=" + json.dumps(fixture.receipts), flush=True)

    def test_real_api_scopes_sse_and_durable_terminal_states(self):
        with RealRuntimeFixture(os.environ["SN_CLI_BIN"]) as fixture, TestClient(main.app) as http:
            for project in ("global", "sample", "other"):
                with self.subTest(project=project):
                    submitted = http.post("/api/runtime/runs", json={"project": project, "profile": "api-cx", "prompt": "fixture completed"})
                    self.assertEqual(submitted.status_code, 200, submitted.text)
                    value = submitted.json()
                    self.assertNotEqual(value["run_id"], value["session_id"])
                    self.assertIn(value["state"], ("queued", "running"))
                    final = fixture.settle(value["run_id"], "completed")
                    self.assertEqual(final["request"]["task_id"], project)
                    self.assertNotIn("cwd", final["request"])
                    self.assertEqual(final["request"]["labels"]["workbench_workspace_cwd"], str(fixture.workbench_root / project))
                    readback = http.get(f"/api/runtime/runs/{value['run_id']}", params={"project": project})
                    self.assertEqual(readback.status_code, 200, readback.text)
                    self.assertIn("隔离验证完成", readback.json()["result_text"])
                    self.assertNotIn("request", readback.json())
                    self.assertEqual(http.get(f"/api/chat/sessions/{value['session_id']}", params={"project": project}).status_code, 200)
                    with http.stream("GET", f"/api/runtime/runs/{value['run_id']}/events?project={project}", headers={"Accept": "text/event-stream"}) as response:
                        text = "\n".join(response.iter_lines())
                    self.assertIn("run.settled", text)
                    self.assertNotIn("fixture-only-token", text)
                    self.assertNotIn('"data":', text)
                    other = "sample" if project != "sample" else "other"
                    self.assertEqual(http.get(f"/api/runtime/runs/{value['run_id']}", params={"project": other}).status_code, 404)

            print("RUNTIME_V9_RECEIPTS=" + json.dumps(fixture.receipts), flush=True)

    def test_real_cli_sse_cancel_fail_and_three_projects(self):
        with RealRuntimeFixture(os.environ["SN_CLI_BIN"]) as fixture, TestClient(main.app) as http:
            for project in ("global", "sample", "other", ""):
                cwd = fixture.workbench_root / project if project else fixture.extra_root
                cli = fixture.client.submit_turn("", profile="cx-deep", project_id=project, cwd=cwd, content="fixture CLI")
                final = fixture.settle(cli["run_id"], "completed")
                self.assertEqual(final["request"]["cwd"], str(cwd))
                params = {"project": project} if project else {"workspace_cwd": str(cwd)}
                response = http.get(f"/api/runtime/runs/{cli['run_id']}", params=params)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn("隔离 CLI 验证完成", response.json()["result_text"])
                with http.stream("GET", f"/api/runtime/runs/{cli['run_id']}/events", params=params,
                                 headers={"Accept": "text/event-stream"}) as stream:
                    text = "\n".join(stream.iter_lines())
                self.assertIn("run.settled", text)
                self.assertNotIn("request", text)
            failed = fixture.client.submit_turn("", profile="cx-deep", project_id="", cwd=fixture.extra_root, content="[fixture:fail]")
            fixture.settle(failed["run_id"], "failed")
            held = fixture.client.submit_turn("", profile="cx-deep", project_id="", cwd=fixture.extra_root, content="[fixture:hold]")
            import time
            deadline = time.monotonic() + 5
            while fixture.client.get_run(held["run_id"])["state"] == "queued" and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(fixture.client.get_run(held["run_id"])["state"], "running")
            async def disconnect_without_cancel():
                upstream = workbench.watch_runtime_run(held["run_id"], workspace_cwd=str(fixture.extra_root))
                try:
                    return await asyncio.wait_for(anext(upstream), 3)
                finally:
                    await upstream.aclose()
            self.assertNotIn(b"id:", asyncio.run(disconnect_without_cancel()))
            self.assertEqual(fixture.client.get_run(held["run_id"])["state"], "running")
            stopped = http.post(f"/api/runtime/runs/{held['run_id']}/stop", params={"workspace_cwd": str(fixture.extra_root)})
            self.assertEqual(stopped.status_code, 200, stopped.text)
            fixture.settle(held["run_id"], "cancelled")
            listed = http.get("/api/runtime/runs", params={"workspace_cwd": str(fixture.extra_root), "limit": 2})
            self.assertEqual(len(listed.json()["runs"]), 2)
            self.assertTrue(listed.json()["next_cursor"])
            events = fixture.client.session_events(cli["session_id"])
            last_sequence = str(events[-1]["sequence"])
            async def watch_once():
                stream = workbench.watch_session(cli["session_id"], workspace_cwd=str(fixture.extra_root))
                chunks = []
                try:
                    async for chunk in stream:
                        chunks.append(chunk)
                        if f"id: {last_sequence}\n".encode() in chunk:
                            break
                finally:
                    await stream.aclose()
                return b"".join(chunks)
            async def bounded_watch():
                return await asyncio.wait_for(watch_once(), 8)
            self.assertIn(f'id: {last_sequence}\n'.encode(), asyncio.run(bounded_watch()))
            print("RUNTIME_V9_RECEIPTS=" + json.dumps(fixture.receipts), flush=True)


    def test_real_conversation_creation_dedup_and_explicit_turn_scope(self):
        import uuid
        from unittest.mock import patch
        with RealRuntimeFixture(os.environ["SN_CLI_BIN"]) as fixture, TestClient(main.app) as http:
            session_id, request_id = "session_" + uuid.uuid4().hex, "request_" + uuid.uuid4().hex
            body = {"session_id": session_id, "client_request_id": request_id, "profile": "cx-deep",
                    "workspace_cwd": str(fixture.workbench_root),
                    "project": "global", "first_message": "$wb-repo 查看隔离夹具"}
            with patch.object(workbench, "_scheduler_registry_payload", return_value={"jobs": []}):
                state = http.get("/api/state", params={"workspace_cwd": str(fixture.workbench_root)})
                self.assertEqual(state.status_code, 200, state.text)
                for project in ("global", "sample", "other"):
                    state = http.get("/api/state", params={"project": project})
                    self.assertEqual(state.status_code, 200, state.text)
                response = http.post("/api/chat/sessions", json=body)
                self.assertEqual(response.status_code, 200, response.text)
                rows = fixture.client.list_runs(session_id=session_id)
                self.assertEqual(len(rows), 1)
                fixture.settle(rows[0]["run_id"], "completed")
                replay = http.post("/api/chat/sessions", json=body)
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertTrue(replay.json()["deduplicated"])
                self.assertEqual(len(fixture.client.list_runs(session_id=session_id)), 1)
                conflict = http.post("/api/chat/sessions", json={**body, "first_message": "different"})
                self.assertEqual(conflict.status_code, 409, conflict.text)
                pure_id = "session_" + uuid.uuid4().hex
                pure = http.post("/api/chat/sessions", json={
                    **body, "session_id": pure_id, "client_request_id": "request_" + uuid.uuid4().hex,
                    "project": "sinan", "first_message": "本地目录会话"})
                self.assertEqual(pure.status_code, 200, pure.text)
                fixture.settle(fixture.client.list_runs(session_id=pure_id)[0]["run_id"], "completed")
                for project, expected in (("global", {session_id}), ("sinan", {pure_id})):
                    params = {"scope": "current", "project": project, "workspace_cwd": str(fixture.workbench_root)}
                    listing = http.get("/api/chat/sessions", params=params)
                    self.assertEqual({s["session_id"] for s in listing.json()["sessions"]}, expected, listing.text)
                all_sessions = http.get("/api/chat/sessions", params={"scope": "all"})
                self.assertEqual({s["session_id"] for s in all_sessions.json()["sessions"]}, {session_id, pure_id})
                self.assertEqual(http.get(f"/api/chat/sessions/{session_id}?project=global").status_code, 200)
                self.assertEqual(http.get(f"/api/chat/sessions/{session_id}?project=sinan").status_code, 404)
                next_turn = http.post(f"/api/chat/sessions/{session_id}/messages?project=global", json={
                    "content": "$wb-repo 查看隔离夹具", "profile": "cx-deep",
                    "client_request_id": "request_" + uuid.uuid4().hex,
                    "project": "sample", "workspace_cwd": str(fixture.workbench_root / "sample")})
                self.assertEqual(next_turn.status_code, 200, next_turn.text)
                self.assertEqual(next_turn.json()["project_id"], "sample")
                latest = fixture.client.list_runs(session_id=session_id)[0]
                self.assertEqual(latest["request"]["task_id"], "sample")
                fixture.settle(latest["run_id"], "completed")
                self.assertEqual(http.get(f"/api/chat/sessions/{session_id}?project=sample").status_code, 200)
                self.assertEqual(http.get(f"/api/chat/sessions/{session_id}?project=global").status_code, 404)
                back = http.post(f"/api/chat/sessions/{session_id}/messages?project=sample", json={
                    "content": "$wb-repo 查看隔离夹具", "profile": "cx-deep", "project": "global",
                    "workspace_cwd": str(fixture.workbench_root)})
                self.assertEqual(back.status_code, 200, back.text)
                self.assertEqual(back.json()["project_id"], "global")
                last = fixture.client.list_runs(session_id=session_id)[0]
                self.assertEqual(last["request"]["task_id"], "global")
                fixture.settle(last["run_id"], "completed")
            print("CONVERSATION_V9_RECEIPTS=" + json.dumps(fixture.receipts), flush=True)
