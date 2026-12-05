#!/usr/bin/env python3
"""Stage-agnostic native launch-plan tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import resolve  # noqa: E402


class ResolveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.registry = resolve.load_registry()

    def request(
        self,
        *,
        skill: str = "anything",
        stage: str = "analyze",
        quality: str = "strong",
        effect: str = "readonly",
    ) -> dict[str, object]:
        request: dict[str, object] = {
            "schema_version": resolve.REQUEST_SCHEMA,
            "source": {"skill": skill, "stage": stage},
            "prompt": "# Agent task\n\nAnalyze the supplied evidence.",
            "delegation": {
                "role": "evidence_analyst",
                "instructions": ["Return evidence-backed findings only."],
            },
            "execution_hints": {
                "context": "fresh",
                "isolation": "preferred",
                "quality": quality,
                "parallelizable": False,
                "durability": "ephemeral",
            },
            "effects": {"class": effect},
            "completion": {"owner_validation": "required"},
        }
        request["content_digest"] = resolve.digest(resolve.semantic_payload(request))
        return request

    def test_host_policy_contains_no_business_stage_registry(self) -> None:
        self.assertEqual(self.registry["schema_version"], resolve.HOSTS_SCHEMA)
        self.assertEqual(set(self.registry), {"schema_version", "hosts"})
        serialized = json.dumps(self.registry, ensure_ascii=False)
        self.assertNotIn("wb-repo", serialized)
        self.assertNotIn("stages", serialized)
        self.assertEqual(set(self.registry["hosts"]), {"codex", "claude", "grok"})

    def test_same_strong_request_maps_to_codex_and_claude(self) -> None:
        request = self.request()
        codex = resolve.build_plan(
            request,
            self.registry,
            available_tools=["collaboration.spawn_agent"],
        )
        claude = resolve.build_plan(
            request,
            self.registry,
            available_tools=["Agent"],
        )
        self.assertEqual(codex["arguments"]["model"], "gpt-5.6-sol")
        self.assertEqual(codex["arguments"]["reasoning_effort"], "xhigh")
        self.assertEqual(claude["arguments"]["model"], "opus")
        self.assertNotIn("reasoning_effort", claude["arguments"])
        self.assertEqual(codex["policy"]["quality"], "strong")
        self.assertEqual(claude["policy"]["quality"], "strong")

    def test_source_changes_identity_only_not_policy_or_prompt(self) -> None:
        first = self.request(skill="alpha", stage="review")
        second = copy.deepcopy(first)
        second["source"] = {"skill": "beta", "stage": "inspect"}
        first_plan = resolve.build_plan(
            first,
            self.registry,
            available_tools=["spawn_agent"],
        )
        second_plan = resolve.build_plan(
            second,
            self.registry,
            available_tools=["spawn_agent"],
        )
        self.assertEqual(first_plan["policy"], second_plan["policy"])
        self.assertEqual(
            first_plan["arguments"]["message"],
            second_plan["arguments"]["message"],
        )
        self.assertNotEqual(
            first_plan["arguments"]["task_name"],
            second_plan["arguments"]["task_name"],
        )

    def test_digest_binds_semantics_but_not_source(self) -> None:
        request = self.request()
        changed_source = copy.deepcopy(request)
        changed_source["source"] = {"skill": "other", "stage": "work"}
        resolve.validate_request(changed_source)

        changed_effect = copy.deepcopy(request)
        changed_effect["effects"] = {"class": "local_write"}
        with self.assertRaisesRegex(resolve.SubagentPolicyError, "content_digest"):
            resolve.validate_request(changed_effect)

    def test_unavailable_model_degrades_to_inherited_native_spawn(self) -> None:
        plan = resolve.build_plan(
            self.request(),
            self.registry,
            available_tools=["spawn_agent"],
            available_models=["gpt-current"],
        )
        self.assertEqual(plan["status"], "degraded")
        self.assertEqual(plan["policy"]["model_resolution"], "inherit")
        self.assertNotIn("model", plan["arguments"])

    def test_unsupported_effect_and_durable_requirement_fail_closed(self) -> None:
        request = self.request(effect="remote_write")
        with self.assertRaisesRegex(resolve.SubagentPolicyError, "does not support"):
            resolve.build_plan(
                request,
                self.registry,
                available_tools=["spawn_agent"],
            )

        durable = self.request()
        durable["execution_requirements"] = {"durability": "durable"}
        durable["content_digest"] = resolve.digest(resolve.semantic_payload(durable))
        with self.assertRaisesRegex(resolve.SubagentPolicyError, "durable"):
            resolve.build_plan(
                durable,
                self.registry,
                available_tools=["spawn_agent"],
            )

    def test_host_detection_rejects_ambiguous_or_missing_tools(self) -> None:
        for tools in ([], ["spawn_agent", "Agent"]):
            with self.subTest(tools=tools):
                with self.assertRaisesRegex(resolve.SubagentPolicyError, "exactly one"):
                    resolve.detect_host(self.registry, tools)

    def test_grok_without_native_tool_returns_explicit_fallback(self) -> None:
        plan = resolve.build_plan(
            self.request(),
            self.registry,
            available_tools=[],
            host="grok",
        )
        self.assertEqual(plan["status"], "fallback")
        self.assertEqual(plan["host"], "grok")
        self.assertIsNone(plan["tool"])
        self.assertEqual(plan["fallback"]["action"], "execute_in_current_host")

    def test_grok_required_isolation_is_unavailable(self) -> None:
        request = self.request()
        request["execution_requirements"] = {"isolation": "required"}
        request["content_digest"] = resolve.digest(resolve.semantic_payload(request))
        plan = resolve.build_plan(
            request,
            self.registry,
            available_tools=[],
            host="grok",
        )
        self.assertEqual(plan["status"], "unavailable")
        self.assertEqual(plan["fallback"]["action"], "fail_closed")
        self.assertEqual(plan["fallback"]["max_attempts"], 0)

    def test_receipt_is_ephemeral_and_digest_bound(self) -> None:
        plan = resolve.build_plan(
            self.request(),
            self.registry,
            available_tools=["spawn_agent"],
        )
        receipt = resolve.build_receipt(plan, status="launched", executor="subagent")
        self.assertEqual(receipt["schema_version"], resolve.RECEIPT_SCHEMA)
        self.assertFalse(receipt["persisted"])
        self.assertEqual(receipt["request_digest"], plan["request_digest"])


if __name__ == "__main__":
    unittest.main()
