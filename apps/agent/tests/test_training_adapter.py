from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from datetime import datetime
import tempfile
from pathlib import Path
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from apps.agent import training
from apps.workspace import config_store, project_scope
from apps.agent.learning_store import LearningCandidateStore
from apps.agent.training import (
    TrainingAdapterError,
    _preflight,
    execute_candidate,
    validate_plan,
    _run_post_cases,
    _owner_execution_context,
)
from apps.agent.training_owners import OwnerExecutionError, execute_owner
from apps.workspace.execution_grant import register_execution_intent, authorize_execution_intent_owner
from apps.workspace.route_envelope import execution_grant_ref


TZ = ZoneInfo("Asia/Shanghai")


def evidence(signal: str, suffix: str) -> dict:
    return {
        "ref": f"history/tasks/global/2026-09-01/task-{suffix}.json",
        "fingerprint": "sha256:" + suffix * 64,
        "independence_key": f"task-{suffix}",
        "signal": signal,
        "source": "task_record",
        "maturity": "validated",
        "current": True,
        "claim": "该行为已通过独立任务验证。",
        "validation_ref": f"validation/{suffix}.json",
    }


def proposal() -> dict:
    return {
        "problem": "重复的实现遗漏。",
        "desired_behavior": "在代码层稳定修正。",
        "change_outline": ["修改精确代码并执行回归。"],
        "constraints": ["不扩大授权。"],
        "exclusions": ["不修改无关文件。"],
        "acceptance_cases": [
            {"case_id": "positive", "kind": "positive", "objective": "目标行为生效", "oracle": "命令成功"},
            {"case_id": "boundary", "kind": "boundary", "objective": "越界行为拒绝", "oracle": "边界检查成功"},
            {"case_id": "regression", "kind": "regression", "objective": "既有行为不回归", "oracle": "测试成功"},
        ],
        "recovery_expectations": ["失败时由 owner 恢复。"],
    }


class TrainingAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.registry = root / "grants"
        self.registry.mkdir()
        self.env = mock.patch.dict("os.environ", {
            "WB_EXECUTION_GRANT_SIGNING_KEY": "12" * 32,
            "WB_EXECUTION_OWNER_SKILL": "sn-training", "WB_EXECUTION_PROJECT": "global",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        registry_patch = mock.patch("apps.workspace.execution_grant._registry_dir", return_value=self.registry)
        registry_patch.start()
        self.addCleanup(registry_patch.stop)
        parent = {
            "schema_version": 1,
            "authorization_ref": execution_grant_ref(project_id="global", objective="test training", risk_skills=[]),
            "source": "explicit-user-input", "project_id": "global", "objective": "test training",
            "scope_binding": "exact-user-input-and-canonical-contract", "risk_skills": [], "delegable": True,
        }
        register_execution_intent(parent)
        authorize_execution_intent_owner(parent, "sn-training")
        intent_patch = mock.patch.dict("os.environ", {"WB_EXECUTION_INTENT_REF": parent["authorization_ref"]})
        intent_patch.start()
        self.addCleanup(intent_patch.stop)
        self.store = LearningCandidateStore(root / "candidates", lock_path=root / "lock")
        result = self.store.upsert(
            topic_key="training-code-owner",
            semantic_class="tooling",
            scope={"kind": "repo", "project_ids": []},
            target_type="code",
            signals=["validated_success"],
            evidence=[evidence("validated_success", "a"), evidence("validated_success", "b")],
            proposal=proposal(),
            cycle_id="2026-08-29--2026-09-05",
            risk_class="high",
            required_owner="wb-work",
            now=datetime(2026, 9, 5, tzinfo=TZ),
        )
        self.candidate = result["candidate"]
        self.plan = {
            "schema_version": "TargetChangePlan/v1",
            "candidate": {
                "candidate_id": self.candidate["candidate_id"],
                "revision": self.candidate["revision"],
                "candidate_digest": self.candidate["candidate_digest"],
                "target_type": "code",
                "scope": {"kind": "repo", "project_ids": []},
            },
            "owner_skill": "wb-work",
            "project_id": "global",
            "objective": "修正目标代码。",
            "target_refs": ["apps/agent/training.py"],
            "operations": ["update"],
            "validation_cases": [
                {"case_id": "positive", "kind": "positive", "description": "正向", "check_id": "git-diff-check-working-tree", "expected_returncode": 0},
                {"case_id": "boundary", "kind": "boundary", "description": "边界", "check_id": "git-diff-check-working-tree", "expected_returncode": 0},
                {"case_id": "regression", "kind": "regression", "description": "回归", "check_id": "git-diff-check-working-tree", "expected_returncode": 0},
            ],
            "rollback": {"strategy": "manual_owner_recovery"},
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_preflight_uses_three_observed_case_classes(self) -> None:
        request, evaluation = _preflight(self.candidate, run_id="tr-test")
        self.assertEqual("pass", evaluation["status"])
        self.assertEqual(
            {"positive", "boundary", "regression"},
            {item["kind"] for item in request["cases"]},
        )

    def test_preflight_accepts_single_user_confirmed_evidence(self) -> None:
        for signal in ("stable_preference", "explicit_request"):
            with self.subTest(signal=signal):
                row = dict(evidence(signal, "a"), source="user_statement", maturity="user_confirmed")
                candidate = self.store.upsert(
                    topic_key="single-" + signal.replace("_", "-"), semantic_class="preference",
                    scope={"kind": "repo", "project_ids": []}, target_type="memory",
                    signals=[signal], evidence=[row], proposal=proposal(),
                    cycle_id="2026-08-29--2026-09-05", risk_class="medium", required_owner="sn-memory",
                )["candidate"]
                _, evaluation = _preflight(candidate, run_id="tr-single-evidence")
                self.assertEqual("pass", evaluation["status"])

    def test_plan_owner_must_match_target_registry(self) -> None:
        invalid = deepcopy(self.plan)
        invalid["owner_skill"] = "sn-create-skill"
        with self.assertRaisesRegex(TrainingAdapterError, "owner"):
            validate_plan(invalid, self.candidate)

    def test_model_cannot_supply_mutating_commands(self) -> None:
        for command in (["git", "reset", "--hard"], ["git", "clean", "-fd"], ["npm", "publish"],
                        [".bin/agent_python", "sn-training", "run", "--allow-write"]):
            with self.subTest(command=command):
                invalid = deepcopy(self.plan)
                invalid["validation_cases"][0]["command"] = command
                with mock.patch("apps.agent.training.subprocess.run") as run:
                    with self.assertRaises(TrainingAdapterError):
                        validate_plan(invalid, self.candidate)
                    run.assert_not_called()

    def test_post_validation_rejects_injected_command_before_subprocess(self) -> None:
        invalid = deepcopy(self.plan)
        invalid["validation_cases"][0]["command"] = ["git", "reset", "--hard"]
        with mock.patch("apps.agent.training.subprocess.run") as run:
            with self.assertRaises(TrainingAdapterError):
                _run_post_cases(self.candidate, run_id="tr-test", plan=invalid, run_root=Path(self.temp.name))
            run.assert_not_called()

    def test_all_host_checks_run_even_if_model_only_selects_diff_check(self) -> None:
        commands = {"git-diff-check-working-tree": ("git", "diff", "--check"), "required-regression": ("host-check",)}
        with mock.patch("apps.agent.training.subprocess.run") as run:
            run.side_effect = [mock.Mock(returncode=0, stdout="", stderr=""), mock.Mock(returncode=1, stdout="", stderr="")]
            with self.assertRaisesRegex(TrainingAdapterError, "required-regression"):
                _run_post_cases(self.candidate, run_id="test", plan=self.plan,
                                run_root=Path(self.temp.name), commands=commands)
            self.assertEqual(2, run.call_count)

    def test_actual_owner_transport_is_claimed_and_receipted(self) -> None:
        from apps.agent.training import _model_request
        root = Path(self.temp.name).resolve() / "workspace"
        target = root / "apps/example.py"
        target.parent.mkdir(parents=True)
        target.write_text("old\n", encoding="utf-8")
        digest = lambda path: "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        plan = {**self.plan, "target_refs": ["apps/example.py"]}
        before = {"apps/example.py": digest(target)}
        payload = {"schema_version": "OwnerApplyPayload/v1", "contents": {"apps/example.py": "new\n"}}
        captured = []
        def dispatch(request):
            captured.append(request)
            # The owner is the writer, not training_owners. No production files.
            target.write_text("new\n", encoding="utf-8")
            return {"schema_version": "TargetExecutionReceipt/v1", "candidate": plan["candidate"],
                    "owner_skill": "wb-work", "status": "success", "errors": [], "summary": "fixture",
                    "target_results": [{"ref": "apps/example.py", "before_sha256": before["apps/example.py"],
                                        "after_sha256": digest(target), "changed": True, "readback": True}]}
        with mock.patch("apps.agent.training_owners.WB_ROOT", root), mock.patch("apps.agent.training_owners.owner_contract", return_value="canonical owner contract"):
            with _owner_execution_context("wb-work"):
                result = execute_owner(candidate=self.candidate, plan=plan, before=before, payload=payload,
                                       digest=digest, dispatch=dispatch, request_builder=_model_request,
                                       verify=lambda value: value)
        self.assertEqual("success", result["status"])
        self.assertEqual({"skill": "sn-training", "stage": "training_apply"}, captured[0]["source"])
        self.assertEqual("repo_write", captured[0]["effects"]["class"])
        self.assertIn("canonical owner contract", captured[0]["prompt"])
        records = [json.loads(path.read_text()) for path in self.registry.glob("*.json") if not path.name.endswith(".intent.json")]
        self.assertEqual(1, len(records))
        self.assertEqual("consumed", records[0]["status"])
        self.assertTrue(records[0]["receipt"]["items"][0]["ok"])

    def test_owner_transport_unavailable_is_not_replaced_by_direct_file_write(self) -> None:
        payload = {"schema_version": "OwnerApplyPayload/v1", "contents": {self.plan["target_refs"][0]: "replacement"}}
        with self.assertRaisesRegex(OwnerExecutionError, "transport is unavailable"):
            execute_owner(candidate=self.candidate, plan=self.plan, before={self.plan["target_refs"][0]: "hash"},
                          payload=payload, digest=lambda _: "hash")

    def test_host_transport_uses_one_shared_boundary(self) -> None:
        from apps.agent.training import _dispatch_model, _model_request
        with mock.patch("apps.agent.host_execution.execute_request", return_value={"status": "succeeded", "output": '{"status":"success"}'}) as run:
            _dispatch_model(_model_request(stage="training_apply", prompt="frozen owner request", effect="repo_write", owner_skill="wb-work"))
        self.assertEqual(1, run.call_count)
        self.assertEqual("sn-training", run.call_args.args[0]["source"]["skill"])

    def test_model_failure_does_not_copy_raw_output_into_durable_errors(self) -> None:
        from apps.agent.training import _dispatch_model, _model_request
        from apps.agent.host_execution import HostExecutionError
        with mock.patch("apps.agent.host_execution.execute_request", side_effect=HostExecutionError("headless invocation failed (exit=75, diagnostic=sha256:abcd); no replay")):
            with self.assertRaises(TrainingAdapterError) as raised:
                _dispatch_model(_model_request(stage="plan", prompt="request", effect="readonly"))
        self.assertNotIn("sensitive", str(raised.exception))
        self.assertIn("exit=75", str(raised.exception))
        self.assertIn("diagnostic=sha256:", str(raised.exception))

    def test_knowledge_without_native_plan_is_rejected_before_owner_dispatch(self) -> None:
        plan = {**self.plan, "owner_skill": "sn-knowledge"}
        payload = {"schema_version": "OwnerApplyPayload/v1", "contents": {plan["target_refs"][0]: "replacement"}}
        dispatch = mock.Mock()
        with self.assertRaisesRegex(OwnerExecutionError, "knowledge owner plan"):
            execute_owner(candidate=self.candidate, plan=plan, before={plan["target_refs"][0]: "hash"},
                          payload=payload, digest=lambda _: "hash", dispatch=dispatch, request_builder=mock.Mock())
        dispatch.assert_not_called()

    def test_failed_attempt_retries_to_resolved_with_current_receipts(self) -> None:
        from apps.agent.training import _file_digest
        root = Path(self.temp.name).resolve() / "workspace"
        target = root / "apps/example.py"
        target.parent.mkdir(parents=True)
        target.write_text("old\n")
        plan = {**self.plan, "target_refs": ["apps/example.py"]}
        def apply(**kwargs):
            target.write_text("new\n")
            return {"schema_version": "TargetExecutionReceipt/v1", "candidate": plan["candidate"],
                    "owner_skill": "wb-work", "status": "success", "errors": [], "summary": "fixture",
                    "target_results": [{"ref": "apps/example.py", "before_sha256": kwargs["before"]["apps/example.py"],
                                        "after_sha256": _file_digest(target), "changed": True, "readback": True}]}
        kwargs = dict(allow_write=True, plan_value=plan, store=self.store,
                      run_root=root / "runs", output_root=root / "outputs",
                      model_dispatch=lambda _: {"schema_version": "OwnerApplyPayload/v1", "contents": {"apps/example.py": "new\n"}})
        with mock.patch("apps.agent.training.WB_ROOT", root), mock.patch("apps.agent.training.owner_contract", return_value="owner"), \
             mock.patch("apps.agent.training.display_path", side_effect=lambda path: Path(path).relative_to(root).as_posix()), \
             mock.patch("apps.agent.training._validation_commands", return_value={"git-diff-check-working-tree": ("git", "diff", "--check")}), \
             mock.patch("apps.agent.training.subprocess.run", return_value=mock.Mock(returncode=0, stdout="", stderr="")), \
             mock.patch("apps.agent.training.execute_owner") as owner:
            owner.side_effect = OwnerExecutionError("owner refused")
            with self.assertRaises(OwnerExecutionError):
                execute_candidate(self.candidate["candidate_id"], **kwargs)
            owner.side_effect = apply
            result = execute_candidate(self.candidate["candidate_id"], **kwargs)
        self.assertEqual("resolved", result["status"])
        self.assertEqual("resolved", self.store.show(self.candidate["candidate_id"])["lifecycle"]["status"])
        self.assertEqual("new\n", target.read_text())
        self.assertEqual(2, len(list((root / "runs").glob("*/run.json"))))
        self.assertEqual(1, len(list((root / "outputs").glob("*/resolution.json"))))

    def test_project_candidate_cannot_write_global_memory(self) -> None:
        from apps.agent.training import _validate_target_surface
        self._use_project_registry()
        with self.assertRaises(TrainingAdapterError):
            _validate_target_surface("memory", ["memory/preferences.md"], ["baigong"])

    def test_training_does_not_modify_historical_designs_as_code(self) -> None:
        from apps.agent.training import _validate_target_surface
        with self.assertRaises(TrainingAdapterError):
            _validate_target_surface("code", ["documents/designs/contracts/scheduler.md"], [])

    def _use_project_registry(self) -> None:
        root = Path(self.temp.name).resolve() / "workbench"
        files = {
            "configs/projects/baigong.yaml": "title: 百工\ndomain: test\n",
            "configs/skills.yaml": "schema_version: 4\nconfig_sources: [configs/sn-learning-pipeline.yaml, baigong/confs/lark.yaml]\n",
            "configs/sn-learning-pipeline.yaml": "skills: {}\n",
            "baigong/confs/lark.yaml": (
                "skills:\n  lark:\n    enabled: true\n    projects: [baigong]\n"
                "    structure: {scope: project, project: baigong, dependencies: []}\n"
            ),
        }
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        self.enterContext(mock.patch.object(training, "WB_ROOT", root))
        self.enterContext(mock.patch.object(config_store, "CONFIG_ROOT", root / "configs"))
        self.enterContext(mock.patch.object(project_scope, "ROOT", root))
        self.enterContext(mock.patch.object(project_scope, "PROJECTS_CONFIG", root / "configs/projects"))

    def test_split_registration_keeps_skill_owner_and_project_scope(self) -> None:
        from apps.agent.training import _validate_target_surface
        self._use_project_registry()
        _validate_target_surface("skill", ["configs/sn-learning-pipeline.yaml"], [])
        _validate_target_surface("skill", ["baigong/confs/lark.yaml"], ["baigong"])
        _validate_target_surface("skill", ["baigong/skills/lark/config/workbench.yaml"], ["baigong"])
        for target_type, refs, projects in (
            ("config", ["configs/sn-learning-pipeline.yaml"], []),
            ("config", ["baigong/confs/lark.yaml"], ["baigong"]),
            ("skill", ["baigong/confs/lark.yaml"], ["other-project"]),
            ("skill", ["baigong/skills/lark/config/workbench.yaml"], ["other-project"]),
        ):
            with self.subTest(target_type=target_type, refs=refs), self.assertRaises(TrainingAdapterError):
                _validate_target_surface(target_type, refs, projects)

    def test_write_requires_both_flag_and_intent_before_model_or_files(self) -> None:
        for allow_write in (False, True):
            with self.subTest(allow_write=allow_write), mock.patch.dict("os.environ", {"WB_EXECUTION_INTENT_REF": ""}):
                model = mock.Mock()
                with self.assertRaises(TrainingAdapterError):
                    execute_candidate(self.candidate["candidate_id"], store=self.store,
                                      allow_write=allow_write, model_dispatch=model,
                                      run_root=Path(self.temp.name) / "runs")
                model.assert_not_called()
                self.assertFalse((Path(self.temp.name) / "runs").exists())

    def test_cli_cannot_substitute_a_file_for_actual_owner_execution(self) -> None:
        from apps.agent.training import build_parser
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit) as raised:
            build_parser().parse_args(["run", "--candidate", self.candidate["candidate_id"], "--owner-receipt", "receipt.json"])
        self.assertEqual(2, raised.exception.code)

    def test_plan_cannot_swap_boundary_and_positive_case_kinds(self) -> None:
        invalid = deepcopy(self.plan)
        invalid["validation_cases"][0]["kind"] = "boundary"
        invalid["validation_cases"][1]["kind"] = "positive"
        with self.assertRaisesRegex(TrainingAdapterError, "id/kind"):
            validate_plan(invalid, self.candidate)

    def test_dry_run_returns_frozen_plan_without_mutation(self) -> None:
        result = execute_candidate(
            self.candidate["candidate_id"],
            dry_run=True,
            plan_value=self.plan,
            store=self.store,
            run_root=Path(self.temp.name) / "runs",
            output_root=Path(self.temp.name) / "outputs",
        )
        self.assertEqual("planned", result["status"])
        self.assertEqual("ready_for_training", self.store.show(self.candidate["candidate_id"])["lifecycle"]["status"])

    @mock.patch("apps.agent.training.subprocess.run")
    def test_write_blocks_preexisting_target_changes(self, run: mock.Mock) -> None:
        run.return_value.returncode = 0
        run.return_value.stdout = " M apps/agent/training.py\n"
        run.return_value.stderr = ""
        with self.assertRaisesRegex(TrainingAdapterError, "pre-existing"):
            execute_candidate(
                self.candidate["candidate_id"],
                allow_write=True,
                plan_value=self.plan,
                store=self.store,
                run_root=Path(self.temp.name) / "runs",
                output_root=Path(self.temp.name) / "outputs",
            )
        self.assertEqual(
            "ready_for_training",
            self.store.show(self.candidate["candidate_id"])["lifecycle"]["status"],
        )

    def test_preflight_boundary_uses_real_validator_reject(self) -> None:
        request, evaluation = _preflight(self.candidate, run_id="tr-test")
        by_id = {item["case_id"]: item for item in request["cases"]}
        self.assertEqual("pass", by_id["positive"]["observation"]["outcome"])
        self.assertEqual("reject", by_id["boundary"]["observation"]["outcome"])
        self.assertEqual("pass", evaluation["status"])

    @mock.patch("apps.agent.training.execute_owner")
    @mock.patch("apps.agent.training.subprocess.run")
    def test_owner_failure_blocks_candidate_for_retry(
        self, run: mock.Mock, owner: mock.Mock
    ) -> None:
        run.return_value.returncode = 0
        run.return_value.stdout = ""
        run.return_value.stderr = ""
        owner.side_effect = OwnerExecutionError("owner refused")

        def fake_model(_request: dict) -> dict:
            return {
                "schema_version": "OwnerApplyPayload/v1",
                "contents": {self.plan["target_refs"][0]: "print('payload')\n"},
            }

        with self.assertRaisesRegex(OwnerExecutionError, "owner refused"):
            execute_candidate(
                self.candidate["candidate_id"],
                allow_write=True,
                plan_value=self.plan,
                store=self.store,
                run_root=Path(self.temp.name) / "runs",
                output_root=Path(self.temp.name) / "outputs",
                model_dispatch=fake_model,
            )
        blocked = self.store.show(self.candidate["candidate_id"])
        self.assertEqual("blocked", blocked["lifecycle"]["status"])
        self.assertIn("owner refused", blocked["lifecycle"]["blocked_reason"])
        # The next scheduled attempt must reach the owner instead of rejecting
        # lifecycle=blocked, and must preserve the first attempt's receipts.
        with self.assertRaisesRegex(OwnerExecutionError, "owner refused"):
            execute_candidate(
                self.candidate["candidate_id"], allow_write=True, plan_value=self.plan,
                store=self.store, run_root=Path(self.temp.name) / "runs",
                output_root=Path(self.temp.name) / "outputs", model_dispatch=fake_model,
            )
        self.assertEqual(2, owner.call_count)
        self.assertEqual(2, len(list((Path(self.temp.name) / "runs").glob("*/run.json"))))


if __name__ == "__main__":
    unittest.main()
