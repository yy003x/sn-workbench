import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

from apps.api import main, workbench
from apps.api.tests.runtime_fixture import ProjectWorkbenchFixture
from apps.workspace import project_scope


class AssetScopeTests(unittest.TestCase):
    def test_three_projects_use_owner_roots_and_reject_cross_scope(self):
        with ProjectWorkbenchFixture(), TestClient(main.app) as client:
            for project in ("global", "sample", "other"):
                with self.subTest(project=project):
                    scope = project_scope.get_project(project)
                    params = {"project": project, "workspace_cwd": str(scope.root)}
                    listed = client.get("/api/outputs", params=params)
                    self.assertEqual(listed.status_code, 200, listed.text)
                    self.assertEqual([item["path"] for item in listed.json()["entries"]], [f"outputs/{project}/fixture.md"])
                    preview = client.get("/api/files", params={**params, "path": "outputs/fixture.md"})
                    self.assertEqual(preview.status_code, 200, preview.text)
                    self.assertIn(scope.title, preview.json()["text"])
                    other = "sample" if project != "sample" else "other"
                    rejected = client.get("/api/files", params={**params, "path": f"outputs/{other}/fixture.md"})
                    self.assertEqual(rejected.status_code, 404)
                    knowledge = client.get("/api/skills/internal/knowledge", params=params)
                    self.assertEqual(knowledge.status_code, 200, knowledge.text)
                    self.assertEqual(knowledge.json()["project"]["id"], project)

    def test_pure_workspace_is_empty_of_project_assets_and_never_creates_outputs(self):
        with ProjectWorkbenchFixture() as fixture, TestClient(main.app) as client:
            for root in (fixture.workbench_root, fixture.extra_root):
                params = {"workspace_cwd": str(root)}
                listed = client.get("/api/outputs", params=params)
                self.assertEqual(listed.status_code, 200, listed.text)
                self.assertNotIn("百工", listed.text)
                self.assertNotIn("outputs/global/", listed.text)
                knowledge = client.get("/api/skills/internal/knowledge", params=params)
                self.assertEqual(knowledge.json()["buckets"], [])
            empty = fixture.extra_root / "empty"
            empty.mkdir()
            self.assertEqual(client.get("/api/outputs", params={"workspace_cwd": str(empty)}).json()["entries"], [])
            self.assertFalse((empty / "outputs").exists())

    def test_symlink_and_sensitive_paths_are_not_listed_or_previewed(self):
        with ProjectWorkbenchFixture() as fixture, tempfile.TemporaryDirectory() as outside, TestClient(main.app) as client:
            other = Path(outside) / "private.md"
            other.write_text("fixture-private", encoding="utf-8")
            outputs = fixture.extra_root / "outputs"
            (outputs / "escape.md").symlink_to(other)
            (outputs / ".env.test").write_text("fixture-private", encoding="utf-8")
            params = {"workspace_cwd": str(fixture.extra_root)}
            listed = client.get("/api/outputs", params=params)
            self.assertEqual(len(listed.json()["entries"]), 1, listed.text)
            for path in ("outputs/escape.md", "outputs/.env.test", "../runtime"):
                response = client.get("/api/files", params={**params, "path": path})
                self.assertEqual(response.status_code, 404)
                self.assertNotIn("fixture-private", response.text)

    def test_unavailable_knowledge_owner_is_typed_and_redacted(self):
        with ProjectWorkbenchFixture(), TestClient(main.app) as client, patch.object(workbench.subprocess, "run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "token=fixture-secret"
            response = client.get("/api/kb/search", params={"project": "global", "query": "fixture"})
            self.assertEqual(response.status_code, 503, response.text)
            self.assertNotIn("fixture-secret", response.text)
            self.assertEqual(run.call_args.args[0][1], "kb-runtime")
