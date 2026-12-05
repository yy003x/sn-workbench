from __future__ import annotations

import argparse
from copy import deepcopy
import unittest
from unittest import mock

from apps.agent import portable_stages, skill_scope, stage_entry


class StageEntryTest(unittest.TestCase):
    def test_renaming_owner_does_not_move_data_namespace(self):
        from apps.workspace import workspace_paths
        from apps.workspace.skill_identity import (
            LEGACY_SKILL_IDS,
            canonical_skill_id,
            data_namespace,
        )
        for old, canonical in LEGACY_SKILL_IDS.items():
            with self.subTest(owner=canonical, alias=old):
                self.assertEqual(canonical, canonical_skill_id(old))
                path = workspace_paths.resolve_workspace_dir(canonical, bucket="repo_runs_owner").path
                self.assertEqual(data_namespace(canonical), path.name)

    def test_every_internal_entry_resolves_an_owner_stage(self):
        registry = skill_scope.load_payload()
        internal = {name: raw for name, raw in registry["skills"].items() if raw["structure"]["scope"] == "workbench"}
        self.assertEqual(12, len(internal))
        for name, raw in internal.items():
            self.assertEqual("stage", raw["contract_mode"])
            for entry, local in raw["entry_stages"].items():
                with self.subTest(skill=name, entry=entry):
                    self.assertEqual(f"{name}.{local}", stage_entry.resolve_entry(name, entry)["stage"])

    def test_invalid_or_disabled_binding_fails_before_handler(self):
        handler = mock.Mock()
        guarded = stage_entry.business_entry("sn-memory", "apply")(handler)
        for disabled in (False, True):
            registry = deepcopy(skill_scope.load_payload())
            raw = registry["skills"]["sn-memory"]
            if disabled:
                raw["enabled"] = False
            else:
                raw["entry_stages"]["apply"] = "missing_stage"
            with mock.patch.object(skill_scope, "load_payload", return_value=registry):
                with self.assertRaises(stage_entry.StageEntryError):
                    guarded()
        handler.assert_not_called()

    def test_project_local_and_public_basic_need_no_stage(self):
        self.assertIsNone(stage_entry.resolve_entry("wb-plan"))
        self.assertIsNone(stage_entry.resolve_entry("lark-docs"))

    def test_existing_cli_subcommands_are_registered(self):
        from apps.agent import finalize, learning, training, memory_manager
        from apps.knowledge import cli as knowledge
        modules = {"sn-finalize": finalize, "sn-learning": learning, "sn-training": training, "sn-memory": memory_manager, "sn-knowledge": knowledge}
        def paths(parser, prefix=()):
            subs = [action for action in parser._actions if isinstance(action, argparse._SubParsersAction)]
            if not subs:
                yield ".".join(prefix) or "default"
            for action in subs:
                for name, child in action.choices.items():
                    yield from paths(child, (*prefix, name))
        for skill, module in modules.items():
            if not hasattr(module, "build_parser"):
                continue  # Flat parsers are covered by the explicit binding matrix.
            for entry in paths(module.build_parser()):
                with self.subTest(skill=skill, entry=entry):
                    stage_entry.resolve_entry(skill, entry)

    def test_unknown_mode_is_not_a_fourth_contract(self):
        registry = deepcopy(skill_scope.load_payload())
        registry["skills"]["lark-docs"]["contract_mode"] = "project_framework_v2"
        with self.assertRaises(skill_scope.SkillScopeError):
            skill_scope.identities_from_payload(registry)


if __name__ == "__main__":
    unittest.main()
