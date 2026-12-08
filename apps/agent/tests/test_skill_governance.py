from __future__ import annotations

from contextlib import AbstractContextManager, redirect_stderr
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from apps.agent import skill_governance, skill_scope


class SkillGovernanceTest(unittest.TestCase):
    def test_unclaimed_link_to_retired_source_is_reported_and_left_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            item = replace(self._identity(root, home, "sn-example", "workbench"), host_retired=True)
            identities = {item.name: item}
            item.projection.parent.mkdir(parents=True, exist_ok=True)
            item.projection.symlink_to(item.source)
            check = skill_governance.inspect_skill(item, identities, root=root, home=home)
            self.assertEqual(check["projection_status"], "conflict")
            self.assertFalse(check["projections"][0]["managed"])
            with self.assertRaisesRegex(skill_governance.SkillGovernanceError, "unowned link"):
                skill_governance.sync_projections(identities, root=root, home=home)
            self.assertTrue(item.projection.samefile(item.source))
            self.assertFalse((item.projection.parent / skill_governance.MANIFEST_NAME).exists())

    def test_registered_skill_can_retire_and_republish_without_moving_its_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            item = self._identity(root, home, "sn-example", "workbench")
            active = {item.name: item}
            retired = {item.name: replace(item, host_retired=True)}
            skill_governance.sync_projections(active, root=root, home=home)
            foreign = item.projection.with_name("user-skill")
            foreign.symlink_to(item.source)

            self.assertEqual(skill_governance.sync_projections(retired, root=root, home=home)["changed"], 1)
            self.assertFalse(item.projection.is_symlink())
            self.assertTrue((item.source / "SKILL.md").is_file())
            self.assertTrue(foreign.is_symlink())
            self.assertEqual(skill_governance.sync_projections(retired, root=root, home=home)["changed"], 0)
            self.assertEqual(skill_governance.sync_projections(active, root=root, home=home)["changed"], 1)
            self.assertTrue(item.projection.samefile(item.source))

    def test_sync_retires_only_owned_links_after_project_deregistration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            item = self._identity(root, home, "book-intake", "project", project="project-a")
            skill_governance.sync_projections({item.name: item}, root=root, home=home)
            foreign = item.projection.with_name("user-skill")
            foreign.symlink_to(item.source)
            (root / "configs/projects/project-a.yaml").unlink()
            layout = root / "apps/workspace/conf/workspace.yaml"
            layout.parent.mkdir(parents=True)
            layout.write_text("layout:\n  standalone_skill_workspaces: [project-a]\n")
            preview = skill_governance.sync_projections({}, root=root, home=home, dry_run=True)
            self.assertEqual(preview["changed"], 1)
            self.assertTrue(item.projection.is_symlink())
            skill_governance.sync_projections({}, root=root, home=home)
            self.assertFalse(item.projection.is_symlink())
            self.assertTrue(foreign.is_symlink())
            self.assertTrue(item.source.is_dir())
            self.assertFalse((foreign.parent / skill_governance.MANIFEST_NAME).exists())
            self.assertEqual(0, skill_governance.sync_projections({}, root=root, home=home)["changed"])

    def test_ui_display_name_matches_projection_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "wb-display", "public")
            interface = identity.source / "agents" / "openai.yaml"
            interface.parent.mkdir()
            for value, accepted in (("wb-display", True), ("workbench-display", False), ("中文别名", False)):
                with self.subTest(display_name=value):
                    interface.write_text(f'interface:\n  display_name: "{value}"\npolicy:\n  allow_implicit_invocation: false\n')
                    findings = skill_scope.source_findings({identity.name: identity}, root=root)
                    self.assertEqual(accepted, not findings)
                    if not accepted:
                        self.assertEqual("display-name-mismatch", findings[0].code)

    def test_reserved_source_groups_cannot_be_project_ids(self) -> None:
        for project in ("public", "internal"):
            with self.subTest(project=project), self.assertRaises(skill_scope.SkillScopeError):
                skill_scope.identities_from_payload({"skills": {"project-skill": {
                    "enabled": True, "structure": {"scope": "project", "project": project, "dependencies": []},
                }}}, project_ids={project})

    def test_retired_source_roots_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "wb-current", "public")
            for retired in ("public", "workbench"):
                legacy = root / retired / "legacy-skill"
                legacy.mkdir(parents=True)
                (legacy / "SKILL.md").write_text("---\nname: legacy-skill\ndescription: test\n---\n")
            findings = skill_scope.source_findings({identity.name: identity}, root=root)
            self.assertEqual(2, sum(f.code == "source-directory-scope-mismatch" for f in findings))

    def test_checkout_relocation_is_explicit_owned_and_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            first = self._identity(root, home, "project-one", "project", project="project-a")
            second = self._identity(root, home, "project-two", "project", project="project-b")
            identities = {item.name: item for item in (first, second)}
            skill_governance.sync_projections(identities, root=root, home=home)
            new_root = root.with_name("renamed-repo")
            root.rename(new_root)
            moved = {}
            for name, identity in identities.items():
                moved[name] = skill_scope.SkillIdentity(**{
                    **identity.__dict__, "source": new_root / identity.source.relative_to(root),
                    "projection": new_root / identity.projection.relative_to(root),
                })
            before = {name: (item.projection.parent / skill_governance.MANIFEST_NAME).read_text() for name, item in moved.items()}
            preview = skill_governance.relocate_projection_metadata(moved, previous_root=root, root=new_root, home=home)
            self.assertEqual(2, preview["changed"])
            # One externally replaced link blocks the whole batch, including the
            # otherwise healthy first surface. Unknown assets are not adopted.
            replaced = moved[second.name].projection
            replaced.unlink()
            replaced.symlink_to(Path(directory) / "foreign")
            with self.assertRaisesRegex(skill_governance.SkillGovernanceError, "ownership"):
                skill_governance.relocate_projection_metadata(moved, previous_root=root, root=new_root, home=home, allow_write=True)
            for name, item in moved.items():
                self.assertEqual(before[name], (item.projection.parent / skill_governance.MANIFEST_NAME).read_text())
            replaced.unlink()
            replaced.symlink_to(second.source)
            result = skill_governance.relocate_projection_metadata(moved, previous_root=root, root=new_root, home=home, allow_write=True)
            self.assertEqual(2, result["changed"])
            skill_governance.sync_projections(moved, root=new_root, home=home)
            self.assertEqual(0, skill_governance.sync_projections(moved, root=new_root, home=home)["changed"])

    HOST_ENVIRONMENTS = {
        "CODEX_HOME": "codex-home",
        "GROK_HOME": "grok-home",
        "CLAUDE_CONFIG_DIR": "claude-config",
        "PI_CODING_AGENT_DIR": "pi-coding-agent",
    }
    HOST_IDS = {
        "CODEX_HOME": "codex",
        "GROK_HOME": "grok",
        "CLAUDE_CONFIG_DIR": "claude",
        "PI_CODING_AGENT_DIR": "pi-coding-agent",
    }

    def setUp(self) -> None:
        patcher = mock.patch.dict(
            os.environ,
            {name: "" for name in self.HOST_ENVIRONMENTS},
            clear=False,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _host_environment(
        self,
        home: Path,
        *variables: str,
    ) -> AbstractContextManager[None]:
        selected = variables or tuple(self.HOST_ENVIRONMENTS)
        return mock.patch.dict(
            os.environ,
            {
                variable: str(home / self.HOST_ENVIRONMENTS[variable])
                for variable in selected
            },
            clear=False,
        )

    def _host_skill_dir(self, home: Path, variable: str) -> Path:
        return home / self.HOST_ENVIRONMENTS[variable] / "skills"

    def _projection_config(self) -> str:
        return (
            "schema_version: 4\n"
            "control_plane:\n"
            "  projections:\n"
            "    home_envs: [CODEX_HOME, GROK_HOME, CLAUDE_CONFIG_DIR, "
            "PI_CODING_AGENT_DIR]\n"
        )

    def _root(self, directory: str) -> tuple[Path, Path]:
        root = Path(directory) / "repo"
        home = Path(directory) / "home"
        for project in ("project-a", "project-b"):
            config = root / "configs" / "projects" / f"{project}.yaml"
            config.parent.mkdir(parents=True, exist_ok=True)
            config.write_text("schema_version: 1\n", encoding="utf-8")
            (root / project).mkdir(parents=True)
        (root / "configs" / "skills.yaml").write_text(
            self._projection_config(), encoding="utf-8"
        )
        return root, home

    def _identity(
        self,
        root: Path,
        home: Path,
        name: str,
        scope: str,
        *,
        project: str | None = None,
        dependencies: list[str] | None = None,
        body: str = "",
    ) -> skill_scope.SkillIdentity:
        structure: dict[str, object] = {
            "scope": scope,
            "dependencies": dependencies or [],
        }
        raw: dict[str, object] = {"enabled": True, "structure": structure}
        if project:
            structure["project"] = project
            raw["projects"] = [project]
        payload = {"skills": {name: raw}}
        identity = skill_scope.identities_from_payload(
            payload,
            root=root,
            home=home,
            project_ids={"project-a", "project-b"},
        )[name]
        identity.source.mkdir(parents=True, exist_ok=True)
        (identity.source / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: test\n---\n{body}\n",
            encoding="utf-8",
        )
        if scope == "workbench":
            (identity.source / "stages.yaml").write_text(json.dumps({
                "schema_version": "portable-skill-stages/v1", "skill": name,
                "stages": {"inspect": {"description": "Inspect fixture", "input": "fixture", "output": "facts", "effects": {"class": "readonly"}, "delegation": {"role": "inspector"}, "completion": {"owner_validation": "required"}, "retry": {"after_start": "owner_decides"}}},
            }))
        return identity

    def test_scope_derives_source_and_projection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            public = self._identity(root, home, "public-a", "public")
            workbench = self._identity(root, home, "sn-a", "workbench")
            project = self._identity(
                root, home, "project-only", "project", project="project-a"
            )
            self.assertEqual(public.source, root / "skills" / "public" / "public-a")
            self.assertEqual(public.projection, home / ".agents" / "skills" / "public-a")
            self.assertEqual(workbench.source, root / "skills" / "internal" / "sn-a")
            self.assertEqual(workbench.projection, root / ".agents" / "skills" / "sn-a")
            self.assertEqual(project.source, root / "project-a" / "skills" / "project-only")
            self.assertEqual(
                project.projection,
                root / "project-a" / ".agents" / "skills" / "project-only",
            )

    def test_training_preview_lists_exact_owned_surface_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            config = self._projection_config() + "skills:\n  sn-a:\n    enabled: true\n    structure:\n      scope: workbench\n      dependencies: []\n"
            (root / "configs" / "skills.yaml").write_text(config, encoding="utf-8")
            preview = skill_governance.training_projection_preview(
                {"skills/internal/sn-a/SKILL.md": "updated source"}, root=root,
            )
            self.assertIn(str(identity.projection), preview["targets"])
            manifest = str(identity.projection.parent / skill_governance.MANIFEST_NAME)
            self.assertIn(manifest, preview["targets"])
            self.assertIn(manifest, preview["manifests"])
            self.assertFalse(identity.projection.exists())
            with self.assertRaisesRegex((skill_governance.SkillGovernanceError, skill_scope.SkillScopeError), "lifecycle|scope"):
                skill_governance.training_projection_preview(
                    {"configs/skills.yaml": config.replace("scope: workbench", "scope: public")}, root=root,
                )
            identity.projection.mkdir(parents=True)
            with self.assertRaisesRegex(skill_governance.SkillGovernanceError, "conflicting assets"):
                skill_governance.training_projection_preview({}, root=root)

    def test_cli_does_not_expose_legacy_projection_cleanup(self) -> None:
        for arguments in (["cleanup-legacy"], ["sync", "--cleanup-legacy"]):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()):
                with self.assertRaisesRegex(SystemExit, "2"):
                    skill_governance.main(arguments)

    def test_dependency_scope_matrix(self) -> None:
        def identity(name: str, scope: str, dependencies: tuple[str, ...], project: str | None = None):
            return skill_scope.SkillIdentity(
                name=name,
                scope=scope,
                project=project,
                source=Path("/") / name,
                projection=Path("/projection") / name,
                dependencies=dependencies,
                enabled=True,
            )

        identities = {
            "pub-a": identity("pub-a", "public", ("pub-b",)),
            "pub-b": identity("pub-b", "public", ()),
            "sn-a": identity("sn-a", "workbench", ("pub-a", "sn-b")),
            "sn-b": identity("sn-b", "workbench", ()),
            "pa-a": identity("pa-a", "project", ("pub-a", "sn-a", "pa-b"), "project-a"),
            "pa-b": identity("pa-b", "project", (), "project-a"),
        }
        self.assertEqual(skill_scope.dependency_findings(identities), [])

        forbidden = dict(identities)
        forbidden.update(
            {
                "bad-public-workbench": identity("bad-public-workbench", "public", ("sn-a",)),
                "bad-public-project": identity("bad-public-project", "public", ("pa-a",)),
                "bad-workbench-project": identity("bad-workbench-project", "workbench", ("pa-a",)),
                "pb-a": identity("pb-a", "project", ("pa-a",), "project-b"),
            }
        )
        issues = skill_scope.dependency_findings(forbidden)
        self.assertEqual(
            {item.skill for item in issues},
            {"bad-public-workbench", "bad-public-project", "bad-workbench-project", "pb-a"},
        )

    def test_public_portability_rejects_private_import_and_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(
                root,
                home,
                "portable-a",
                "public",
                body="[private](../../configs/skills.yaml)\n",
            )
            scripts = identity.source / "scripts"
            scripts.mkdir()
            (scripts / "run.py").write_text(
                "from apps.workspace import paths\n",
                encoding="utf-8",
            )
            codes = {
                item.code for item in skill_scope.public_portability_findings(identity)
            }
            self.assertIn("public-relative-path-escape", codes)
            self.assertIn("public-private-module-dependency", codes)

    def test_public_portability_does_not_treat_explanatory_prose_as_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(
                root,
                home,
                "portable-a",
                "public",
                body="Public Skills must not depend on skills/internal/ or apps/ paths.",
            )
            self.assertEqual(skill_scope.public_portability_findings(identity), [])

    def test_public_source_is_copyable_and_runs_without_workbench_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            script = identity.source / "scripts" / "run.py"
            script.parent.mkdir()
            script.write_text("print('portable-ok')\n", encoding="utf-8")
            external = Path(directory) / "external-repository" / "portable-a"
            external.parent.mkdir()
            shutil.copytree(identity.source, external)
            completed = subprocess.run(
                [sys.executable, str(external / "scripts" / "run.py")],
                cwd=external.parent,
                env={**os.environ, "PYTHONPATH": ""},
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(completed.stdout.strip(), "portable-ok")

    def test_public_registry_rejects_project_or_workbench_data_binding(self) -> None:
        for field, value in (("projects", ["project-a"]), ("data", {"input": {}})):
            payload = {
                "skills": {
                    "portable-a": {
                        "enabled": True,
                        "structure": {"scope": "public", "dependencies": []},
                        field: value,
                    }
                }
            }
            with self.subTest(field=field), self.assertRaisesRegex(
                skill_scope.SkillScopeError, f"{field} is forbidden"
            ):
                skill_scope.identities_from_payload(
                    payload,
                    root=Path("/repo"),
                    home=Path("/home"),
                    project_ids={"project-a"},
                )

    def test_public_registry_accepts_only_narrow_workbench_binding(self) -> None:
        payload = {
            "skills": {
                "portable-a": {
                    "enabled": True,
                    "structure": {"scope": "public", "dependencies": []},
                    "bindings": {
                        "workbench": {
                            "projects": ["project-a"],
                            "data": {"output": {"reports": "<repo>/outputs"}},
                        }
                    },
                }
            }
        }
        identity = skill_scope.identities_from_payload(
            payload,
            root=Path("/repo"),
            home=Path("/home"),
            project_ids={"project-a"},
        )["portable-a"]
        self.assertEqual(
            identity.workbench_binding,
            {
                "projects": ["project-a"],
                "data": {"output": {"reports": "<repo>/outputs"}},
            },
        )

        invalid = (
            ("workbench-scope", {**payload["skills"]["portable-a"], "structure": {"scope": "workbench", "dependencies": []}}),
            ("unknown-field", {**payload["skills"]["portable-a"], "bindings": {"workbench": {"options": {}}}}),
            ("top-level-conflict", {**payload["skills"]["portable-a"], "projects": ["project-a"]}),
        )
        for label, raw in invalid:
            with self.subTest(label=label), self.assertRaises(skill_scope.SkillScopeError):
                skill_scope.identities_from_payload(
                    {"skills": {"portable-a": raw}},
                    root=Path("/repo"),
                    home=Path("/home"),
                    project_ids={"project-a"},
                )

    def test_sync_is_owned_idempotent_and_refuses_externally_replaced_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            identities = {identity.name: identity}
            first = skill_governance.sync_projections(
                identities, root=root, home=home
            )
            self.assertEqual(first["status"], "ready")
            self.assertEqual(first["changed"], 1)
            self.assertTrue(identity.projection.is_symlink())
            self.assertEqual(identity.projection.resolve(), identity.source.resolve())

            manifest = identity.projection.parent / skill_governance.MANIFEST_NAME
            payload = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(payload["owner"], "wb-create-skill")
            second = skill_governance.sync_projections(
                identities, root=root, home=home
            )
            self.assertEqual(second["changed"], 0)

            other = root / "skills" / "internal" / "other"
            other.mkdir()
            identity.projection.unlink()
            identity.projection.symlink_to(other)
            finding = next(
                item
                for item in skill_governance.inspect_projections(
                    identities, root=root, home=home
                )
                if item.skill == "sn-a"
            )
            self.assertEqual(finding.status, "wrong_target")
            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "target differs from its ownership receipt",
            ):
                skill_governance.sync_projections(
                    identities, root=root, home=home
                )
            self.assertEqual(identity.projection.resolve(), other.resolve())

    def test_public_sync_uses_only_configured_host_environment_roots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")

            with self._host_environment(home):
                result = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )

            self.assertEqual(result["status"], "ready")
            self.assertEqual(result["changed"], 4)
            for variable in self.HOST_ENVIRONMENTS:
                link = self._host_skill_dir(home, variable) / identity.name
                self.assertTrue(link.is_symlink())
                manifest = link.parent / skill_governance.MANIFEST_NAME
                payload = json.loads(manifest.read_text(encoding="utf-8"))
                claim = payload["projections"][identity.name]
                self.assertEqual(payload["schema_version"], 2)
                self.assertEqual(
                    self.HOST_IDS[variable], payload["surface"]["host"]
                )
                self.assertEqual(self.HOST_IDS[variable], claim["host"])
                self.assertEqual(claim["target"], str(link))
                self.assertRegex(claim["source_digest"], r"^[0-9a-f]{64}$")
            for host in (".agents", ".codex", ".claude", ".grok"):
                self.assertFalse((home / host / "skills" / identity.name).exists())
            self.assertFalse((root / ".agents" / "skills" / identity.name).exists())
            for project in ("project-a", "project-b"):
                self.assertFalse(
                    (root / project / ".agents" / "skills" / identity.name).exists()
                )

    def test_public_sync_skips_unset_host_environments_and_keeps_agents_opt_in(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")

            skipped = skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )
            self.assertEqual(0, skipped["changed"])
            self.assertFalse(identity.projection.exists())
            inspection = skill_governance.inspect_skill(
                identity,
                {identity.name: identity},
                root=root,
                home=home,
            )
            self.assertEqual("not_configured", inspection["projection_status"])
            self.assertEqual([], inspection["projections"])

            agents = skill_governance.ProjectionSurface(
                host="agents",
                scope="public",
                base=identity.projection.parent,
            )
            enabled = skill_governance.sync_projections(
                {identity.name: identity},
                root=root,
                home=home,
                additional_surfaces=(agents,),
            )
            self.assertEqual(1, enabled["changed"])
            self.assertTrue(identity.projection.is_symlink())
            self.assertEqual(identity.projection.resolve(), identity.source.resolve())

    def test_public_sync_uses_only_set_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")

            with self._host_environment(home, "CODEX_HOME"):
                result = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )

            self.assertEqual(1, result["changed"])
            self.assertTrue(
                (self._host_skill_dir(home, "CODEX_HOME") / identity.name).is_symlink()
            )
            for variable in (
                "GROK_HOME",
                "CLAUDE_CONFIG_DIR",
                "PI_CODING_AGENT_DIR",
            ):
                self.assertFalse(
                    (self._host_skill_dir(home, variable) / identity.name).exists()
                )
            self.assertFalse((home / ".claude" / "skills").exists())

    def test_create_update_and_clean_share_the_configured_home_environment(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            config = root / "configs" / "skills.yaml"
            config.write_text(
                config.read_text(encoding="utf-8").replace(
                    "CODEX_HOME", "WB_TEST_CODEX_HOME"
                ),
                encoding="utf-8",
            )
            ignored_home = home / "ignored-codex-home"
            configured_home = home / "configured-codex-home"
            environment = {
                "CODEX_HOME": str(ignored_home),
                "WB_TEST_CODEX_HOME": "",
            }

            with mock.patch.dict(os.environ, environment, clear=False):
                skipped = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertEqual(0, skipped["changed"])
            self.assertFalse((ignored_home / "skills").exists())

            environment["WB_TEST_CODEX_HOME"] = str(configured_home)
            with mock.patch.dict(os.environ, environment, clear=False):
                created = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertEqual(1, created["changed"])
            projection = configured_home / "skills" / identity.name
            manifest = projection.parent / skill_governance.MANIFEST_NAME
            self.assertTrue(projection.is_symlink())
            before_digest = json.loads(manifest.read_text(encoding="utf-8"))[
                "projections"
            ][identity.name]["source_digest"]

            (identity.source / "SKILL.md").write_text(
                "---\nname: portable-a\ndescription: updated\n---\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, environment, clear=False):
                updated = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertEqual(1, updated["changed"])
            self.assertEqual(
                ["refresh_manifest"],
                [item["action"] for item in updated["actions"]],
            )
            after_digest = json.loads(manifest.read_text(encoding="utf-8"))[
                "projections"
            ][identity.name]["source_digest"]
            self.assertNotEqual(before_digest, after_digest)

            configured_text = config.read_text(encoding="utf-8")
            config.write_text(
                configured_text.replace(
                    "home_envs: [WB_TEST_CODEX_HOME, GROK_HOME, "
                    "CLAUDE_CONFIG_DIR, PI_CODING_AGENT_DIR]",
                    "home_envs: []",
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, environment, clear=False):
                inactive_sync = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
                inactive_clean = skill_governance.clean_global_projections(
                    root=root, home=home
                )
            self.assertEqual(0, inactive_sync["changed"])
            self.assertEqual(0, inactive_clean["changed"])
            self.assertTrue(projection.is_symlink())

            config.write_text(configured_text, encoding="utf-8")
            with mock.patch.dict(os.environ, environment, clear=False):
                cleaned = skill_governance.clean_global_projections(
                    root=root, home=home
                )
            self.assertEqual(1, cleaned["changed"])
            self.assertFalse(projection.exists())
            self.assertFalse(manifest.exists())
            self.assertFalse((ignored_home / "skills").exists())

    def test_projection_source_digest_ignores_runtime_cache_but_tracks_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            before = skill_governance._source_digest(identity.source)
            cache = identity.source / "__pycache__"
            cache.mkdir()
            (cache / "tool.pyc").write_bytes(b"runtime-cache")
            self.assertEqual(before, skill_governance._source_digest(identity.source))
            (identity.source / "SKILL.md").write_text("changed", encoding="utf-8")
            self.assertNotEqual(before, skill_governance._source_digest(identity.source))

    def test_clean_removes_only_owned_global_projections(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            public = self._identity(root, home, "portable-a", "public")
            workbench = self._identity(root, home, "sn-a", "workbench")
            identities = {public.name: public, workbench.name: workbench}
            with self._host_environment(home, "CODEX_HOME"):
                skill_governance.sync_projections(identities, root=root, home=home)
            global_base = self._host_skill_dir(home, "CODEX_HOME")
            third_party = global_base / "third-party"
            third_party.write_text("keep", encoding="utf-8")

            with self._host_environment(home, "CODEX_HOME"):
                result = skill_governance.clean_global_projections(root=root, home=home)

            self.assertEqual(result["status"], "ready")
            self.assertEqual(result["changed"], 1)
            self.assertFalse((global_base / public.name).exists())
            self.assertFalse(
                (global_base / skill_governance.MANIFEST_NAME).exists()
            )
            self.assertEqual(third_party.read_text(encoding="utf-8"), "keep")
            self.assertTrue(workbench.projection.is_symlink())
            self.assertTrue(public.source.is_dir())
            self.assertTrue(workbench.source.is_dir())

    def test_default_sync_does_not_touch_existing_fixed_home_surfaces(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            fixed_surfaces = tuple(
                skill_governance.ProjectionSurface(
                    host=host,
                    scope="public",
                    base=home / host_dir / "skills",
                )
                for host, host_dir in (("agents", ".agents"), ("claude", ".claude"))
            )
            seeded = skill_governance.sync_projections(
                {identity.name: identity},
                root=root,
                home=home,
                additional_surfaces=fixed_surfaces,
            )
            self.assertEqual(2, seeded["changed"])
            for host_dir in (".agents", ".claude"):
                base = home / host_dir / "skills"
                (base / "third-party").write_text("keep", encoding="utf-8")
                self.assertTrue((base / identity.name).is_symlink())

            ignored = skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )

            self.assertEqual("ready", ignored["status"])
            self.assertEqual(0, ignored["changed"])
            for host_dir in (".agents", ".claude"):
                base = home / host_dir / "skills"
                self.assertTrue((base / identity.name).is_symlink())
                self.assertTrue((base / skill_governance.MANIFEST_NAME).is_file())
                self.assertEqual("keep", (base / "third-party").read_text(encoding="utf-8"))

    def test_clean_refuses_global_projection_with_changed_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            with self._host_environment(home, "CODEX_HOME"):
                skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            projection = self._host_skill_dir(home, "CODEX_HOME") / identity.name
            replacement = Path(directory) / "replacement"
            replacement.mkdir()
            projection.unlink()
            projection.symlink_to(replacement)

            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "target differs from ownership manifest",
            ), self._host_environment(home, "CODEX_HOME"):
                skill_governance.clean_global_projections(root=root, home=home)

            self.assertTrue(projection.is_symlink())
            self.assertTrue(
                (projection.parent / skill_governance.MANIFEST_NAME).is_file()
            )

    def test_all_host_preflight_prevents_partial_projection_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            conflict = self._host_skill_dir(home, "CLAUDE_CONFIG_DIR") / identity.name
            conflict.parent.mkdir(parents=True)
            conflict.write_text("foreign", encoding="utf-8")

            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "preflight failed",
            ), self._host_environment(home, "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )

            codex_base = self._host_skill_dir(home, "CODEX_HOME")
            self.assertFalse((codex_base / identity.name).exists())
            self.assertFalse((codex_base / skill_governance.MANIFEST_NAME).exists())
            self.assertEqual(conflict.read_text(encoding="utf-8"), "foreign")

    def test_apply_failure_rolls_back_every_host_surface(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            original_atomic_write = skill_governance._atomic_write
            claude_base = self._host_skill_dir(home, "CLAUDE_CONFIG_DIR")

            def fail_last_host(path: Path, content: str) -> None:
                if path.parent == claude_base:
                    raise OSError("injected manifest failure")
                original_atomic_write(path, content)

            with mock.patch.object(
                skill_governance,
                "_atomic_write",
                side_effect=fail_last_host,
            ), self.assertRaisesRegex(
                OSError, "injected manifest failure"
            ), self._host_environment(home, "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )

            for variable in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                base = self._host_skill_dir(home, variable)
                self.assertFalse((base / identity.name).is_symlink())
                self.assertFalse((base / skill_governance.MANIFEST_NAME).exists())

    def test_receipt_rollback_is_atomic_and_preserves_foreign_mozi_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            external = Path(directory) / "mozi-source"
            external.mkdir()
            preserved: list[tuple[Path, str]] = []
            for variable in self.HOST_ENVIRONMENTS:
                base = self._host_skill_dir(home, variable)
                base.mkdir(parents=True)
                file_asset = base / "mozi-owned-elsewhere"
                file_asset.write_text(variable, encoding="utf-8")
                link_asset = base / "foreign-link"
                link_asset.symlink_to(external)
                preserved.append((file_asset, variable))

            with self._host_environment(home):
                applied = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertEqual(applied["receipt"]["operation"], "sync")
            self.assertTrue(applied["receipt"]["reversible"])

            with self._host_environment(home):
                rolled_back = skill_governance.rollback_projection_receipt(
                    applied["receipt"],
                    root=root,
                    home=home,
                    allow_write=True,
                )

            self.assertEqual(rolled_back["status"], "ready")
            self.assertEqual(rolled_back["receipt"]["operation"], "rollback")
            for variable in self.HOST_ENVIRONMENTS:
                base = self._host_skill_dir(home, variable)
                self.assertFalse((base / identity.name).exists())
                self.assertFalse((base / skill_governance.MANIFEST_NAME).exists())
                self.assertTrue((base / "foreign-link").is_symlink())
            for path, content in preserved:
                self.assertEqual(path.read_text(encoding="utf-8"), content)

    def test_rollback_refuses_one_replaced_link_before_changing_other_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            with self._host_environment(home, "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                applied = skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            replacement = Path(directory) / "replacement"
            replacement.mkdir()
            changed = self._host_skill_dir(home, "CLAUDE_CONFIG_DIR") / identity.name
            changed.unlink()
            changed.symlink_to(replacement)

            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "projection no longer matches receipt",
            ), self._host_environment(home, "CODEX_HOME", "CLAUDE_CONFIG_DIR"):
                skill_governance.rollback_projection_receipt(
                    applied["receipt"],
                    root=root,
                    home=home,
                    allow_write=True,
                )

            self.assertTrue(
                (
                    self._host_skill_dir(home, "CODEX_HOME") / identity.name
                ).is_symlink()
            )
            self.assertEqual(changed.resolve(), replacement.resolve())

    def test_check_and_doctor_emit_stable_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            identities = {identity.name: identity}
            with self._host_environment(home, "CODEX_HOME"):
                check = skill_governance.sync_projections(
                    identities, root=root, home=home, check=True
                )
                doctor = skill_governance.doctor_workspace(
                    identities, root=root, home=home
                )
            self.assertEqual(check["receipt"]["operation"], "check")
            self.assertEqual(check["receipt"]["status"], "drift")
            self.assertEqual(doctor["receipt"]["operation"], "doctor")
            self.assertEqual(doctor["receipt"]["status"], "fail")
            self.assertTrue(check["receipt_id"].startswith("spr_"))

    def test_additional_profile_surface_is_explicit_and_globs_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            extra = skill_governance.ProjectionSurface(
                host="codex-aip",
                scope="public",
                base=home / ".codex-aip" / "skills",
            )
            result = skill_governance.sync_projections(
                {identity.name: identity},
                root=root,
                home=home,
                additional_surfaces=(extra,),
            )
            self.assertEqual(result["changed"], 1)
            self.assertTrue((extra.base / identity.name).is_symlink())
            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "glob syntax",
            ):
                skill_governance._parse_additional_surface(
                    f"codex-other={home}/.codex*/skills"
                )

    def test_host_environment_root_must_be_absolute_and_non_glob(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            identities = {identity.name: identity}
            for value, message in (
                ("relative/codex", "absolute directory"),
                (str(home / "codex-*"), "glob syntax"),
            ):
                with self.subTest(value=value), mock.patch.dict(
                    os.environ, {"CODEX_HOME": value}, clear=False
                ), self.assertRaisesRegex(
                    skill_governance.SkillGovernanceError, message
                ):
                    skill_governance.sync_projections(
                        identities, root=root, home=home
                    )

    def test_duplicate_environment_roots_fail_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            shared = str(home / "shared-host-home")
            with mock.patch.dict(
                os.environ,
                {"CODEX_HOME": shared, "GROK_HOME": shared},
                clear=False,
            ), self.assertRaisesRegex(
                skill_governance.SkillGovernanceError, "conflicting owners"
            ):
                skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertFalse((Path(shared) / "skills").exists())

    def test_sync_refuses_unknown_file_and_preserves_third_party_entry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            base = self._host_skill_dir(home, "CODEX_HOME")
            base.mkdir(parents=True)
            projection = base / identity.name
            projection.write_text("user owned", encoding="utf-8")
            third_party = base / "third-party"
            third_party.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError, "not owned"
            ), self._host_environment(home, "CODEX_HOME"):
                skill_governance.sync_projections(
                    {identity.name: identity}, root=root, home=home
                )
            self.assertEqual(projection.read_text(encoding="utf-8"), "user owned")
            self.assertEqual(third_party.read_text(encoding="utf-8"), "keep")

    def test_doctor_reports_cross_surface_duplicate_without_deleting_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            identities = {identity.name: identity}
            skill_governance.sync_projections(identities, root=root, home=home)
            duplicate = self._host_skill_dir(home, "CODEX_HOME") / identity.name
            duplicate.parent.mkdir(parents=True)
            duplicate.write_text("third party", encoding="utf-8")

            with self._host_environment(home, "CODEX_HOME"):
                doctor = skill_governance.doctor_workspace(
                    identities, root=root, home=home
                )

            self.assertEqual(doctor["status"], "fail")
            self.assertTrue(
                any(
                    item["status"] == "conflict"
                    and "another Scope surface" in item["message"]
                    for item in doctor["projection_findings"]
                )
            )
            self.assertEqual(duplicate.read_text(encoding="utf-8"), "third party")

    def test_invalid_projection_manifest_is_reported_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            base = identity.projection.parent
            base.mkdir(parents=True)
            manifest = base / skill_governance.MANIFEST_NAME
            manifest.write_text("{}\n", encoding="utf-8")
            findings = skill_governance.inspect_projections(
                {identity.name: identity}, root=root, home=home
            )
            self.assertTrue(any(item.status == "invalid" for item in findings))
            self.assertEqual(manifest.read_text(encoding="utf-8"), "{}\n")

    def test_stale_owned_projection_is_pruned_but_unknown_entry_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )
            unknown = identity.projection.parent / "third-party"
            unknown.write_text("keep", encoding="utf-8")
            identity.source.rename(root / "retired-sn-a")
            result = skill_governance.sync_projections({}, root=root, home=home)
            self.assertEqual(result["status"], "ready")
            self.assertFalse(identity.projection.exists())
            self.assertEqual(unknown.read_text(encoding="utf-8"), "keep")

    def test_project_projections_are_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            a = self._identity(root, home, "a-only", "project", project="project-a")
            b = self._identity(root, home, "b-only", "project", project="project-b")
            skill_governance.sync_projections(
                {a.name: a, b.name: b}, root=root, home=home
            )
            self.assertTrue(a.projection.is_symlink())
            self.assertTrue(b.projection.is_symlink())
            self.assertFalse((a.projection.parent / "b-only").exists())
            self.assertFalse((b.projection.parent / "a-only").exists())

    def test_dangling_projection_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "sn-a", "workbench")
            skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )
            identity.source.rename(root / "moved-outside-source")
            finding = next(
                item
                for item in skill_governance.inspect_projections(
                    {identity.name: identity}, root=root, home=home
                )
                if item.skill == identity.name
            )
            self.assertEqual(finding.status, "dangling")

    def test_move_updates_source_metadata_and_projection_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(root, home, "portable-a", "public")
            config = root / "configs" / "skills.yaml"
            config.write_text(
                self._projection_config() + "skills:\n"
                "  portable-a:\n"
                "    enabled: true\n"
                "    structure: {scope: public, dependencies: []}\n",
                encoding="utf-8",
            )
            skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )
            result = skill_governance.move_scope(
                "portable-a",
                "project",
                project="project-a",
                root=root,
                home=home,
                allow_write=True,
            )
            moved = skill_scope.load_identities(config, root=root, home=home)["portable-a"]
            self.assertEqual(result["status"], "ready")
            self.assertEqual(moved.scope, "project")
            self.assertEqual(moved.project, "project-a")
            self.assertTrue((moved.source / "SKILL.md").is_file())
            self.assertTrue(moved.projection.is_symlink())
            self.assertFalse(identity.projection.is_symlink())

    def test_move_between_projects_updates_membership_and_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            identity = self._identity(
                root, home, "project-only", "project", project="project-a"
            )
            config = root / "configs" / "skills.yaml"
            config.write_text(
                self._projection_config() + "skills:\n"
                "  project-only:\n"
                "    enabled: true\n"
                "    structure: {scope: project, project: project-a, dependencies: []}\n"
                "    projects: [project-a]\n",
                encoding="utf-8",
            )
            skill_governance.sync_projections(
                {identity.name: identity}, root=root, home=home
            )

            skill_governance.move_scope(
                identity.name,
                "project",
                project="project-b",
                root=root,
                home=home,
                allow_write=True,
            )

            moved = skill_scope.load_identities(config, root=root, home=home)[identity.name]
            self.assertEqual(moved.project, "project-b")
            self.assertTrue(moved.projection.is_symlink())
            self.assertFalse(identity.projection.is_symlink())

    def test_cross_class_move_requires_explicit_identity_migration(self) -> None:
        # Scope-only move may not turn sn-* into a Public identity. RENAME
        # must review active references, contracts and dependencies together.
        for dry_run in (False, True):
            with self.subTest(dry_run=dry_run), tempfile.TemporaryDirectory() as directory:
                root, home = self._root(directory)
                identity = self._identity(root, home, "sn-a", "workbench")
                config = root / "configs" / "skills.yaml"
                original = self._projection_config() + "skills:\n  sn-a:\n    enabled: true\n    structure: {scope: workbench, dependencies: []}\n    data: {output: {reports: <repo>/outputs}}\n"
                config.write_text(original, encoding="utf-8")
                with self.assertRaises(skill_scope.SkillScopeError):
                    skill_governance.move_scope(identity.name, "public", project=None, root=root, home=home, allow_write=True, dry_run=dry_run)
                self.assertEqual(original, config.read_text())
                self.assertTrue(identity.source.is_dir())
                self.assertFalse((root / "skills" / "public" / identity.name).exists())

    def test_set_dependencies_validates_scope_and_updates_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root, home = self._root(directory)
            public = self._identity(root, home, "portable-a", "public")
            workbench = self._identity(root, home, "sn-a", "workbench")
            config = root / "configs" / "skills.yaml"
            config.write_text(
                self._projection_config() + "skills:\n"
                "  portable-a:\n"
                "    enabled: true\n"
                "    structure: {scope: public, dependencies: []}\n"
                "  sn-a:\n"
                "    enabled: true\n"
                "    structure: {scope: workbench, dependencies: []}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                skill_governance.SkillGovernanceError,
                "public dependency cannot target workbench",
            ):
                skill_governance.set_dependencies(
                    public.name,
                    (workbench.name,),
                    root=root,
                    home=home,
                    allow_write=True,
                )
            result = skill_governance.set_dependencies(
                workbench.name,
                (public.name,),
                root=root,
                home=home,
                allow_write=True,
            )
            refreshed = skill_scope.load_identities(config, root=root, home=home)
            self.assertEqual(result["status"], "ready")
            self.assertEqual(refreshed[workbench.name].dependencies, (public.name,))

if __name__ == "__main__":
    unittest.main()
