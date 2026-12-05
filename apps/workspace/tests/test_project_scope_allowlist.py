#!/usr/bin/env python3
"""project-scope skill allowlist 契约自测。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from apps.workspace import project_scope, run_journal, skill_access, write_policy


class TestProjectScopeAllowlist(unittest.TestCase):
    def _register_test_projects(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        registry = Path(directory.name)
        for project in ("global", "other"):
            (registry / f"{project}.yaml").write_text(f"title: {project}\ndomain: test\n")
        self.enterContext(patch.object(project_scope, "PROJECTS_CONFIG", registry))

    def test_domain_skills_only_allow_their_declared_project(self) -> None:
        self._register_test_projects()
        scope = project_scope.load_skill_scope("global", "sn-knowledge")
        self.assertIn("global", scope.allowed_projects)
        with self.assertRaisesRegex(project_scope.ProjectScopeError, "not allowed"):
            project_scope.load_skill_scope("other", "sn-knowledge")

    def test_shared_project_skill_allows_every_registered_project(self) -> None:
        expected = {"global"}
        self.assertEqual(set(project_scope.skill_allowed_projects("sn-knowledge") or ()), expected)
        for project_id in expected:
            with self.subTest(project=project_id):
                project_scope.load_skill_scope(project_id, "sn-knowledge")

    def test_write_policy_rejects_cross_project_resolution(self) -> None:
        self._register_test_projects()
        write_policy.resolve_writes("sn-knowledge", project_id="global")
        with self.assertRaisesRegex(write_policy.WritePolicyError, "not allowed"):
            write_policy.resolve_writes("sn-knowledge", project_id="other")

    def test_configured_journal_cannot_bypass_allowlist(self) -> None:
        self._register_test_projects()
        with self.assertRaisesRegex(write_policy.WritePolicyError, "not allowed"):
            run_journal.begin_configured_run(skill="sn-knowledge", project_id="other")

    def test_unconfigured_skills_are_not_governed(self) -> None:
        configured = set(project_scope.scoped_skill_names())
        self.assertNotIn("wb-work", configured)
        self.assertNotIn("sn-cli-ops", configured)
        with self.assertRaisesRegex(write_policy.WritePolicyError, "not configured"):
            write_policy.resolve_writes("wb-work", project_id="global")
        with self.assertRaisesRegex(project_scope.ProjectScopeError, "not configured"):
            project_scope.load_skill_scope("global", "sn-cli-ops")

    def test_all_runtime_input_dependencies_are_configured(self) -> None:
        policies = skill_access.policies()
        readers = {
            skill: operation.read_path
            for skill, policy in policies.items()
            for operation in policy.operations.values()
            if operation.read_path
        }
        self.assertEqual(
            readers,
            {
                "sn-learning": {
                    "session_digests": "<repo>/runs/global/wb-finalize/session-digests",
                    "task_records": "<repo>/history/tasks",
                },
                "sn-memory": {
                    "task_records": "<repo>/history/tasks",
                    "training_candidates": "<repo>/runs/global/wb-learning/candidates",
                },
                "sn-training": {
                    "candidates": "<repo>/runs/global/wb-learning/candidates",
                },
            },
        )

    def test_access_paths_use_clean_placeholder_contract(self) -> None:
        for skill, policy in skill_access.policies().items():
            with self.subTest(skill=skill):
                self.assertIn("default", policy.operations)
                for operation in policy.operations.values():
                    self.assertTrue(operation.write_path)
                    self.assertIn("run_journal", operation.write_path)
                    self.assertFalse(
                        {"logs", "tmp", "state"} & set(operation.write_path)
                    )
                    for template in (
                        *operation.read_path.values(),
                        *operation.write_path.values(),
                    ):
                        self.assertTrue(template.startswith("<repo>/"))
                        self.assertNotRegex(template, r"<[^>]*-id(?:[|>])")

    def test_every_project_declares_documents_bucket(self) -> None:
        for project in project_scope.projects().values():
            with self.subTest(project=project.id):
                self.assertEqual(project.documents_root, project.root / "documents")

    def test_project_root_cannot_diverge_from_project_id(self) -> None:
        with TemporaryDirectory() as tmp:
            registry = Path(tmp) / "projects"
            registry.mkdir()
            (registry / "demo.yaml").write_text(
                "# 用途：验证 project id 与目录名统一。\n"
                "title: Demo\n"
                "domain: demo\n"
                "root: another-directory\n",
                encoding="utf-8",
            )
            with patch.object(project_scope, "PROJECTS_CONFIG", registry):
                with self.assertRaisesRegex(
                    project_scope.ProjectScopeError,
                    "root is derived from project id",
                ):
                    project_scope.projects()

    def test_project_knowledge_references_do_not_scan_the_whole_project_root(self) -> None:
        for project in project_scope.projects().values():
            with self.subTest(project=project.id):
                paths = {item.path for item in project.knowledge_references}
                self.assertNotIn(project.root, paths)
                self.assertTrue(project.documents_root in paths)
                self.assertTrue(project.memory_root in paths)
                self.assertTrue(project.rules_root in paths)


if __name__ == "__main__":
    unittest.main()
