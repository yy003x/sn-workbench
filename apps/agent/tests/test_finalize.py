#!/usr/bin/env python3
"""sn-finalize task history and feedback state-machine tests."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from jsonschema import Draft202012Validator
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from apps.agent.finalize import FinalizeError, TaskHistoryStore, parse_skill_steps
from apps.workspace.route_envelope import ROUTED_CONTENT_PREFIX, ROUTED_CONTENT_SEPARATOR
from apps.workspace.route_envelope import execution_grant_ref
from apps.agent.task_history import CURRENT_SCHEMA_VERSION, TaskRecordCodec
from apps.workspace.paths import WB_ROOT


STEP = {
    "skill": "wb-work",
    "why": "用户明确要求实现",
    "what": "实现任务记录 manager",
    "how": "修改代码并运行单测",
    "status": "completed",
    "result": "验证通过",
}
LEARNING_CANDIDATE_ID = "lc-20260727-abcdef123456"
LEARNING_FINGERPRINT = "sha256:" + "a" * 64


class TestFinalize(unittest.TestCase):
    def test_visible_owner_input_preserves_actual_route_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            receipt = {
                "schema_version": 1, "owner": "wb-repo", "project_id": "global",
                "title": "检查路由", "goal": "保留真实路由", "inputs": ["查看项目"],
                "status": "success", "summary": "只读检查完成",
                "routing_entries": [{
                    "decision": "direct", "skill": "wb-repo", "project_id": "global",
                    "match_type": "semantic-model", "router_source": "host_agent",
                    "client_request_id": "request_carryroute1",
                }],
            }
            store = TaskHistoryStore(Path(tmp))
            first, reused = store.record_owner_result(receipt)
            second, reused_second = store.record_owner_result(receipt)
            self.assertFalse(reused)
            self.assertTrue(reused_second)
            self.assertEqual(first.payload["task_id"], second.payload["task_id"])
            self.assertEqual(first.payload["routing_trace"]["status"], "recorded")
            self.assertEqual(first.payload["routing_trace"]["entries"][0]["router_source"], "host_agent")
            from apps.agent.skill_doctor import usage_summary
            before = first.path.read_bytes()
            usage = usage_summary(30, history_root=Path(tmp))
            self.assertTrue(usage["available"])
            self.assertEqual(usage["summary"]["routed_tasks_by_skill"], {"wb-repo": 1})
            self.assertEqual(usage["summary"]["executed_tasks_by_skill"], {"wb-repo": 1})
            self.assertEqual(usage["summary"]["current_routing_coverage"], 1.0)
            self.assertEqual(first.path.read_bytes(), before)
            receipt["routing_entries"][0]["project_id"] = "unregistered"
            with self.assertRaisesRegex(FinalizeError, "scope"):
                store.record_owner_result(receipt)
            receipt["routing_entries"] = ["not-a-route"]
            with self.assertRaisesRegex(FinalizeError, "object"):
                store.record_owner_result(receipt)

    def _record(self, root: Path, **overrides: object):
        values = {
            "project_id": "global",
            "title": "完善任务记录",
            "goal": "让 sn-finalize 写入任务结果",
            "original_inputs": ["请记录任务，token=secret-value"],
            "steps": [STEP],
            "assessment": "success",
            "assessment_summary": "实现和测试均通过",
            "result_summary": "新增本地任务记录",
            "feedback_mode": "request",
            "feedback_reason": "用户满意度无法从自动测试判断",
        }
        values.update(overrides)
        return TaskHistoryStore(root).record(**values)

    def test_success_record_redacts_secret_and_closes_without_local_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root, steps=[{**STEP, "how": "使用 token=step-secret 执行"}])

            self.assertTrue(write.path.is_file())
            self.assertFalse((root / "state").exists())
            self.assertTrue((root / ".runtime" / ".task-history.lock").is_file())
            stored = write.path.read_text(encoding="utf-8")
            self.assertNotIn("secret-value", stored)
            self.assertNotIn("step-secret", stored)
            self.assertIn("token=<redacted>", stored)
            self.assertEqual(write.payload["safety"]["redaction_count"], 2)
            self.assertEqual(write.payload["schema_version"], CURRENT_SCHEMA_VERSION)
            self.assertEqual(write.payload["scope"]["kind"], "global")
            self.assertEqual(write.payload["expectation"]["source"], "derived_from_goal")
            self.assertEqual(write.payload["expectation"]["assessment"]["status"], "met")
            self.assertEqual(write.payload["routing_trace"]["status"], "unavailable")
            self.assertEqual(write.payload["original_inputs"][0]["kind"], "text")
            self.assertEqual(write.payload["evidence_quality"]["source"], "native")
            self.assertEqual(write.payload["git_evidence"]["status"], "not_recorded")
            self.assertEqual(write.payload["decision_context"]["decisions"], [])
            self.assertEqual(write.payload["classification"]["task_type"], "task")
            self.assertEqual(len(write.payload["execution_process"]["attempts"]), 1)
            self.assertEqual(write.payload["execution_process"]["steps"][0]["why"], "用户明确要求实现")
            self.assertEqual(write.payload["lifecycle_status"], "closed")
            self.assertEqual(write.payload["user_feedback"]["status"], "not_requested")
            self.assertIsNone(write.payload["user_feedback"]["question"])
            self.assertIn("默认闭环", write.payload["user_feedback"]["reason"])
            self.assertEqual(write.payload["user_feedback"]["routing_quality"], "unknown")
            self.assertEqual(list(root.rglob("*.jsonl")), [])

    def test_record_can_use_an_explicit_historical_occurrence_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            occurred_at = datetime(2026, 7, 3, 23, 6, 58, tzinfo=ZoneInfo("Asia/Shanghai"))

            write = self._record(Path(tmp), occurred_at=occurred_at)

            self.assertEqual(write.payload["created_at"], "2026-07-03T23:06:58+08:00")
            self.assertEqual(write.payload["finalized_at"], "2026-07-03T23:06:58+08:00")
            self.assertEqual(write.path.parent.name, "2026-07-03")

    def test_global_scope_rejects_redundant_project_refs_before_schema_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            with self.assertRaisesRegex(
                FinalizeError,
                "global task cannot declare project refs",
            ):
                self._record(
                    root,
                    project_id="global",
                    project_refs=["global"],
                )

            self.assertEqual(list(root.rglob("*.json")), [])

    def test_host_routed_input_records_no_skill_owner(self) -> None:
        direct = {"decision": "direct", "skill": "wb-plan", "match_type": "exact-phrase"}
        host = {"decision": "host", "match_type": "host", "router_source": "host", "client_request_id": "request_native_001"}
        def envelope(route: dict) -> str:
            return ROUTED_CONTENT_PREFIX + json.dumps(route) + ROUTED_CONTENT_SEPARATOR + "继续"

        schema = Draft202012Validator(json.loads((WB_ROOT / "apps/agent/conf/task-record/v2.schema.json").read_text()))
        with tempfile.TemporaryDirectory() as tmp:
            write = self._record(Path(tmp), original_inputs=[], routed_inputs=[envelope(direct), envelope(host)])
            payload = json.loads(write.path.read_text())
            trace = payload["routing_trace"]
            self.assertEqual(trace["status"], "recorded")
            self.assertIsNone(trace["final_owner"])
            self.assertIsNone(trace["entries"][-1]["target"])
            self.assertEqual(trace["entries"][-1]["client_request_id"], host["client_request_id"])
            schema.validate(payload)
            self.assertEqual(TaskRecordCodec.validate(payload), [])
            trace["entries"][-1]["target"] = trace["entries"][0]["target"]
            self.assertFalse(schema.is_valid(payload))
            self.assertTrue(TaskRecordCodec.validate(payload))
            trace["entries"][-1].update(decision="direct", target=None)
            self.assertFalse(schema.is_valid(payload))
            self.assertTrue(TaskRecordCodec.validate(payload))
            with self.assertRaisesRegex(FinalizeError, "host routing"):
                self._record(Path(tmp), routing_entries=[{**host, "skill": "wb-work"}])

    def test_routed_input_is_split_and_persisted_as_structured_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            execution_grant = {
                "schema_version": 1,
                "authorization_ref": execution_grant_ref(
                    project_id="global",
                    objective="按照方案实现",
                    risk_skills=[],
                ),
                "source": "explicit-user-input",
                "project_id": "global",
                "objective": "按照方案实现",
                "scope_binding": "exact-user-input-and-canonical-contract",
                "risk_skills": [],
                "delegable": True,
            }
            route = {
                "decision": "direct",
                "skill": "wb-work",
                "mode": "implement",
                "workflow": None,
                "match_type": "semantic-model",
                "router_source": "cx-adv",
                "confidence": 0.96,
                "margin": 0.52,
                "complexity": "complex",
                "interaction_mode": "execution",
                "client_request_id": "request_finalize123",
                "intent_family": "work",
                "execution_grant": execution_grant,
                "active_owner": {
                    "skill": "wb-work",
                    "mode": "implement",
                    "workflow": None,
                },
                "pending_handoff": None,
                "missing_context": [],
                "reason_codes": ["owner-match"],
            }
            routed = (
                ROUTED_CONTENT_PREFIX
                + json.dumps(route, ensure_ascii=False)
                + ROUTED_CONTENT_SEPARATOR
                + "按照方案实现"
            )

            write = self._record(
                Path(tmp),
                original_inputs=[],
                routed_inputs=[routed],
            )

            self.assertEqual(write.payload["original_inputs"][0]["text"], "按照方案实现")
            trace = write.payload["routing_trace"]
            self.assertEqual(trace["status"], "recorded")
            self.assertEqual(trace["entries"][0]["router_source"], "cx-adv")
            self.assertEqual(trace["entries"][0]["target"]["skill"], "wb-work")
            self.assertEqual(
                trace["entries"][0]["client_request_id"],
                "request_finalize123",
            )
            self.assertEqual(trace["entries"][0]["intent_family"], "work")
            self.assertEqual(
                trace["entries"][0]["execution_grant"]["authorization_ref"],
                execution_grant["authorization_ref"],
            )
            self.assertEqual(trace["final_owner"]["skill"], "wb-work")

    def test_minimal_owner_result_receipt_closes_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            route = {
                "decision": "direct",
                "skill": "wb-work",
                "mode": "implement",
                "workflow": None,
                "intent_family": "work",
                "match_type": "exact-phrase",
                "router_source": "exact",
                "client_request_id": "request_ownerresult1",
            }
            routed = (
                ROUTED_CONTENT_PREFIX
                + json.dumps(route, ensure_ascii=False)
                + ROUTED_CONTENT_SEPARATOR
                + "完成当前优化落地"
            )
            receipt = {
                "schema_version": 1,
                "owner": "wb-work",
                "project_id": "global",
                "title": "完成优化",
                "goal": "完成当前优化落地",
                "inputs": [routed],
                "status": "success",
                "summary": "实现与验证均完成",
                "changed_files": ["apps/agent/example.py"],
                "validation_receipt": {
                    "schema_version": 1,
                    "contract": "WB_VALIDATION_RECEIPT_V1",
                    "receipt_id": "vr_1234567890abcdef12345678",
                    "status": "passed",
                    "results": [
                        {"id": "unit", "status": "passed", "returncode": 0}
                    ],
                },
            }
            store = TaskHistoryStore(root)

            first, first_deduplicated = store.record_owner_result(receipt)
            second, second_deduplicated = store.record_owner_result(receipt)

            self.assertFalse(first_deduplicated)
            self.assertTrue(second_deduplicated)
            self.assertEqual(first.payload["task_id"], second.payload["task_id"])
            self.assertEqual(first.payload["lifecycle_status"], "closed")
            self.assertEqual(
                first.payload["routing_trace"]["entries"][0]["client_request_id"],
                "request_ownerresult1",
            )
            self.assertIn(
                "receipt=vr_1234567890abcdef12345678",
                first.payload["execution_result"]["validations"][0]["summary"],
            )

            review = store.review(
                project_id="global",
                days=30,
                terminal_receipts={
                    "source": "sn-cli/run-list",
                    "status": "available",
                    "receipts": [
                        {"client_request_id": "request_ownerresult1"},
                        {"client_request_id": "request_missing000"},
                    ],
                },
            )
            coverage = review["evidence_coverage"]["finalization"]
            self.assertEqual(coverage["eligible_terminal_count"], 2)
            self.assertEqual(coverage["matched_terminal_count"], 1)
            self.assertEqual(coverage["coverage_rate"], 0.5)
            self.assertEqual(coverage["status"], "partial")

    def test_expectation_and_routing_feedback_are_learning_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(
                root,
                expectation_summary="生成可验证的 TaskRecord",
                expectation_source="explicit",
                acceptance_criteria=[
                    {
                        "summary": "doctor 通过",
                        "status": "met",
                        "evidence_refs": ["apps/agent/tests/test_finalize.py"],
                    }
                ],
                expected_artifacts=["history/tasks/<task-id>.json"],
                authorization_scope="local_write",
                routing_entries=[
                    {
                        "decision": "direct",
                        "skill": "wb-plan",
                        "match_type": "semantic-self",
                        "router_source": "self",
                        "confidence": 0.94,
                        "margin": 0.4,
                    }
                ],
            )
            store = TaskHistoryStore(root)

            updated = store.record_feedback(
                task_id=write.payload["task_id"],
                completion="unknown",
                satisfaction="unknown",
                routing_quality="incorrect",
                expected_skill="wb-work",
                comment="应该直接进入实现",
            )
            review = store.review(project_id="global", days=30)

            self.assertEqual(updated.payload["user_feedback"]["routing_quality"], "incorrect")
            self.assertEqual(updated.payload["user_feedback"]["expected_skill"], "wb-work")
            self.assertIn(
                "user_routing_quality:incorrect",
                updated.payload["learning_signal"]["reasons"],
            )
            self.assertEqual(review["routing"]["user_quality"]["incorrect"], 1)
            self.assertEqual(review["routing"]["mismatches"][0]["actual_skill"], "wb-plan")
            self.assertEqual(review["routing"]["mismatches"][0]["expected_skill"], "wb-work")
            self.assertEqual(review["counts"]["expectation_source"]["explicit"], 1)
            self.assertEqual(review["expectation"]["criterion_status"]["met"], 1)

    def test_feedback_updates_closed_success_and_downgrades_effective_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self._record(root)
            store = TaskHistoryStore(root)

            updated = store.record_feedback(
                task_id=first.payload["task_id"],
                completion="completed",
                satisfaction="partial",
                comment="任务完成，但收尾提示需要精简",
            )

            self.assertEqual(updated.path, first.path)
            self.assertEqual(updated.payload["lifecycle_status"], "closed")
            self.assertEqual(updated.payload["user_feedback"]["completion"], "completed")
            self.assertEqual(updated.payload["user_feedback"]["satisfaction"], "partial")
            self.assertEqual(updated.payload["agent_assessment"]["status"], "success")
            self.assertEqual(TaskRecordCodec.effective_outcome(updated.payload), "partial")
            self.assertTrue(updated.payload["learning_signal"]["needs_review"])
            self.assertEqual(store.pending(), [])

    def test_feedback_without_task_id_rejects_ambiguous_pending_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._record(root, cwd="/workspace/one", assessment="partial")
            self._record(root, cwd="/workspace/two", assessment="partial")
            store = TaskHistoryStore(root)

            with self.assertRaisesRegex(FinalizeError, "multiple pending tasks"):
                store.record_feedback(
                    completion="completed",
                    satisfaction="unknown",
                    comment="完成",
                    project_id="global",
                    cwd="/workspace/none",
                )

    def test_historical_backfill_pending_can_close_without_user_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(
                root,
                assessment="partial",
                tags=["historical-backfill"],
                evidence_source="derived",
                input_completeness="partial",
            )
            store = TaskHistoryStore(root)

            updated = store.resolve_pending(
                task_id=write.payload["task_id"],
                resolution_kind="historical-backfill",
            )

            self.assertEqual(updated.payload["lifecycle_status"], "closed")
            self.assertEqual(updated.payload["user_feedback"]["status"], "not_applicable")
            self.assertEqual(
                updated.payload["user_feedback"]["resolution"],
                {
                    "kind": "historical_backfill",
                    "resolved_by_task_id": None,
                },
            )
            self.assertEqual(updated.payload["agent_assessment"]["status"], "partial")
            self.assertEqual(TaskRecordCodec.effective_outcome(updated.payload), "partial")
            self.assertEqual(store.pending(), [])
            self.assertTrue(store.doctor()["ok"])

            received = store.record_feedback(
                task_id=write.payload["task_id"],
                completion="partial",
                satisfaction="unknown",
                comment="历史任务仍只完成了一部分",
            )
            self.assertEqual(received.payload["user_feedback"]["status"], "received")
            self.assertNotIn("resolution", received.payload["user_feedback"])
            self.assertTrue(store.doctor()["ok"])

    def test_successful_followup_can_close_pending_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            resolver = self._record(root)
            pending = self._record(root, assessment="partial")
            store = TaskHistoryStore(root)

            updated = store.resolve_pending(
                task_id=pending.payload["task_id"],
                resolution_kind="resolved-by-followup",
                resolved_by_task_id=resolver.payload["task_id"],
            )
            repeated = store.resolve_pending(
                task_id=pending.payload["task_id"],
                resolution_kind="resolved-by-followup",
                resolved_by_task_id=resolver.payload["task_id"],
            )

            self.assertEqual(updated.payload, repeated.payload)
            self.assertEqual(
                updated.payload["user_feedback"]["resolution"],
                {
                    "kind": "resolved_by_followup",
                    "resolved_by_task_id": resolver.payload["task_id"],
                },
            )
            self.assertIn(
                resolver.payload["task_id"],
                updated.payload["relations"]["related_task_ids"],
            )
            self.assertEqual(updated.payload["agent_assessment"]["status"], "partial")
            self.assertEqual(TaskRecordCodec.effective_outcome(updated.payload), "partial")
            self.assertTrue(store.doctor()["ok"])

    def test_followup_resolution_requires_closed_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            resolver = self._record(root, assessment="partial")
            pending = self._record(root, assessment="partial")
            store = TaskHistoryStore(root)

            with self.assertRaisesRegex(
                FinalizeError,
                "requires a closed successful TaskRecord",
            ):
                store.resolve_pending(
                    task_id=pending.payload["task_id"],
                    resolution_kind="resolved-by-followup",
                    resolved_by_task_id=resolver.payload["task_id"],
                )

    def test_unknown_assessment_adjusts_to_request_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write = self._record(
                Path(tmp),
                assessment="unknown",
                feedback_mode="not-needed",
                feedback_reason="无法判断是否完成",
            )
            self.assertEqual("pending_feedback", write.payload["lifecycle_status"])
            self.assertEqual("pending", write.payload["user_feedback"]["status"])
            self.assertEqual("自动调整为待确认：无法判断是否完成", write.payload["user_feedback"]["reason"])
            self.assertEqual("请补充未完成、未解决或不满意的地方。", write.payload["user_feedback"]["question"])

    def test_parse_skill_steps_requires_result(self) -> None:
        with self.assertRaisesRegex(FinalizeError, "step 1.result is required"):
            parse_skill_steps([
                json.dumps({
                    "skill": "wb-work",
                    "why": "用户要求",
                    "what": "执行动作",
                    "how": "调用接口",
                }),
            ])

    def test_component_step_metadata_is_optional_and_covered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            component_step = {
                **STEP,
                "stage": "wb-work.implement",
                "status": "failed",
                "failure_code": "validation-failed",
                "result": "恢复路径完成了整体任务",
            }

            parsed = parse_skill_steps([json.dumps(component_step, ensure_ascii=False)])
            write = self._record(root, steps=parsed)
            review = TaskHistoryStore(root).review(project_id="global", days=30)

            stored = write.payload["execution_process"]["steps"][0]
            self.assertEqual(stored["stage"], "wb-work.implement")
            self.assertEqual(stored["failure_code"], "validation-failed")
            self.assertEqual(
                review["evidence_coverage"]["component_failures"],
                {
                    "total": 1,
                    "with_stage": 1,
                    "with_failure_code": 1,
                    "structured": 1,
                    "structured_rate": 1.0,
                },
            )
            self.assertEqual(
                review["evidence_coverage"]["finalization"]["status"],
                "denominator_unavailable",
            )

    def test_component_step_metadata_rejects_unknown_fields(self) -> None:
        with self.assertRaisesRegex(FinalizeError, "unknown field"):
            parse_skill_steps(
                [json.dumps({**STEP, "provider_output": "raw transcript"})]
            )

    def test_redaction_covers_headers_private_keys_and_identifiers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            private_key = "-----BEGIN PRIVATE KEY-----\nabc123\n-----END PRIVATE KEY-----"
            write = self._record(
                Path(tmp),
                original_inputs=[
                    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
                    private_key,
                    'open_id="ou-sensitive" chat_id=oc-sensitive',
                ],
            )
            stored = write.path.read_text(encoding="utf-8")
            self.assertNotIn("abcdefghijklmnopqrstuvwxyz", stored)
            self.assertNotIn("abc123", stored)
            self.assertNotIn("ou-sensitive", stored)
            self.assertNotIn("oc-sensitive", stored)
            self.assertTrue(write.payload["safety"]["redaction_applied"])
            self.assertTrue(TaskHistoryStore(Path(tmp)).doctor()["ok"])

    def test_review_exposes_failure_and_user_dissatisfaction_signals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(
                root,
                assessment="partial",
                assessment_summary="仍有未验证项",
            )
            store = TaskHistoryStore(root)
            store.record_feedback(
                task_id=write.payload["task_id"],
                completion="partial",
                satisfaction="unsatisfied",
                comment="结果不完整",
            )

            review = store.review(project_id="global", days=30)
            self.assertEqual(review["task_count"], 1)
            self.assertEqual(review["counts"]["agent_assessment"]["partial"], 1)
            self.assertEqual(review["counts"]["effective_outcome"]["partial"], 1)
            self.assertEqual(review["counts"]["user_satisfaction"]["unsatisfied"], 1)
            self.assertEqual(len(review["review_candidates"]), 1)
            self.assertEqual(review["counts"]["evidence_source"]["native"], 1)
            self.assertEqual(review["skill_outcomes"]["wb-work"]["completed"], 1)
            self.assertEqual(review["cohorts"]["current_native"]["task_count"], 1)
            self.assertEqual(review["review_candidates"][0]["cohort"], "current_native")

    def test_review_separates_current_native_and_historical_backfill_cohorts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._record(
                root,
                acceptance_criteria=[
                    {
                        "summary": "验证通过",
                        "status": "met",
                        "evidence_refs": ["apps/agent/tests/test_finalize.py"],
                    }
                ],
                routing_status="not_applicable",
            )
            self._record(
                root,
                assessment="partial",
                tags=["historical-backfill"],
                evidence_source="derived",
                input_completeness="partial",
            )

            review = TaskHistoryStore(root).review(project_id="global", days=30)

            self.assertEqual(review["task_count"], 2)
            self.assertEqual(review["cohorts"]["current_native"]["task_count"], 1)
            self.assertEqual(review["cohorts"]["historical_backfill"]["task_count"], 1)
            self.assertEqual(review["cohorts"]["other"]["task_count"], 0)
            self.assertEqual(
                review["cohorts"]["historical_backfill"]["counts"][
                    "input_completeness"
                ],
                {"partial": 1},
            )
            self.assertEqual(
                review["cohorts"]["historical_backfill"]["counts"][
                    "feedback_status"
                ],
                {"pending": 1},
            )
            self.assertEqual(
                review["cohorts"]["current_native"]["coverage"][
                    "with_acceptance_criteria"
                ],
                1,
            )
            self.assertIsNotNone(review["evidence_window"]["created_at_min"])

    def test_doctor_accepts_valid_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._record(root)
            payload = TaskHistoryStore(root).doctor()
            self.assertTrue(payload["ok"], json.dumps(payload, ensure_ascii=False))
            self.assertEqual(payload["pending_source"], "derived_from_task_records")
            self.assertTrue(payload["lock_path"].endswith(".runtime/.task-history.lock"))

    def test_repair_adds_current_fields_and_closes_stale_success_without_reordering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root)
            legacy = dict(write.payload)
            legacy.pop("expectation")
            legacy.pop("routing_trace")
            legacy["user_feedback"] = dict(legacy["user_feedback"])
            legacy["user_feedback"].pop("routing_quality")
            legacy["user_feedback"].pop("expected_skill")
            legacy["user_feedback"].update(
                {
                    "status": "pending",
                    "question": "是否满意？",
                }
            )
            legacy["lifecycle_status"] = "pending_feedback"
            original_updated_at = legacy["updated_at"]
            write.path.write_text(
                json.dumps(legacy, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            store = TaskHistoryStore(root)

            preview = store.repair(write=False)
            self.assertEqual(preview["changed_count"], 1)
            self.assertEqual(preview["changes"]["close_success_without_feedback"], 1)
            self.assertNotIn("expectation", json.loads(write.path.read_text(encoding="utf-8")))

            applied = store.repair(write=True)
            repaired = store.show(write.payload["task_id"])

            self.assertEqual(applied["changed_count"], 1)
            self.assertEqual(repaired["updated_at"], original_updated_at)
            self.assertEqual(repaired["expectation"]["source"], "derived_from_goal")
            self.assertEqual(repaired["routing_trace"]["status"], "unavailable")
            self.assertEqual(repaired["user_feedback"]["status"], "not_requested")
            self.assertEqual(repaired["lifecycle_status"], "closed")
            self.assertTrue(store.doctor()["ok"])
            self.assertEqual(store.repair(write=False)["changed_count"], 0)

    def test_doctor_rejects_success_pending_feedback_semantic_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root)
            payload = dict(write.payload)
            payload["user_feedback"] = dict(payload["user_feedback"])
            payload["user_feedback"].update(
                {
                    "status": "pending",
                    "question": "是否满意？",
                }
            )
            payload["lifecycle_status"] = "pending_feedback"
            write.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            doctor = TaskHistoryStore(root).doctor()

            self.assertFalse(doctor["ok"])
            self.assertTrue(
                any("success assessment must not remain pending_feedback" in item for item in doctor["errors"])
            )

    def test_repo_lock_path_is_under_global_runs(self) -> None:
        store = TaskHistoryStore()

        self.assertEqual(
            store.lock_path,
            WB_ROOT / "runs" / "global" / "wb-finalize" / "state" / ".task-history.lock",
        )

    def test_v2_supports_scope_relations_attempts_and_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            related = "task-20260720-120000-abcdef12"
            write = self._record(
                Path(tmp),
                task_type="implementation",
                tags=["rules", "history"],
                related_task_ids=[related],
                attempts=[
                    {
                        "status": "success",
                        "summary": "一次完成",
                        "step_sequences": [1],
                        "blockers": [],
                    }
                ],
                extensions={"example": {"quality_score": 1}},
                artifacts=["outputs/result.md"],
                validations=["unit tests: passed"],
            )
            payload = write.payload
            self.assertEqual(payload["classification"]["tags"], ["rules", "history"])
            self.assertEqual(payload["relations"]["related_task_ids"], [related])
            self.assertEqual(payload["extensions"]["example"]["quality_score"], 1)
            self.assertEqual(payload["execution_result"]["artifacts"][0]["ref"], "outputs/result.md")
            self.assertEqual(payload["execution_result"]["validations"][0]["status"], "reported")

    def test_learning_link_and_resolution_are_atomic_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root)
            store = TaskHistoryStore(root)

            linked = store.link_learning(
                task_id=write.payload["task_id"],
                candidate_id=LEARNING_CANDIDATE_ID,
            )
            linked_again = store.link_learning(
                task_id=write.payload["task_id"],
                candidate_id=LEARNING_CANDIDATE_ID,
            )
            resolved = store.resolve_learning(
                task_id=write.payload["task_id"],
                fingerprint=LEARNING_FINGERPRINT,
                candidate_id=LEARNING_CANDIDATE_ID,
                status="promoted",
                target_ref="rules/core-routing.md",
                resolved_at="2026-07-27T12:00:00+08:00",
            )
            resolved_again = store.resolve_learning(
                task_id=write.payload["task_id"],
                fingerprint=LEARNING_FINGERPRINT,
                candidate_id=LEARNING_CANDIDATE_ID,
                status="promoted",
                target_ref="rules/core-routing.md",
                resolved_at="2026-07-27T12:00:00+08:00",
            )

            self.assertEqual(
                linked.payload["learning_signal"]["candidate_refs"],
                [LEARNING_CANDIDATE_ID],
            )
            self.assertEqual(linked.payload, linked_again.payload)
            self.assertEqual(
                resolved.payload["learning_signal"]["candidate_refs"],
                [],
            )
            self.assertEqual(
                resolved.payload["extensions"]["wb_learning"],
                {
                    "schema_version": 1,
                    "resolutions": [
                        {
                            "fingerprint": LEARNING_FINGERPRINT,
                            "candidate_id": LEARNING_CANDIDATE_ID,
                            "status": "promoted",
                            "target_ref": "rules/core-routing.md",
                            "resolved_at": "2026-07-27T12:00:00+08:00",
                        }
                    ],
                },
            )
            self.assertEqual(resolved.payload, resolved_again.payload)
            self.assertTrue(store.doctor()["ok"])

    def test_learning_link_batch_rolls_back_when_second_task_write_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self._record(root)
            second = self._record(root)
            store = TaskHistoryStore(root)
            writes = [first, second]
            before = {
                write.payload["task_id"]: write.path.read_text(encoding="utf-8")
                for write in writes
            }
            real_atomic_write = store._atomic_write
            calls = 0

            def fail_second_write(path: Path, payload: dict[str, object]) -> None:
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("second TaskRecord write failed")
                real_atomic_write(path, payload)

            with (
                mock.patch.object(
                    store,
                    "_atomic_write",
                    side_effect=fail_second_write,
                ),
                self.assertRaisesRegex(
                    OSError,
                    "second TaskRecord write failed",
                ),
            ):
                store.link_learning_many(
                    task_ids=[
                        first.payload["task_id"],
                        second.payload["task_id"],
                    ],
                    candidate_id=LEARNING_CANDIDATE_ID,
                )

            for write in writes:
                self.assertEqual(
                    write.path.read_text(encoding="utf-8"),
                    before[write.payload["task_id"]],
                )
                self.assertEqual(
                    store.show(write.payload["task_id"])["learning_signal"][
                        "candidate_refs"
                    ],
                    [],
                )
            self.assertTrue(store.doctor()["ok"])

    def test_learning_resolution_list_is_derived_from_all_task_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self._record(root)
            second = self._record(root)
            store = TaskHistoryStore(root)
            store.resolve_learning(
                task_id=first.payload["task_id"],
                fingerprint=LEARNING_FINGERPRINT,
                candidate_id=LEARNING_CANDIDATE_ID,
                status="rejected",
                resolved_at="2026-07-27T12:00:00+08:00",
            )
            other_fingerprint = "sha256:" + "b" * 64
            store.resolve_learning(
                task_id=second.payload["task_id"],
                fingerprint=other_fingerprint,
                candidate_id="lc-20260727-fedcba654321",
                status="promoted",
                target_ref="documents/insights/test.md",
                resolved_at="2026-07-27T12:01:00+08:00",
            )

            payload = store.list_learning_resolutions()

            self.assertEqual(payload["task_count"], 2)
            self.assertEqual(payload["resolution_count"], 2)
            self.assertEqual(
                payload["resolved_fingerprints"],
                sorted([LEARNING_FINGERPRINT, other_fingerprint]),
            )
            self.assertEqual(len(payload["sources"]), 2)

    def test_learning_resolution_rejects_invalid_target_and_namespace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root)
            store = TaskHistoryStore(root)

            with self.assertRaisesRegex(FinalizeError, "portable target_ref"):
                store.resolve_learning(
                    task_id=write.payload["task_id"],
                    fingerprint=LEARNING_FINGERPRINT,
                    candidate_id=LEARNING_CANDIDATE_ID,
                    status="promoted",
                    target_ref="/tmp/outside.md",
                )
            with self.assertRaisesRegex(FinalizeError, "must not include target_ref"):
                store.resolve_learning(
                    task_id=write.payload["task_id"],
                    fingerprint=LEARNING_FINGERPRINT,
                    candidate_id=LEARNING_CANDIDATE_ID,
                    status="rejected",
                    target_ref="rules/core-routing.md",
                )

            invalid = dict(write.payload)
            invalid["extensions"] = {
                "wb_learning": {
                    "schema_version": 1,
                    "resolutions": [
                        {
                            "fingerprint": "bad",
                            "candidate_id": LEARNING_CANDIDATE_ID,
                            "status": "rejected",
                            "target_ref": None,
                            "resolved_at": "2026-07-27T12:00:00+08:00",
                        }
                    ],
                }
            }
            errors = TaskRecordCodec.validate(invalid)
            self.assertTrue(
                any("fingerprint is invalid" in item for item in errors),
                errors,
            )

    def test_learning_writes_allow_only_owner_namespace_git_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repository = Path(tmp)
            subprocess.run(
                ["git", "init", "-q", repository],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            history_root = repository / "history" / "tasks"
            write = self._record(history_root)
            subprocess.run(
                ["git", "add", "history/tasks"],
                cwd=repository,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Workbench Test",
                    "-c",
                    "user.email=workbench@example.invalid",
                    "commit",
                    "-qm",
                    "task baseline",
                ],
                cwd=repository,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            store = TaskHistoryStore(
                history_root,
                repository_root=repository,
                check_git_dirty=True,
            )

            store.link_learning(
                task_id=write.payload["task_id"],
                candidate_id=LEARNING_CANDIDATE_ID,
            )
            store.resolve_learning(
                task_id=write.payload["task_id"],
                fingerprint=LEARNING_FINGERPRINT,
                candidate_id=LEARNING_CANDIDATE_ID,
                status="rejected",
            )
            subprocess.run(
                ["git", "add", "history/tasks"],
                cwd=repository,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Workbench Test",
                    "-c",
                    "user.email=workbench@example.invalid",
                    "commit",
                    "-qm",
                    "learning resolution",
                ],
                cwd=repository,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            payload = json.loads(write.path.read_text(encoding="utf-8"))
            payload["title"] = "用户尚未提交的标题修改"
            write.path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(FinalizeError, "non-learning changes"):
                store.link_learning(
                    task_id=write.payload["task_id"],
                    candidate_id="lc-20260727-fedcba654321",
                )

    def test_snapshot_supports_image_git_decisions_and_portable_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write = self._record(
                Path(tmp),
                cwd=str(WB_ROOT / "documents"),
                image_understandings=["截图显示构建任务失败，错误码为 E42；未保存源图片。"],
                git_repositories=[
                    {
                        "repository": ".",
                        "branch": "main",
                        "base_commit": "1234567",
                        "result_commits": ["abcdef12"],
                        "related_commits": ["fedcba98"],
                        "delivery": "committed",
                        "changed_paths": ["wb/agent/finalize.py"],
                    }
                ],
                decisions=[
                    {
                        "summary": "TaskRecord 只保存图片解析内容",
                        "rationale": "原图和完整会话由 Runtime 事实源负责",
                        "alternatives": ["复制原图"],
                        "evidence_refs": ["history/README.md"],
                    }
                ],
                constraints=["不保存 Provider transcript"],
                contracts=[
                    {
                        "ref": "documents/designs/contracts/workbench-task-history-contract-design.md",
                        "summary": "任务语义快照契约",
                    }
                ],
                validations=["target tests passed"],
            )
            payload = write.payload
            self.assertEqual(payload["original_inputs"][1]["kind"], "image_understanding")
            self.assertEqual(payload["provenance"]["cwd"], "documents")
            self.assertEqual(payload["provenance"]["cwd_kind"], "workspace_relative")
            self.assertEqual(payload["provenance"]["record_kind"], "task_semantic_snapshot")
            self.assertEqual(payload["git_evidence"]["status"], "recorded")
            self.assertEqual(payload["git_evidence"]["repositories"][0]["result_commits"], ["abcdef12"])
            self.assertEqual(payload["git_evidence"]["repositories"][0]["related_commits"], ["fedcba98"])
            self.assertEqual(payload["decision_context"]["decisions"][0]["summary"], "TaskRecord 只保存图片解析内容")
            self.assertEqual(payload["evidence_quality"]["validation"], "recorded")

    def test_home_cwd_is_stored_as_portable_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write = self._record(Path(tmp), cwd=str(Path.home() / "go" / "run" / "runtime"))

            self.assertEqual(write.payload["provenance"]["cwd"], "~/go/run/runtime")
            self.assertEqual(write.payload["provenance"]["cwd_kind"], "home_relative")

    def test_pending_is_derived_from_canonical_records_without_persisted_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root, assessment="partial")
            store = TaskHistoryStore(root)

            pending = store.pending()
            self.assertEqual([item["task_id"] for item in pending], [write.payload["task_id"]])
            self.assertFalse((root / "state").exists())
            store.record_feedback(
                task_id=write.payload["task_id"],
                completion="completed",
                satisfaction="satisfied",
                comment="已完成",
            )
            self.assertEqual(store.pending(), [])

    def test_git_evidence_rejects_absolute_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FinalizeError, "must be portable"):
                self._record(
                    Path(tmp),
                    git_repositories=[
                        {
                            "repository": "/tmp/repo",
                            "result_commits": [],
                            "delivery": "working_tree",
                            "changed_paths": ["/tmp/repo/file.py"],
                        }
                    ],
                )

    def test_git_evidence_rejects_overlapping_commit_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(FinalizeError, "commit roles overlap"):
                self._record(
                    Path(tmp),
                    git_repositories=[
                        {
                            "repository": ".",
                            "result_commits": ["abcdef12"],
                            "related_commits": ["abcdef12"],
                            "delivery": "committed",
                            "changed_paths": [],
                        }
                    ],
                )

    def test_non_v2_record_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write = self._record(root, assessment="partial")
            legacy = dict(write.payload)
            legacy["schema_version"] = 1
            legacy.pop("scope")
            legacy.pop("classification")
            legacy.pop("relations")
            legacy.pop("extensions")
            legacy["execution_process"] = {"steps": legacy["execution_process"]["steps"]}
            legacy["execution_result"] = {
                "summary": legacy["execution_result"]["summary"],
                "artifacts": [],
                "changed_files": [],
                "validations": [],
                "risks": [],
                "next_steps": [],
            }
            legacy["learning_signal"] = {
                "needs_review": legacy["learning_signal"]["needs_review"],
                "reasons": legacy["learning_signal"]["reasons"],
            }
            write.path.write_text(json.dumps(legacy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            store = TaskHistoryStore(root)
            self.assertFalse(store.doctor()["ok"])
            with self.assertRaisesRegex(FinalizeError, "invalid TaskRecord V2"):
                store.pending()
            with self.assertRaisesRegex(FinalizeError, "invalid TaskRecord V2"):
                store.iter_tasks()


if __name__ == "__main__":
    unittest.main()
