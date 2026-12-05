from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from apps.workspace.sn_cli import SnCLIError

from fastapi import HTTPException

from apps.api import main, projects, workbench
from apps.api.schemas import WorkspaceResolveRequest
from apps.workspace import project_scope


class RuntimeWorkspaceTest(unittest.TestCase):
    def test_builtin_presets_and_project_child_resolve_to_project_roots(self) -> None:
        presets = {item["id"]: item for item in projects.workspace_presets()}

        self.assertEqual(set(presets), {*projects.web_projects(), "sinan"})
        self.assertEqual(presets["sinan"]["overlay"], "none")
        self.assertEqual(projects.resolve_workspace(presets["global"]["workspace_cwd"], project_id="global")["overlay"], "project")
        for project_id in project_scope.project_ids():
            scope = project_scope.get_project(project_id)
            child = next(item for item in scope.root.iterdir() if item.is_dir())
            resolved = projects.resolve_workspace(str(child))
            self.assertEqual(resolved["workspace_cwd"], str(scope.root.resolve()))
            self.assertEqual(resolved["project_id"], project_id)
            self.assertEqual(resolved["overlay"], "project")

    def test_workbench_root_is_pure_runtime_workspace(self) -> None:
        resolved = projects.resolve_workspace(str(project_scope.ROOT))

        self.assertEqual(resolved["workspace_cwd"], str(project_scope.ROOT.resolve()))
        self.assertEqual(resolved["project_id"], "")
        self.assertEqual(resolved["overlay"], "none")

    def test_registered_nested_roots_take_precedence_over_global(self) -> None:
        for project in project_scope.projects().values():
            with self.subTest(project=project.id):
                self.assertEqual(project_scope.infer_project_from_path(project.root), project.id)

    def test_local_extra_root_can_enable_an_unregistered_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as outside, patch.object(
            projects,
            "_runtime_workspace_config",
            return_value={"extra_allowed_roots": [outside]},
        ):
            resolved = projects.resolve_workspace(outside)

        self.assertEqual(resolved["workspace_cwd"], str(Path(outside).resolve()))
        self.assertEqual(resolved["project_id"], "")
        self.assertEqual(resolved["overlay"], "none")

    def test_resolver_rejects_unsafe_or_invalid_paths(self) -> None:
        with self.assertRaisesRegex(Exception, "absolute path"):
            projects.resolve_workspace("global")
        with self.assertRaisesRegex(Exception, "does not exist"):
            projects.resolve_workspace(str(project_scope.ROOT / "missing-runtime-workspace"))
        with self.assertRaisesRegex(Exception, "configuration metadata"):
            projects.resolve_workspace(str(project_scope.ROOT / "configs" / "projects"))

        with tempfile.TemporaryDirectory() as outside:
            with self.assertRaisesRegex(Exception, "outside allowed"):
                projects.resolve_workspace(outside)

        with tempfile.NamedTemporaryFile() as file_handle:
            with self.assertRaisesRegex(Exception, "must be a directory"):
                projects.resolve_workspace(file_handle.name)

    def test_symlink_escape_is_checked_after_canonicalization(self) -> None:
        with tempfile.TemporaryDirectory() as inside, tempfile.TemporaryDirectory() as outside, patch.object(
                projects, "_runtime_workspace_config", return_value={"extra_allowed_roots": [inside]}):
            link = Path(inside) / "escape"
            link.symlink_to(outside, target_is_directory=True)
            with self.assertRaisesRegex(Exception, "outside allowed"):
                projects.resolve_workspace(str(link))

    def test_resolve_endpoint_maps_validation_error_without_path_disclosure(self) -> None:
        with self.assertRaises(HTTPException) as caught:
            main.resolve_workspace(WorkspaceResolveRequest(path="/definitely/not/here"))

        self.assertEqual(caught.exception.status_code, 400)
        self.assertNotIn(str(Path.home()), str(caught.exception.detail))

    def test_pure_runtime_submission_keeps_user_input_unwrapped(self) -> None:
        class FakeRuntime:
            def __init__(self) -> None:
                self.created: dict = {}

            def list_runs(self, **_kwargs) -> list[dict]:
                return []

            def create_session(self, **kwargs) -> dict:
                self.created = kwargs
                return {
                    "session_id": "session_0123456789abcdef0123456789abcdef",
                    "run_id": "run-1",
                    "state": "queued",
                }

            def show(self, session_id: str) -> dict:
                if not self.created:
                    raise SnCLIError("session missing", code="not_found", status=404)
                return {
                    "session": {"session_id": session_id},
                    "messages": [],
                    "events": [],
                    "attempts": [],
                    "executions": [],
                }

        runtime = FakeRuntime()
        with patch.object(workbench, "HISTORY_RUNTIME", runtime), patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_profile": "api-cx"},
        ), patch.object(
            workbench,
            "_profile_for_selection",
            return_value="api-cx",
        ):
            result = workbench.create_session(
                first_message="保持原文",
                profile="api-cx",
                workspace_cwd=str(project_scope.ROOT),
                session_id="session_0123456789abcdef0123456789abcdef",
                client_request_id="request_0123456789abcdef",
            )

        self.assertEqual(runtime.created["content"], "保持原文")
        self.assertEqual(runtime.created["project_id"], "")
        self.assertEqual(runtime.created["cwd"], str(project_scope.ROOT.resolve()))
        self.assertEqual(
            runtime.created["labels"],
            {
                "workbench_title": "保持原文",
                "client_request_id": "request_0123456789abcdef",
            },
        )
        self.assertEqual(result["workspace"]["overlay"], "none")
        self.assertIsNone(result["routing"])
        self.assertEqual(result["agent"]["id"], "runtime-conversation")


if __name__ == "__main__":
    unittest.main()
