from __future__ import annotations

import unittest

from apps.api.workbench import workbench_skills_payload
from apps.workspace.skill_access import configured_skills


class WorkbenchSkillsPayloadTest(unittest.TestCase):
    def test_payload_aggregates_source_metadata_and_human_configuration(self) -> None:
        payload = workbench_skills_payload()
        skills = {item["name"]: item for item in payload["skills"]}

        self.assertEqual(payload["configuration_source"], "configs/skills.yaml")
        self.assertEqual(payload["count"], payload["configured_count"])
        self.assertEqual(
            [item["id"] for item in payload["intent_families"]],
            ["ask", "design", "work", "operate", "deliver", "learn"],
        )
        self.assertEqual(payload["automatic_skills"], ["sn-finalize"])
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
        self.assertEqual(skills["sn-chat"]["intent_family"], "ask")
        self.assertEqual(skills["sn-finalize"]["surface"], "automatic")
        self.assertTrue(skills["sn-chat"]["description"])
        self.assertFalse(any(item.get("project") in {"shuheng", "guanlan"} for item in skills.values()))
        self.assertNotIn("content-package", skills)


if __name__ == "__main__":
    unittest.main()
