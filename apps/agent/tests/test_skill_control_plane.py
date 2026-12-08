#!/usr/bin/env python3
"""Workbench Skill v4 registration, Scope, and routing tests."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from apps.agent import portable_stages, skill_control_plane, skill_index, skill_scope


ROOT = Path(__file__).resolve().parents[3]


class SkillControlPlaneTests(unittest.TestCase):
    def test_source_routing_metadata_rejects_malformed_yaml_and_duplicate_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for content in ("positive_triggers: [unclosed", "- scalar", "positive_triggers: [one, ' one ']"):
                with self.subTest(content=content):
                    (root / "routing.yaml").write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        skill_index.read_routing_metadata(root)

    @classmethod
    def setUpClass(cls) -> None:
        cls.payload = skill_control_plane.load_control_plane()

    def _load_mutation(self, mutate) -> dict:
        payload = copy.deepcopy(self.payload)
        mutate(payload)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "skills.yaml"
            path.write_text(
                yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            return skill_control_plane.load_control_plane(path)

    def test_live_counts_and_compatibility_views(self) -> None:
        report = skill_control_plane.report(self.payload)

        scopes = [spec["structure"]["scope"] for spec in self.payload["skills"].values()]
        self.assertEqual(report.public_count, scopes.count("public"))
        self.assertEqual(report.workbench_count, scopes.count("workbench"))
        self.assertEqual(report.project_count, scopes.count("project"))
        self.assertEqual(report.invalid_count, 0)
        self.assertEqual(report.stage_count, len(portable_stages.stage_ids()))
        view = skill_control_plane.compatibility_view()
        self.assertNotIn("book-campaign-operations", view)
        self.assertEqual(view["wb-plan"]["status"], "native_v4")
        self.assertNotIn("lark", view)
        self.assertNotIn("stock", view)
        self.assertNotIn("paper-trade", view)

    def test_projection_home_environments_have_one_canonical_array(self) -> None:
        environments = skill_scope.projection_home_environments_from_payload(
            self.payload
        )
        self.assertEqual(environments, tuple(self.payload["control_plane"]["projections"]["home_envs"]))

        def duplicate_environment(payload: dict) -> None:
            payload["control_plane"]["projections"]["home_envs"].extend(["CODEX_HOME", "CODEX_HOME"])

        with self.assertRaisesRegex(
            skill_control_plane.SkillControlPlaneError,
            "must not contain duplicates",
        ):
            self._load_mutation(duplicate_environment)

    def test_generated_index_projects_taxonomy_from_control_plane(self) -> None:
        records = {
            item["name"]: item for item in skill_index.build_index()["skills"]
        }
        self.assertEqual(records["wb-plan"]["taxonomy_category"], "public")
        self.assertEqual(
            records["wb-instruction"]["taxonomy_category"], "public"
        )
        self.assertEqual(
            records["sn-cli-ops"]["taxonomy_category"], "scoped_service"
        )
        self.assertEqual(
            records["sn-model"]["taxonomy_category"], "internal_adapter"
        )
        self.assertNotIn("lark", records)
        self.assertEqual(records["sn-chat"]["scope"], "workbench")
        self.assertEqual(records["sn-chat"]["source"], "skills/internal/sn-chat")
        retired = set(self.payload["control_plane"]["projections"].get("retired_skills", []))
        for name, record in records.items():
            self.assertEqual(record["host_retired"], name in retired)
            self.assertEqual(record["projection"] is None, name in retired)
        wb_names = {
            name for name in self.payload["skills"] if name.startswith("wb-")
        }
        for name in wb_names:
            self.assertEqual(records[name]["scope"], "public")
            self.assertEqual(records[name]["source"], f"skills/public/{name}")
            self.assertTrue(records[name]["enabled"])

    def test_generated_compatibility_views_match_single_source(self) -> None:
        self.assertEqual(skill_control_plane.check_generated(self.payload), [])
        self.assertEqual(len(skill_control_plane.rendered_artifacts(self.payload)), 1)

    def test_hidden_project_policy_cannot_enter_user_routing(self) -> None:
        policy = skill_control_plane.routing_compatibility_view()["skill_policies"]
        self.assertEqual(policy["sn-model"]["explicit_user"], "deny")
        self.assertNotIn("lark-interview-flow", policy)

    def test_typed_handoffs_are_not_structural_dependencies(self) -> None:
        skills = copy.deepcopy(self.payload["skills"])
        source = skills["sn-training"]
        dependencies = list(source["structure"]["dependencies"])
        source["relationships"] = [
            {"kind": "handoff_to", "target": "sn-memory", "grant_policy": "inherit_within_scope"}
        ]
        skill_control_plane._validate_relationships(skills)
        self.assertEqual(source["structure"]["dependencies"], dependencies)
        skills["sn-memory"]["structure"].update(scope="project", project="example")
        with self.assertRaisesRegex(skill_control_plane.SkillControlPlaneError, "cross-project"):
            skill_control_plane._validate_relationships(skills)

    def test_source_mode_compatibility_views_match_generated_files(self) -> None:
        routing = yaml.safe_load(
            skill_control_plane.GENERATED_PATHS["routing"].read_text(encoding="utf-8")
        )
        self.assertEqual(skill_control_plane.routing_compatibility_view(), routing)
        self.assertFalse((ROOT / "apps/agent/conf/skill-runtime.yaml").exists())
        self.assertFalse((ROOT / "apps/agent/skill_projection.py").exists())

    def test_unicode_equivalent_duplicate_phrase_fails_source_validation(self) -> None:
        def mutate(payload: dict) -> None:
            route = next(
                item for item in payload["control_plane"]["routing"]["routes"]
                if item["id"] == "cli-ops"
            )
            phrase = route["exact_phrases"][0]
            fullwidth = "".join(
                chr(ord(char) + 0xFEE0) if 33 <= ord(char) <= 126 else char
                for char in phrase
            )
            route["exact_phrases"].append(fullwidth)

        with self.assertRaisesRegex(
            skill_control_plane.SkillControlPlaneError,
            "duplicate exact phrase",
        ):
            self._load_mutation(mutate)

    def test_wb_design_cannot_return_as_live_registration(self) -> None:
        def mutate(payload: dict) -> None:
            payload["skills"]["wb-design"] = copy.deepcopy(payload["skills"]["wb-plan"])

        with self.assertRaisesRegex(
            skill_control_plane.SkillControlPlaneError,
            "wb-design live registration remains",
        ):
            self._load_mutation(mutate)

    def test_optional_adapter_availability_does_not_break_registration(self) -> None:
        def mutate(payload: dict) -> None:
            payload["skills"]["sn-subagent"]["enabled"] = False
            payload["skills"]["sn-model"]["enabled"] = False

        loaded = self._load_mutation(mutate)
        self.assertFalse(loaded["skills"]["sn-subagent"]["enabled"])
        self.assertFalse(loaded["skills"]["sn-model"]["enabled"])

    def test_public_workbench_binding_is_narrow_and_host_only(self) -> None:
        def add_binding(payload: dict) -> None:
            payload["skills"]["wb-plan"]["bindings"] = {
                "workbench": {
                    "projects": ["global"],
                    "data": {"output": {"reports": "<repo>/outputs/global"}},
                }
            }

        loaded = self._load_mutation(add_binding)
        self.assertEqual(
            loaded["skills"]["wb-plan"]["bindings"]["workbench"]["projects"],
            ["global"],
        )

        def add_to_non_public_scope(payload: dict) -> None:
            payload["skills"]["sn-learning"]["bindings"] = {
                "workbench": {"projects": ["global"]}
            }

        with self.assertRaisesRegex(
            ValueError,
            "only valid for public",
        ):
            self._load_mutation(add_to_non_public_scope)

        def duplicate_top_level(payload: dict) -> None:
            payload["skills"]["wb-plan"]["projects"] = ["global"]
            payload["skills"]["wb-plan"]["bindings"] = {
                "workbench": {"projects": ["global"]}
            }

        with self.assertRaisesRegex(
            ValueError,
            "(?:duplicates top-level field|conflicts with bindings.workbench).*[.]?projects",
        ):
            self._load_mutation(duplicate_top_level)

    def test_wb_instruction_is_public_global_and_stage_free(self) -> None:
        instruction = self.payload["skills"]["wb-instruction"]
        self.assertEqual(
            instruction["taxonomy"],
            {"category": "public", "role": "task_instruction_authoring"},
        )
        self.assertEqual(instruction["structure"]["scope"], "public")
        self.assertEqual(instruction["structure"]["dependencies"], [])
        self.assertEqual(instruction["visibility"], "public")
        self.assertEqual(instruction["routing"]["semantic"], "global")
        self.assertEqual(instruction["invocation"]["explicit_user"], "allow")
        self.assertEqual(instruction["ownership"]["canonical"], "global")
        self.assertEqual(instruction["scope"]["kind"], "global")
        self.assertNotIn("data", instruction)
        self.assertFalse(
            any(
                stage.startswith("wb-instruction.")
                for stage in portable_stages.stage_ids()
            )
        )
        serialized = json.dumps(instruction, ensure_ascii=False)
        self.assertNotIn("sn-subagent", serialized)
        self.assertNotIn("sn-model", serialized)

    def test_wb_chat_is_a_portable_entry_router_not_a_canonical_owner(self) -> None:
        chat = self.payload["skills"]["sn-chat"]
        self.assertEqual(
            chat["taxonomy"],
            {"category": "public", "role": "entry_router"},
        )
        self.assertEqual(chat["routing"]["semantic"], "never")
        self.assertEqual(chat["ownership"]["canonical"], "never")
        self.assertEqual(
            {stage for stage in portable_stages.stage_ids() if stage.startswith("sn-chat.")},
            {"sn-chat.route", "sn-chat.refresh"},
        )

    def test_internal_adapter_cannot_enter_semantic_pool(self) -> None:
        def mutate(payload: dict) -> None:
            payload["skills"]["sn-subagent"]["routing"]["semantic"] = "global"

        with self.assertRaisesRegex(
            skill_control_plane.SkillControlPlaneError,
            "internal_adapter requires",
        ):
            self._load_mutation(mutate)

    def test_internal_service_cannot_use_business_route(self) -> None:
        def mutate(payload: dict) -> None:
            payload["control_plane"]["routing"]["route_kinds"]["git"] = "business"

        with self.assertRaisesRegex(
            skill_control_plane.SkillControlPlaneError,
            "internal_service cannot use business route",
        ):
            self._load_mutation(mutate)

    def test_stage_contracts_are_owned_locally_and_extension_free(self) -> None:
        stage = portable_stages.resolve("wb-repo.investigate")
        self.assertEqual(stage["effects"]["class"], "readonly")
        self.assertEqual(stage["delegation"]["role"], "repository_investigator")
        serialized = json.dumps(stage, ensure_ascii=False)
        for marker in ("sn-subagent", "sn-model", "profile", "reasoning_effort"):
            self.assertNotIn(marker, serialized)

    def test_disabling_extensions_does_not_remove_public_stages(self) -> None:
        before = portable_stages.stage_ids()

        def mutate(payload: dict) -> None:
            payload["skills"]["sn-subagent"]["enabled"] = False
            payload["skills"]["sn-model"]["enabled"] = False

        self._load_mutation(mutate)
        self.assertEqual(before, portable_stages.stage_ids())

    def test_session_is_host_scoped_and_object_gated(self) -> None:
        session = self.payload["skills"]["sn-cli-ops"]
        self.assertEqual(session["scope"]["kind"], "host")
        self.assertEqual(session["routing"]["semantic"], "gated")
        self.assertNotIn(
            ".bin/agent_python wb-design",
            (ROOT / "documents" / "designs" / "INDEX.md").read_text(encoding="utf-8"),
        )
        self.assertEqual(
            session["routing"]["object_gate"]["type"],
            "host_runtime_object",
        )


if __name__ == "__main__":
    unittest.main()
