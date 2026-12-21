#!/usr/bin/env python3
"""sn-create-skill Scope-aware creation contract tests."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import yaml

from apps.agent import scaffold_skill as scaffold
from apps.agent import skill_doctor
from apps.agent import skill_scope
from apps.workspace.config_layers import load_document


ROOT = Path(__file__).resolve().parents[3]


class SkillLifecycleContractTest(unittest.TestCase):
    def test_skill_owner_covers_portable_lifecycle_and_host_projection(self) -> None:
        source = skill_scope.load_identities(
            ROOT / "configs/skills.yaml", root=ROOT
        )["sn-create-skill"].source
        skill = (source / "SKILL.md").read_text(encoding="utf-8")
        lifecycle = (source / "references/lifecycle.md").read_text(
            encoding="utf-8"
        )
        for capability in ("创建", "修改", "改名", "自包含", "adapter", "投影"):
            self.assertIn(capability, skill)
        for phase in ("ANALYZE", "DESIGN", "MODIFY", "REVIEW", "VALIDATE", "FINALIZE"):
            self.assertIn(phase, lifecycle)

    def test_public_skill_body_has_no_fixed_section_template(self) -> None:
        skill = skill_doctor.SkillInfo(
            name="wb-demo-audit",
            dir=Path("skills/public/wb-demo-audit"),
            skill_file=Path("skills/public/wb-demo-audit/SKILL.md"),
            description="Review demo assets.",
            short_description="审查演示资产",
            category="public",
            sections=[],
            body="Follow the request.",
            has_scripts_dir=True,
            has_reference_docs_dir=True,
        )
        self.assertEqual([], skill_doctor._structure_findings(skill))


class SkillScaffoldTest(unittest.TestCase):
    def _fixture(self, directory: str) -> dict[str, Path]:
        root = Path(directory)
        paths = {
            "root": root,
            "skills": root / "skills",
            "public": root / "skills" / "public",
            "workbench": root / "skills" / "internal",
            "config": root / "configs/skills.yaml",
            "index": root / "skills/index.json",
        }
        (root / "configs/projects").mkdir(parents=True)
        (root / "configs/projects/example.yaml").write_text("title: Example\ndomain: example\n")
        paths["skills"].mkdir(parents=True)
        paths["public"].mkdir()
        paths["workbench"].mkdir()
        paths["config"].parent.mkdir(parents=True, exist_ok=True)
        paths["config"].write_text(
            "schema_version: 4\nskills:\n"
            "  wb-existing:\n"
            "    enabled: true\n"
            "    structure: {scope: public, dependencies: []}\n"
            "control_plane:\n  lifecycle: {legacy_new_starts: false}\n",
            encoding="utf-8",
        )
        paths["index"].write_text("{}\n", encoding="utf-8")
        return paths

    def _patches(self, paths: dict[str, Path], **overrides) -> ExitStack:
        stack = ExitStack()
        for name, value in {
            "ROOT": paths["root"],
            "SKILLS_DIR": paths["skills"],
            "PUBLIC_DIR": paths["public"],
            "WORKBENCH_DIR": paths["workbench"],
            "INDEX_PATH": paths["index"],
            "SKILLS_CONFIG": paths["config"],
        }.items():
            stack.enter_context(mock.patch.object(scaffold, name, value))
        for name in ("_refresh_skill_index", "_refresh_projections"):
            stack.enter_context(mock.patch.object(scaffold, name, **overrides.get(name, {})))
        stack.enter_context(mock.patch("apps.agent.skill_control_plane.load_control_plane"))
        return stack

    def test_scope_is_required(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            scaffold.main(
                [
                    "--name", "wb-demo-audit",
                    "--description", "Review demo assets.",
                    "--short-description", "审查演示资产",
                    "--category", "public",
                ]
            )

    def test_split_manifest_creates_single_owner_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            physical = yaml.safe_load(paths['config'].read_text())
            existing = physical.pop('skills')
            existing_path = paths['public'] / 'wb-existing/config/workbench.yaml'
            existing_path.parent.mkdir(parents=True)
            existing_path.write_text(yaml.safe_dump({'skills': existing}, sort_keys=False))
            physical['config_sources'] = ['skills/public/wb-existing/config/workbench.yaml']
            paths['config'].write_text(yaml.safe_dump(physical, sort_keys=False))
            with self._patches(paths), redirect_stdout(io.StringIO()):
                scaffold.main(['--name', 'wb-demo-audit', '--scope', 'public', '--category', 'public',
                               '--description', 'Review demo assets.', '--short-description', '审查演示资产', '--allow-write'])
                composed = scaffold._load_config(paths['config'])
            self.assertIn('wb-demo-audit', composed['skills'])
            self.assertNotIn('skills', yaml.safe_load(paths['config'].read_text()))
            self.assertTrue((paths['public'] / 'wb-demo-audit/config/workbench.yaml').is_file())

    def test_public_create_uses_public_source_and_structure_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            with self._patches(paths), redirect_stdout(io.StringIO()):
                result = scaffold.main(
                    [
                        "--name", "wb-demo-audit",
                        "--description", "Review demo assets. Not for implementation.",
                        "--short-description", "审查演示资产",
                        "--category", "public",
                        "--scope", "public",
                        "--dependency", "wb-existing",
                        "--allow-write",
                    ]
                )
            payload = load_document(paths["config"])
            source = paths["public"] / "wb-demo-audit"
            self.assertEqual(result, 0)
            self.assertTrue((source / "SKILL.md").is_file())
            self.assertTrue((source / "agents/openai.yaml").is_file())
            self.assertEqual(
                "wb-demo-audit",
                load_document(source / "agents/openai.yaml")["interface"]["display_name"],
            )
            skill_text = (source / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("## Instructions", skill_text)
            self.assertNotIn("## Workflow", skill_text)
            self.assertNotIn("## 输出契约", skill_text)
            self.assertEqual(
                ["SKILL.md", "agents/openai.yaml"],
                sorted(path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file()),
            )
            self.assertEqual(
                payload["skills"]["wb-demo-audit"]["structure"],
                {"scope": "public", "dependencies": ["wb-existing"]},
            )
            self.assertNotIn("routing", payload["control_plane"])

    def test_workbench_internal_create_uses_workbench_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            stages_dir = paths["root"] / "reviewed" / "sn-demo"
            stages_dir.mkdir(parents=True)
            stage_file = stages_dir / "stages.yaml"
            import json
            document = json.loads((ROOT / "skills/internal/sn-memory/stages.yaml").read_text())
            document["skill"] = "sn-demo"
            stage_file.write_text(json.dumps(document))
            with self._patches(paths), redirect_stdout(io.StringIO()):
                scaffold.main(
                    [
                        "--name", "sn-demo",
                        "--description", "Internal demo manager.",
                        "--short-description", "内部演示 manager",
                        "--category", "public",
                        "--scope", "workbench",
                        "--stages-file", str(stage_file),
                        "--internal",
                        "--allow-write",
                    ]
                )
            payload = load_document(paths["config"])
            self.assertTrue((paths["workbench"] / "sn-demo/SKILL.md").is_file())
            self.assertEqual(
                payload["skills"]["sn-demo"]["structure"],
                {"scope": "workbench", "dependencies": []},
            )
            self.assertEqual(
                payload["skills"]["sn-demo"]["invocation"]["explicit_user"],
                "deny",
            )

    def test_project_create_preserves_existing_project_source_rule(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            with self._patches(paths), redirect_stdout(io.StringIO()):
                scaffold.main(
                    [
                        "--name", "book-demo",
                        "--description", "Project demo skill.",
                        "--short-description", "项目演示 Skill",
                        "--category", "example",
                        "--scope", "project",
                        "--project", "example",
                        "--allow-write",
                    ]
                )
            payload = load_document(paths["config"])
            self.assertTrue((paths["root"] / "example/skills/book-demo/SKILL.md").is_file())
            self.assertEqual(
                payload["skills"]["book-demo"]["structure"],
                {"scope": "project", "project": "example", "dependencies": []},
            )
            self.assertEqual(payload["skills"]["book-demo"]["projects"], ["example"])

    def test_public_cannot_be_internal(self) -> None:
        with self.assertRaisesRegex(SystemExit, "only valid for Workbench"):
            scaffold.main(
                [
                    "--name", "wb-demo-audit",
                    "--description", "Review demo assets.",
                    "--short-description", "审查演示资产",
                    "--category", "public",
                    "--scope", "public",
                    "--internal",
                ]
            )

    def test_public_category_must_match_scope(self) -> None:
        with self.assertRaisesRegex(SystemExit, "category must be public"):
            scaffold.main(
                [
                    "--name", "wb-demo-audit",
                    "--description", "Review demo assets.",
                    "--short-description", "审查演示资产",
                    "--category", "workbench",
                    "--scope", "public",
                ]
            )

    def test_create_rejects_unknown_dependency_before_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            with self._patches(paths), redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(SystemExit, "dependency is not registered"):
                    scaffold.main(
                        [
                            "--name", "wb-demo-audit",
                            "--description", "Review demo assets.",
                            "--short-description", "审查演示资产",
                            "--category", "public",
                            "--scope", "public",
                            "--dependency", "missing-skill",
                        ]
                    )
            self.assertFalse((paths["public"] / "wb-demo-audit").exists())

    def test_failed_refresh_rolls_back_source_and_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            before = paths["config"].read_bytes()
            refresh = {"_refresh_skill_index": {"side_effect": RuntimeError("refresh failed")}}
            with (
                self._patches(paths, **refresh),
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
            ):
                with self.assertRaisesRegex(RuntimeError, "refresh failed"):
                    scaffold.main(
                        [
                            "--name", "wb-demo-audit",
                            "--description", "Review demo assets.",
                            "--short-description", "审查演示资产",
                            "--category", "public",
                            "--scope", "public",
                                "--allow-write",
                        ]
                    )
            self.assertFalse((paths["public"] / "wb-demo-audit").exists())
            self.assertEqual(paths["config"].read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
