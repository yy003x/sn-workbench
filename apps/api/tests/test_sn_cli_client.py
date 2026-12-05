from __future__ import annotations

import json
import signal
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import call, patch

from apps.workspace.sn_cli import (
    SnCLIClient,
    SnCLIError,
    _clear_negative_capability_registry,
    _run_session_process,
    aggregate_usage,
    normalize_message,
    normalize_run,
    resolve_sn_cli_binary,
)

class SnCLIClientTest(unittest.TestCase):
    def test_machine_contract_missing_old_or_invalid_fails_closed(self):
        for payload in ({}, {"schema_version": 1}, {"schema_version": 1, "contract_version": 8},
                        {"schema_version": True, "contract_version": 9}):
            with self.subTest(payload=payload), patch("apps.workspace.sn_cli.subprocess.run", return_value=
                    subprocess.CompletedProcess([], 0, json.dumps(payload), "")):
                with self.assertRaises(SnCLIError) as caught:
                    SnCLIClient("/fixture/sn-cli")._call(["version"], check=False)
                self.assertEqual((caught.exception.code, caught.exception.status), ("runtime_incompatible", 503))

    def test_probe_uses_only_machine_version_and_help_and_refreshes_on_binary_change(self):
        client = SnCLIClient("/fixture/sn-cli")
        def machine(args, **_kwargs):
            self.assertIn(args[0], ("version", "help"))
            return {"topic": {"name": args[-1]}} if args[0] == "help" else {}
        with patch.object(client, "available", return_value=True), patch.object(client, "_call", side_effect=machine) as call:
            self.assertTrue(client.interface_status()["ok"])
            count = call.call_count
            self.assertTrue(client.interface_status()["ok"])
            self.assertEqual(call.call_count, count)
            with patch.object(client, "_current_binary_fingerprint", return_value=("/fixture/new", 1)):
                self.assertTrue(client.interface_status()["ok"])
            self.assertGreater(call.call_count, count)
            self.assertEqual(call.call_args_list[0].args, (["version"],))

    def test_readiness_never_starts_and_checks_actual_http_contract(self):
        client = SnCLIClient("/fixture/sn-cli")
        for response in ({"status": "ready"}, {"status": "not_ready"}):
            with self.subTest(response=response), patch.object(client, "ensure_available", return_value={"ok": True}), \
                 patch.object(client, "server_status", return_value={"running": False}), \
                 patch.object(client, "server_start") as start, patch.object(client, "_http_json", return_value=response), \
                 patch.object(client, "list_runs", return_value=[]) as runs:
                if response["status"] == "ready":
                    value = client.ensure_server_running()
                    self.assertFalse(value["server_running"])
                    self.assertTrue(value["execution_ready"])
                    runs.assert_called_once_with(session_id="session_00000000000000000000000000000000", task_id="workbench-v9-readiness", limit=1)
                else:
                    with self.assertRaises(SnCLIError):
                        client.ensure_server_running()
                start.assert_not_called()

    def test_http_filters_exact_set_and_bounded_correlated_scan(self):
        client = SnCLIClient("/fixture/sn-cli")
        filters = dict(state="running", kind="session", session_id="session-a", task_id="global",
                       profile_id="api-cx", before_run_id="run-a", limit=19)
        with patch.object(client, "_http_json", return_value={"runs": []}) as request:
            self.assertEqual(client.list_runs(**filters), [])
            self.assertEqual(request.call_args.kwargs["query"], filters)
        pages = [[{"run_id": f"run-{offset + i}"} for i in range(100)] for offset in range(0, 700, 100)] + [[]]
        with patch.object(client, "list_runs", side_effect=pages) as request:
            self.assertEqual(len(client.session_runs("session-a")), 700)
            self.assertEqual(request.call_args_list[1].kwargs["before_run_id"], "run-99")
            self.assertTrue(all(c.kwargs["session_id"] == "session-a" for c in request.call_args_list))
        with patch.object(client, "list_runs", return_value=[{"run_id": str(i)} for i in range(100)]):
            with self.assertRaisesRegex(SnCLIError, "尚未确认"):
                client.session_runs("session-a", budget=100)

    def test_http_does_not_accept_cli_envelope_or_missing_list(self):
        client = SnCLIClient("/fixture/sn-cli")
        for value in ({"run": {"run_id": "x"}}, {}, {"runs": "invalid"}):
            with self.subTest(value=value), patch.object(client, "_http_json", return_value=value):
                with self.assertRaises(SnCLIError):
                    client.list_runs()

    def test_redirect_is_rejected_before_forwarding_credentials(self):
        from apps.workspace.sn_cli import _NoRuntimeRedirect
        from urllib.request import Request
        with self.assertRaises(SnCLIError) as caught:
            _NoRuntimeRedirect().redirect_request(Request("http://127.0.0.1:9999/v1/runs",
                headers={"Authorization": "Bearer fixture-secret"}), None, 302, "", {}, "http://example.test")
        self.assertEqual(caught.exception.code, "upstream_redirect")
        self.assertNotIn("fixture-secret", str(caught.exception))

    def test_failed_query_never_cancels_using_guessed_session_fact(self):
        client = SnCLIClient("/fixture/sn-cli")
        with patch.object(client, "list_runs", side_effect=SnCLIError("query unavailable")), \
             patch.object(client, "cancel_run") as cancel:
            with self.assertRaises(SnCLIError):
                client.stop("session-a")
            cancel.assert_not_called()

    def setUp(self) -> None:
        _clear_negative_capability_registry()

    def test_profile_kind_exposes_only_task_transport_kind(self) -> None:
        client = SnCLIClient(binary="sn-cli")
        with patch.object(client, "_web_profile", return_value={"kind": "cli", "command": "secret"}):
            self.assertEqual("cli", client.profile_kind("cx"))

    def test_resolver_falls_back_to_user_local_install_without_shell_path(self) -> None:
        with tempfile.TemporaryDirectory() as raw_home:
            binary = Path(raw_home) / ".local" / "bin" / "sn-cli"
            binary.parent.mkdir(parents=True)
            binary.write_text("#!/bin/sh\n", encoding="utf-8")
            binary.chmod(0o755)

            resolved = resolve_sn_cli_binary(
                env={"HOME": raw_home, "PATH": "/usr/bin:/bin"}
            )

        self.assertEqual(str(binary), resolved)

    def test_call_uses_one_leading_global_json(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"schema_version": 1, "contract_version": 9,"profiles": []}),
            stderr="",
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch("apps.workspace.sn_cli.subprocess.run", return_value=completed) as run:
            client._call(["--json", "profile", "list"])

        self.assertEqual(
            run.call_args.args[0],
            ["/opt/sn-cli", "--json", "profile", "list"],
        )

    def test_call_extracts_typed_machine_error_message(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps({"schema_version": 1, "contract_version": 9,
                "schema_version": 1,
                "contract_version": 9,
                "error": {
                    "code": "invalid_request",
                    "phase": "request",
                    "message": "API Session profile does not accept --cwd",
                    "retryable": False,
                },
            }),
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch("apps.workspace.sn_cli.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(
                SnCLIError,
                "API Session profile does not accept --cwd",
            ):
                client._call(["session", "call", "api-cx", "--queue"])

    def test_call_timeout_uses_bounded_redacted_error(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        timeout = subprocess.TimeoutExpired(
            cmd=[
                "/Users/example/.local/bin/sn-cli",
                "--json",
                "session",
                "call",
            ],
            timeout=30,
            output="token=test-only-secret",
        )
        with patch(
            "apps.workspace.sn_cli.subprocess.run",
            side_effect=timeout,
        ) as run:
            with self.assertRaises(SnCLIError) as caught:
                client._call(["session", "call", "api-cx", "--queue"])

        self.assertEqual(str(caught.exception), "sn-cli 请求超时（15 秒）")
        self.assertNotIn("/Users/example", str(caught.exception))
        self.assertNotIn("test-only-secret", str(caught.exception))
        self.assertEqual(run.call_args.kwargs["timeout"], 15.0)

    def test_session_exec_timeout_terminates_process_group_before_kill(self) -> None:
        class FakeProcess:
            pid = 4321
            returncode = -9

            def __init__(self) -> None:
                self.calls = 0

            def communicate(self, input=None, timeout=None):
                del input, timeout
                self.calls += 1
                if self.calls <= 2:
                    raise subprocess.TimeoutExpired(
                        cmd=["/private/sn-cli"],
                        timeout=1,
                    )
                return "", ""

        process = FakeProcess()
        with patch(
            "apps.workspace.sn_cli.subprocess.Popen",
            return_value=process,
        ) as popen, patch(
            "apps.workspace.sn_cli.os.killpg",
        ) as killpg:
            with self.assertRaises(subprocess.TimeoutExpired):
                _run_session_process(
                    ["/opt/sn-cli", "--json", "session", "exec", "cx-deep"],
                    input_text="执行",
                    timeout_seconds=1,
                )

        self.assertTrue(popen.call_args.kwargs["start_new_session"])
        self.assertEqual(
            killpg.call_args_list,
            [
                call(4321, signal.SIGTERM),
                call(4321, signal.SIGKILL),
            ],
        )

    def test_typed_and_plain_errors_are_sanitized(self) -> None:
        sensitive = (
            "failed /Users/example/private/runtime.log "
            "token=test-only-secret Bearer bearer-secret "
            "https://user:pass@example.test/v1?api_key=test-only-query-secret"
        )
        responses = (
            subprocess.CompletedProcess(
                args=[],
                returncode=1,
                stdout="",
                stderr=json.dumps({"schema_version": 1, "contract_version": 9,"error": {"message": sensitive}}),
            ),
            subprocess.CompletedProcess(
                args=[],
                returncode=1,
                stdout="",
                stderr=sensitive,
            ),
        )
        client = SnCLIClient("/opt/sn-cli")
        for completed in responses:
            with self.subTest(stderr=completed.stderr[:1]), patch(
                "apps.workspace.sn_cli.subprocess.run",
                return_value=completed,
            ):
                with self.assertRaises(SnCLIError) as caught:
                    client._call(["profile", "list"])

            message = str(caught.exception)
            if completed.stderr.startswith("{"):
                self.assertIn("<home>", message)
                self.assertIn("https://example.test/v1", message)
            else:
                self.assertEqual(caught.exception.code, "runtime_incompatible")
            self.assertNotIn("example/private", message)
            self.assertNotIn("test-only-secret", message)
            self.assertNotIn("bearer-secret", message)
            self.assertNotIn("user:pass", message)
            self.assertNotIn("test-only-query-secret", message)

    def test_server_calls_use_short_lifecycle_timeout(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"schema_version": 1, "contract_version": 9,"running": True}),
            stderr="",
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli.subprocess.run",
            return_value=completed,
        ) as run:
            client._call(["server", "status"])

        self.assertEqual(run.call_args.kwargs["timeout"], 5.0)

    def test_check_false_still_rejects_invalid_success_json(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="not-json",
            stderr="",
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli._run_session_process",
            return_value=completed,
        ):
            with self.assertRaisesRegex(SnCLIError, "returned invalid JSON"):
                client._call(["session", "exec", "cx-deep"], check=False)

    def test_missing_binary_is_the_only_global_hard_failure(self) -> None:
        client = SnCLIClient("/missing/sn-cli")
        with patch.object(client, "available", return_value=False):
            with self.assertRaisesRegex(SnCLIError, "未安装或不可执行"):
                client.ensure_available()

    def test_check_false_cancel_returns_bounded_failure(self) -> None:
        client = SnCLIClient("/opt/sn-cli-cancel-unknown")
        with patch.object(
            client,
            "_http_json",
            side_effect=SnCLIError("Runtime HTTP request failed"),
        ):
            result = client.cancel_run("run-1", check=False)

        self.assertEqual(result, {"run_id": "run-1", "returncode": 1})

    def test_cancel_default_raises_on_business_failure(self) -> None:
        client = SnCLIClient("/opt/sn-cli-cancel-failed")
        with patch.object(
            client,
            "_http_json",
            side_effect=SnCLIError("run cannot be cancelled in terminal state"),
        ):
            with self.assertRaisesRegex(SnCLIError, "cannot be cancelled"):
                client.cancel_run("run-1")

    def test_cancel_uses_http_without_cli_capability_probe(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        with patch.object(
            client,
            "_http_json",
            return_value={"run_id": "run-1", "state": "cancelled", "request": {"kind": "session", "profile_id": "api-cx"}},
        ) as request:
            result = client.cancel_run("run-1", check=False)

        request.assert_called_once_with("POST", "/v1/runs/run-1:cancel", body={})
        self.assertEqual(result["state"], "cancelled")

    def test_binary_change_clears_persisted_negative_capabilities(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        client._probe_cache = (float("inf"), {"ok": True})
        client._mark_operation_unavailable("session", "call")

        with patch.object(
            client,
            "_current_binary_fingerprint",
            return_value=("/opt/sn-cli", "replaced"),
        ):
            client._refresh_binary_fingerprint()

        evidence, generation = client._negative_capability_snapshot()
        self.assertEqual(evidence, set())
        self.assertEqual(generation, 0)
        self.assertEqual(client._probe_cache, (0.0, {}))

    def test_runtime_http_base_accepts_only_plain_loopback_address(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        with patch.object(
            client,
            "server_info",
            return_value={"configured_address": "127.0.0.1:8080"},
        ):
            self.assertEqual(client._runtime_http_base(), "http://127.0.0.1:8080")

        for address in (
            "https://127.0.0.1:8080",
            "http://example.test:8080",
            "http://user:password@127.0.0.1:8080",
            "http://127.0.0.1:8080/private",
            "127.0.0.1:not-a-port",
        ):
            with self.subTest(address=address):
                other = SnCLIClient("/opt/sn-cli")
                with patch.object(
                    other,
                    "server_info",
                    return_value={"configured_address": address},
                ):
                    with self.assertRaises(SnCLIError):
                        other._runtime_http_base()

    def test_runtime_http_error_message_is_sanitized(self) -> None:
        message = SnCLIClient._http_error_message(
            json.dumps({
                "error": {
                    "message": (
                        "failed /Users/example/private/runtime.log "
                        "token=test-only-secret "
                        "https://user:password@example.test/v1?api_key=hidden"
                    ),
                },
            }).encode(),
            "HTTP 500",
        )

        self.assertIn("<home>", message)
        self.assertIn("https://example.test/v1", message)
        self.assertNotIn("example/private", message)
        self.assertNotIn("test-only-secret", message)
        self.assertNotIn("user:password", message)
        self.assertNotIn("hidden", message)

    def test_config_choices_uses_readiness_and_allowlist_only_for_sorting(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        profiles = {
            "cx": {
                "ok": True,
                "id": "cx",
                "kind": "cli",
                "profile": {
                    "command": "codex",
                    "args": ["--secret-looking-detail"],
                    "env": {"TOKEN": "${TOKEN}"},
                    "exec": False,
                },
            },
            "cx-deep": {
                "ok": True,
                "id": "cx-deep",
                "kind": "cli",
                "profile": {
                    "command": "codex",
                    "exec": False,
                },
            },
            "cx-image": {
                "ok": True,
                "id": "cx-image",
                "kind": "cli",
                "profile": {
                    "command": "codex",
                },
            },
            "api-cx": {
                "ok": True,
                "id": "api-cx",
                "kind": "api",
                "profile": {
                    "driver": "openai-compatible",
                    "model": "qwen-test",
                    "endpoint": "https://example.invalid",
                    "auth": {"from_env": "TOKEN"},
                },
            },
        }

        def fake_call(args: list[str], **_kwargs) -> dict:
            if args == ["profile", "list"]:
                return {
                    "profiles": [
                        {"id": profile_id, "kind": value["kind"]}
                        for profile_id, value in profiles.items()
                    ]
                }
            if args[:2] == ["profile", "show"]:
                return profiles[args[-1]]
            if args[:2] == ["profile", "check"]:
                return {"ok": True, "checked": [args[-1]]}
            raise AssertionError(args)

        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(client, "_call", side_effect=fake_call):
            web = client.config_choices()
            all_choices = client.config_choices(include_all=True)

        self.assertEqual(
            [item["id"] for item in web],
            ["api-cx", "cx-deep", "cx", "cx-image"],
        )
        interactive = next(item for item in all_choices if item["id"] == "cx")
        self.assertTrue(interactive["ready_for_web"])
        self.assertEqual(interactive["web_unavailable_reason"], "")
        self.assertNotIn("args", interactive)
        self.assertNotIn("env", interactive)
        self.assertNotIn("command", interactive)
        self.assertTrue(next(item for item in web if item["id"] == "cx-deep")["ready_for_web"])
        special = next(item for item in all_choices if item["id"] == "cx-image")
        self.assertFalse(special["allowlisted_for_web"])

    def test_missing_profile_management_fails_closed_without_typed_profiles(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        operations = {
            ("profile", "list"): False,
            ("profile", "show"): False,
            ("profile", "check"): False,
        }
        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            side_effect=lambda namespace, operation: operations.get(
                (namespace, operation),
                True,
            ),
        ), patch.object(client, "_call") as call:
            choices = client.config_choices()

        call.assert_not_called()
        self.assertEqual(choices, [])

    def test_config_choices_preserves_successful_empty_profile_registry(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(
            client,
            "_call",
            return_value={"profiles": []},
        ) as call:
            choices = client.config_choices(include_all=True)

        self.assertEqual(choices, [])
        call.assert_called_once_with(["profile", "list"])

    def test_config_choices_marks_profile_missing_from_show_unavailable(self) -> None:
        client = SnCLIClient("/opt/sn-cli")

        def fake_call(args: list[str], **_kwargs) -> dict:
            if args == ["profile", "list"]:
                return {"profiles": [{"id": "cx-deep", "kind": "cli"}]}
            if args[:2] == ["profile", "show"]:
                raise SnCLIError("profile cx-deep not found")
            if args[:2] == ["profile", "check"]:
                return {"ok": True, "checked": ["cx-deep"]}
            raise AssertionError(args)

        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(client, "_call", side_effect=fake_call):
            choices = client.config_choices(include_all=True)

        self.assertEqual(len(choices), 1)
        self.assertFalse(choices[0]["ready_for_web"])
        self.assertIn("not found", choices[0]["web_unavailable_reason"])
        self.assertTrue(any(
            "profile show 失败" in warning
            for warning in choices[0]["warnings"]
        ))

    def test_config_choices_marks_dependency_check_error_unavailable(self) -> None:
        client = SnCLIClient("/opt/sn-cli")

        def fake_call(args: list[str], **_kwargs) -> dict:
            if args == ["profile", "list"]:
                return {"profiles": [{"id": "cx-deep", "kind": "cli"}]}
            if args[:2] == ["profile", "show"]:
                return {
                    "ok": True,
                    "id": "cx-deep",
                    "kind": "cli",
                    "profile": {"command": "codex"},
                }
            if args[:2] == ["profile", "check"]:
                raise SnCLIError("dependency codex not found")
            raise AssertionError(args)

        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(client, "_call", side_effect=fake_call):
            choices = client.config_choices(include_all=True)

        self.assertEqual(len(choices), 1)
        self.assertFalse(choices[0]["ready_for_web"])
        self.assertIn(
            "dependency codex not found",
            choices[0]["web_unavailable_reason"],
        )
        self.assertTrue(any(
            "profile check 失败" in warning
            for warning in choices[0]["warnings"]
        ))

    def test_config_choice_warnings_sanitize_secondary_probe_errors(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        sensitive = (
            "profile failed /Users/example/private/profile.yaml "
            "password=test-only-secret "
            "https://user:pass@example.test/v1?token=test-only-query-secret"
        )

        def fake_call(args: list[str], **_kwargs) -> dict:
            if args == ["profile", "list"]:
                return {"profiles": [{"id": "cx-deep", "kind": "cli"}]}
            if args[:2] == ["profile", "show"]:
                raise SnCLIError(sensitive)
            if args[:2] == ["profile", "check"]:
                return {"ok": True, "checked": ["cx-deep"]}
            raise AssertionError(args)

        with patch.object(
            client,
            "ensure_available",
            return_value={"ok": True},
        ), patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(client, "_call", side_effect=fake_call):
            choices = client.config_choices(include_all=True)

        serialized = json.dumps(choices)
        self.assertIn("<home>", serialized)
        self.assertNotIn("example/private", serialized)
        self.assertNotIn("test-only-secret", serialized)
        self.assertNotIn("user:pass", serialized)
        self.assertNotIn("test-only-query-secret", serialized)

    def test_session_history_does_not_hide_run_query_failure(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        with patch.object(
            client,
            "_http_json",
            return_value={"sessions": [{"session_id": "session-1", "state": "idle"}]},
        ), patch.object(
            client,
            "list_runs",
            side_effect=SnCLIError("Runtime runs unavailable"),
        ):
            with self.assertRaises(SnCLIError):
                client.list_sessions()

    def test_create_session_accepts_runtime_generated_session_id(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        response = {
            "session_id": "session-runtime",
            "run": {
                "run_id": "run-runtime",
                "state": "queued",
                "request": {
                    "kind": "session",
                    "profile_id": "cx-deep",
                    "session_id": "session-runtime",
                    "task_id": "agent",
                },
            },
        }
        with patch.object(
            client, "_web_profile", return_value={"ready_for_web": True, "kind": "cli"},
        ), patch.object(
            client, "ensure_server_running", return_value={"running": True},
        ), patch.object(
            client, "_http_json", return_value=response["run"],
        ) as request:
            result = client.create_session(
                project_id="agent",
                cwd="/workspace",
                title="测试",
                profile="cx-deep",
                content="第一轮",
                labels={"client_request_id": "request_0123456789abcdef"},
            )

        request.assert_called_once_with(
            "POST",
            "/v1/runs",
            body={
                "kind": "session",
                "profile_id": "cx-deep",
                "input": "第一轮",
                "task_id": "agent",
                "cwd": "/workspace",
                "labels": {
                    "client_request_id": "request_0123456789abcdef",
                    "workbench_workspace_cwd": "/workspace",
                },
            },
        )
        self.assertEqual(result["session_id"], "session-runtime")
        self.assertEqual(result["run_id"], "run-runtime")

    def test_submit_turn_rejects_unavailable_profile_before_submission(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        with patch.object(
            client,
            "_web_profile",
            side_effect=SnCLIError("Profile 依赖检查未通过"),
        ), patch.object(client, "_http_json") as request:
            with self.assertRaisesRegex(SnCLIError, "依赖检查"):
                client.submit_turn(
                    "",
                    profile="cx",
                    project_id="agent",
                    content="hi",
                )
        request.assert_not_called()

    def test_submit_managed_turn_uses_checked_profile_without_widening_web_allowlist(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        response = {
            "session_id": "session-runtime",
            "run": {
                "run_id": "run-runtime",
                "state": "queued",
                "request": {
                    "kind": "session",
                    "profile_id": "cx-remote",
                    "session_id": "session-runtime",
                    "task_id": "lark",
                },
            },
        }
        with patch.object(
            client,
            "_managed_profile",
            return_value={
                "kind": "cli",
                "model": "gpt-5.6-sol",
                "effort": "xhigh",
                "allowlisted_for_web": False,
            },
        ), patch.object(
            client, "_http_json", return_value=response["run"],
        ) as request, patch.object(client, "ensure_server_running"):
            result = client.submit_managed_turn(
                "",
                profile="cx-remote",
                project_id="lark",
                cwd="/workspace",
                content="第一轮",
            )

        request.assert_called_once_with(
            "POST",
            "/v1/runs",
            body={
                "kind": "session",
                "profile_id": "cx-remote",
                "input": "第一轮",
                "task_id": "lark",
                "cwd": "/workspace",
                "labels": {"workbench_workspace_cwd": "/workspace"},
            },
        )
        self.assertEqual(result["run_id"], "run-runtime")

    def test_submit_turn_omits_cwd_for_api_profile(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        response = {
            "session_id": "session_0123456789abcdef0123456789abcdef",
            "run": {
                "run_id": "run-runtime",
                "state": "queued",
                "request": {
                    "kind": "session",
                    "profile_id": "api-cx",
                    "session_id": "session_0123456789abcdef0123456789abcdef",
                    "task_id": "agent",
                },
            },
        }
        with patch.object(
            client, "_web_profile", return_value={"ready_for_web": True, "kind": "api"},
        ), patch.object(
            client, "ensure_server_running", return_value={"running": True},
        ), patch.object(client, "_http_json", return_value=response["run"]) as request:
            client.submit_turn(
                "",
                profile="api-cx",
                project_id="agent",
                cwd="/workspace",
                content="第一轮",
            )

        body = request.call_args.kwargs["body"]
        self.assertNotIn("cwd", body)
        self.assertEqual(body["profile_id"], "api-cx")

    def test_task_command_uses_only_current_session_flags(self) -> None:
        command = SnCLIClient("/opt/sn-cli").task_run_command(
            profile="cx-deep",
            profile_kind="cli",
            project_id="agent",
            cwd="/workspace",
            model="gpt-test",
            reasoning_effort="high",
            queue=True,
        )

        self.assertEqual(
            command[:6],
            ["/opt/sn-cli", "--json", "session", "exec", "cx-deep", "--queue"],
        )
        self.assertIn("--task-id", command)
        self.assertIn("--cwd", command)
        self.assertEqual(command[command.index("--model") + 1], "gpt-test")
        self.assertEqual(command[command.index("--effort") + 1], "high")
        for retired in (
            "--command-arg",
            "--run-id",
            "--project",
            "--deadline-seconds",
            "--queue-timeout-seconds",
            "--record-mode",
            "--force",
        ):
            self.assertNotIn(retired, command)
        self.assertEqual(command[4], "cx-deep")

        api_command = SnCLIClient("/opt/sn-cli").task_run_command(
            profile="api-cx",
            profile_kind="api",
            project_id="agent",
            cwd="/workspace",
            queue=True,
        )
        self.assertNotIn("--cwd", api_command)
        self.assertEqual(
            api_command[:6],
            ["/opt/sn-cli", "--json", "session", "call", "api-cx", "--queue"],
        )

    def test_show_composes_session_messages_events_and_nested_runs(self) -> None:
        client = SnCLIClient("/opt/sn-cli")

        def fake_http(_method: str, path: str, **_kwargs) -> dict:
            if path == "/v1/sessions/session-test":
                return {
                        "session_id": "session-test",
                        "state": "idle",
                        "last_profile_id": "api-cx",
                        "last_profile_kind": "api",
                }
            if path.endswith("/messages"):
                return {
                    "messages": [{
                        "sequence": 1,
                        "time": "now",
                        "turn_id": "turn-1",
                        "run_id": "run-1",
                        "profile_id": "api-cx",
                        "message": {"role": "assistant", "content": "完成"},
                    }]
                }
            if path.endswith("/events"):
                return {
                    "events": [{
                        "sequence": 1,
                        "time": "now",
                        "type": "turn.settled",
                        "state": "completed",
                    }]
                }
            if path.endswith("/executions"):
                return {
                    "executions": [{
                        "execution_id": "execution-1",
                        "session_id": "session-test",
                        "turn_id": "turn-1",
                        "run_id": "run-1",
                        "profile_id": "api-cx",
                        "profile_kind": "api",
                        "state": "settled",
                        "outcome": "completed",
                    }]
                }
            raise AssertionError(path)

        run = {
            "run_id": "run-1",
            "state": "completed",
            "run_type": "session",
            "session_id": "session-test",
            "profile": "api-cx",
            "project_id": "agent",
            "cwd": "/workspace",
        }
        with patch.object(client, "_http_json", side_effect=fake_http), patch.object(
            client, "list_runs", return_value=[run],
        ):
            result = client.show("session-test")

        self.assertEqual(result["session"]["project_id"], "agent")
        self.assertEqual(result["messages"][0]["content"], "完成")
        self.assertEqual(result["messages"][0]["profile_id"], "api-cx")
        self.assertEqual(result["events"][0]["status"], "completed")
        self.assertEqual(result["attempts"][0]["run_id"], "run-1")
        self.assertEqual(result["executions"][0]["state"], "completed")

    def test_show_never_reconciles_known_terminal_session_execution(self) -> None:
        client = SnCLIClient("/opt/sn-cli")

        def fake_http(_method: str, path: str, **_kwargs) -> dict:
            if path == "/v1/sessions/session-test":
                return {
                        "session_id": "session-test",
                        "state": "idle",
                        "last_profile_id": "cx-deep",
                        "last_profile_kind": "cli",
                }
            if path.endswith("/messages"):
                return {"messages": []}
            if path.endswith("/events"):
                return {"events": []}
            if path.endswith("/executions"):
                return {
                    "executions": [{
                        "execution_id": "execution-1",
                        "session_id": "session-test",
                        "run_id": "run-1",
                        "profile_id": "cx-deep",
                        "profile_kind": "cli",
                        "state": "settled",
                        "outcome": "completed",
                    }],
                }
            raise AssertionError(path)

        run = {
            "run_id": "run-1",
            "state": "needs_reconciliation",
            "session_id": "session-test",
            "profile": "cx-deep",
        }
        with patch.object(client, "_http_json", side_effect=fake_http), patch.object(
            client,
            "list_runs",
            return_value=[run],
        ), patch.object(
            client,
            "reconcile_run",
            return_value={
                **run,
                "state": "completed",
                "returncode": 0,
            },
        ) as reconcile:
            result = client.show("session-test")

        reconcile.assert_not_called()
        self.assertEqual(result["attempts"][0]["state"], "needs_reconciliation")

    def test_nested_normalizers_and_usage_aggregation(self) -> None:
        message = normalize_message({
            "sequence": 3,
            "time": "now",
            "turn_id": "turn-1",
            "profile_id": "api-cx",
            "message": {"role": "assistant", "content": "ok"},
        })
        run = normalize_run({
            "run_id": "run-1",
            "state": "completed",
            "request": {
                "kind": "session",
                "profile_id": "api-cx",
                "session_id": "session-1",
                "task_id": "agent",
            },
            "result": {
                "usage": {
                    "input_tokens": 4,
                    "output_tokens": 2,
                    "total_tokens": 6,
                }
            },
        })
        usage = aggregate_usage(
            {"usage": {"input_tokens": 2, "output_tokens": 1}},
            {"model": {"result": {"usage": {"total_tokens": 5}}}},
        )

        self.assertEqual(message["id"], "turn-1:3:assistant")
        self.assertEqual(run["session_id"], "session-1")
        self.assertEqual(run["profile"], "api-cx")
        self.assertEqual(run["usage"]["total_tokens"], 6)
        self.assertEqual(usage["input_tokens"], 2)
        self.assertEqual(usage["total_tokens"], 5)

    def test_http_run_queries_use_bare_v9_dto(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        wrapped = {
            "run": {
                "run_id": "run-1",
                "state": "running",
                "request": {
                    "kind": "session",
                    "profile_id": "cx-deep",
                    "session_id": "session-1",
                    "task_id": "global",
                },
            },
        }
        with patch.object(
            client, "_http_json", return_value=wrapped["run"],
        ) as request:
            fetched = client.get_run("run-1")
            cancelled = client.cancel_run("run-1")

        self.assertEqual(fetched["run_id"], "run-1")
        self.assertEqual(fetched["project_id"], "global")
        self.assertEqual(cancelled["session_id"], "session-1")
        self.assertEqual(
            [(item.args[0], item.args[1]) for item in request.call_args_list],
            [
                ("GET", "/v1/runs/run-1"),
                ("POST", "/v1/runs/run-1:cancel"),
            ],
        )

    def test_usage_aggregation_ignores_missing_and_explicitly_unavailable_usage(self) -> None:
        self.assertEqual(aggregate_usage({"usage": {}}), {})
        self.assertEqual(
            aggregate_usage({
                "usage": {
                    "available": False,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "total_tokens": 0,
                },
            }),
            {},
        )

    def test_session_enrichment_exposes_latest_request_for_product_title(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        session = {"session_id": "session-1", "state": "idle"}
        run = normalize_run({
            "run_id": "run-1",
            "state": "completed",
            "request": {
                "kind": "session",
                "profile_id": "cx-deep",
                "session_id": "session-1",
                "task_id": "global",
                "input": "第一条真实消息",
                "labels": {"workbench_title": "第一条真实消息"},
            },
        })
        def fake_http(_method: str, path: str, **_kwargs) -> dict:
            if path == "/v1/sessions":
                return {"sessions": [session]}
            raise AssertionError(path)

        with patch.object(
            client,
            "_http_json",
            side_effect=fake_http,
        ), patch.object(client, "list_runs", return_value=[run]):
            items = client.list_sessions()

        self.assertEqual(items[0]["input"], "第一条真实消息")
        self.assertEqual(items[0]["title"], "第一条真实消息")
        self.assertEqual(items[0]["latest_run_state"], "completed")
        self.assertEqual(items[0]["project_id"], "global")
        self.assertEqual(items[0]["task_id"], "global")

    def test_runtime_status_keeps_provider_run_and_session_ids_distinct(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        queued = {
            "run_id": "run-1",
            "session_id": "session-1",
            "state": "completed",
            "profile": "cx-deep",
            "created_at": "2026-07-28T10:00:00Z",
            "updated_at": "2026-07-28T10:00:18Z",
        }
        view = {
            "session": {"session_id": "session-1", "state": "idle", "profile": "cx-deep"},
            "attempts": [queued],
            "executions": [],
            "messages": [],
        }
        with patch.object(client, "show", return_value=view), patch.object(
            client,
            "get_run",
            return_value=queued,
        ), patch.object(client, "run_events", return_value=[]):
            result = client.runtime_run_status("session-1", queued_run=queued)

        self.assertEqual(result["run_id"], "run-1")
        self.assertEqual(result["session_id"], "session-1")
        self.assertEqual(result["created_at"], "2026-07-28T10:00:00Z")
        self.assertEqual(result["updated_at"], "2026-07-28T10:00:18Z")

    def test_stop_cancels_queued_run_before_session_materializes(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        queued = {
            "run_id": "run-queued",
            "session_id": "session-1",
            "state": "queued",
            "profile": "cx-deep",
        }
        with patch.object(
            client,
            "operation_available",
            return_value=True,
        ), patch.object(
            client,
            "list_runs",
            return_value=[queued],
        ), patch.object(
            client,
            "cancel_run",
            return_value={**queued, "state": "cancelled"},
        ) as cancel, patch.object(client, "show") as show:
            result = client.stop("session-1")

        cancel.assert_called_once_with("run-queued")
        show.assert_not_called()
        self.assertEqual(result["state"], "cancelled")

    def test_stop_propagates_session_view_http_failure(self) -> None:
        client = SnCLIClient("/opt/sn-cli-stop-show-failed")
        with patch.object(
            client,
            "list_runs",
            side_effect=SnCLIError("Runtime run list unavailable"),
        ), patch.object(
            client,
            "show",
            side_effect=SnCLIError("Runtime session unavailable"),
        ):
            with self.assertRaisesRegex(SnCLIError, "run list unavailable"):
                client.stop("session-1")

    def test_runtime_status_uses_run_before_session_materializes(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        queued = {
            "run_id": "run-queued",
            "session_id": "session-1",
            "state": "queued",
            "profile": "cx-deep",
            "created_at": "2026-07-29T10:00:00Z",
        }
        with patch.object(
            client,
            "list_runs",
            return_value=[queued],
        ), patch.object(
            client,
            "show",
            side_effect=SnCLIError("session not materialized"),
        ), patch.object(
            client,
            "get_run",
            return_value={**queued, "returncode": 0},
        ):
            result = client.runtime_run_status("session-1")

        self.assertEqual(result["run_id"], "run-queued")
        self.assertEqual(result["state"], "queued")
        self.assertEqual(result["profile_id"], "cx-deep")

    def test_list_runs_uses_kind_and_normalizes_nested_request(self) -> None:
        client = SnCLIClient("/opt/sn-cli")
        response = {
            "runs": [
                {
                    "run_id": "run-queued",
                    "state": "queued",
                    "request": {
                        "kind": "session",
                        "profile_id": "cx-deep",
                        "session_id": "session-1",
                    },
                },
                {
                    "run_id": "run-done",
                    "state": "completed",
                    "request": {"kind": "session", "profile_id": "cx-deep"},
                },
            ]
        }
        with patch.object(client, "_http_json", return_value=response) as request:
            runs = client.list_runs(kind="session")

        request.assert_called_once_with(
            "GET",
            "/v1/runs",
            query={"state": None, "kind": "session", "session_id": None, "task_id": None,
                   "profile_id": None, "before_run_id": None, "limit": 100},
        )
        self.assertEqual([item["run_id"] for item in runs], ["run-queued", "run-done"])
        self.assertEqual(runs[0]["profile"], "cx-deep")

    def test_one_shot_session_exec_uses_returned_result_without_run_lookup(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"schema_version": 1, "contract_version": 9,
                "session_id": "session-1",
                "turn_id": "turn-1",
                "run_id": "turn-run-1",
                "state": "completed",
                "message": {"role": "assistant", "content": "ok"},
            }),
            stderr="",
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli._run_session_process",
            return_value=completed,
        ) as run, patch.object(
            client, "_require_operation",
        ), patch.object(
            client, "_web_profile", return_value={"ready_for_web": True, "kind": "cli"},
        ), patch.object(client, "task_result") as result_lookup:
            payload = client.run_task(
                profile="cx-deep",
                project_id="agent",
                cwd="/workspace",
                prompt="summary",
                timeout_seconds=30,
            )

        self.assertEqual(
            run.call_args.args[0][1:5],
            ["--json", "session", "exec", "cx-deep"],
        )
        result_lookup.assert_not_called()
        self.assertEqual(payload["result"]["content"], "ok")

    def test_one_shot_session_exec_uses_typed_error_parser(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps({"schema_version": 1, "contract_version": 9,
                "error": {
                    "code": "provider_error",
                    "message": "provider refused request",
                    "retryable": True,
                },
            }),
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli._run_session_process",
            return_value=completed,
        ) as run, patch.object(
            client,
            "_require_operation",
        ), patch.object(
            client,
            "_web_profile",
            return_value={"ready_for_web": True, "kind": "cli"},
        ):
            payload = client.run_task(
                profile="cx-deep",
                project_id="agent",
                cwd="/workspace",
                prompt="summary",
                timeout_seconds=30,
            )

        self.assertFalse(payload["ok"])
        self.assertEqual(payload["state"], "failed")
        self.assertEqual(payload["error"], "provider refused request")
        self.assertEqual(run.call_args.kwargs["timeout_seconds"], 40.0)

    def test_one_shot_api_session_uses_call_with_profile_before_options(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"schema_version": 1, "contract_version": 9,
                "session_id": "session-1",
                "turn_id": "turn-1",
                "run_id": "turn-run-1",
                "state": "completed",
                "message": {"role": "assistant", "content": "ok"},
            }),
            stderr="",
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli._run_session_process",
            return_value=completed,
        ) as run, patch.object(
            client, "_require_operation",
        ), patch.object(
            client, "_web_profile", return_value={"ready_for_web": True, "kind": "api"},
        ):
            payload = client.run_task(
                profile="api-cx",
                project_id="agent",
                cwd="/workspace",
                prompt="summary",
                timeout_seconds=30,
            )

        self.assertEqual(
            run.call_args.args[0][1:5],
            ["--json", "session", "call", "api-cx"],
        )
        self.assertNotIn("--cwd", run.call_args.args[0])
        self.assertEqual(payload["result"]["content"], "ok")

    def test_one_shot_unknown_action_updates_negative_capability(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps({"schema_version": 1, "contract_version": 9,
                "error": {
                    "code": "invalid_request",
                    "message": "unknown session action exec",
                    "retryable": False,
                },
            }),
        )
        client = SnCLIClient("/opt/sn-cli")
        with patch(
            "apps.workspace.sn_cli._run_session_process",
            return_value=completed,
        ), patch.object(
            client,
            "_require_operation",
        ), patch.object(
            client,
            "_web_profile",
            return_value={"ready_for_web": True, "kind": "cli"},
        ):
            with self.assertRaisesRegex(
                SnCLIError,
                "unknown session action exec",
            ):
                client.run_task(
                    profile="cx-deep",
                    project_id="agent",
                    cwd="/workspace",
                    prompt="summary",
                    timeout_seconds=30,
                )

        evidence, _ = client._negative_capability_snapshot()
        self.assertIn(("session", "exec"), evidence)

    def test_profile_run_keeps_native_single_call_contract(self) -> None:
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout="final answer\n", stderr=""
        )
        client = SnCLIClient("/opt/sn-cli")
        with tempfile.TemporaryDirectory() as raw_dir, patch(
            "apps.workspace.sn_cli.subprocess.run", return_value=completed,
        ) as run, patch.object(client, "ensure_available", return_value={"ok": True}):
            result = client.run_profile(
                profile="cx-image",
                prompt="describe",
                cwd=Path(raw_dir),
                timeout_seconds=30,
                env={"WB_RUNTIME_IMAGE_PATH": "/tmp/image.png"},
            )

        self.assertEqual(run.call_args.args[0], ["/opt/sn-cli", "cx-image"])
        self.assertEqual(run.call_args.kwargs["input"], "describe")
        self.assertEqual(result.stdout, "final answer\n")


if __name__ == "__main__":
    unittest.main()
