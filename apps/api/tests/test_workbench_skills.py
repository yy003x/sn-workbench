from __future__ import annotations

import unittest

from apps.api.workbench import workbench_skills_payload
from apps.agent.skill_control_plane import load_control_plane
from apps.workspace.skill_access import configured_skills


class WorkbenchSkillsPayloadTest(unittest.TestCase):
    def test_payload_aggregates_source_metadata_and_human_configuration(self) -> None:
        payload = workbench_skills_payload()
        skills = {item["name"]: item for item in payload["skills"]}

        self.assertEqual(payload["configuration_source"], "configs/skills.yaml")
        self.assertEqual(payload["count"], payload["configured_count"])
        plane = load_control_plane()["control_plane"]
        retired = set(plane["projections"].get("retired_skills", []))
        self.assertEqual(set(payload["automatic_skills"]), set(plane["routing"]["automatic_skills"]) - retired)
        family_skills = {name for family in payload["intent_families"] for name in family["skills"]}
        self.assertEqual(family_skills, {name for family in plane["routing"]["intent_families"] for name in family["skills"]} - retired)
        self.assertEqual(skills["sn-chat"]["scope"], "workbench")
        self.assertEqual(skills["sn-chat"]["contract_mode"], "stage")
        self.assertEqual(skills["sn-chat"]["entry_stages"]["default"], "route")
        self.assertEqual(skills["wb-plan"]["contract_mode"], "basic")
        self.assertEqual(skills["sn-chat"]["source"], "skills/internal/sn-chat")
        config = configured_skills()
        self.assertEqual(set(skills), set(config))
        for name, spec in config.items():
            structure = spec["structure"]
            if structure["scope"] == "project":
                self.assertEqual(skills[name]["scope"], "project")
                self.assertEqual(skills[name]["project"], structure["project"])
                self.assertEqual(skills[name]["data"], spec.get("data") or {})
        for name, item in skills.items():
            self.assertEqual(item["surface"] == "retired", name in retired)
            self.assertTrue(item["source_exists"])
        self.assertTrue(skills["sn-chat"]["description"])
        self.assertFalse(any(item.get("project") in {"shuheng", "guanlan"} for item in skills.values()))
        self.assertNotIn("content-package", skills)


if __name__ == "__main__":
    unittest.main()
