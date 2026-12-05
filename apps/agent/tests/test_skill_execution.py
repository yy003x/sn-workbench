from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from apps.agent import skill_execution


class SkillExecutionPolicyTest(unittest.TestCase):
    def test_default_policy_is_generic_and_complete(self) -> None:
        policy = skill_execution.load_policy()
        self.assertEqual(set(policy.quality_profiles), {"economy", "balanced", "strong"})
        self.assertEqual(policy.supported_effects, {"readonly", "local_write", "repo_write"})
        self.assertIn("wb-git.commit", policy.overrides)

    def test_quality_resolves_without_registered_stage(self) -> None:
        resolved = skill_execution.load_policy().resolve(
            "example-skill.analyze", quality="strong"
        )
        self.assertEqual(resolved.profile, "cx-deep")
        self.assertEqual(resolved.effort, "xhigh")
        self.assertFalse(resolved.override_applied)

    def test_optional_override_cannot_change_business_contract(self) -> None:
        resolved = skill_execution.load_policy().resolve(
            "wb-git.commit", quality="strong"
        )
        self.assertEqual(resolved.profile, "commit")
        self.assertIsNone(resolved.effort)
        self.assertTrue(resolved.override_applied)

    def test_deleting_overrides_preserves_generic_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.yaml"
            path.write_text(
                skill_execution.DEFAULT_CONFIG.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            resolved = skill_execution.load_policy(path).resolve(
                "wb-git.commit", quality="strong"
            )
        self.assertEqual(resolved.profile, "cx-deep")
        self.assertFalse(resolved.override_applied)

    def test_interactive_host_executes_portable_stage_directly(self) -> None:
        resolved = skill_execution.resolve_for_caller(
            "wb-repo.investigate", env={"CODEX_THREAD_ID": "thread"}
        )
        self.assertEqual(resolved.executor, "host")
        self.assertIsNone(resolved.profile)

    def test_headless_host_consumes_owner_hints(self) -> None:
        resolved = skill_execution.resolve_for_caller(
            "sn-learning.review_synthesis", env={"WB_MODEL_CALLER": "headless"}
        )
        self.assertEqual(resolved.executor, "headless")
        self.assertEqual(resolved.quality, "strong")
        self.assertEqual(resolved.profile, "cx-spark")

    def test_durable_request_is_not_for_wb_model(self) -> None:
        with self.assertRaisesRegex(skill_execution.SkillExecutionError, "durable"):
            skill_execution.load_policy().resolve(
                "example-skill.run", quality="balanced", durability="durable"
            )

    def test_profiles_reject_remote_effect_capability(self) -> None:
        payload = json.loads(skill_execution.DEFAULT_CONFIG.read_text(encoding="utf-8"))
        payload["supported_effects"].append("remote_write")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profiles.yaml"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(skill_execution.SkillExecutionError, "supported_effects"):
                skill_execution.load_policy(path)


if __name__ == "__main__":
    unittest.main()
