#!/usr/bin/env python3
"""Learning evidence gates and deterministic review tests."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from apps.agent.finalize import TaskHistoryStore
from apps.agent.learning_config import LearningPolicy
from apps.agent.learning_evidence import (
    LearningEvidenceError,
    canonical_task_evidence_index,
    derive_resolved_fingerprints,
    evidence_fingerprint,
    review_records,
    validate_model_synthesis,
)


TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 7, 27, 12, 0, tzinfo=TZ)
POLICY = LearningPolicy.model_validate(
    {
        "sources": {
            "task_records": True,
            "session_digests": True,
            "repository_contracts": True,
            "rules": True,
            "skills": True,
            "configs": True,
            "registered_outputs": True,
            "scheduler": True,
            "validation": True,
            "lifecycle_reports": True,
            "insights": True,
            "memory": True,
            "knowledge_metadata": True,
        },
        "review": {
            "interactive_window_days": 30,
            "scheduled_window_days": 7,
            "max_task_records": 2,
        },
        "signals": {
            "repeated_friction_min_count": 2,
            "validated_success_min_count": 2,
            "stable_method_min_count": 2,
        },
        "candidates": {
            "max_per_run": 5,
            "max_evidence_refs": 20,
        },
    }
)


def task(
    number: int,
    *,
    days_ago: int = 0,
    assessment: str = "partial",
    reasons: list[str] | None = None,
    historical: bool = False,
    routing_quality: str = "unknown",
    actual_skill: str = "wb-work",
    expected_skill: str | None = None,
    contract_ref: str | None = None,
    feedback_completion: str = "unknown",
    result_commit: str | None = None,
    steps: list[dict] | None = None,
) -> dict:
    stamp = NOW - timedelta(days=days_ago, minutes=number)
    extensions = (
        {"historical_backfill": {"source_kind": "test"}}
        if historical
        else {}
    )
    contracts = (
        [{"ref": contract_ref, "summary": "当前契约"}]
        if contract_ref
        else []
    )
    repositories = (
        [
            {
                "repository": ".",
                "result_commits": [result_commit],
            }
        ]
        if result_commit
        else []
    )
    return {
        "task_id": f"task-20260727-1200{number:02d}-{number:08x}",
        "project_id": "global",
        "scope": {"kind": "global", "project_ids": []},
        "classification": {
            "task_type": "implementation",
            "tags": ["historical-backfill"] if historical else [],
        },
        "routing_trace": {
            "status": "recorded",
            "final_owner": {"skill": actual_skill},
        },
        "execution_process": {"steps": steps or [], "attempts": []},
        "agent_assessment": {"status": assessment},
        "execution_result": {"validations": [{"summary": "reported"}]},
        "evidence_quality": {
            "source": "derived" if historical else "native",
            "validation": "recorded",
        },
        "git_evidence": {
            "status": "recorded" if result_commit else "not_recorded",
            "repositories": repositories,
        },
        "decision_context": {"contracts": contracts},
        "user_feedback": {
            "status": "received" if routing_quality != "unknown" or feedback_completion != "unknown" else "not_requested",
            "completion": feedback_completion,
            "satisfaction": "unknown",
            "routing_quality": routing_quality,
            "expected_skill": expected_skill,
        },
        "learning_signal": {
            "needs_review": bool(reasons),
            "reasons": reasons or [],
        },
        "extensions": extensions,
        "created_at": stamp.isoformat(),
        "finalized_at": stamp.isoformat(),
        "updated_at": stamp.isoformat(),
    }


class LearningEvidenceTest(unittest.TestCase):
    def test_fingerprint_uses_only_source_ref_and_signal(self) -> None:
        first = evidence_fingerprint(
            "task_record",
            "task-1#/learning_signal/reasons/x",
            "repeated_friction",
        )
        second = evidence_fingerprint(
            "task_record",
            "task-1#/learning_signal/reasons/x",
            "repeated_friction",
        )
        changed = evidence_fingerprint(
            "task_record",
            "task-1#/learning_signal/reasons/y",
            "repeated_friction",
        )
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed)

    def test_single_failure_is_insufficient_but_two_native_tasks_are_eligible(self) -> None:
        one = review_records(
            [task(1, reasons=["agent_assessment:partial"])],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        two = review_records(
            [
                task(1, reasons=["agent_assessment:partial"]),
                task(2, reasons=["agent_assessment:partial"]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        self.assertEqual(one.result["signals"][0]["gate_status"], "insufficient")
        self.assertEqual(two.result["signals"][0]["gate_status"], "eligible")

    def test_review_window_is_half_open_at_explicit_end(self) -> None:
        bundle = review_records(
            [
                task(1, reasons=["agent_assessment:partial"]),
                task(2, reasons=["agent_assessment:partial"], days_ago=-1),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        self.assertEqual(1, bundle.result["stats"]["input_total"])

    def test_historical_only_never_becomes_eligible(self) -> None:
        bundle = review_records(
            [
                task(1, reasons=["agent_assessment:partial"], historical=True),
                task(2, reasons=["agent_assessment:partial"], historical=True),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        self.assertEqual(bundle.result["signals"][0]["gate_status"], "insufficient")

    def test_contract_reuse_remains_preview_even_when_user_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            contract = root / "rules.md"
            contract.write_text("current", encoding="utf-8")
            unconfirmed = review_records(
                [
                    task(1, assessment="success", contract_ref="rules.md"),
                    task(2, assessment="success", contract_ref="rules.md"),
                ],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                root=root,
            )
            confirmed = review_records(
                [
                    task(
                        1,
                        assessment="success",
                        contract_ref="rules.md",
                        feedback_completion="completed",
                    ),
                    task(2, assessment="success", contract_ref="rules.md"),
                ],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                root=root,
            )
        success_unconfirmed = next(
            item for item in unconfirmed.result["signals"]
            if item["signal_type"] == "validated_success"
        )
        success_confirmed = next(
            item for item in confirmed.result["signals"]
            if item["signal_type"] == "validated_success"
        )
        self.assertEqual(success_unconfirmed["gate_status"], "preview_only")
        self.assertEqual(success_confirmed["gate_status"], "preview_only")
        self.assertEqual(confirmed.eligible_topics, {})

    def test_contract_reuse_does_not_duplicate_stable_method(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "rules.md").write_text("current contract", encoding="utf-8")
            bundle = review_records(
                [
                    task(1, assessment="success", contract_ref="rules.md"),
                    task(2, assessment="success", contract_ref="rules.md"),
                ],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                root=root,
            )
        self.assertEqual(
            [item["signal_type"] for item in bundle.result["signals"]],
            ["validated_success"],
        )

    def test_registered_public_skill_contract_is_a_skill_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "configs" / "skills.yaml"
            config.parent.mkdir(parents=True)
            (root / "configs" / "projects").mkdir()
            config.write_text(
                """schema_version: 4
skills:
  wb-demo:
    enabled: true
    structure: {scope: public, dependencies: []}
""",
                encoding="utf-8",
            )
            contract = root / "skills" / "public" / "wb-demo" / "SKILL.md"
            contract.parent.mkdir(parents=True)
            contract.write_text("# wb-demo\n", encoding="utf-8")
            bundle = review_records(
                [
                    task(1, assessment="success", contract_ref="skills/public/wb-demo/SKILL.md"),
                    task(2, assessment="success", contract_ref="skills/public/wb-demo/SKILL.md"),
                ],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                root=root,
            )

        signal = next(
            item
            for item in bundle.result["signals"]
            if item["signal_type"] == "validated_success"
        )
        self.assertEqual(signal["target_type"], "skill")

    def test_missing_and_pending_contracts_are_not_current_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pending = root / "documents" / "designs" / "pending" / "draft.md"
            pending.parent.mkdir(parents=True)
            pending.write_text("draft", encoding="utf-8")
            bundle = review_records(
                [
                    task(1, assessment="success", contract_ref="missing.md"),
                    task(
                        2,
                        assessment="success",
                        contract_ref="documents/designs/pending/draft.md",
                    ),
                ],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                root=root,
            )

        self.assertEqual(bundle.result["signals"], [])

    def test_routing_mismatch_requires_two_confirmed_incorrect(self) -> None:
        one = review_records(
            [
                task(
                    1,
                    routing_quality="incorrect",
                    actual_skill="sn-chat",
                    expected_skill="wb-repo",
                )
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        two = review_records(
            [
                task(
                    1,
                    routing_quality="incorrect",
                    actual_skill="sn-chat",
                    expected_skill="wb-repo",
                ),
                task(
                    2,
                    routing_quality="incorrect",
                    actual_skill="sn-chat",
                    expected_skill="wb-repo",
                ),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        routing_one = next(
            item for item in one.result["signals"]
            if item["signal_type"] == "routing_mismatch"
        )
        routing_two = next(
            item for item in two.result["signals"]
            if item["signal_type"] == "routing_mismatch"
        )
        self.assertEqual(routing_one["gate_status"], "insufficient")
        self.assertEqual(routing_two["gate_status"], "eligible")

    def test_scheduled_review_never_infers_preference(self) -> None:
        with self.assertRaisesRegex(LearningEvidenceError, "must not infer"):
            review_records(
                [],
                mode="scheduled",
                days=7,
                policy=POLICY,
                now=NOW,
                explicit_preferences=["以后默认先给结论"],
            )
        interactive = review_records(
            [],
            mode="interactive",
            days=30,
            policy=POLICY,
            now=NOW,
            explicit_preferences=["以后默认先给结论"],
        )
        self.assertEqual(
            interactive.result["signals"][0]["signal_type"],
            "stable_preference",
        )
        self.assertEqual(
            interactive.result["signals"][0]["gate_status"],
            "preview_only",
        )

    def test_original_input_is_an_explicit_request_but_not_a_stable_preference(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = TaskHistoryStore(root / "history" / "tasks")
            write = store.record(
                project_id="global",
                title="检查学习证据派生",
                goal="验证原始输入不会扩大为稳定偏好",
                original_inputs=["检查当前实现是否需要优化"],
                steps=[
                    {
                        "skill": "sn-learning",
                        "why": "验证证据语义",
                        "what": "生成 canonical evidence index",
                        "how": "执行本地确定性派生",
                        "status": "completed",
                        "result": "完成派生检查",
                    }
                ],
                assessment="success",
                assessment_summary="证据派生完成",
                result_summary="获得 canonical evidence index",
                validations=["canonical evidence: passed"],
                feedback_mode="not-needed",
                feedback_reason="本地确定性验证已完成",
            )
            index = canonical_task_evidence_index(
                [write.payload],
                root=root,
            )
        input_signals = {
            row["signal"]
            for row in index.values()
            if row["canonical_ref"].endswith("#/original_inputs/0")
        }

        self.assertEqual(input_signals, {"explicit_request"})

    def test_failed_wb_skill_steps_remain_component_friction_after_task_success(
        self,
    ) -> None:
        failed_step = {
            "sequence": 1,
            "skill": "sn-model",
            "why": "执行模型阶段",
            "what": "生成结构化结果",
            "how": "调用固定 stage",
            "status": "failed",
            "failure_code": "no-output",
            "result": "由后续恢复路径完成任务",
        }
        bundle = review_records(
            [
                task(1, assessment="success", steps=[failed_step]),
                task(2, assessment="success", steps=[failed_step]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )

        friction = next(
            row
            for row in bundle.result["signals"]
            if row["signal_type"] == "repeated_friction"
        )
        self.assertEqual(friction["gate_status"], "eligible")
        self.assertEqual(friction["target_type"], "skill")
        self.assertEqual(friction["scope"], {"kind": "repo", "project_ids": []})

    def test_unstructured_or_stale_component_failure_is_trend_only(self) -> None:
        legacy_step = {
            "sequence": 1,
            "skill": "sn-model",
            "why": "执行模型阶段",
            "what": "生成结构化结果",
            "how": "调用历史 stage",
            "status": "failed",
            "result": "由恢复路径完成",
        }
        stale_stage_step = {
            **legacy_step,
            # Historical, intentionally unregistered Stage used to verify that
            # stale component failures never become current learning signals.
            "stage": "wb-retired.critic",
            "failure_code": "no-output",
        }
        legacy = review_records(
            [
                task(1, assessment="success", steps=[legacy_step]),
                task(2, assessment="success", steps=[legacy_step]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        stale = review_records(
            [
                task(1, assessment="success", steps=[stale_stage_step]),
                task(2, assessment="success", steps=[stale_stage_step]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )

        self.assertEqual(legacy.result["signals"][0]["gate_status"], "insufficient")
        self.assertEqual(stale.result["signals"][0]["gate_status"], "insufficient")

    def test_removed_wb_skill_failure_is_not_a_current_signal(self) -> None:
        removed_step = {
            "sequence": 1,
            "skill": "wb-runtime",
            "why": "历史执行",
            "what": "历史检查",
            "how": "旧 owner",
            "status": "failed",
            "failure_code": "no-output",
            "result": "历史记录",
        }
        bundle = review_records(
            [
                task(1, assessment="success", steps=[removed_step]),
                task(2, assessment="success", steps=[removed_step]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )

        self.assertEqual(bundle.result["signals"], [])

    def test_resolved_fingerprint_is_full_scan_and_exact(self) -> None:
        records = [
            task(1, reasons=["agent_assessment:partial"], days_ago=40),
            task(2, reasons=["agent_assessment:partial"]),
            task(3, reasons=["agent_assessment:partial"]),
        ]
        resolved = evidence_fingerprint(
            "task_record",
            f"{records[1]['task_id']}#/learning_signal/reasons/agent_assessment-partial",
            "repeated_friction",
        )
        records[0]["extensions"]["wb_learning"] = {
            "schema_version": 1,
            "resolutions": [
                {
                    "fingerprint": resolved,
                    "status": "rejected",
                }
            ],
        }
        bundle = review_records(
            records,
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        self.assertIn(resolved, derive_resolved_fingerprints(records))
        signal = bundle.result["signals"][0]
        self.assertEqual(len(signal["evidence_refs"]), 1)
        self.assertNotIn(resolved, signal["evidence_refs"])

    def test_superseded_task_is_excluded_but_its_resolutions_still_apply(self) -> None:
        superseded = task(1, reasons=["agent_assessment:partial"])
        current = task(2, reasons=["agent_assessment:partial"])
        replacement = task(3, assessment="success")
        replacement["relations"] = {
            "supersedes_task_ids": [superseded["task_id"]],
        }
        current_fingerprint = evidence_fingerprint(
            "task_record",
            f"{current['task_id']}#/learning_signal/reasons/agent_assessment-partial",
            "repeated_friction",
        )
        superseded["extensions"]["wb_learning"] = {
            "schema_version": 1,
            "resolutions": [
                {
                    "fingerprint": current_fingerprint,
                    "status": "rejected",
                }
            ],
        }

        bundle = review_records(
            [superseded, current, replacement],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )

        self.assertIn(current_fingerprint, bundle.resolved_fingerprints)
        self.assertEqual(bundle.result["stats"]["input_total"], 2)
        self.assertEqual(bundle.result["signals"][0]["gate_status"], "resolved")
        self.assertEqual(bundle.result["signals"][0]["evidence_refs"], [])

    def test_deterministic_truncation_reports_discarded_count(self) -> None:
        records = [
            task(1, reasons=["agent_assessment:partial"]),
            task(2, reasons=["agent_assessment:partial"]),
            task(3, reasons=["agent_assessment:partial"]),
        ]
        bundle = review_records(
            records,
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        self.assertTrue(bundle.result["truncated"])
        self.assertEqual(
            bundle.result["stats"],
            {"input_total": 3, "used": 2, "discarded": 1},
        )

    def test_model_draft_cannot_invent_evidence_or_confirmation(self) -> None:
        bundle = review_records(
            [
                task(1, reasons=["agent_assessment:partial"]),
                task(2, reasons=["agent_assessment:partial"]),
            ],
            mode="scheduled",
            days=7,
            policy=POLICY,
            now=NOW,
        )
        signal = bundle.result["signals"][0]
        base = {
            "topic_key": signal["topic_key"],
            "target_type": "insight",
            "scope": signal["scope"],
            "signal_types": ["repeated_friction"],
            "evidence_refs": signal["evidence_refs"],
            "problem": "重复摩擦",
            "transferable": "复用本地门禁",
            "non_transferable": "单次上下文",
            "blast_radius": "学习控制面",
            "validation": "定向测试通过",
        }
        accepted = validate_model_synthesis(
            {"candidate_drafts": [base]},
            bundle=bundle,
            max_candidates=5,
        )
        self.assertEqual(len(accepted), 1)
        invented = deepcopy(base)
        invented["evidence_refs"] = ["sha256:" + "f" * 64]
        with self.assertRaisesRegex(LearningEvidenceError, "unapproved evidence"):
            validate_model_synthesis(
                {"candidate_drafts": [invented]},
                bundle=bundle,
                max_candidates=5,
            )
        with self.assertRaisesRegex(LearningEvidenceError, "only candidate_drafts"):
            validate_model_synthesis(
                {"candidate_drafts": [base], "confirmed": True},
                bundle=bundle,
                max_candidates=5,
            )


if __name__ == "__main__":
    unittest.main()
