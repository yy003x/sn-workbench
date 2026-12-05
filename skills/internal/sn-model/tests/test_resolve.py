from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import resolve  # noqa: E402


class ModelResolveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.profiles, cls.overrides = resolve.load_policy()

    def request(self, *, skill: str = "example-skill", stage: str = "synthesize") -> dict[str, object]:
        request: dict[str, object] = {
            "schema_version": resolve.REQUEST_SCHEMA,
            "source": {"skill": skill, "stage": stage},
            "prompt": "Return a concise evidence synthesis.",
            "delegation": {"role": "evidence_synthesizer"},
            "execution_hints": {
                "context": "fresh",
                "isolation": "preferred",
                "quality": "strong",
                "parallelizable": False,
                "durability": "ephemeral",
            },
            "effects": {"class": "readonly"},
            "completion": {"owner_validation": "required"},
        }
        request["content_digest"] = resolve.digest(resolve.semantic_payload(request))
        return request

    def test_policy_is_skill_local_and_commit_override_is_optional(self) -> None:
        self.assertEqual(self.profiles["schema_version"], resolve.PROFILES_SCHEMA)
        self.assertIn("wb-git.commit", self.overrides["overrides"])

    def test_missing_cli_is_explicitly_unavailable(self) -> None:
        plan = resolve.build_plan(
            self.request(),
            self.profiles,
            self.overrides,
            sn_cli="definitely-missing-sn-cli-for-test",
        )
        self.assertEqual(plan["status"], "unavailable")
        self.assertEqual(plan["reason"], "sn_cli_unavailable")

    def test_commit_override_selects_commit_profile(self) -> None:
        plan = resolve.build_plan(
            self.request(skill="wb-git", stage="commit"),
            self.profiles,
            self.overrides,
            sn_cli=sys.executable,
        )
        self.assertTrue(plan["override_applied"])
        self.assertEqual(plan["profile"], "commit")
        self.assertEqual(plan["command"][1:4], ["sn-model", "--profile", "commit"])

    def test_required_isolation_never_falls_back(self) -> None:
        request = self.request()
        request["execution_requirements"] = {"isolation": "required"}
        request["content_digest"] = resolve.digest(resolve.semantic_payload(request))
        plan = resolve.build_plan(
            request,
            self.profiles,
            self.overrides,
            sn_cli=sys.executable,
        )
        self.assertEqual(plan["status"], "unavailable")
        self.assertIn("requirement", plan["reason"])

    def test_source_has_no_second_execution_loop(self) -> None:
        self.assertFalse(hasattr(resolve, "_run"))

    def test_request_digest_binds_effects(self) -> None:
        request = self.request()
        changed = json.loads(json.dumps(request))
        changed["effects"] = {"class": "local_write"}
        with self.assertRaisesRegex(resolve.ModelPolicyError, "content_digest"):
            resolve.validate_request(changed)


if __name__ == "__main__":
    unittest.main()
