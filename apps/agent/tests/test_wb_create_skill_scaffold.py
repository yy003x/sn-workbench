#!/usr/bin/env python3
"""sn-create-skill Scope-aware creation contract tests."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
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


def _routing_body() -> str:
    return """    route_kinds: {}
    semantic_only_skills: []
    routes: []
"""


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
            "routing": root / "apps/agent/conf/skill-routing.yaml",
            "config": root / "configs/skills.yaml",
            "index": root / "skills/index.json",
        }
        (root / "configs/projects").mkdir(parents=True)
        (root / "configs/projects/example.yaml").write_text("title: Example\ndomain: example\n")
        paths["skills"].mkdir(parents=True)
        paths["public"].mkdir()
        paths["workbench"].mkdir()
        paths["routing"].parent.mkdir(parents=True)
        paths["config"].parent.mkdir(parents=True, exist_ok=True)
        paths["routing"].write_text("routes: []\n", encoding="utf-8")
        paths["config"].write_text(
            "schema_version: 4\nskills:\n"
            "  wb-existing:\n"
            "    enabled: true\n"
            "    structure: {scope: public, dependencies: []}\n"
            "control_plane:\n  routing:\n" + _routing_body(),
            encoding="utf-8",
        )
        paths["index"].write_text("{}\n", encoding="utf-8")
        return paths

    def _patches(self, paths: dict[str, Path]):
        return (
            mock.patch.object(scaffold, "ROOT", paths["root"]),
            mock.patch.object(scaffold, "SKILLS_DIR", paths["skills"]),
            mock.patch.object(scaffold, "PUBLIC_DIR", paths["public"]),
            mock.patch.object(scaffold, "WORKBENCH_DIR", paths["workbench"]),
            mock.patch.object(scaffold, "INDEX_PATH", paths["index"]),
            mock.patch.object(scaffold, "ROUTING_CONFIG", paths["routing"]),
            mock.patch.object(scaffold, "SKILLS_CONFIG", paths["config"]),
            mock.patch.object(scaffold, "_refresh_generated_configs"),
            mock.patch.object(scaffold, "_refresh_skill_index"),
            mock.patch.object(scaffold, "_refresh_projections"),
            mock.patch.object(scaffold, "load_routing_config"),
        )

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
            patches = self._patches(paths)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], redirect_stdout(io.StringIO()):
                scaffold.main(['--name', 'wb-demo-audit', '--scope', 'public', '--category', 'public',
                               '--description', 'Review demo assets.', '--short-description', '审查演示资产', '--allow-write'])
                composed = scaffold._load_config(paths['config'])
            self.assertIn('wb-demo-audit', composed['skills'])
            self.assertNotIn('skills', yaml.safe_load(paths['config'].read_text()))
            self.assertTrue((paths['public'] / 'wb-demo-audit/config/workbench.yaml').is_file())

    def test_public_create_uses_public_source_and_structure_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            patches = self._patches(paths)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], redirect_stdout(io.StringIO()):
                result = scaffold.main(
                    [
                        "--name", "wb-demo-audit",
                        "--description", "Review demo assets. Not for implementation.",
                        "--short-description", "审查演示资产",
                        "--category", "public",
                        "--scope", "public",
                        "--dependency", "wb-existing",
                        "--routing", "semantic",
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
            self.assertIn(
                "wb-demo-audit",
                payload["control_plane"]["routing"]["semantic_only_skills"],
            )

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
            patches = self._patches(paths)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], redirect_stdout(io.StringIO()):
                scaffold.main(
                    [
                        "--name", "sn-demo",
                        "--description", "Internal demo manager.",
                        "--short-description", "内部演示 manager",
                        "--category", "public",
                        "--scope", "workbench",
                        "--stages-file", str(stage_file),
                        "--routing", "internal",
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
            patches = self._patches(paths)
            with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10], redirect_stdout(io.StringIO()):
                scaffold.main(
                    [
                        "--name", "book-demo",
                        "--description", "Project demo skill.",
                        "--short-description", "项目演示 Skill",
                        "--category", "example",
                        "--scope", "project",
                        "--project", "example",
                        "--routing", "semantic",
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

    def test_public_cannot_use_internal_routing(self) -> None:
        with self.assertRaisesRegex(SystemExit, "only valid for Workbench"):
            scaffold.main(
                [
                    "--name", "wb-demo-audit",
                    "--description", "Review demo assets.",
                    "--short-description", "审查演示资产",
                    "--category", "public",
                    "--scope", "public",
                    "--routing", "internal",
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
            patches = self._patches(paths)
            with (
                patches[0], patches[1], patches[2], patches[3], patches[4],
                patches[5], patches[6], redirect_stderr(io.StringIO()),
            ):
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

    def test_exact_route_requires_unique_phrase(self) -> None:
        payload = {"routes": [{"id": "wb-existing", "exact_phrases": ["运行检查"]}]}
        with self.assertRaisesRegex(SystemExit, "conflicts with route wb-existing"):
            scaffold._validate_routing_request(
                "wb-demo-audit", "exact", ["运行检查。"], payload
            )

    def test_failed_refresh_rolls_back_source_and_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths = self._fixture(directory)
            before = paths["config"].read_bytes()
            patches = self._patches(paths)
            with (
                patches[0], patches[1], patches[2], patches[3], patches[4],
                patches[5], patches[6], patches[7],
                mock.patch.object(scaffold, "_refresh_skill_index", side_effect=RuntimeError("refresh failed")),
                patches[9], patches[10],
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
                            "--routing", "semantic",
                            "--allow-write",
                        ]
                    )
            self.assertFalse((paths["public"] / "wb-demo-audit").exists())
            self.assertEqual(paths["config"].read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
