from __future__ import annotations

import json
import asyncio
from apps.workspace.sn_cli import SnCLIError
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import ValidationError

from apps.api import file_browser, health, main, workbench
from apps.api.tests.runtime_fixture import ProjectWorkbenchFixture
from apps.api.schemas import RuntimeConfigRequest, StartRuntimeRequest



def _legacy_envelope(content: str, routing: dict) -> str:
    """Build a history envelope written before host turns stopped routing to Skills."""
    return (
        workbench.ROUTED_CONTENT_PREFIX
        + json.dumps(routing, ensure_ascii=False, separators=(",", ":"))
        + workbench.ROUTED_CONTENT_SEPARATOR
        + content
    )

class WorkbenchAgentApiTest(unittest.TestCase):
    def test_public_session_dtos_use_current_ids_without_transition_aliases(self) -> None:
        message = workbench._normalize_history_message({
            "role": "assistant",
            "content": "完成",
            "run_id": "run-1",
            "profile_id": "cx-deep",
        })
        session = workbench._history_session_state({
            "session_id": "session-1",
            "state": "idle",
            "profile_id": "cx-deep",
        })
        status = workbench._safe_runtime_status({
            "run_id": "run-1",
            "session_id": "session-1",
            "profile_id": "cx-deep",
            "state": "completed",
        })

        self.assertEqual(message["profile_id"], "cx-deep")
        self.assertEqual(session["profile_id"], "cx-deep")
        self.assertEqual(status["run_id"], "run-1")
        for payload in (message, session, status):
            self.assertNotIn("runtime_profile", payload)
            self.assertNotIn("provider_run_id", payload)
            self.assertNotIn("provider_profile", payload)

    def test_nested_message_hides_route_envelope_and_exposes_usage(self) -> None:
        content = _legacy_envelope(
            "修复这个问题",
            {"decision": "direct", "skill": "wb-work", "project_id": "global"},
        )
        message = workbench._normalize_history_message({
            "sequence": 3,
            "run_id": "run_1",
            "message": {
                "id": "message_1",
                "role": "user",
                "content": content,
            },
        })
        usage = workbench._usage_summary([{
            "type": "model.completed",
            "model": {
                "result": {
                    "usage": {
                        "input_tokens": 12,
                        "output_tokens": 8,
                    },
                },
            },
        }])

        self.assertEqual(message["content"], "修复这个问题")
        self.assertEqual(message["routing"]["project_id"], "global")
        self.assertEqual(message["routing"]["skill"], "wb-work")
        self.assertTrue(usage["available"])
        self.assertEqual(usage["total_tokens"], 20)

    def test_message_artifacts_use_public_whitelist_and_safe_paths(self) -> None:
        message = workbench._normalize_history_message({
            "role": "assistant",
            "content": "完成",
            "metadata": {
                "artifacts": [
                    {
                        "path": "outputs/report.md",
                        "label": "项目报告",
                        "name": "api_key=test-only-secret",
                        "type": "document",
                        "size": 128,
                        "mtime": 123.5,
                        "provider_env": {"TOKEN": "test-only-token"},
                        "secret": "test-only-secret",
                    },
                    {
                        "path": str(Path.home() / ".env"),
                        "label": "sensitive",
                    },
                ],
            },
        })

        self.assertEqual(len(message["artifacts"]), 1)
        self.assertEqual(
            message["artifacts"][0],
            {
                "path": "outputs/report.md",
                "label": "项目报告",
                "name": "api_key=[redacted]",
                "type": "document",
                "size": 128,
                "mtime": 123.5,
            },
        )
        serialized = json.dumps(message)
        self.assertNotIn("provider_env", serialized)
        self.assertNotIn("test-only-secret", serialized)
        self.assertNotIn("test-only-token", serialized)
        self.assertNotIn(str(Path.home()), serialized)

    def test_message_artifacts_are_confined_to_requested_project(self) -> None:
        with ProjectWorkbenchFixture():
            message = workbench._normalize_history_message(
                {
                    "role": "assistant",
                    "content": "完成",
                    "metadata": {
                        "artifacts": [
                            {"path": "outputs/report.md"},
                            {"path": "other/outputs/private.md"},
                        ],
                    },
                },
                project="global",
            )

            self.assertEqual(
                message["artifacts"],
                [{"path": "outputs/global/report.md"}],
            )
            self.assertEqual(
                file_browser.rel(
                    file_browser.safe_project_path(
                        "outputs/report.md",
                        "global",
                    )
                ),
                "outputs/global/report.md",
            )
            with self.assertRaisesRegex(
                ValueError,
                "outside requested project",
            ):
                file_browser.safe_project_path(
                    "other/outputs/private.md",
                    "global",
                )

    def test_usage_unavailable_marker_is_not_promoted_by_zero_counters(self) -> None:
        usage = workbench._usage_for_view(
            {
                "usage": {
                    "available": False,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                },
            },
            [],
            [{"role": "user", "content": "hi"}],
        )

        self.assertFalse(usage["available"])
        self.assertEqual(usage["turns"], 1)

    def test_agent_dto_is_project_scoped_and_never_returns_profile_secrets(self) -> None:
        scope = SimpleNamespace(id="global", title="百工")
        session_view = {
            "session": {"session_id": "session_1", "profile_id": "cx-deep"},
            "messages": [{
                "role": "user",
                "content": _legacy_envelope(
                    "按照方案实现",
                    {"skill": "wb-work", "mode": "implement", "project_id": "global"},
                ),
            }],
            "events": [],
            "runs": [{"run_id": "run_1", "state": "running"}],
        }
        config = {
            "config": {"chat_profile": "cx-deep"},
            "profiles": [{
                "id": "cx-deep",
                "kind": "cli",
                "label": "Codex 深度执行",
                "ready": True,
                "ready_for_web": True,
            }],
        }
        with patch.object(workbench.projects, "resolve_project", return_value=scope), patch.object(
            workbench,
            "_agent_capabilities",
            return_value=[{
                "id": "wb-work",
                "name": "执行",
                "description": "实现已确认的修改",
                "category": "public",
            }],
        ), patch.object(workbench, "runtime_config_payload", return_value=config):
            payload = workbench.agent_payload(
                project="global",
                session_view=session_view,
            )

        self.assertEqual(payload["id"], "workbench")
        self.assertEqual(payload["mode"], "automatic")
        self.assertEqual(payload["status"], "working")
        self.assertEqual(payload["active_owner"]["id"], "wb-work")
        self.assertFalse(payload["usage"]["available"])
        self.assertEqual(payload["usage"]["turns"], 1)
        serialized = json.dumps(payload)
        self.assertNotIn("provider_env", serialized)
        self.assertNotIn("\"env\"", serialized)
        self.assertNotIn("\"binary\"", serialized)
        self.assertNotIn("\"args\"", serialized)

    def test_agent_route_rejects_unknown_project(self) -> None:
        with self.assertRaises(Exception) as caught:
            main.get_agent(project="unknown-project")

        self.assertEqual(caught.exception.status_code, 404)

    def test_agent_route_rejects_cross_project_session(self) -> None:
        view = {
            "session": {
                "session_id": "session-guanlan",
                "project_id": "guanlan",
            },
            "messages": [],
            "events": [],
        }
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "show",
            return_value=view,
        ):
            with self.assertRaises(Exception) as caught:
                main.get_agent(
                    project="global",
                    session_id="session-guanlan",
                )

        self.assertEqual(caught.exception.status_code, 404)

    def test_state_keeps_project_shell_when_optional_sections_fail(self) -> None:
        scope = SimpleNamespace(id="global", title="百工")
        shell = {
            "active_project": {"id": "global", "title": "百工"},
            "available_projects": [{"id": "global", "title": "百工"}],
        }
        workspace = {
            "workspace_cwd": "/workspace/global",
            "workspace_name": "百工",
            "project_id": "global",
            "project_title": "百工",
            "overlay": "project",
            "presets": [],
        }
        with patch.object(workbench, "_conversation_workspace", return_value=workspace), patch.object(
            workbench.projects, "resolve_project", return_value=scope,
        ), patch.object(
            workbench.projects,
            "project_info",
            return_value=shell["active_project"],
        ), patch.object(
            workbench.projects,
            "available_projects",
            return_value=shell["available_projects"],
        ), patch.object(
            workbench,
            "list_sessions",
            side_effect=RuntimeError("session secret detail"),
        ), patch.object(
            workbench.file_browser,
            "list_outputs",
            return_value={"entries": []},
        ), patch.object(
            workbench,
            "list_runtime_runs",
            side_effect=RuntimeError("runtime secret detail"),
        ), patch.object(
            workbench,
            "runtime_config_payload",
            return_value={"config": {}, "profiles": []},
        ), patch.object(
            workbench,
            "list_skills",
            return_value=[],
        ), patch.object(
            workbench,
            "agent_payload",
            return_value={"id": "workbench", "status": "ready"},
        ):
            payload = workbench.state_payload("global")

        self.assertEqual(payload["active_project"]["id"], "global")
        self.assertEqual(payload["sessions"], [])
        self.assertEqual(payload["runtime_runs"], [])
        self.assertEqual(
            {item["id"] for item in payload["degraded_sections"]},
            {"sessions", "runtime_runs"},
        )
        self.assertNotIn("secret detail", json.dumps(payload))

    def test_session_list_resolves_registered_task_id_and_keeps_projects_isolated(self) -> None:
        records = [
            {
                "session_id": "session-global",
                "task_id": "global",
                "input": workbench._routed_content("百工任务", {}, "global"),
                "state": "idle",
            },
            {
                "session_id": "session-guanlan",
                "task_id": "guanlan",
                "input": workbench._routed_content("观澜任务", {}, "guanlan"),
                "state": "idle",
            },
            {
                "session_id": "session-smoke",
                "task_id": "workbench-ui-smoke",
                "input": "smoke",
                "state": "idle",
            },
        ]
        with patch.object(workbench.HISTORY_RUNTIME, "list_sessions", return_value=records):
            sessions = workbench.list_sessions("global")

        self.assertEqual([item["session_id"] for item in sessions], ["session-global"])
        self.assertEqual(sessions[0]["title"], "百工任务")

    def test_runtime_run_list_filters_requested_project_fail_closed(self) -> None:
        records = [
            {
                "run_id": "run-global",
                "request": {"task_id": "global"},
                "state": "running",
            },
            {
                "run_id": "run-guanlan",
                "session_id": "session-guanlan",
                "request": {"task_id": "guanlan"},
                "state": "running",
            },
            {
                "run_id": "run-unscoped",
                "state": "running",
            },
        ]
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "list_runs",
            return_value=records,
        ):
            with self.assertRaisesRegex(SnCLIError, "不匹配"):
                workbench.list_runtime_runs("global")

    def test_start_runtime_run_rejects_mismatched_runtime_project(self) -> None:
        with patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_profile": "cx-deep"},
        ), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="cx-deep",
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "start_runtime_run",
            return_value={
                "run_id": "run-guanlan",
                "session_id": "session-guanlan",
                "request": {"task_id": "guanlan"},
                "state": "running",
            },
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "其它项目",
            ):
                workbench.start_runtime_run(
                    profile="cx-deep",
                    prompt="执行",
                    project="global",
                )

    def test_completed_event_produces_done_progress_with_fixed_elapsed(self) -> None:
        event = workbench._normalize_history_event({
            "sequence": 2,
            "time": "2026-07-28T10:00:18Z",
            "type": "turn.settled",
            "state": "completed",
            "turn_id": "turn-1",
            "run_id": "run-1",
        })
        progress = workbench._progress_for_session(
            {"session_id": "session-1", "state": "idle", "title": "测试"},
            [{"role": "user", "content": "完成任务"}],
            [event],
            [],
            {
                "state": "completed",
                "run_id": "run-1",
                "elapsed_seconds": 18,
            },
            [],
        )

        self.assertEqual(progress["status"], "done")
        self.assertEqual(progress["diagnostic"]["turn_id"], "turn-1")
        self.assertEqual(progress["elapsed_seconds"], 18)

    def test_retried_message_is_deduplicated_from_persisted_route_envelope(self) -> None:
        request_id = "request_0123456789abcdef"
        view = {
            "session": {
                "session_id": "session-1",
                "project_id": "global",
                "profile": "cx-deep",
            },
            "messages": [{
                "role": "user",
                "content": workbench._routed_content(
                    "只执行一次",
                    {"skill": "wb-work", "client_request_id": request_id},
                    "global",
                ),
            }],
        }
        with patch.object(workbench.HISTORY_RUNTIME, "show", return_value=view), patch.object(
            workbench,
            "get_session",
            return_value={"session_id": "session-1", "messages": []},
        ), patch.object(workbench.HISTORY_RUNTIME, "submit_turn") as submit:
            result = workbench.add_message(
                "session-1",
                "只执行一次",
                client_request_id=request_id,
            )

        self.assertTrue(result["deduplicated"])
        submit.assert_not_called()

    def test_create_retry_deduplicates_queued_run_before_session_materializes(self) -> None:
        session_id = "session_0123456789abcdef0123456789abcdef"
        request_id = "request_0123456789abcdef"
        content = "只执行一次"
        queued_run = {
            "run_id": "run-1",
            "session_id": session_id,
            "state": "queued",
            "request": {
                "kind": "session",
                "session_id": session_id,
                "task_id": "global",
                "profile_id": "cx-deep",
                "input": workbench._routed_content(
                    content,
                    {"client_request_id": request_id},
                    "global",
                ),
            },
        }
        scope = workbench.projects.resolve_project("global")
        with patch.object(workbench, "workbench_config", return_value={"chat_profile": "cx-deep"}), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="cx-deep",
        ), patch.object(
            workbench.projects,
            "resolve_project",
            return_value=scope,
        ), patch.object(
            workbench,
            "_route_message",
            return_value={"decision": "host", "match_type": "host", "router_source": "host"},
        ), patch.object(
            workbench,
            "agent_payload",
            return_value={"id": "workbench", "status": "working"},
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "ensure_server_running",
            return_value={"running": True},
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "list_runs",
            return_value=[queued_run],
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "show",
            side_effect=RuntimeError("not materialized"),
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "create_session",
        ) as create:
            result = workbench.create_session(
                session_id=session_id,
                client_request_id=request_id,
                first_message=content,
                profile="cx-deep",
                project="global",
            )

        self.assertTrue(result["deduplicated"])
        self.assertEqual(result["submission"]["run_id"], "run-1")
        create.assert_not_called()

    def test_get_session_uses_queued_run_before_session_materializes(self) -> None:
        session_id = "session_0123456789abcdef0123456789abcdef"
        queued_run = {
            "run_id": "run-queued",
            "session_id": session_id,
            "profile_id": "cx-spark",
            "state": "queued",
            "created_at": "2026-07-29T10:00:00Z",
            "request": {
                "kind": "session",
                "session_id": session_id,
                "profile_id": "cx-spark",
                "task_id": "global",
                "cwd": "/workspace/global",
                "input": workbench._routed_content(
                    "立即轮询",
                    {"decision": "host", "project_id": "global"},
                    "global",
                ),
            },
        }
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "show",
            side_effect=SnCLIError("session not materialized", code="not_found", status=404),
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "list_runs",
            return_value=[queued_run],
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "runtime_run_status",
            return_value=queued_run,
        ), patch.object(
            workbench,
            "agent_payload",
            return_value={"id": "workbench", "status": "working"},
        ):
            payload = workbench.get_session(session_id)

        self.assertEqual(payload["status"], "processing")
        self.assertEqual(payload["profile_id"], "cx-spark")
        self.assertEqual(payload["runtime_status"]["run_id"], "run-queued")
        self.assertEqual(payload["messages"][0]["content"], "立即轮询")

    def test_get_session_rejects_mismatched_runtime_status_project(self) -> None:
        view = {
            "session": {
                "session_id": "session-global",
                "project_id": "global",
            },
            "messages": [],
            "events": [],
            "attempts": [],
        }
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "show",
            return_value=view,
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "runtime_run_status",
            return_value={
                "run_id": "run-guanlan",
                "request": {"task_id": "guanlan"},
                "state": "running",
            },
        ):
            with self.assertRaisesRegex(
                FileNotFoundError,
                "Session not found",
            ):
                workbench.get_session(
                    "session-global",
                    project="global",
                )

    def test_add_retry_deduplicates_queued_run_before_message_materializes(self) -> None:
        session_id = "session_0123456789abcdef0123456789abcdef"
        request_id = "request_abcdef0123456789"
        content = "继续执行一次"
        view = {
            "session": {
                "session_id": session_id,
                "project_id": "global",
                "profile": "cx-deep",
                "state": "active",
            },
            "messages": [{
                "role": "user",
                "content": workbench._routed_content(
                    "第一轮",
                    {"client_request_id": "request_first0123456789"},
                    "global",
                ),
            }],
            "events": [],
            "attempts": [],
        }
        queued_run = {
            "run_id": "run-2",
            "session_id": session_id,
            "state": "queued",
            "request": {
                "kind": "session",
                "session_id": session_id,
                "task_id": "global",
                "profile_id": "cx-deep",
                "input": workbench._routed_content(
                    content,
                    {"client_request_id": request_id},
                    "global",
                ),
            },
        }
        with patch.object(workbench.HISTORY_RUNTIME, "show", return_value=view), patch.object(
            workbench.HISTORY_RUNTIME,
            "ensure_server_running",
            return_value={"running": True},
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "list_runs",
            return_value=[queued_run],
        ), patch.object(workbench.HISTORY_RUNTIME, "submit_turn") as submit, patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_profile": "cx-deep"},
        ), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="cx-deep",
        ), patch.object(
            workbench,
            "_route_message",
            return_value={"decision": "host", "match_type": "host", "router_source": "host"},
        ), patch.object(
            workbench,
            "agent_payload",
            return_value={"id": "workbench", "status": "working"},
        ):
            result = workbench.add_message(
                session_id,
                content,
                profile="cx-deep",
                client_request_id=request_id,
            )

        self.assertTrue(result["deduplicated"])
        self.assertEqual(result["runtime"]["run_id"], "run-2")
        submit.assert_not_called()

    def test_runtime_run_routes_use_run_id_and_safe_dtos(self) -> None:
        raw = {
            "run_id": "run-1",
            "state": "failed",
            "session_id": "session-1",
            "request": {"input": "private prompt", "task_id": "global"},
            "error": {
                "code": "provider_error",
                "message": (
                    "Authorization: Bearer top-secret "
                    "https://user:pass@example.test/v1?api_key=secret "
                    "/Users/example/private"
                ),
                "retryable": True,
            },
        }
        with patch.object(workbench.HISTORY_RUNTIME, "get_run", return_value=raw), patch.object(
            workbench.HISTORY_RUNTIME,
            "run_events",
            return_value=[{"type": "run.failed", "state": "failed"}],
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "cancel_run",
            return_value=raw,
        ) as cancel:
            status = workbench.runtime_run_status("run-1", project="global")
            logs = workbench.runtime_run_logs("run-1", project="global")
            stopped = workbench.stop_runtime_run("run-1", project="global")

        self.assertEqual(status["run_id"], "run-1")
        self.assertEqual(status["session_id"], "session-1")
        self.assertEqual(status["error_code"], "provider_error")
        self.assertEqual(logs["events"][0]["state"], "failed")
        self.assertNotIn("request", stopped)
        self.assertNotIn("private prompt", json.dumps(stopped))
        serialized = json.dumps({"status": status, "stopped": stopped})
        self.assertNotIn("test-only-secret", serialized)
        self.assertNotIn("user:pass", serialized)
        self.assertNotIn("api_key=secret", serialized)
        cancel.assert_not_called()

    def test_runtime_run_operations_reject_cross_project_ids(self) -> None:
        raw = {
            "run_id": "run-guanlan",
            "session_id": "session-guanlan",
            "request": {"task_id": "guanlan"},
            "state": "running",
        }
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "get_run",
            return_value=raw,
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "run_events",
        ) as events, patch.object(
            workbench.HISTORY_RUNTIME,
            "send_runtime_run",
        ) as send, patch.object(
            workbench.HISTORY_RUNTIME,
            "cancel_run",
        ) as cancel:
            for operation in (
                lambda: workbench.runtime_run_status(
                    "run-guanlan",
                    project="global",
                ),
                lambda: workbench.runtime_run_logs(
                    "run-guanlan",
                    project="global",
                ),
                lambda: workbench.send_runtime_run(
                    "run-guanlan",
                    "继续",
                    project="global",
                ),
                lambda: workbench.stop_runtime_run(
                    "run-guanlan",
                    project="global",
                ),
            ):
                with self.subTest(operation=operation):
                    with self.assertRaisesRegex(
                        FileNotFoundError,
                        "Runtime Run not found",
                    ):
                        operation()

        events.assert_not_called()
        send.assert_not_called()
        cancel.assert_not_called()

    def test_runtime_cross_project_route_returns_not_found(self) -> None:
        with patch.object(
            workbench,
            "runtime_run_status",
            side_effect=FileNotFoundError("Runtime Run not found"),
        ):
            with self.assertRaises(Exception) as caught:
                main.get_runtime_run(
                    "run-guanlan",
                    project="global",
                )

        self.assertEqual(caught.exception.status_code, 404)

    def test_session_watch_emits_only_safe_invalidation_events(self) -> None:
        async def upstream():
            for line in ("id: 4", "event: session.failed",
                         'data: {"error":{"message":"token=test-only-secret"}}',
                         "", ": upstream heartbeat", ""):
                yield line
        with patch.object(workbench, "_scoped_session_view", return_value=({}, {})), patch.object(
            workbench.HISTORY_RUNTIME, "async_watch", return_value=upstream(),
        ) as watch:
            async def collect():
                return b"".join([chunk async for chunk in workbench.watch_session("session-1", after_seq=3)])
            payload = asyncio.run(collect())
        watch.assert_called_once_with("sessions", "session-1", after_seq=3)
        self.assertIn(b"id: 4", payload)
        self.assertIn(b"runtime.invalidate", payload)
        self.assertIn(b"keepalive", payload)
        self.assertNotIn(b"test-only-secret", payload)
        self.assertNotIn(b"session.failed", payload)

    def test_delete_cancels_blocked_session_before_moving_it_to_trash(self) -> None:
        workspace = {"project_id": "global", "workspace_cwd": "/workspace"}
        with patch.object(
            workbench,
            "_scoped_session_view",
            return_value=({}, workspace),
        ), patch.object(
            workbench,
            "session_runtime_status",
            side_effect=[
                {"status": "action_required", "run_id": "run-1"},
                {"status": "cancelled"},
            ],
        ), patch.object(workbench.HISTORY_RUNTIME, "cancel_run") as stop, patch.object(
            workbench.HISTORY_RUNTIME,
            "delete",
            return_value={"ok": True, "trash_path": "redacted"},
        ) as delete:
            result = workbench.delete_session("session-1")

        stop.assert_called_once_with("run-1")
        delete.assert_called_once_with("session-1")
        self.assertTrue(result["ok"])
        self.assertNotIn("trash_path", result)

    def test_delete_rejects_active_session_without_run_id(self) -> None:
        workspace = {"project_id": "global", "workspace_cwd": "/workspace"}
        with patch.object(
            workbench,
            "_scoped_session_view",
            return_value=({}, workspace),
        ), patch.object(
            workbench,
            "session_runtime_status",
            return_value={"status": "processing"},
        ), patch.object(workbench.HISTORY_RUNTIME, "cancel_run") as stop, patch.object(
            workbench.HISTORY_RUNTIME,
            "delete",
        ) as delete:
            with self.assertRaisesRegex(RuntimeError, "缺少 Run ID"):
                workbench.delete_session("session-1")

        stop.assert_not_called()
        delete.assert_not_called()

    def test_delete_rejects_cross_project_session_before_mutation(self) -> None:
        view = {
            "session": {
                "session_id": "session-guanlan",
                "project_id": "guanlan",
            },
            "messages": [],
        }
        with patch.object(
            workbench.HISTORY_RUNTIME,
            "show",
            return_value=view,
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "delete",
        ) as delete, patch.object(
            workbench.HISTORY_RUNTIME,
            "cancel_run",
        ) as cancel:
            with self.assertRaisesRegex(
                FileNotFoundError,
                "Session not found",
            ):
                workbench.delete_session(
                    "session-guanlan",
                    project="global",
                )

        delete.assert_not_called()
        cancel.assert_not_called()

    def test_file_api_passes_project_to_scoped_reader(self) -> None:
        with patch.object(
            file_browser,
            "read_file",
            return_value={"path": "outputs/global/report.md"},
        ) as read_file:
            payload = main.get_file(
                path="outputs/report.md",
                list=False,
                project="global",
                workspace_cwd=None,
            )

        self.assertEqual(
            payload["path"],
            "outputs/global/report.md",
        )
        read_file.assert_called_once_with(
            "outputs/report.md",
            project="global",
            workspace_cwd=str(workbench.projects.project_scope.get_project("global").root),
        )

    def test_runtime_stop_route_converts_cancel_failure_to_http_error(self) -> None:
        with patch.object(
            workbench,
            "stop_runtime_run",
            side_effect=RuntimeError("cancel rejected"),
        ):
            with self.assertRaises(Exception) as caught:
                main.stop_runtime_run("run-1")

        self.assertGreaterEqual(caught.exception.status_code, 400)

    def test_delete_accepts_cancelled_run_without_materialized_session(self) -> None:
        with patch.object(workbench.HISTORY_RUNTIME, "show", side_effect=SnCLIError("missing", status=404)), patch.object(
            workbench,
            "session_runtime_status",
            return_value={"status": "cancelled"},
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "delete",
            side_effect=SnCLIError("session not found", status=404),
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "list_sessions",
            return_value=[],
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "list_runs",
            return_value=[{
                "run_id": "run-1",
                "session_id": "session-1",
                "state": "cancelled",
                "request": {"task_id": "global"},
            }],
        ):
            result = workbench.delete_session("session-1")

        self.assertTrue(result["ok"])
        self.assertFalse(result["recoverable"])

    def test_batch_delete_sanitizes_per_session_errors(self) -> None:
        raw_error = (
            "delete failed: token=test-only-secret Bearer bearer-secret "
            f"{Path.home()}/private/session.json"
        )
        with patch.object(
            workbench,
            "delete_session",
            side_effect=RuntimeError(raw_error),
        ):
            result = workbench.delete_sessions(["session-1"])

        self.assertFalse(result["ok"])
        serialized = json.dumps(result)
        self.assertNotIn("top-secret", serialized)
        self.assertNotIn("bearer-secret", serialized)
        self.assertNotIn(str(Path.home()), serialized)
        self.assertIn("[redacted]", result["errors"][0]["error"])

    def test_project_summary_reads_completed_content_and_sanitizes_run(self) -> None:
        run = {
            "ok": True,
            "state": "completed",
            "run": {
                "run_id": "run-1",
                "state": "completed",
                "request": {"input": "private project context", "task_id": "global"},
            },
            "result": {"state": "completed", "content": "项目摘要"},
        }
        context = {
            "prompt": "private project context",
            "question": "当前状态",
            "context_bytes": 10,
            "max_context_bytes": 100,
            "truncated": False,
            "sources": ["README.md"],
        }
        with patch.object(workbench, "workbench_config", return_value={"chat_profile": "api-cx"}), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="api-cx",
        ), patch.object(
            workbench,
            "build_project_summary_prompt",
            return_value=context,
        ) as prompt_builder, patch.object(
            workbench.HISTORY_RUNTIME,
            "run_task",
            return_value=run,
        ) as run_task:
            payload = workbench.run_project_summary(
                "当前状态",
                project="global",
            )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["summary"], "项目摘要")
        self.assertNotIn("private project context", json.dumps(payload["run"]))
        self.assertEqual(
            prompt_builder.call_args.args[0],
            workbench.ROOT,
        )
        self.assertEqual(
            run_task.call_args.kwargs["project_id"],
            "global",
        )
        self.assertEqual(
            run_task.call_args.kwargs["cwd"],
            str(workbench.ROOT),
        )
        self.assertEqual(payload["run"]["project_id"], "global")

    def test_project_summary_propagates_sanitized_runtime_error(self) -> None:
        run = {
            "ok": False,
            "state": "failed",
            "run": {
                "run_id": "run-1",
                "state": "failed",
            },
            "result": {},
            "error": (
                "provider failed: api_key=test-only-secret "
                f"{Path.home()}/private/runtime.log"
            ),
        }
        context = {
            "prompt": "private project context",
            "question": "当前状态",
            "context_bytes": 10,
            "max_context_bytes": 100,
            "truncated": False,
            "sources": ["README.md"],
        }
        with patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_profile": "api-cx"},
        ), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="api-cx",
        ), patch.object(
            workbench,
            "build_project_summary_prompt",
            return_value=context,
        ), patch.object(
            workbench.HISTORY_RUNTIME,
            "run_task",
            return_value=run,
        ):
            payload = workbench.run_project_summary("当前状态")

        self.assertFalse(payload["ok"])
        self.assertEqual(payload["summary"], "")
        self.assertIn("[redacted]", payload["error"])
        self.assertNotIn("test-only-secret", payload["error"])
        self.assertNotIn(str(Path.home()), payload["error"])

    def test_public_runtime_requests_reject_provider_and_command_overrides(self) -> None:
        with self.assertRaises(ValidationError):
            RuntimeConfigRequest(
                chat_profile="cx-deep",
                chat_provider="cli",
            )
        with self.assertRaises(ValidationError):
            RuntimeConfigRequest(
                chat_profile="cx-deep",
                runtime_profile="api-cx",
            )
        with self.assertRaises(ValidationError):
            StartRuntimeRequest(
                profile="cx-deep",
                command="codex exec",
                provider_env={"TOKEN": "secret"},
            )

    def test_health_splits_interface_dependencies_and_server(self) -> None:
        interface = {
            "ok": True,
            "available": True,
            "entrypoints": {
                "profile": {"available": True},
                "session": {"available": True},
                "tmux": {"available": True},
            },
            "operations": {},
            "warnings": [],
        }
        with patch.object(health.SN_CLI, "interface_status", return_value=interface), patch.object(
            health.SN_CLI,
            "doctor",
            return_value={"ok": True, "profile_count": 3},
        ), patch.object(
            health.SN_CLI,
            "server_status",
            return_value={"running": False},
        ), patch.object(
            health.SN_CLI,
            "validate_config",
            return_value={"ok": True, "checked": 3},
        ):
            payload = health.collect_health()

        self.assertTrue(payload["runtime"]["interface"]["ok"])
        self.assertTrue(payload["runtime"]["dependencies"]["ok"])
        self.assertFalse(payload["runtime"]["server"]["running"])
        check_ids = {item["id"] for item in payload["checks"]}
        self.assertIn("sn-cli-interface", check_ids)
        self.assertIn("sn-cli-executors", check_ids)
        self.assertIn("sn-cli-conversations", check_ids)
        self.assertIn("sn-cli-interactive-tasks", check_ids)
        self.assertIn("sn-cli-dependencies", check_ids)
        self.assertIn("sn-cli-server", check_ids)

    def test_public_errors_redact_credentials(self) -> None:
        error = main._api_error(RuntimeError(
            "Authorization: Bearer top-secret "
            "https://user:pass@example.test/v1?api_key=secret"
        ))

        self.assertNotIn("top-secret", str(error.detail))
        self.assertNotIn("user:pass", str(error.detail))


if __name__ == "__main__":
    unittest.main()
