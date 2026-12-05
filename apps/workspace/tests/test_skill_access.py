from __future__ import annotations

import unittest

from apps.workspace import skill_access


class WorkbenchSkillBindingTests(unittest.TestCase):
    def test_current_public_skill_bindings_preserve_workbench_deployment_data(self) -> None:
        configured = skill_access.configured_skills()

        self.assertEqual(
            configured["wb-plan"]["projects"],
            ["global"],
        )
        self.assertEqual(
            configured["wb-plan"]["data"]["output"]["global_plans"],
            "<repo>/outputs/global/wb-plan",
        )
        self.assertEqual(
            configured["wb-repo"]["projects"],
            ["global"],
        )
        self.assertEqual(
            configured["wb-research"]["data"]["output"]["documents"],
            "<repo>/documents/research",
        )

    def test_public_workbench_binding_is_exposed_only_in_deployment_view(self) -> None:
        raw = {
            "enabled": True,
            "structure": {"scope": "public", "dependencies": []},
            "bindings": {
                "workbench": {
                    "projects": ["project-a"],
                    "data": {
                        "process": {
                            "run_journal": "<repo>/runs/<project>/portable-a"
                        }
                    },
                }
            },
        }

        view = skill_access.workbench_skill_view(raw, context="portable-a")

        self.assertNotIn("projects", raw)
        self.assertNotIn("data", raw)
        self.assertEqual(view["projects"], ["project-a"])
        self.assertEqual(
            view["data"]["process"]["run_journal"],
            "<repo>/runs/<project>/portable-a",
        )

    def test_binding_rejects_top_level_duplicates(self) -> None:
        raw = {
            "structure": {"scope": "public", "dependencies": []},
            "projects": ["project-a"],
            "bindings": {"workbench": {"projects": ["project-a"]}},
        }
        with self.assertRaisesRegex(
            skill_access.SkillAccessError,
            "duplicates top-level field",
        ):
            skill_access.workbench_skill_view(raw, context="portable-a")

    def test_binding_is_rejected_outside_public_scope(self) -> None:
        raw = {
            "structure": {"scope": "workbench", "dependencies": []},
            "bindings": {"workbench": {"projects": ["project-a"]}},
        }
        with self.assertRaisesRegex(
            skill_access.SkillAccessError,
            "only valid for public Scope",
        ):
            skill_access.workbench_skill_view(raw, context="portable-a")

    def test_binding_rejects_unknown_fields(self) -> None:
        raw = {
            "structure": {"scope": "public", "dependencies": []},
            "bindings": {"workbench": {"runtime": "private"}},
        }
        with self.assertRaisesRegex(
            skill_access.SkillAccessError,
            "unknown key",
        ):
            skill_access.workbench_skill_view(raw, context="portable-a")


if __name__ == "__main__":
    unittest.main()
