"""Targeted validation selection contract tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from apps.agent import validation_selector


ROOT = Path(__file__).resolve().parents[3]


class ValidationSelectionTests(unittest.TestCase):
    def test_broken_project_registration_cannot_select_only_whitespace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = root / "configs"
            (registry / "projects").mkdir(parents=True)
            (registry / "projects/guanlan.yaml").write_text("title: 观澜\n")
            owner = "guanlan/skills/stock/config/workbench.yaml"
            (registry / "skills.yaml").write_text(f"schema_version: 4\nconfig_sources: [{owner}]\n")
            (root / owner).parent.mkdir(parents=True)
            (root / owner).write_text(
                "skills:\n  stock:\n    enabled: true\n    structure: {scope: project, project: missing, dependencies: []}\n"
            )
            with self.assertRaisesRegex(validation_selector.ValidationSelectionError, owner):
                validation_selector.load_policy(root, config_path=ROOT / validation_selector.CONFIG_RELATIVE_PATH,
                                                schema_path=ROOT / validation_selector.SCHEMA_RELATIVE_PATH)

    def test_live_policy_is_valid_and_only_uses_registered_check_ids(self) -> None:
        policy = validation_selector.load_policy(ROOT)

        self.assertEqual(policy.config_path, ROOT / "apps/agent/conf/validation-selection.yaml")
        self.assertGreaterEqual(len(policy.rules), 1)
        self.assertIn("git-diff-check", policy.defaults.checks)

    def test_shell_entrypoints_select_owner_and_model_control_plane_regressions(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/public/wb-git/scripts/auto-commit.sh",
                "skills/internal/sn-model/scripts/run.sh",
            ],
            root=ROOT,
        )

        self.assertEqual(selection.tier, "contract")
        self.assertEqual(
            selection.matched_rules,
            (
                "skill-control-plane",
                "wb-git-shell-entry",
                "wb-git-python-entry",
                "wb-model-shell-entry",
            ),
        )
        self.assertIn("shell-syntax", selection.checks)
        self.assertIn("wb-git-helper-tests", selection.checks)
        self.assertIn("wb-model-dispatch-tests", selection.checks)
        commands = validation_selector.build_commands(selection)
        rendered = [command.argv for command in commands]
        self.assertFalse(any("scripts/validate.sh" in command for command in rendered))

    def test_wb_chat_and_host_paths_select_routing_contract_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "apps/agent/chat_router.py",
                "skills/internal/sn-chat/SKILL.md",
            ],
            root=ROOT,
        )

        self.assertIn("wb-chat-routing", selection.matched_rules)
        self.assertEqual(selection.tier, "contract")
        self.assertIn("python-compile", selection.checks)
        self.assertIn("skill-execution-policy", selection.checks)
        self.assertIn("wb-chat-routing-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-chat-portable-tests", command_ids)
        self.assertIn("wb-chat-routing-tests", command_ids)
        self.assertIn("wb-chat-portable-evaluation", command_ids)

    def test_execution_grant_and_lark_paths_select_side_effect_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "apps/workspace/execution_grant.py",
            ],
            root=ROOT,
        )

        self.assertIn("execution-grant-control-plane", selection.matched_rules)
        self.assertIn("execution-grant-tests", selection.checks)

    def test_lark_readme_and_rules_select_owner_contract_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "rules/core-routing.md",
            ],
            root=ROOT,
        )

        self.assertIn("rules-control-plane", selection.matched_rules)
        self.assertIn("rules-control-plane-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("rules-manager-tests", command_ids)
        self.assertIn("rules-doctor", command_ids)

    def test_agent_instruction_files_select_loading_structure_check(self) -> None:
        selection = validation_selector.select_files(
            ["AGENTS.md", "CLAUDE.md"],
            root=ROOT,
        )

        self.assertIn("agent-instruction-loading", selection.matched_rules)
        self.assertIn("agent-instruction-loading", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("agent-instruction-loading", command_ids)

    def test_skill_configs_select_complete_control_plane_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "configs/skills.yaml",
                "skills/public/wb-repo/stages.yaml",
                "apps/agent/skill_governance.py",
                "apps/agent/scaffold_skill.py",
            ],
            root=ROOT,
        )

        self.assertIn("skill-control-plane", selection.matched_rules)
        self.assertIn("human-config", selection.matched_rules)
        self.assertEqual(selection.tier, "contract")
        self.assertIn("skill-control-plane-tests", selection.checks)
        self.assertIn("config-doctor", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("skill-execution-policy", command_ids)
        self.assertIn("skill-control-plane-validate", command_ids)
        self.assertIn("portable-stage-contracts", command_ids)
        self.assertIn("skill-control-plane-generated", command_ids)
        self.assertIn("skill-index-check", command_ids)
        self.assertIn("skill-router-check", command_ids)
        self.assertIn("skill-doctor-lint", command_ids)
        self.assertIn("public-skill-portability-tests", command_ids)

    def test_each_scoped_skill_config_selects_registration_gates(self) -> None:
        for path in (
            "configs/sn-learning-pipeline.yaml", "configs/wb-projections.yaml",
            "skills/public/wb-git/config/workbench.yaml",
        ):
            with self.subTest(path=path):
                selection = validation_selector.select_files([path], root=ROOT)
                self.assertIn("skill-control-plane-tests", selection.checks)

    def test_standalone_workbuddy_skill_is_outside_sinan_registration(self) -> None:
        selection = validation_selector.select_files(["shuheng/skills/content-package/SKILL.md"], root=ROOT)
        self.assertNotIn("skill-control-plane-tests", selection.checks)

    def test_wb_source_rules_cover_both_migration_paths_and_build_from_registry(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/internal/wb-plan/SKILL.md",
                "skills/internal/sn-subagent/SKILL.md",
            ],
            root=ROOT,
        )

        self.assertIn("wb-plan-entry", selection.matched_rules)
        self.assertIn("wb-subagent-entry", selection.matched_rules)
        commands = {
            command.identifier: command
            for command in validation_selector.build_commands(selection)
        }
        plan_source = validation_selector._skill_source_relative(selection, "wb-plan")
        subagent_source = validation_selector._skill_source_relative(
            selection, "sn-subagent"
        )
        self.assertIn(f"{plan_source}/tests", commands["wb-plan-tests"].argv)
        self.assertIn(
            f"{subagent_source}/tests",
            commands["wb-subagent-tests"].argv,
        )

    def test_model_stage_source_and_contracts_select_control_plane_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "apps/agent/model_dispatch.py",
                "apps/agent/agent_task.py",
                "skills/internal/sn-model/SKILL.md",
                "skills/internal/sn-create-skill/references/workflow-authoring.md",
                "documents/designs/contracts/workbench-model-stage-contract.md",
            ],
            root=ROOT,
        )

        self.assertIn("skill-control-plane", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        self.assertIn("skill-control-plane-tests", selection.checks)

    def test_wb_subagent_paths_select_registry_contract_tests(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/internal/sn-subagent/SKILL.md",
                "skills/internal/sn-subagent/config/hosts.yaml",
                "skills/internal/sn-subagent/scripts/resolve.py",
            ],
            root=ROOT,
        )

        self.assertIn("wb-subagent-entry", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        self.assertIn("python-compile", selection.checks)
        self.assertIn("wb-subagent-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-subagent-tests", command_ids)

    def test_wb_create_skill_paths_select_portable_release_tests(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/internal/sn-create-skill/SKILL.md",
                "skills/internal/sn-create-skill/scripts/package_skill.py",
            ],
            root=ROOT,
        )

        self.assertIn("wb-create-skill-entry", selection.matched_rules)
        self.assertIn("wb-create-skill-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-create-skill-tests", command_ids)

    def test_wb_plan_skill_paths_select_loading_and_artifact_contract_tests(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/public/wb-plan/SKILL.md",
                "skills/public/wb-plan/scripts/validate_plan.py",
                "skills/public/wb-plan/assets/plan-template.md",
            ],
            root=ROOT,
        )

        self.assertIn("wb-plan-entry", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        self.assertIn("python-compile", selection.checks)
        self.assertIn("skill-control-plane-tests", selection.checks)
        self.assertIn("wb-plan-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-plan-tests", command_ids)
        self.assertIn("skill-index-check", command_ids)
        self.assertIn("skill-doctor-lint", command_ids)

    def test_wb_instruction_paths_select_contract_and_routing_tests(self) -> None:
        selection = validation_selector.select_files(
            [
                "skills/public/wb-instruction/SKILL.md",
                "skills/public/wb-instruction/references/instruction-contract.md",
                "skills/public/wb-instruction/references/evaluation-cases.json",
                "skills/public/wb-instruction/tests/test_instruction_skill.py",
                "apps/agent/tests/test_skill_routing_regression.py",
            ],
            root=ROOT,
        )

        self.assertIn("wb-instruction-entry", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        self.assertIn("python-compile", selection.checks)
        self.assertIn("skill-control-plane-tests", selection.checks)
        self.assertIn("wb-chat-routing-tests", selection.checks)
        self.assertIn("wb-instruction-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-instruction-tests", command_ids)
        self.assertIn("wb-chat-routing-tests", command_ids)
        self.assertIn("skill-index-check", command_ids)
        self.assertIn("skill-doctor-lint", command_ids)

    def test_wb_work_readiness_and_progress_changes_select_skill_tests(self) -> None:
        for path in (
            "skills/public/wb-work/SKILL.md",
            "skills/public/wb-work/references/interaction-cases.json",
            "skills/public/wb-work/agents/openai.yaml",
            "skills/public/wb-work/tests/test_readiness_contract.py",
            "skills/public/wb-work/scripts/validate_progress.py",
        ):
            with self.subTest(path=path):
                selection = validation_selector.select_files([path], root=ROOT)
                self.assertEqual(selection.unmatched_files, ())
                self.assertIn("wb-work-entry", selection.matched_rules)
                self.assertIn("wb-work-tests", selection.checks)
                commands = {item.identifier: item for item in validation_selector.build_commands(selection)}
                source = validation_selector._skill_source_relative(selection, "wb-work")
                self.assertIn(f"{source}/tests", commands["wb-work-tests"].argv)
                self.assertNotIn("repo-quick", commands)

    def test_git_and_repo_owner_sources_select_owner_regressions(self) -> None:
        selection = validation_selector.select_files(
            [
                ".bin/commit",
                "skills/public/wb-git/SKILL.md",
                "skills/public/wb-repo/SKILL.md",
            ],
            root=ROOT,
        )

        self.assertIn("wb-git-shell-entry", selection.matched_rules)
        self.assertIn("wb-git-python-entry", selection.matched_rules)
        self.assertIn("wb-repo-python-entry", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        self.assertIn("wb-git-helper-tests", selection.checks)
        self.assertIn("wb-repo-tests", selection.checks)

    def test_schedule_config_selects_scheduler_contract_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "configs/schedule.yaml",
                "apps/schedule/conf/task-bindings.json",
            ],
            root=ROOT,
        )

        self.assertIn("scheduler-control-plane", selection.matched_rules)
        self.assertIn("human-config", selection.matched_rules)
        self.assertIn("scheduler-control-plane-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("scheduler-control-plane-tests", command_ids)
        self.assertIn("scheduler-doctor", command_ids)

    def test_wb_finalize_paths_select_history_and_learning_checks(self) -> None:
        selection = validation_selector.select_files(
            [
                "wb/agent/finalize.py",
                "history/tasks/global/2026-07-26/task-example.json",
                "skills/internal/sn-learning/SKILL.md",
            ],
            root=ROOT,
        )

        self.assertIn("wb-finalize-learning", selection.matched_rules)
        self.assertEqual(selection.tier, "contract")
        self.assertIn("python-compile", selection.checks)
        self.assertIn("wb-finalize-learning-tests", selection.checks)
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-finalize-tests", command_ids)
        self.assertIn("wb-learning-tests", command_ids)
        self.assertIn("wb-finalize-doctor", command_ids)
        self.assertIn("wb-learning-check", command_ids)

    def test_learning_implementation_paths_select_owned_regressions(self) -> None:
        selection = validation_selector.select_files(
            [
                "apps/agent/learning_evidence.py",
                "apps/agent/governance_review.py",
                "apps/agent/tests/test_learning_promotion.py",
            ],
            root=ROOT,
        )

        self.assertIn("wb-finalize-learning", selection.matched_rules)
        self.assertEqual(selection.unmatched_files, ())
        command_ids = [
            command.identifier
            for command in validation_selector.build_commands(selection)
        ]
        self.assertIn("wb-learning-tests", command_ids)

    def test_unknown_paths_keep_only_minimum_diff_check_and_are_reported(self) -> None:
        selection = validation_selector.select_files(["README.md"], root=ROOT)

        self.assertEqual(selection.checks, ("git-diff-check",))
        self.assertEqual(selection.unmatched_files, ("README.md",))
        self.assertEqual(selection.tier, "changed")

    def test_full_repository_check_requires_explicit_opt_in(self) -> None:
        selection = validation_selector.select_files(["README.md"], root=ROOT)

        default = validation_selector.build_commands(selection)
        full = validation_selector.build_commands(selection, include_full_repo=True)

        self.assertFalse(any(command.identifier == "repo-quick" for command in default))
        self.assertTrue(any(command.identifier == "repo-quick" for command in full))

    def test_validation_receipt_is_compact_stable_and_reusable(self) -> None:
        selection = validation_selector.select_files(["README.md"], root=ROOT)
        command = validation_selector.ValidationCommand(
            "git-diff-check",
            ("git", "diff", "--check", "--", "README.md"),
        )
        results = (
            validation_selector.CommandResult(command, 0, "ignored output", ""),
        )

        first = validation_selector.validation_receipt(
            selection,
            results,
            full_repo_requested=False,
        )
        second = validation_selector.validation_receipt(
            selection,
            results,
            full_repo_requested=False,
        )

        self.assertEqual(first, second)
        self.assertEqual(first["contract"], "WB_VALIDATION_RECEIPT_V1")
        self.assertEqual(first["status"], "passed")
        self.assertNotIn("stdout", first["results"][0])
        self.assertTrue(str(first["receipt_id"]).startswith("vr_"))

    def test_outside_repository_path_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory) / "outside.txt"
            outside.write_text("outside\n", encoding="utf-8")
            with self.assertRaisesRegex(
                validation_selector.ValidationSelectionError, "repository 内"
            ):
                validation_selector.select_files([outside], root=ROOT)

    def test_unregistered_check_id_is_rejected_by_loader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "selection.yaml"
            schema = root / "selection.schema.json"
            config.write_text(
                """
schema_version: 1
defaults:
  tier: changed
  checks: [not-registered]
rules: []
""".strip()
                + "\n",
                encoding="utf-8",
            )
            schema.write_text(
                (ROOT / "apps/agent/conf/schemas/validation-selection.schema.json").read_text(
                    encoding="utf-8"
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                validation_selector.ValidationSelectionError, "未登记 check id"
            ):
                validation_selector.load_policy(
                    root,
                    config_path=config,
                    schema_path=schema,
                )

    def test_unknown_rule_field_is_rejected_by_loader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "selection.yaml"
            schema = root / "selection.schema.json"
            config.write_text(
                """
schema_version: 1
defaults:
  tier: changed
  checks: [git-diff-check]
rules:
- id: demo
  paths: [README.md]
  tier: changed
  checks: [git-diff-check]
  command: forbidden
""".strip()
                + "\n",
                encoding="utf-8",
            )
            schema.write_text(
                (
                    ROOT
                    / "apps/agent/conf/schemas/validation-selection.schema.json"
                ).read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                validation_selector.ValidationSelectionError, "包含未知字段"
            ):
                validation_selector.load_policy(
                    root,
                    config_path=config,
                    schema_path=schema,
                )


if __name__ == "__main__":
    unittest.main()
