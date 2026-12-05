#!/usr/bin/env python3
"""Workbench governance review contract tests."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from apps.agent import learning
from apps.agent.governance_review import (
    _recommendations,
    auto_promote_confirmed_candidates,
    classify_output_usage,
    collect_repo_learning_sources,
    collect_skill_outputs,
    render_report,
    run_governance_review,
    summarize_schedule_log,
    output_usage_evidence,
)
from apps.agent.learning_config import LearningSourcePolicy


TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 7, 27, 12, 0, tzinfo=TZ)


class GovernanceReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        self.legacy_learning = patch.dict(
            os.environ, {"WB_LEARNING_LEGACY_MIGRATION": "1"}
        )
        self.legacy_learning.start()
        self.addCleanup(self.legacy_learning.stop)

    @patch("apps.agent.governance_review.TaskHistoryStore")
    @patch("apps.agent.governance_review.load_learning_policy")
    def test_host_continuation_exception_is_not_folded_into_partial_report(
        self,
        load_policy,
        history_store,
    ) -> None:
        class HostContinuation(Exception):
            pass

        load_policy.return_value = SimpleNamespace(
            sources=LearningSourcePolicy(
                **{
                    field: field == "task_records"
                    for field in LearningSourcePolicy.model_fields
                }
            )
        )
        history_store.return_value.iter_tasks.return_value = []
        history_store.return_value.review.return_value = {"task_count": 0}

        with self.assertRaises(HostContinuation):
            run_governance_review(
                days=7,
                learning_review=lambda: (_ for _ in ()).throw(HostContinuation()),
                propagate_learning_exceptions=(HostContinuation,),
                dry_run=True,
                at=NOW,
            )

    def test_evidence_coverage_is_reported_without_inventing_finalization_rate(self) -> None:
        payload = {
            "week_key": "2026-W31",
            "window_start": "2026-07-20T00:00:00+08:00",
            "window_end": "2026-07-27T00:00:00+08:00",
            "status": "success",
            "diagnostics": [],
            "scheduler": {"errors": [], "jobs": []},
            "outputs": [],
            "learning_sources": [],
            "promotions": [],
            "task_review": {
                "task_count": 4,
                "repeated_blockers": [],
                "evidence_coverage": {
                    "routing": {
                        "eligible_task_count": 4,
                        "recorded_task_count": 1,
                        "unavailable_task_count": 3,
                        "not_applicable_task_count": 0,
                        "recorded_rate": 0.25,
                    },
                    "component_failures": {"total": 2, "structured": 1},
                    "finalization": {
                        "persisted_task_record_count": 4,
                        "eligible_terminal_count": None,
                        "coverage_rate": None,
                        "status": "denominator_unavailable",
                    },
                },
            },
        }
        payload["recommendations"] = _recommendations(payload)
        report = render_report(payload)

        self.assertIn("路由证据覆盖：`1/4` (`25.0%`", report)
        self.assertIn("状态 `denominator_unavailable`", report)
        self.assertEqual(
            [row["category"] for row in payload["recommendations"]],
            ["evidence_coverage", "evidence_coverage"],
        )

    def test_output_usage_separates_configured_produced_and_consumed(self) -> None:
        old = (NOW - timedelta(days=8)).isoformat()
        recent = (NOW - timedelta(days=1)).isoformat()

        self.assertEqual(
            classify_output_usage(
                inventory={"exists": True, "file_count": 1, "newest_at": old},
                config_ref_count=1,
                task_ref_count=0,
                cutoff=NOW - timedelta(days=7),
            ),
            "lifecycle_handoff",
        )
        self.assertEqual(
            classify_output_usage(
                inventory={"exists": True, "file_count": 1, "newest_at": old},
                config_ref_count=0,
                task_ref_count=0,
                cutoff=NOW - timedelta(days=7),
            ),
            "lifecycle_handoff",
        )
        self.assertEqual(
            classify_output_usage(
                inventory={"exists": True, "file_count": 1, "newest_at": recent},
                config_ref_count=0,
                task_ref_count=0,
                cutoff=NOW - timedelta(days=7),
            ),
            "produced",
        )
        consumed = output_usage_evidence(
            inventory={"exists": True, "file_count": 1, "newest_at": recent},
            config_ref_count=1,
            task_ref_count=1,
            cutoff=NOW - timedelta(days=7),
        )
        self.assertEqual(consumed["state"], "consumed")
        self.assertTrue(consumed["configured"])
        self.assertTrue(consumed["produced"])
        self.assertTrue(consumed["consumed"])

    def test_repo_learning_sources_are_metadata_only_and_candidate_gated(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for path in (
                root / "configs" / "projects",
                root / "configs" / "local",
                root / "documents" / "designs" / "contracts",
                root / "rules",
                root / "skills",
                root / "skills" / "public" / "wb-public",
                root / "skills" / "internal" / "sn-private",
                root / "baigong" / "skills" / "project-skill",
                root / "history" / "tasks",
                root / "outputs" / "wb-lifecycle",
                root / "baigong" / "knowledge",
                root / "baigong" / "documents" / "insights",
                root / "baigong" / "memory",
            ):
                path.mkdir(parents=True, exist_ok=True)
            secret = "test-only-provider-transcript-secret-value"
            (root / "configs" / "projects" / "baigong.yaml").write_text(
                "name: baigong\n",
                encoding="utf-8",
            )
            (root / "configs" / "learning.yaml").write_text(
                "review: metadata\n",
                encoding="utf-8",
            )
            (root / "configs" / "skills.yaml").write_text(
                """schema_version: 4
skills:
  wb-public:
    enabled: true
    structure: {scope: public, dependencies: []}
  sn-private:
    enabled: true
    structure: {scope: workbench, dependencies: []}
  project-skill:
    enabled: true
    structure: {scope: project, project: baigong, dependencies: []}
    projects: [baigong]
""",
                encoding="utf-8",
            )
            for source in (
                root / "skills" / "public" / "wb-public",
                root / "skills" / "internal" / "sn-private",
                root / "baigong" / "skills" / "project-skill",
            ):
                (source / "SKILL.md").write_text("# skill\n", encoding="utf-8")
            (root / "configs" / "local" / "learning.yaml").write_text(
                secret,
                encoding="utf-8",
            )
            (root / "configs" / "provider-token.yaml").write_text(
                secret,
                encoding="utf-8",
            )
            (root / "baigong" / "knowledge" / "index.json").write_text(
                secret,
                encoding="utf-8",
            )
            (root / "baigong" / "knowledge" / "document.md").write_text(
                secret,
                encoding="utf-8",
            )
            task_records = [
                {
                    "task_id": "task-20260727-120000-abcdef12",
                    "extensions": {
                        "wb_learning": {
                            "resolutions": [{"fingerprint": "sha256:" + "a" * 64}]
                        }
                    },
                }
            ]
            policy = LearningSourcePolicy(
                **{field: True for field in LearningSourcePolicy.model_fields}
            )

            rows = collect_repo_learning_sources(
                root=root,
                policy=policy,
                task_records=task_records,
                outputs=[{"usage": "lifecycle_handoff"}],
                scheduler={"jobs": [], "errors": [], "warnings": []},
                diagnostics=[],
            )

        by_source = {row["source"]: row for row in rows}
        encoded = json.dumps(rows, ensure_ascii=False)
        self.assertNotIn(secret, encoded)
        self.assertEqual(
            by_source["task_records"]["candidate_gate"],
            "canonical_task_record",
        )
        self.assertEqual(by_source["task_records"]["resolution_count"], 1)
        self.assertTrue(
            all(
                row["candidate_gate"] == "observation_only"
                for row in rows
                if row["source"] not in {"task_records", "session_digests"}
            )
        )
        self.assertEqual(
            by_source["session_digests"]["candidate_gate"],
            "redacted_session_digest",
        )
        self.assertEqual(
            by_source["registered_outputs"]["usage_counts"],
            {"lifecycle_handoff": 1},
        )
        self.assertEqual(by_source["knowledge_metadata"]["file_count"], 1)
        self.assertEqual(by_source["configs"]["file_count"], 3)
        self.assertEqual(by_source["skills"]["file_count"], 3)

    def test_repo_learning_sources_reject_project_root_symlink_escape(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temp,
            tempfile.TemporaryDirectory() as outside,
        ):
            root = Path(temp)
            outside_root = Path(outside)
            (root / "configs" / "projects").mkdir(parents=True)
            (root / "configs" / "projects" / "baigong.yaml").write_text(
                "name: baigong\n",
                encoding="utf-8",
            )
            (outside_root / "memory").mkdir()
            secret = "test-only-outside-repository-secret"
            (outside_root / "memory" / "preferences.md").write_text(
                secret,
                encoding="utf-8",
            )
            (root / "baigong").symlink_to(outside_root, target_is_directory=True)
            policy = LearningSourcePolicy(
                **{
                    field: source == "memory"
                    for field, source in (
                        (field, field) for field in LearningSourcePolicy.model_fields
                    )
                }
            )

            rows = collect_repo_learning_sources(
                root=root,
                policy=policy,
                task_records=[],
                outputs=[],
                scheduler={"jobs": [], "errors": [], "warnings": []},
                diagnostics=[],
            )

        memory = next(row for row in rows if row["source"] == "memory")
        self.assertEqual(memory["file_count"], 0)
        self.assertEqual(memory["unsafe_root_count"], 1)
        self.assertEqual(memory["status"], "degraded")
        self.assertEqual(
            memory["diagnostics"],
            [{"code": "unsafe_roots_skipped", "count": 1}],
        )
        self.assertNotIn(secret, json.dumps(rows, ensure_ascii=False))

    def test_registered_outputs_respect_disabled_config_reference_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "configs" / "projects").mkdir(parents=True)
            (root / "configs" / "projects" / "baigong.yaml").write_text(
                "name: baigong\n",
                encoding="utf-8",
            )
            (root / "configs" / "skills.yaml").write_text(
                "\n".join(
                    [
                        "skills:",
                        "  demo:",
                        "    enabled: true",
                        "    projects: [baigong]",
                        "    data:",
                        "      output:",
                        "        outputs: <repo>/<project>/outputs/demo",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            output = root / "baigong" / "outputs" / "demo"
            output.mkdir(parents=True)
            (output / "result.md").write_text("result\n", encoding="utf-8")
            (root / "configs" / "ordinary.yaml").write_text(
                "consumer: baigong/outputs/demo\n",
                encoding="utf-8",
            )

            rows = collect_skill_outputs(
                root=root,
                cutoff=NOW,
                task_records=[],
                include_config_references=False,
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["config_refs"], [])

    def test_metadata_inventory_enforces_entry_budget_before_full_directory_walk(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            knowledge = root / "baigong" / "knowledge"
            knowledge.mkdir(parents=True)
            for index in range(10):
                (knowledge / f"document-{index}.md").write_text(
                    "body\n",
                    encoding="utf-8",
                )
            (root / "configs" / "projects").mkdir(parents=True)
            (root / "configs" / "projects" / "baigong.yaml").write_text(
                "name: baigong\n",
                encoding="utf-8",
            )
            policy = LearningSourcePolicy(
                **{
                    field: field == "knowledge_metadata"
                    for field in LearningSourcePolicy.model_fields
                }
            )

            with patch(
                "apps.agent.governance_review.MAX_INVENTORY_ENTRIES",
                3,
            ):
                rows = collect_repo_learning_sources(
                    root=root,
                    policy=policy,
                    task_records=[],
                    outputs=[],
                    scheduler={"jobs": [], "errors": [], "warnings": []},
                    diagnostics=[],
                )

        knowledge_row = next(
            row for row in rows if row["source"] == "knowledge_metadata"
        )
        self.assertTrue(knowledge_row["truncated"])
        self.assertEqual(knowledge_row["visited_entry_count"], 3)
        self.assertEqual(knowledge_row["status"], "degraded")
        self.assertEqual(
            knowledge_row["diagnostics"],
            [{"code": "inventory_truncated", "visited_entry_count": 3}],
        )

    def test_scheduler_log_summary_keeps_metadata_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stdout = root / "stdout.log"
            stderr = root / "stderr.log"
            secret = "sensitive-provider-transcript"
            stdout.write_text(secret, encoding="utf-8")

            payload = summarize_schedule_log(
                stdout_path=stdout,
                stderr_path=stderr,
                cutoff=NOW - timedelta(days=3650),
            )

        encoded = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(payload["status"], "recent")
        self.assertEqual(payload["stdout"]["bytes"], len(secret))
        self.assertNotIn(secret, encoded)

    def test_newer_stdout_marks_prior_stderr_as_recovered(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stdout = root / "stdout.log"
            stderr = root / "stderr.log"
            stderr.write_text("old failure\n", encoding="utf-8")
            stdout.write_text("later success\n", encoding="utf-8")
            stderr_at = (NOW - timedelta(days=2)).timestamp()
            stdout_at = (NOW - timedelta(days=1)).timestamp()
            os.utime(stderr, (stderr_at, stderr_at))
            os.utime(stdout, (stdout_at, stdout_at))

            payload = summarize_schedule_log(
                stdout_path=stdout,
                stderr_path=stderr,
                cutoff=NOW - timedelta(days=7),
            )

        self.assertEqual(payload["status"], "recovered_after_stderr")

    @patch("apps.agent.governance_review.PromotionManager")
    @patch("apps.agent.governance_review.CandidateStore")
    def test_auto_promotion_requires_explicit_auto_apply(
        self,
        candidate_store_class,
        promotion_manager_class,
    ) -> None:
        store = candidate_store_class.return_value
        store.list.return_value = [Path("candidate.md")]
        store.show.return_value = SimpleNamespace(
            frontmatter=SimpleNamespace(
                candidate_id="lc-20260727-aaaaaaaa",
                confirmation=SimpleNamespace(
                    status="approved",
                    auto_apply=False,
                ),
                target=SimpleNamespace(type="memory"),
                scope=SimpleNamespace(kind="repo", project_ids=[]),
            )
        )

        result = auto_promote_confirmed_candidates()

        self.assertEqual(result, [])
        promotion_manager_class.return_value.plan.assert_not_called()
        promotion_manager_class.return_value.complete.assert_not_called()

    @patch(
        "apps.agent.governance_review.evaluate_candidate",
        return_value={"status": "pass", "evaluation_ref": "evaluation.json"},
    )
    @patch("apps.agent.governance_review.PromotionManager")
    @patch("apps.agent.governance_review.CandidateStore")
    def test_delegated_auto_apply_remains_handoff(
        self,
        candidate_store_class,
        promotion_manager_class,
        _evaluate_candidate,
    ) -> None:
        store = candidate_store_class.return_value
        store.list.return_value = [Path("candidate.md")]
        store.show.return_value = SimpleNamespace(
            frontmatter=SimpleNamespace(
                candidate_id="lc-20260727-bbbbbbbb",
                confirmation=SimpleNamespace(
                    status="approved",
                    auto_apply=True,
                ),
                target=SimpleNamespace(type="skill"),
                scope=SimpleNamespace(kind="repo", project_ids=[]),
            )
        )
        manager = promotion_manager_class.return_value
        manager.plan.return_value = {
            "owner_kind": "skill",
            "owner_id": "sn-create-skill",
        }

        result = auto_promote_confirmed_candidates()

        self.assertEqual(result[0]["status"], "handoff")
        self.assertEqual(result[0]["owner_id"], "sn-create-skill")
        manager.complete.assert_not_called()

    @patch(
        "apps.agent.governance_review.promote_memory_candidate",
        side_effect=RuntimeError("owner readback failed"),
    )
    @patch(
        "apps.agent.governance_review.evaluate_candidate",
        return_value={"status": "pass", "evaluation_ref": "evaluation.json"},
    )
    @patch("apps.agent.governance_review.PromotionManager")
    @patch("apps.agent.governance_review.CandidateStore")
    def test_direct_auto_apply_failure_is_reported_and_candidate_retained(
        self,
        candidate_store_class,
        promotion_manager_class,
        _evaluate_candidate,
        _promote_memory_candidate,
    ) -> None:
        store = candidate_store_class.return_value
        store.list.return_value = [Path("candidate.md")]
        store.show.return_value = SimpleNamespace(
            frontmatter=SimpleNamespace(
                candidate_id="lc-20260727-cccccccc",
                confirmation=SimpleNamespace(
                    status="approved",
                    auto_apply=True,
                ),
                target=SimpleNamespace(type="memory"),
                scope=SimpleNamespace(kind="repo", project_ids=[]),
            )
        )
        manager = promotion_manager_class.return_value
        manager.plan.return_value = {
            "owner_kind": "manager",
            "owner_id": "sn-memory",
        }

        result = auto_promote_confirmed_candidates()

        self.assertEqual(result[0]["status"], "failed")
        self.assertNotIn("owner readback failed", json.dumps(result))
        store.show.assert_called_once()

    @patch(
        "apps.agent.governance_review.evaluate_candidate",
        return_value={"status": "pass", "evaluation_ref": "evaluation.json"},
    )
    @patch("apps.agent.governance_review.PromotionManager")
    @patch("apps.agent.governance_review.CandidateStore")
    def test_multi_project_auto_promotion_keeps_per_project_partial_state(
        self,
        candidate_store_class,
        promotion_manager_class,
        _evaluate_candidate,
    ) -> None:
        store = candidate_store_class.return_value
        store.list.return_value = [Path("candidate.md")]
        store.show.return_value = SimpleNamespace(
            frontmatter=SimpleNamespace(
                candidate_id="lc-20260727-dddddddd",
                confirmation=SimpleNamespace(status="approved", auto_apply=True),
                target=SimpleNamespace(type="insight"),
                scope=SimpleNamespace(
                    kind="multi_project",
                    project_ids=["baigong", "shuheng"],
                ),
            )
        )
        manager = promotion_manager_class.return_value
        manager.plan.return_value = {
            "owner_kind": "self",
            "owner_id": "sn-learning",
        }
        manager.complete.side_effect = [
            {"status": "partial"},
            RuntimeError("owner readback failed"),
        ]

        result = auto_promote_confirmed_candidates()

        self.assertEqual(result[0]["status"], "failed")
        self.assertEqual(
            [row["status"] for row in result[0]["project_results"]],
            ["partial", "failed"],
        )
        self.assertNotIn("owner readback failed", json.dumps(result))

    @patch("apps.agent.governance_review.command_diagnostic")
    @patch("apps.agent.governance_review.load_learning_policy")
    def test_governance_repo_health_covers_every_registered_project(
        self,
        load_policy,
        command_diagnostic,
    ) -> None:
        load_policy.return_value = SimpleNamespace(
            sources=LearningSourcePolicy(
                **{
                    field: field == "validation"
                    for field in LearningSourcePolicy.model_fields
                }
            )
        )
        command_diagnostic.return_value = {"ok": True}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project_root = root / "configs" / "projects"
            project_root.mkdir(parents=True)
            for project_id in ("baigong", "guanlan", "shuheng"):
                (project_root / f"{project_id}.yaml").write_text(
                    f"id: {project_id}\n",
                    encoding="utf-8",
                )

            payload = run_governance_review(
                days=7,
                learning_review=lambda: {"status": "unused"},
                dry_run=True,
                root=root,
                at=NOW,
            )

        health_ids = [
            row["id"]
            for row in payload["diagnostics"]
            if row["id"].startswith("repo-health:")
        ]
        self.assertEqual(
            health_ids,
            ["repo-health:baigong", "repo-health:guanlan", "repo-health:shuheng"],
        )
        health_projects = [
            call.args[0][3]
            for call in command_diagnostic.call_args_list
            if "wb-repo" in call.args[0]
        ]
        self.assertEqual(health_projects, ["baigong", "guanlan", "shuheng"])

    @patch("apps.agent.governance_review.run_journal.write_text")
    @patch("apps.agent.governance_review.run_journal.write_json")
    @patch("apps.agent.governance_review.run_journal.begin_configured_run")
    @patch("apps.agent.governance_review.auto_promote_confirmed_candidates")
    @patch("apps.agent.governance_review.load_learning_policy")
    def test_promotion_failure_marks_governance_review_partial(
        self,
        load_policy,
        auto_promote,
        begin_run,
        _write_json,
        _write_text,
    ) -> None:
        load_policy.return_value = SimpleNamespace(
            sources=LearningSourcePolicy(
                **{
                    field: False
                    for field in LearningSourcePolicy.model_fields
                }
            )
        )
        auto_promote.return_value = [
            {
                "candidate_id": "lc-20260727-dddddddd",
                "status": "failed",
                "target_type": "memory",
                "error": {"present": True},
            }
        ]

        with tempfile.TemporaryDirectory() as temp:
            payload = run_governance_review(
                days=7,
                learning_review=lambda: {"status": "ok"},
                root=Path(temp),
                at=NOW,
            )

        self.assertFalse(payload["ok"])
        self.assertEqual(payload["status"], "partial")
        self.assertIn(
            "learning-promotion:lc-20260727-dddddddd",
            payload["hard_failures"],
        )
        self.assertTrue(
            any(
                item["severity"] == "high"
                and item["category"] == "learning_promotion"
                and "lc-20260727-dddddddd" in item["recommendation"]
                for item in payload["recommendations"]
            )
        )
        begin_run.return_value.finish.assert_called_once_with("partial")

    @patch("apps.agent.learning.load_learning_policy")
    @patch("apps.agent.learning.run_governance_review")
    def test_cli_dry_run_disables_candidate_writes_and_promotions(
        self,
        run_review,
        load_policy,
    ) -> None:
        load_policy.return_value = argparse.Namespace(
            review=argparse.Namespace(
                scheduled_window_days=7,
                interactive_window_days=30,
            )
        )
        run_review.return_value = {
            "ok": True,
            "status": "success",
            "week_key": "2026-W31",
            "window_start": NOW.isoformat(),
            "window_end": NOW.isoformat(),
            "task_review": {"task_count": 0},
            "outputs": [],
            "promotions": [],
            "diagnostics": [],
            "scheduler": {"jobs": []},
            "recommendations": [],
        }
        args = learning.build_parser().parse_args(
            [
                "governance-review",
                "--mode",
                "scheduled",
                "--write-candidates",
                "--dry-run",
                "--json",
            ]
        )

        self.assertEqual(learning.cmd_governance_review(args), 0)

        self.assertTrue(run_review.call_args.kwargs["dry_run"])
        review_callback = run_review.call_args.kwargs["learning_review"]
        with patch("apps.agent.learning._review_result") as review_result:
            review_result.return_value = {"status": "ok"}
            review_callback()
            self.assertFalse(review_result.call_args.args[0].write_candidates)


if __name__ == "__main__":
    unittest.main()
