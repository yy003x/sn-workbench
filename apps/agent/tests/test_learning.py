#!/usr/bin/env python3
"""sn-learning configuration and effective view tests."""

from __future__ import annotations

import json
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

from apps.agent import learning, learning_config
from apps.agent.learning_evidence import ReviewBundle, evidence_fingerprint


class LearningConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.caller = mock.patch.dict(
            os.environ,
            {
                "WB_MODEL_CALLER": "headless",
                "WB_LEARNING_LEGACY_MIGRATION": "1",
            },
        )
        self.caller.start()

    def tearDown(self) -> None:
        self.caller.stop()

    def _write(self, directory: str, name: str, text: str) -> Path:
        path = Path(directory) / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_synthesis_sends_self_contained_model_request(self) -> None:
        completed = {"status": "succeeded", "output": '{"candidate_drafts":[]}', "receipt": {}}
        with mock.patch.object(
            learning,
            "execute_request",
            return_value=completed,
        ) as run:
            result = learning._run_synthesis(
                "sn-learning.review_synthesis",
                "private prompt",
            )

        self.assertEqual(result, '{"candidate_drafts":[]}')
        request = run.call_args.args[0]
        self.assertEqual(request["schema_version"], "ModelExecutionRequest/v1")
        self.assertEqual(request["source"]["skill"], "sn-learning")

    def test_current_effective_config_resolves_all_provenance(self) -> None:
        payload = learning_config.effective_config()

        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["policy"]["signals"]["repeated_friction_min_count"], 2)
        self.assertTrue(payload["policy"]["sources"]["task_records"])
        # 非 gate 源只校验存在与类型；开关随 configs/learning.yaml 收缩策略变化。
        self.assertIsInstance(
            payload["policy"]["sources"]["knowledge_metadata"], bool
        )
        self.assertEqual(
            payload["paths"]["candidate_root"],
            "runs/global/wb-learning/candidates",
        )
        self.assertEqual(payload["paths"]["evidence_root"], "history/tasks")
        self.assertIn("global", payload["paths"]["projects"])
        self.assertEqual(
            {item["target_type"] for item in payload["targets"]},
            learning_config.TARGET_TYPES,
        )
        self.assertTrue(
            all(item["readback"]["available"] for item in payload["targets"])
        )
        code_target = next(
            item for item in payload["targets"] if item["target_type"] == "code"
        )
        self.assertEqual(
            code_target["readback"]["contract"],
            "skills/public/wb-work/SKILL.md",
        )
        self.assertEqual(code_target["owner_source"], "configs/skills.yaml")
        self.assertTrue(
            payload["model_stages"][0]["resolved_stage"].startswith("sn-learning.")
        )
        self.assertTrue(payload["schedule"]["resolved_job"])
        self.assertGreaterEqual(len(payload["sources"]), 7)
        self.assertTrue(
            any(
                item["layer"] == "portable-stage"
                and item["path"] == "skills/internal/sn-learning/stages.yaml"
                for item in payload["sources"]
            )
        )
        self.assertTrue(
            any("全量 TaskRecord" in item for item in payload["invariants"])
        )
        self.assertTrue(
            any(
                "validated_success preview" in item
                and "不重复生成 stable_method" in item
                for item in payload["invariants"]
            )
        )

    def test_learning_catalog_has_single_producer(self) -> None:
        catalog = json.loads(
            (
                learning_config.WB_ROOT / "apps" / "agent" / "conf" / "catalog.json"
            ).read_text(encoding="utf-8")
        )

        self.assertEqual(
            catalog["directories"]["documents/learning"]["allowed_producers"],
            ["sn-learning"],
        )

    def test_policy_rejects_threshold_below_two(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning.yaml",
                """
sources:
  task_records: true
  session_digests: true
  repository_contracts: true
  rules: true
  skills: true
  configs: true
  registered_outputs: true
  scheduler: true
  validation: true
  lifecycle_reports: true
  insights: true
  memory: true
  knowledge_metadata: true
review:
  interactive_window_days: 30
  scheduled_window_days: 7
  max_task_records: 500
signals:
  repeated_friction_min_count: 1
  validated_success_min_count: 2
  stable_method_min_count: 2
candidates:
  max_per_run: 5
  max_evidence_refs: 20
""",
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "greater than or equal to 2",
            ):
                learning_config.load_learning_policy(path)

    def test_policy_rejects_unknown_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning.yaml",
                """
sources:
  task_records: true
  session_digests: true
  repository_contracts: true
  rules: true
  skills: true
  configs: true
  registered_outputs: true
  scheduler: true
  validation: true
  lifecycle_reports: true
  insights: true
  memory: true
  knowledge_metadata: true
review:
  interactive_window_days: 30
  scheduled_window_days: 7
  max_task_records: 500
signals:
  repeated_friction_min_count: 2
  validated_success_min_count: 2
  stable_method_min_count: 2
candidates:
  max_per_run: 5
  max_evidence_refs: 20
require_user_confirmation: false
""",
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "Extra inputs are not permitted",
            ):
                learning_config.load_learning_policy(path)

    def test_policy_rejects_unknown_learning_source(self) -> None:
        payload = learning_config.load_learning_policy().model_dump(mode="json")
        payload["sources"]["provider_transcripts"] = True
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning.yaml",
                json.dumps(payload, ensure_ascii=False),
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "Extra inputs are not permitted",
            ):
                learning_config.load_learning_policy(path)

    def test_target_registry_rejects_duplicate_json_key(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning-targets.json",
                '{"schema_version":1,"schema_version":1,"targets":{}}',
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "duplicate JSON key",
            ):
                learning_config.load_target_registry(path)

    def test_effective_config_fails_closed_for_unknown_target_owner(self) -> None:
        payload = json.loads(learning_config.TARGETS_CONFIG.read_text(encoding="utf-8"))
        payload["targets"]["rule"]["owner_id"] = "missing-manager"
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning-targets.json",
                json.dumps(payload, ensure_ascii=False),
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "manager not registered",
            ):
                learning_config.effective_config(targets_path=path)

    def test_knowledge_target_rejects_non_project_scope(self) -> None:
        payload = json.loads(learning_config.TARGETS_CONFIG.read_text(encoding="utf-8"))
        payload["targets"]["knowledge"]["supported_scopes"] = ["repo"]
        with tempfile.TemporaryDirectory() as directory:
            path = self._write(
                directory,
                "learning-targets.json",
                json.dumps(payload, ensure_ascii=False),
            )
            with self.assertRaisesRegex(
                learning_config.LearningConfigError,
                "knowledge target only supports project scope",
            ):
                learning_config.effective_config(targets_path=path)

    def test_config_show_cli_prints_effective_json(self) -> None:
        self.assertEqual(
            learning.main(["config", "show", "--effective", "--json"]),
            0,
        )

    def test_candidate_upsert_accepts_strict_input_json(self) -> None:
        candidate = {
            "topic_key": "repo:insight:strict-input",
            "scope": {"kind": "repo", "project_ids": []},
            "target_type": "insight",
            "signal_types": ["explicit_request"],
            "evidence": [
                {
                    "ref": "current_request",
                    "fingerprint": "sha256:" + "a" * 64,
                    "signal": "explicit_request",
                    "quality": "user_confirmed",
                }
            ],
            "problem": "需要统一输入协议。",
            "transferable": "使用严格 JSON draft。",
            "non_transferable": "单次命令参数。",
            "blast_radius": "sn-learning candidate CLI。",
            "validation": "CLI 单测通过。",
        }
        store = mock.Mock()
        store.upsert.return_value = {
            "schema_version": 1,
            "status": "created",
            "candidate_id": "lc-20260727-abcdef123456",
            "path": "documents/learning/candidate.repo.insight.strict-input.md",
            "revision": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            input_path = self._write(
                directory,
                "candidate.json",
                json.dumps(candidate, ensure_ascii=False),
            )
            output = io.StringIO()
            with (
                mock.patch.object(learning, "CandidateStore", return_value=store),
                redirect_stdout(output),
            ):
                code = learning.main(
                    ["candidate", "upsert", "--input", str(input_path)]
                )

        self.assertEqual(code, 0)
        scope = learning.CandidateScope(kind="repo", project_ids=[])
        evidence = [learning.CandidateEvidence.model_validate(candidate["evidence"][0])]
        store.upsert.assert_called_once_with(
            topic=candidate["topic_key"],
            scope=scope,
            target_type=candidate["target_type"],
            signal_types=candidate["signal_types"],
            evidence=evidence,
            problem=candidate["problem"],
            transferable=candidate["transferable"],
            non_transferable=candidate["non_transferable"],
            blast_radius=candidate["blast_radius"],
            validation=candidate["validation"],
            trigger="manual-cli",
        )
        self.assertEqual(json.loads(output.getvalue())["linked_task_ids"], [])

    def test_review_honors_disabled_task_record_source(self) -> None:
        policy = learning_config.load_learning_policy()
        disabled = policy.model_copy(
            update={
                "sources": policy.sources.model_copy(update={"task_records": False})
            }
        )
        history = mock.Mock()
        output = io.StringIO()
        with (
            mock.patch.object(learning, "load_learning_policy", return_value=disabled),
            mock.patch.object(learning, "TaskHistoryStore", return_value=history),
            mock.patch.object(learning, "CandidateStore") as candidate_store,
            redirect_stdout(output),
        ):
            code = learning.main(
                [
                    "review",
                    "--mode",
                    "interactive",
                    "--write-candidates",
                    "--explicit-request",
                    "沉淀人工确认的方法",
                    "--json",
                ]
            )

        self.assertEqual(code, 0)
        history.iter_tasks.assert_not_called()
        candidate_store.assert_not_called()
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["status"], "insufficient")
        self.assertEqual(payload["sources"], [])
        self.assertEqual(payload["errors"][0]["code"], "task_records_disabled")
        self.assertEqual(payload["signals"][0]["gate_status"], "preview_only")

    def test_candidate_upsert_rejects_nonmanual_non_task_evidence(self) -> None:
        candidate = {
            "topic_key": "repo:insight:forged-friction",
            "scope": {"kind": "repo", "project_ids": []},
            "target_type": "insight",
            "signal_types": ["repeated_friction"],
            "evidence": [
                {
                    "ref": "current_request",
                    "fingerprint": "sha256:" + "b" * 64,
                    "signal": "repeated_friction",
                    "quality": "user_confirmed",
                }
            ],
            "problem": "伪造重复摩擦。",
            "transferable": "不应写入。",
            "non_transferable": "全部。",
            "blast_radius": "Workbench。",
            "validation": "必须被拒绝。",
        }
        with tempfile.TemporaryDirectory() as directory:
            input_path = self._write(
                directory,
                "candidate.json",
                json.dumps(candidate, ensure_ascii=False),
            )
            error = io.StringIO()
            with (
                mock.patch.object(learning, "CandidateStore") as candidate_store,
                redirect_stderr(error),
            ):
                code = learning.main(
                    ["candidate", "upsert", "--input", str(input_path)]
                )

        self.assertEqual(code, 2)
        candidate_store.assert_not_called()
        self.assertIn("non-TaskRecord evidence", error.getvalue())

    def test_candidate_upsert_rejects_task_evidence_outside_current_gate(
        self,
    ) -> None:
        task_id = "task-20260727-120000-abcdef12"
        candidate = {
            "topic_key": "repo:insight:forged-task-friction",
            "scope": {"kind": "repo", "project_ids": []},
            "target_type": "insight",
            "signal_types": ["repeated_friction"],
            "evidence": [
                {
                    "ref": task_id,
                    "fingerprint": "sha256:" + "d" * 64,
                    "signal": "repeated_friction",
                    "quality": "native_validated",
                }
            ],
            "problem": "单条 TaskRecord 不能伪造重复摩擦。",
            "transferable": "必须复用 deterministic gate。",
            "non_transferable": "任意 fingerprint。",
            "blast_radius": "Workbench。",
            "validation": "必须被拒绝。",
        }
        history = mock.Mock()
        history.iter_tasks.return_value = []
        with tempfile.TemporaryDirectory() as directory:
            input_path = self._write(
                directory,
                "candidate.json",
                json.dumps(candidate, ensure_ascii=False),
            )
            error = io.StringIO()
            with (
                mock.patch.object(learning, "TaskHistoryStore", return_value=history),
                mock.patch.object(learning, "CandidateStore") as candidate_store,
                redirect_stderr(error),
            ):
                code = learning.main(
                    ["candidate", "upsert", "--input", str(input_path)]
                )

        self.assertEqual(code, 2)
        history.check_learning_writable.assert_called_once_with(task_id)
        candidate_store.assert_not_called()
        self.assertIn("deterministic evidence gate", error.getvalue())

    def test_candidate_upsert_links_manual_canonical_task_anchor(self) -> None:
        task_id = "task-20260727-120000-abcdef12"
        fingerprint = evidence_fingerprint(
            "task_record",
            f"{task_id}#/original_inputs/0",
            "explicit_request",
        )
        candidate = {
            "topic_key": "repo:insight:manual-anchor",
            "scope": {"kind": "repo", "project_ids": []},
            "target_type": "insight",
            "signal_types": ["explicit_request"],
            "evidence": [
                {
                    "ref": task_id,
                    "fingerprint": fingerprint,
                    "signal": "explicit_request",
                    "quality": "user_confirmed",
                }
            ],
            "problem": "人工候选需要 canonical anchor。",
            "transferable": "TaskRecord 可回写。",
            "non_transferable": "单次措辞。",
            "blast_radius": "sn-learning。",
            "validation": "link-learning 可回读。",
        }
        history = mock.Mock()
        records = [{"task_id": task_id}]
        history.iter_tasks.return_value = records
        store = mock.Mock()
        store.upsert.return_value = {
            "schema_version": 1,
            "status": "created",
            "candidate_id": "lc-20260727-abcdef123456",
            "path": "documents/learning/candidate.repo.insight.manual-anchor.md",
            "revision": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            input_path = self._write(
                directory,
                "candidate.json",
                json.dumps(candidate, ensure_ascii=False),
            )
            output = io.StringIO()
            with (
                mock.patch.object(learning, "TaskHistoryStore", return_value=history),
                mock.patch.object(learning, "CandidateStore", return_value=store),
                mock.patch.object(
                    learning,
                    "validate_canonical_task_evidence",
                    return_value=[],
                ) as validate_evidence,
                redirect_stdout(output),
            ):
                code = learning.main(
                    ["candidate", "upsert", "--input", str(input_path)]
                )

        self.assertEqual(code, 0)
        history.check_learning_writable.assert_called_once_with(task_id)
        validate_evidence.assert_called_once()
        self.assertEqual(validate_evidence.call_args.args[1], records)
        link_writer = store.upsert.call_args.kwargs["link_writer"]
        transaction = mock.Mock()
        history.link_learning_many.return_value = transaction
        returned = link_writer(
            SimpleNamespace(
                frontmatter=SimpleNamespace(
                    candidate_id="lc-20260727-abcdef123456",
                    evidence=[
                        learning.CandidateEvidence.model_validate(
                            candidate["evidence"][0]
                        )
                    ],
                )
            )
        )
        history.link_learning_many.assert_called_once_with(
            task_ids=[task_id],
            candidate_id="lc-20260727-abcdef123456",
        )
        self.assertIs(returned, transaction)
        history.link_learning.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["linked_task_ids"], [task_id])

    def test_new_candidate_multiple_sources_remains_manual_explicit_request(
        self,
    ) -> None:
        upsert = mock.Mock(
            return_value={
                "status": "created",
                "candidate_id": "lc-20260727-abcdef123456",
            }
        )
        output = io.StringIO()
        with (
            mock.patch.object(learning, "_upsert_cli_candidate", upsert),
            redirect_stdout(output),
        ):
            code = learning.main(
                [
                    "new-candidate",
                    "--name",
                    "manual-sources",
                    "--problem",
                    "人工请求。",
                    "--source",
                    "source-a",
                    "--source",
                    "source-b",
                    "--target",
                    "insight",
                    "--validation",
                    "人工复核。",
                ]
            )

        self.assertEqual(code, 0)
        candidate_input = upsert.call_args.args[0]
        self.assertEqual(candidate_input["signal_types"], ["explicit_request"])
        self.assertEqual(
            {item["signal"] for item in candidate_input["evidence"]},
            {"explicit_request"},
        )
        self.assertEqual(
            {item["quality"] for item in candidate_input["evidence"]},
            {"user_confirmed"},
        )

    def test_learning_doctor_passes_current_contract(self) -> None:
        payload = learning_config.doctor_payload()
        self.assertTrue(payload["ok"], payload["errors"])
        self.assertTrue(all(payload["checks"].values()))

    def test_synthesis_prompt_includes_the_configured_candidate_limit(self) -> None:
        prompt = learning._synthesis_prompt([], max_candidates=5)

        self.assertIn("candidate_drafts 最多 5 条", prompt)
        self.assertIn("task: sn-learning.review_synthesis", prompt)
        self.assertIn("input_mode: closed_payload", prompt)

    def test_scheduled_model_failure_does_not_start_candidate_writes(self) -> None:
        result = {
            "schema_version": 1,
            "status": "ok",
            "sources": [],
            "mode": "scheduled",
            "scope": {"kind": "repo", "project_ids": []},
            "truncated": False,
            "stats": {"input_total": 2, "used": 2, "discarded": 0},
            "signals": [],
            "candidate_drafts": [],
            "candidate_writes": [],
            "errors": [],
        }
        bundle = ReviewBundle(
            result=result,
            evidence_index={},
            eligible_topics={"repo:insight:test": {"gate_status": "eligible"}},
            resolved_fingerprints=frozenset(),
        )
        with (
            mock.patch.object(learning.TaskHistoryStore, "iter_tasks", return_value=[]),
            mock.patch.object(learning, "review_records", return_value=bundle),
            mock.patch.object(
                learning,
                "effective_config",
                return_value={
                    "model_stages": [{"resolved_stage": "sn-learning.review_synthesis"}]
                },
            ),
            mock.patch.object(
                learning,
                "_run_synthesis",
                side_effect=learning.LearningEvidenceError("model failed"),
            ),
            mock.patch.object(learning, "CandidateStore") as candidate_store,
            tempfile.TemporaryDirectory() as temp,
        ):
            session_index = Path(temp) / "session.json"
            lifecycle_report = Path(temp) / "bundle.json"
            session_index.write_text(
                json.dumps(
                    {
                        "schema_version": "SessionDigestIndex/v1",
                        "cycle_id": "2026-08-30--2026-09-06",
                        "window": {
                            "start": "2026-08-30T00:00:00+08:00",
                            "end": "2026-09-06T00:00:00+08:00",
                        },
                        "entries": [],
                        "archive_receipts": [],
                        "errors": [],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            lifecycle_report.write_text(
                json.dumps(
                    {
                        "schema_version": "WeeklyEvidenceBundle/v1",
                        "cycle_id": "2026-08-30--2026-09-06",
                        "errors": [],
                        "lifecycle": {"ok": True},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            code = learning.main(
                [
                    "review",
                    "--mode",
                    "scheduled",
                    "--write-candidates",
                    "--session-index",
                    str(session_index),
                    "--lifecycle-report",
                    str(lifecycle_report),
                    "--json",
                ]
            )

        self.assertEqual(code, 2)
        candidate_store.assert_not_called()

    def test_interactive_synthesis_round_trips_through_digest_bound_subagent_result(self) -> None:
        topic_key = "repo:insight:host-roundtrip"
        result = {
            "schema_version": 1,
            "status": "ok",
            "sources": [],
            "mode": "interactive",
            "scope": {"kind": "repo", "project_ids": []},
            "truncated": False,
            "stats": {"input_total": 1, "used": 1, "discarded": 0},
            "signals": [
                {
                    "topic_key": topic_key,
                    "target_type": "code",
                    "signal_type": "repeated_friction",
                    "scope": {"kind": "repo", "project_ids": []},
                    "gate_status": "eligible",
                    "evidence_refs": ["sha256:" + "a" * 64],
                    "claim": "Repeated friction.",
                }
            ],
            "candidate_drafts": [],
            "candidate_writes": [],
            "errors": [],
        }
        bundle = ReviewBundle(
            result=result,
            evidence_index={},
            eligible_topics={topic_key: {"gate_status": "eligible"}},
            resolved_fingerprints=frozenset(),
        )
        history = mock.Mock()
        history.iter_tasks.return_value = []
        with tempfile.TemporaryDirectory() as directory:
            host_result = Path(directory) / "candidate-drafts.json"
            host_result.write_text(
                json.dumps({"candidate_drafts": []}, ensure_ascii=False),
                encoding="utf-8",
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {"WB_MODEL_CALLER": "host_agent"},
                ),
                mock.patch.object(learning, "TaskHistoryStore", return_value=history),
                mock.patch.object(learning, "review_records", return_value=bundle),
                mock.patch.object(learning, "_run_synthesis") as run_synthesis,
                mock.patch.object(learning, "CandidateStore") as candidates,
                redirect_stdout(io.StringIO()) as first_stdout,
            ):
                first = learning.main(
                    ["review", "--mode", "interactive", "--write-candidates", "--json"]
                )
                task = json.loads(first_stdout.getvalue())["execution_request"]
                self.assertEqual("learning_candidate_synthesizer", task["delegation"]["role"])

                second_stdout = io.StringIO()
                with redirect_stdout(second_stdout):
                    second = learning.main(
                        [
                            "review",
                            "--mode",
                            "interactive",
                            "--write-candidates",
                            "--host-result-file",
                            str(host_result),
                            "--content-digest",
                            str(task["content_digest"]),
                            "--host-executor",
                            "subagent",
                            "--json",
                        ]
                    )

            self.assertEqual(3, first)
            self.assertEqual(0, second)
            self.assertEqual([], json.loads(second_stdout.getvalue())["candidate_drafts"])
            run_synthesis.assert_not_called()
            candidates.return_value.upsert.assert_not_called()

    def test_candidate_write_links_every_source_task_through_finalize(self) -> None:
        fingerprints = [
            "sha256:" + "a" * 64,
            "sha256:" + "b" * 64,
        ]
        task_ids = [
            "task-20260727-120000-abcdef12",
            "task-20260727-120001-fedcba98",
        ]
        topic_key = "repo:insight:linked-learning"
        result = {
            "schema_version": 1,
            "status": "ok",
            "sources": [],
            "mode": "scheduled",
            "scope": {"kind": "repo", "project_ids": []},
            "truncated": False,
            "stats": {"input_total": 2, "used": 2, "discarded": 0},
            "signals": [],
            "candidate_drafts": [],
            "candidate_writes": [],
            "errors": [],
        }
        bundle = ReviewBundle(
            result=result,
            evidence_index={
                fingerprint: {
                    "ref": task_id,
                    "fingerprint": fingerprint,
                    "signal": "repeated_friction",
                    "quality": "native_validated",
                }
                for task_id, fingerprint in zip(
                    task_ids,
                    fingerprints,
                    strict=True,
                )
            },
            eligible_topics={
                topic_key: {
                    "gate_status": "eligible",
                    "signal_type": "repeated_friction",
                    "target_type": "code",
                    "scope": {"kind": "repo", "project_ids": []},
                    "evidence_refs": fingerprints,
                    "claim": "两个独立任务出现同类重复摩擦。",
                }
            },
            resolved_fingerprints=frozenset(),
        )
        synthesis = {
            "candidate_drafts": [
                {
                    "topic_key": topic_key,
                    "target_type": "code",
                    "scope": {"kind": "repo", "project_ids": []},
                    "signal_types": ["repeated_friction"],
                    "evidence_refs": fingerprints,
                    "problem": "重复摩擦。",
                    "transferable": "复用确定性检查。",
                    "non_transferable": "单次上下文。",
                    "blast_radius": "Workbench。",
                    "validation": "定向回归通过。",
                }
            ]
        }
        history = mock.Mock()
        history.iter_tasks.return_value = []
        candidates = mock.Mock()
        candidates.upsert.return_value = {
            "schema_version": 1,
            "status": "created",
            "path": "documents/learning/candidate.repo.insight.test.md",
            "candidate_id": "lc-20260727-abcdef123456",
            "revision": 1,
        }
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temp:
            session_index = Path(temp) / "session.json"
            lifecycle_report = Path(temp) / "bundle.json"
            session_index.write_text(
                json.dumps(
                    {
                        "schema_version": "SessionDigestIndex/v1",
                        "cycle_id": "2026-08-30--2026-09-06",
                        "window": {
                            "start": "2026-08-30T00:00:00+08:00",
                            "end": "2026-09-06T00:00:00+08:00",
                        },
                        "entries": [],
                        "archive_receipts": [],
                        "errors": [],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            lifecycle_report.write_text(
                json.dumps(
                    {
                        "schema_version": "WeeklyEvidenceBundle/v1",
                        "cycle_id": "2026-08-30--2026-09-06",
                        "errors": [],
                        "lifecycle": {"ok": True},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(learning, "TaskHistoryStore", return_value=history),
                mock.patch.object(learning, "review_records", return_value=bundle),
                mock.patch.object(
                    learning,
                    "effective_config",
                    return_value={
                        "model_stages": [{"resolved_stage": "sn-learning.review_synthesis"}]
                    },
                ),
                mock.patch.object(
                    learning,
                    "_run_synthesis",
                    return_value=json.dumps(synthesis, ensure_ascii=False),
                ),
                mock.patch.object(learning, "LearningCandidateStore", return_value=candidates),
                redirect_stdout(output),
            ):
                code = learning.main(
                    [
                        "review",
                        "--mode",
                        "scheduled",
                        "--write-candidates",
                        "--session-index",
                        str(session_index),
                        "--lifecycle-report",
                        str(lifecycle_report),
                        "--json",
                    ]
                )

        self.assertEqual(code, 0)
        self.assertEqual(
            history.check_learning_writable.call_args_list,
            [mock.call(task_id) for task_id in task_ids],
        )
        link_writer = candidates.upsert.call_args.kwargs["link_writer"]
        transaction = mock.Mock()
        history.link_learning_many.return_value = transaction
        returned = link_writer(
            {
                "candidate_id": "lc-20260727-abcdef123456",
                "evidence": [
                    {"ref": task_id, "fingerprint": fingerprint}
                    for task_id, fingerprint in zip(task_ids, fingerprints, strict=True)
                ],
            }
        )
        history.link_learning_many.assert_called_once_with(
            task_ids=task_ids,
            candidate_id="lc-20260727-abcdef123456",
        )
        self.assertIs(returned, transaction)
        history.link_learning.assert_not_called()
        payload = json.loads(output.getvalue())
        self.assertEqual(
            payload["candidate_writes"][0]["linked_task_ids"],
            task_ids,
        )


if __name__ == "__main__":
    unittest.main()
