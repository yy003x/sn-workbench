from __future__ import annotations

import json
import threading
import unittest
from unittest.mock import patch

from apps.api import health, workbench_config


def _interface_payload(
    *,
    available: bool = True,
    ok: bool = True,
    profile: bool = True,
    session: bool = True,
    tmux: bool = True,
    warnings: list[str] | None = None,
    operation_states: dict[str, dict[str, str]] | None = None,
) -> dict:
    states = operation_states
    if states is None and available:
        states = {
            "session": {
                "exec": "supported",
                "call": "supported",
                "list": "supported",
                "show": "supported",
                "messages": "supported",
                "delete": "supported",
                "open": "supported",
            },
            "job": {"cancel": "supported"},
        }
    return {
        "ok": ok,
        "available": available,
        "entrypoints": {
            "exec": {"available": True},
            "call": {"available": True},
            "profile": {"available": profile},
            "session": {"available": session},
            "job": {"available": True},
        } if available else {},
        "operations": {
            "profile": ["list", "show"],
            "session": ["exec", "call", "list"],

        } if available else {},
        "operation_states": states or {},
        "warnings": list(warnings or []),
        # These fields guard against accidentally re-exposing protocol generations.
        "schema_version": 1,
        "contract_matches": True,
        "readiness": {"execution_ready": True, "http_ready": True, "server_running": True},
        "contract_version": 9,
    }


class RuntimeInterfaceTest(unittest.TestCase):
    def setUp(self):
        gate = patch("apps.workspace.sn_cli.SnCLIClient.readiness", return_value={
            "execution_ready": True, "http_ready": True, "server_running": True})
        gate.start()
        self.addCleanup(gate.stop)

    def test_product_label_overrides_runtime_default_label(self) -> None:
        profile = workbench_config._safe_profile({
            "id": "api-cx",
            "kind": "api",
            "label": "api-cx",
            "ready_for_web": True,
        })

        self.assertIsNotNone(profile)
        self.assertEqual(profile["label"], "通用 API 执行")

    def test_health_reports_optional_capability_warning_as_degraded(self) -> None:
        interface = _interface_payload(
            warnings=["run events 不可用，已从可用能力移除"],
        )
        with patch.object(
            health.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            health.SN_CLI,
            "doctor",
            return_value={"ok": True, "profile_count": 4},
        ), patch.object(
            health.SN_CLI,
            "server_status",
            return_value={"running": True},
        ), patch.object(
            health.SN_CLI,
            "validate_config",
            return_value={"ok": True, "validated": 4},
        ):
            payload = health.collect_health()

        check = next(
            item for item in payload["checks"]
            if item["id"] == "sn-cli-interface"
        )
        self.assertEqual(check["status"], "warn")
        self.assertEqual(check["detail"], "基础任务接口可用，1 项辅助能力暂不可用")
        runtime_interface = payload["runtime"]["interface"]
        self.assertTrue(runtime_interface["ok"])
        self.assertEqual(runtime_interface["status"], "degraded")
        self.assertEqual(
            runtime_interface["message"],
            "基础任务接口可用，1 项辅助能力暂不可用",
        )
        self.assertEqual(runtime_interface["warning_count"], 1)
        self.assertEqual(runtime_interface["features"], {
            "executors": True,
            "conversations": True,
            "interactive_tasks": True,
        })
        self.assertEqual(
            runtime_interface["capabilities"]["conversation_submit"]["state"],
            "supported",
        )
        entrypoint_checks = {
            item["id"]: item["status"]
            for item in payload["checks"]
            if item["id"] in {
                "sn-cli-executors",
                "sn-cli-conversations",
                "sn-cli-interactive-tasks",
            }
        }
        self.assertEqual(set(entrypoint_checks.values()), {"ok"})
        public_document = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("contract_version", public_document)
        self.assertNotIn("runtime_version", public_document)
        self.assertNotIn('"session"', public_document)
        self.assertNotIn("run events", public_document)

    def test_health_only_marks_binary_missing_as_unavailable(self) -> None:
        interface = _interface_payload(
            ok=False,
            session=False,
            warnings=["session 一级入口不可用"],
        )
        with patch.object(
            health.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            health.SN_CLI,
            "doctor",
            side_effect=health.SnCLIError("doctor unavailable"),
        ), patch.object(
            health.SN_CLI,
            "server_status",
            side_effect=health.SnCLIError("server unavailable"),
        ), patch.object(
            health.SN_CLI,
            "validate_config",
            side_effect=health.SnCLIError("profile unavailable"),
        ):
            payload = health.collect_health()

        self.assertEqual(payload["runtime"]["interface"]["status"], "degraded")
        self.assertFalse(
            payload["runtime"]["interface"]["features"]["conversations"],
        )
        runtime_checks = [
            item
            for item in payload["checks"]
            if item["id"].startswith("sn-cli-")
        ]
        self.assertTrue(runtime_checks)
        self.assertNotIn("missing", {item["status"] for item in runtime_checks})

    def test_health_marks_runtime_unavailable_when_binary_is_missing(self) -> None:
        interface = _interface_payload(available=False, ok=False)
        with patch.object(
            health.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            health.SN_CLI,
            "doctor",
        ) as doctor, patch.object(
            health.SN_CLI,
            "server_status",
        ) as server_status, patch.object(
            health.SN_CLI,
            "validate_config",
        ) as validate_config:
            payload = health.collect_health()

        self.assertEqual(payload["runtime"]["interface"]["status"], "unavailable")
        self.assertEqual(
            set(payload["runtime"]["interface"]["features"].values()),
            {False},
        )
        runtime_checks = [
            item
            for item in payload["checks"]
            if item["id"].startswith("sn-cli-")
        ]
        self.assertTrue(runtime_checks)
        self.assertEqual({item["status"] for item in runtime_checks}, {"missing"})
        doctor.assert_not_called()
        server_status.assert_not_called()
        validate_config.assert_not_called()

    def test_runtime_config_exposes_product_service_status(self) -> None:
        interface = _interface_payload(
            warnings=["run events 不可用，已从可用能力移除"],
        )
        choices = [{
            "id": "cx-deep",
            "kind": "cli",
            "label": "Codex 深度执行",
            "ready": True,
            "ready_for_web": True,
            "model": "gpt",
        }]
        with patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=choices,
        ):
            payload = workbench_config.runtime_config_payload(
                {"chat_profile": "cx-deep"}
            )

        self.assertEqual(payload["config"], {"chat_profile": "cx-deep"})
        self.assertEqual(payload["profiles"], choices)
        self.assertTrue(payload["service"]["ok"])
        self.assertEqual(payload["service"]["status"], "degraded")
        self.assertEqual(payload["service"]["warning_count"], 1)
        self.assertEqual(payload["service"]["features"], {
            "executors": True,
            "conversations": True,
            "interactive_tasks": True,
        })
        self.assertEqual(
            payload["service"]["capabilities"]["conversation_submit"]["state"],
            "supported",
        )
        self.assertNotIn("runtime_choices", payload)
        self.assertNotIn("profiles_all", payload)
        self.assertNotIn("runtime_compatibility", payload)
        public_document = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("contract_version", public_document)
        self.assertNotIn("runtime_version", public_document)
        self.assertNotIn('"session"', public_document)
        self.assertNotIn("run events", public_document)

    def test_runtime_config_marks_only_missing_binary_unavailable(self) -> None:
        interface = _interface_payload(available=False, ok=False)
        with patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=[],
        ):
            payload = workbench_config.runtime_config_payload(
                {"chat_profile": "cx-deep"}
            )

        self.assertFalse(payload["service"]["ok"])
        self.assertEqual(payload["service"]["status"], "unavailable")
        self.assertEqual(set(payload["service"]["features"].values()), {False})

    def test_session_request_unsupported_only_disables_conversations(self) -> None:
        interface = _interface_payload(operation_states={
            "session": {
                "exec": "supported",
                "call": "unsupported",
                "list": "supported",
                "show": "supported",
                "messages": "supported",
                "delete": "supported",
                "open": "supported",
            },
            "job": {"cancel": "supported"},
        })

        service = workbench_config._safe_service(interface)

        self.assertEqual(service["status"], "degraded")
        self.assertFalse(service["features"]["conversations"])
        self.assertTrue(service["features"]["executors"])
        self.assertTrue(service["features"]["interactive_tasks"])
        self.assertEqual(
            service["capabilities"]["conversation_submit"],
            {
                "state": "unsupported",
                "available": False,
                "confirmed": True,
                "label": "发送消息",
                "message": "发送消息暂不可用",
            },
        )
        self.assertEqual(
            service["capabilities"]["history_read"]["state"],
            "supported",
        )

    def test_unknown_action_is_unavailable_and_service_is_degraded(self) -> None:
        interface = _interface_payload(operation_states={
            "session": {
                "exec": "supported",
                "call": "unknown",
                "list": "supported",
                "show": "supported",
                "messages": "supported",
                "delete": "supported",
                "open": "supported",
            },
            "job": {"cancel": "supported"},
        })

        service = workbench_config._safe_service(interface)

        self.assertEqual(service["status"], "degraded")
        self.assertFalse(service["features"]["conversations"])
        capability = service["capabilities"]["conversation_submit"]
        self.assertEqual(capability["state"], "unknown")
        self.assertFalse(capability["available"])
        self.assertFalse(capability["confirmed"])

    def test_task_stop_only_requires_known_run_cancel_operation(self) -> None:
        service = workbench_config._safe_service(_interface_payload(
            operation_states={
                "session": {
                    "exec": "supported",
                    "call": "supported",
                    "list": "supported",
                    "show": "unsupported",
                    "messages": "supported",
                    "delete": "supported",
                },
                "job": {
                    "cancel": "supported",
                    "list": "unsupported",
                },
                },
        ))

        capability = service["capabilities"]["task_stop"]
        self.assertEqual(capability["state"], "supported")
        self.assertTrue(capability["available"])

    def test_task_stop_is_unavailable_when_run_cancel_is_unsupported(self) -> None:
        service = workbench_config._safe_service(_interface_payload(
            operation_states={
                "session": {
                    "exec": "supported",
                    "call": "supported",
                    "list": "supported",
                    "show": "supported",
                    "messages": "supported",
                    "delete": "supported",
                },
                "job": {
                    "cancel": "unsupported",
                    "list": "supported",
                },
                },
        ))

        capability = service["capabilities"]["task_stop"]
        self.assertEqual(capability["state"], "unsupported")
        self.assertFalse(capability["available"])

    def test_entrypoint_unknown_state_is_not_promoted_by_available_flag(self) -> None:
        interface = _interface_payload()
        interface["entrypoints"]["profile"] = {
            "state": "unknown",
            "available": True,
        }

        service = workbench_config._safe_service(interface)

        capability = service["capabilities"]["executors"]
        self.assertEqual(capability["state"], "unknown")
        self.assertFalse(capability["available"])
        self.assertFalse(capability["confirmed"])

    def test_profile_preference_is_preserved_when_probe_returns_no_profiles(self) -> None:
        with patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=[],
        ), patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.runtime_config_payload(
                {"chat_profile": "api-cx"},
            )

        self.assertEqual(payload["config"]["chat_profile"], "api-cx")
        self.assertIsNone(payload["effective"]["profile"])
        self.assertEqual(payload["effective"]["status"], "unavailable")

    def test_no_preference_and_no_profiles_stays_unselected(self) -> None:
        with patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=[],
        ), patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.runtime_config_payload({})

        self.assertEqual(payload["config"]["chat_profile"], "")
        self.assertIsNone(payload["effective"]["profile"])
        self.assertEqual(payload["effective"]["status"], "unselected")

    def test_save_does_not_replace_unavailable_profile_preference(self) -> None:
        with patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=[],
        ), patch.object(
            workbench_config,
            "write_json",
        ) as write_json, patch.object(
            workbench_config,
            "_validate_selected_profiles",
            return_value={"ok": False, "results": []},
        ), patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.save_workbench_config(
                {"chat_profile": "api-cx"},
            )

        write_json.assert_called_once_with(
            workbench_config.CONFIG_PATH,
            {"chat_profile": "api-cx"},
        )
        self.assertEqual(payload["config"]["chat_profile"], "api-cx")
        self.assertFalse(payload["validation"]["ok"])

    def test_empty_save_preserves_existing_profile_preference(self) -> None:
        with patch.object(
            workbench_config,
            "read_json",
            return_value={"chat_profile": "api-cx"},
        ), patch.object(
            workbench_config,
            "_raw_profiles",
            return_value=[],
        ), patch.object(
            workbench_config,
            "write_json",
        ) as write_json, patch.object(
            workbench_config,
            "_validate_selected_profiles",
            return_value={"ok": False, "results": []},
        ), patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.save_workbench_config({})

        write_json.assert_called_once_with(
            workbench_config.CONFIG_PATH,
            {"chat_profile": "api-cx"},
        )
        self.assertEqual(payload["config"]["chat_profile"], "api-cx")

    def test_failed_save_validation_cannot_reuse_stale_ready_profile(self) -> None:
        stale = [{
            "id": "api-cx",
            "kind": "api",
            "ready": True,
            "ready_for_web": True,
        }]
        self.addCleanup(workbench_config._invalidate_profile_cache)
        workbench_config._invalidate_profile_cache()
        with patch.object(
            workbench_config.SN_CLI,
            "config_choices",
            return_value=stale,
        ):
            self.assertEqual(workbench_config._raw_profiles(), stale)
        with patch.object(
            workbench_config,
            "write_json",
        ), patch.object(
            workbench_config.SN_CLI,
            "validate_config",
            return_value={"ok": False, "profile": "api-cx"},
        ), patch.object(
            workbench_config.SN_CLI,
            "config_choices",
            return_value=[{
                "id": "api-cx",
                "kind": "api",
                "ready_for_web": False,
            }],
        ), patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.save_workbench_config(
                {"chat_profile": "api-cx"},
            )

        self.assertFalse(payload["validation"]["ok"])
        self.assertIsNone(payload["effective"]["profile"])
        self.assertEqual(payload["config"]["chat_profile"], "api-cx")

    def test_successful_empty_profile_registry_is_cached(self) -> None:
        self.addCleanup(workbench_config._invalidate_profile_cache)
        workbench_config._invalidate_profile_cache()
        with patch.object(
            workbench_config.SN_CLI,
            "config_choices",
            return_value=[],
        ) as config_choices:
            self.assertEqual(workbench_config._raw_profiles(), [])
            self.assertEqual(workbench_config._raw_profiles(), [])

        config_choices.assert_called_once_with(include_all=True)

    def test_runtime_payload_uses_one_profile_snapshot(self) -> None:
        self.addCleanup(workbench_config._invalidate_profile_cache)
        workbench_config._invalidate_profile_cache()
        ready = [{
            "id": "api-cx",
            "kind": "api",
            "ready": True,
            "ready_for_web": True,
        }]
        with patch.object(
            workbench_config.SN_CLI,
            "config_choices",
            side_effect=[[], ready],
        ) as config_choices, patch.object(
            workbench_config.SN_CLI,
            "interface_status",
            return_value=_interface_payload(),
        ):
            payload = workbench_config.runtime_config_payload(
                {"chat_profile": "api-cx"},
            )

        config_choices.assert_called_once_with(include_all=True)
        self.assertEqual(payload["profiles"], [])
        self.assertIsNone(payload["effective"]["profile"])
        self.assertEqual(payload["effective"]["status"], "unavailable")

    def test_invalidation_prevents_inflight_probe_from_refilling_cache(self) -> None:
        self.addCleanup(workbench_config._invalidate_profile_cache)
        workbench_config._invalidate_profile_cache()
        started = threading.Event()
        release = threading.Event()
        stale = [{
            "id": "old-profile",
            "kind": "cli",
            "ready": True,
            "ready_for_web": True,
        }]
        fresh = [{
            "id": "new-profile",
            "kind": "cli",
            "ready": True,
            "ready_for_web": True,
        }]
        calls = 0

        def probe(*, include_all: bool) -> list[dict]:
            nonlocal calls
            self.assertTrue(include_all)
            calls += 1
            if calls == 1:
                started.set()
                self.assertTrue(release.wait(timeout=2))
                return stale
            return fresh

        first_result: list[list[dict]] = []
        with patch.object(
            workbench_config.SN_CLI,
            "config_choices",
            side_effect=probe,
        ):
            worker = threading.Thread(
                target=lambda: first_result.append(
                    workbench_config._raw_profiles(),
                ),
            )
            worker.start()
            self.assertTrue(started.wait(timeout=2))
            workbench_config._invalidate_profile_cache()
            release.set()
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(first_result, [stale])
            self.assertEqual(workbench_config._raw_profiles(), fresh)
            self.assertEqual(workbench_config._raw_profiles(), fresh)

        self.assertEqual(calls, 2)

    def test_health_accepts_future_nested_validated_counts(self) -> None:
        interface = _interface_payload()
        with patch.object(
            health.SN_CLI,
            "interface_status",
            return_value=interface,
        ), patch.object(
            health.SN_CLI,
            "doctor",
            return_value={"ok": True, "profile_count": {"count": "4"}},
        ), patch.object(
            health.SN_CLI,
            "server_status",
            return_value={"running": True},
        ), patch.object(
            health.SN_CLI,
            "validate_config",
            return_value={"ok": True, "validated": {"count": "4"}},
        ):
            payload = health.collect_health()

        self.assertEqual(payload["runtime"]["dependencies"]["profile_count"], 4)
        config_check = next(
            item for item in payload["checks"]
            if item["id"] == "sn-cli-config"
        )
        self.assertEqual(config_check["status"], "ok")
        self.assertEqual(config_check["detail"], "validated=4")


if __name__ == "__main__":
    unittest.main()
