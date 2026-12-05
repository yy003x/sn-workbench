"""validate_entry_surface 的注册表解析、入口扫描与依赖方向单测。"""
from __future__ import annotations

import textwrap
import unittest
from pathlib import Path

from apps.workspace.cli import validate_entry_surface as ves


class RegistryTest(unittest.TestCase):
    def test_live_registry_parses_with_expected_ids(self) -> None:
        commands, errors = ves.load_registry()
        self.assertEqual(errors, [])
        expected = {
            "agent",
            "task",
            "api",
            "web",
            "scaffold-skill",
        }
        self.assertTrue(expected <= set(commands))
        self.assertTrue({"campaign-article-docx", "campaign-assets-qr"}.isdisjoint(commands))
        self.assertEqual(commands["task"], ("python", ["-m", "apps.workspace.task.service"]))
        self.assertEqual(commands["sh"], ("shell", ["sh"]))
        self.assertEqual(commands["web"], ("npm", ["dev", "build", "typecheck", "test", "gen:api"]))

    def test_live_registry_targets_exist(self) -> None:
        commands, errors = ves.load_registry()
        self.assertEqual(errors, [])
        self.assertEqual(ves.check_registry(commands), [])

    def test_registry_rejects_unknown_kind_and_duplicate(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "agent-commands.yaml"
            path.write_text(
                textwrap.dedent(
                    """
                    schema_version: 1
                    commands:
                      one: python apps/agent/cmd/agent
                      one: python-raw
                      bad: teleport somewhere
                    """
                ).lstrip(),
                encoding="utf-8",
            )
            commands, errors = ves.load_registry(path)
        self.assertIn("one", commands)
        self.assertNotIn("bad", commands)
        self.assertTrue(any("unknown kind" in error for error in errors))
        self.assertTrue(any("duplicate" in error for error in errors))

    def test_registry_shell_requires_sh_or_bash(self) -> None:
        self.assertEqual(
            ves.check_registry({"x": ("shell", ["zsh"])}),
            ["x: kind shell requires exactly one of sh|bash, got ['zsh']"],
        )
        self.assertEqual(ves.check_registry({"x": ("exec-raw", ["extra"])}),
                         ["x: kind exec-raw takes no argv, got ['extra']"])

    def test_registry_rejects_transparent_interpreter_ids(self) -> None:
        errors = ves.check_registry(
            {
                "python": ("python-raw", []),
                "python3": ("python-raw", []),
                "sh": ("shell", ["sh"]),
            }
        )
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("passthrough id is retired" in error for error in errors))


class EntryScanTest(unittest.TestCase):
    def test_direct_py_and_agent_run_detection(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "docs.md"
            target.write_text(
                "run python3 scripts/foo.py now\n"
                "or scripts/agent-run python -m x\n"
                "python -m fine\n",
                encoding="utf-8",
            )
            hits = ves.scan_entry_surface([target], root=root)
        kinds = {kind for _, kind, _ in hits}
        self.assertEqual(kinds, {"direct-py", "agent-run-python"})

    def test_documents_and_bin_are_exempt(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            doc = root / "documents" / "design.md"
            doc.parent.mkdir(parents=True)
            doc.write_text("scripts/agent-run python -m x\n", encoding="utf-8")
            self.assertEqual(ves.scan_entry_surface([doc], root=root), [])

    def test_only_public_skill_entry_is_exempt(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            public = root / "skills" / "public" / "wb-demo" / "SKILL.md"
            workbench = root / "skills" / "internal" / "wb-demo" / "SKILL.md"
            for target in (public, workbench):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("run python3 scripts/demo.py\n", encoding="utf-8")

            self.assertEqual(ves.scan_entry_surface([public], root=root), [])
            self.assertEqual(
                ves.scan_entry_surface([workbench], root=root),
                [("skills/internal/wb-demo/SKILL.md", "direct-py", 1)],
            )


class DependencyDirectionTest(unittest.TestCase):
    def test_extract_imports_handles_plain_and_from(self) -> None:
        text = (
            "from apps.workspace.paths import WB_ROOT\n"
            "import json, os as operating\n"
            "from apps.agent import foo\n"
        )
        modules = ves.extract_imports(text)
        self.assertIn("apps.workspace.paths", modules)
        self.assertIn("json", modules)
        self.assertIn("os", modules)
        self.assertIn("apps.agent", modules)

    def test_extract_imports_expands_platform_aggregate_form(self) -> None:
        modules = ves.extract_imports(
            "from apps.workspace import project_scope, run_journal as journal\n"
        )
        self.assertIn("apps.workspace.project_scope", modules)
        self.assertIn("apps.workspace.run_journal", modules)
        self.assertIn("apps.workspace", modules)

    def _scan_skill(self, text: str) -> list[tuple[str, str, str]]:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = root / "configs" / "projects"
            projects.mkdir(parents=True)
            (projects / "shuheng.yaml").write_text("id: shuheng\n", encoding="utf-8")
            skill = root / "shuheng" / "skills" / "demo" / "scripts" / "run.py"
            skill.parent.mkdir(parents=True)
            skill.write_text(text, encoding="utf-8")
            return ves.scan_dependency_direction([skill], root=root)

    def test_skill_import_rules(self) -> None:
        violations = self._scan_skill(
            "import apps.workspace.paths\n"
            "from apps.agent import foo\n"
            "import apps.workspace.cli.x\n"
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("skill-no-apps-import", rules)
        self.assertIn("skill-no-governance-cli-import", rules)

    def test_skill_platform_base_aggregate_allowed(self) -> None:
        violations = self._scan_skill(
            "from apps.workspace import run_journal, write_policy\n"
        )
        self.assertEqual(violations, [])

    def test_structural_skill_scope_import_boundaries(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = root / "configs" / "projects"
            projects.mkdir(parents=True)
            for project in ("baigong", "shuheng"):
                (projects / f"{project}.yaml").write_text(
                    f"id: {project}\n", encoding="utf-8"
                )
            public = root / "skills" / "public" / "portable" / "scripts" / "run.py"
            workbench = root / "skills" / "internal" / "wb-demo" / "scripts" / "run.py"
            project = root / "shuheng" / "skills" / "demo" / "scripts" / "run.py"
            for path in (public, workbench, project):
                path.parent.mkdir(parents=True, exist_ok=True)
            public.write_text("from apps.workspace import paths\n", encoding="utf-8")
            workbench.write_text("from baigong.apps import lark_runtime\n", encoding="utf-8")
            project.write_text("from shuheng.apps import content\n", encoding="utf-8")
            violations = ves.scan_dependency_direction(
                [public, workbench, project], root=root
            )
            rules_by_path = {
                path: rule for path, rule, _module in violations
            }
            self.assertEqual(
                rules_by_path[public.relative_to(root).as_posix()],
                "public-skill-private-scope-import",
            )
            self.assertEqual(
                rules_by_path[workbench.relative_to(root).as_posix()],
                "workbench-skill-no-project-import",
            )
            self.assertNotIn(project.relative_to(root).as_posix(), rules_by_path)

    def test_nested_source_names_do_not_erase_dependency_boundaries(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = root / "configs" / "projects"
            projects.mkdir(parents=True)
            (projects / "shuheng.yaml").write_text("id: shuheng\n")
            (projects / "baigong.yaml").write_text("id: baigong\n")
            cases = [
                ("public", "import skills.internal.private_module\n", False),
                ("internal", "import shuheng.skills.project_module\n", False),
                ("internal", "import skills.public.shared\nimport skills.internal.peer\n", True),
                ("shuheng", "import skills.public.shared\nimport skills.internal.shared\nimport shuheng.skills.local\n", True),
                ("shuheng", "import baigong.skills.other\n", False),
            ]
            for group, content, allowed in cases:
                with self.subTest(group=group, content=content):
                    base = root / "skills" / group if group in {"public", "internal"} else root / group / "skills"
                    path = base / "demo" / "scripts" / "run.py"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content)
                    self.assertEqual(allowed, not ves.scan_dependency_direction([path], root=root))

    def test_skill_platform_base_task_aggregate_flagged(self) -> None:
        violations = self._scan_skill("from apps.workspace import task\n")
        rules = {rule for _, rule, _ in violations}
        self.assertIn("skill-no-apps-import", rules)

    def _scan_app(self, rel: str, text: str) -> list[tuple[str, str, str]]:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = root / "configs" / "projects"
            projects.mkdir(parents=True)
            (projects / "shuheng.yaml").write_text("id: shuheng\n", encoding="utf-8")
            target = root / rel
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            return ves.scan_dependency_direction([target], root=root)

    def test_app_platform_base_allowed_across_apps(self) -> None:
        violations = self._scan_app(
            "apps/knowledge/runner.py",
            "from apps.workspace import project_scope\n"
            "from apps.workspace.paths import WB_ROOT\n",
        )
        self.assertEqual(violations, [])

    def test_app_cross_app_outside_platform_base_flagged(self) -> None:
        violations = self._scan_app(
            "apps/knowledge/runner.py",
            "from apps.workspace.task import service\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("app-no-cross-app-import", rules)

    def test_platform_base_module_no_upward_import(self) -> None:
        violations = self._scan_app(
            "apps/workspace/run_journal.py",
            "from apps.agent import skill_router\n"
            "from apps.workspace.task import service\n"
            "from apps.workspace import paths\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("platform-base-no-upward-import", rules)
        details = [detail for _, _, detail in violations]
        self.assertTrue(any("apps.agent" in detail for detail in details), details)
        self.assertTrue(
            any("apps.workspace.task" in detail for detail in details), details
        )
        self.assertFalse(any("apps.workspace.paths" in detail for detail in details))


class ProjectAppZoneTest(unittest.TestCase):
    def _scan(self, rel: str, text: str) -> list[tuple[str, str, str]]:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            projects = root / "configs" / "projects"
            projects.mkdir(parents=True)
            (projects / "baigong.yaml").write_text("id: baigong\n", encoding="utf-8")
            (projects / "shuheng.yaml").write_text("id: shuheng\n", encoding="utf-8")
            conf = root / "apps" / "workspace" / "conf"
            conf.mkdir(parents=True)
            (conf / "workspace.yaml").write_text(
                textwrap.dedent(
                    """\
                    layout:
                      project_code_packages:
                        - path: baigong/apps/lark_cli
                          meaning: demo lark cli layer
                        - path: baigong/apps/lark_runtime
                          meaning: demo lark runtime layer
                        - path: baigong/apps/lark_assistant
                          meaning: demo lark assistant layer
                        - path: baigong/apps/lark_knowledge
                          meaning: demo lark knowledge domain
                    """
                ),
                encoding="utf-8",
            )
            target = root / rel
            target.parent.mkdir(parents=True)
            target.write_text(text, encoding="utf-8")
            return ves.scan_dependency_direction([target], root=root)

    def test_project_app_allows_platform_base_and_same_project(self) -> None:
        violations = self._scan(
            "baigong/apps/lark_runtime/runner.py",
            "from apps.workspace import run_journal, atomic_fs\n"
            "from baigong.apps.lark_cli.command import lark_command\n"
            "import json\n",
        )
        self.assertEqual(violations, [])

    def test_project_app_layer_flags_undeclared_peer(self) -> None:
        violations = self._scan(
            "baigong/apps/lark_runtime/runner.py",
            "from baigong.apps.lark_assistant.remote_config import AppConfig\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("project-app-layer-violation", rules)

    def test_project_app_flags_cross_app_without_exemption(self) -> None:
        violations = self._scan(
            "baigong/apps/lark_runtime/runner.py",
            "from apps.agent.skill_router import route_request\n"
            "from apps.knowledge.indexing import rebuild\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("project-app-no-cross-app-import", rules)

    def test_project_app_flags_cross_project_and_skills(self) -> None:
        violations = self._scan(
            "baigong/apps/lark_runtime/runner.py",
            "from shuheng.apps.content import card\n"
            "import baigong.skills.lark_im.hook\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("project-app-no-cross-project-import", rules)
        self.assertIn("project-app-no-skill-import", rules)

    def test_undeclared_project_apps_subtree_stays_zero_py(self) -> None:
        violations = self._scan(
            "baigong/apps/rogue/impl.py",
            "import json\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("project-zero-py", rules)

    def test_app_no_project_import_reverse_rule(self) -> None:
        violations = self._scan(
            "apps/api/main.py",
            "from baigong.apps.lark_cli.command import build\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("app-no-project-import", rules)

    def test_project_skill_may_import_same_project_but_not_another_project(self) -> None:
        violations = self._scan(
            "baigong/skills/lark-im/scripts/run.py",
            "from baigong.apps.lark.command import LarkCommand\n"
            "from shuheng.apps.content import card\n",
        )
        rules = {rule for _, rule, _ in violations}
        self.assertIn("project-skill-no-cross-project-import", rules)
        self.assertNotIn("skill-no-project-import", rules)


if __name__ == "__main__":
    raise unittest.main()
