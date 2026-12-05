from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from apps.agent import portable_stages, skill_scope


ROOT = Path(__file__).resolve().parents[3]
STAGE_OWNER_NAMES = (
    "sn-chat",
    "wb-repo",
    "wb-git",
    "sn-learning",
)


def _stage_owners() -> tuple[Path, ...]:
    identities = skill_scope.load_identities()
    return tuple(identities[name].source for name in STAGE_OWNER_NAMES)


class PortableStageContractTest(unittest.TestCase):
    def test_live_catalog_is_valid(self) -> None:
        result = portable_stages.validate_all()
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["skills"], 14)
        self.assertEqual(result["stages"], 50)

    def test_wb_chat_has_only_route_and_refresh_business_stages(self) -> None:
        document = portable_stages.discover()["sn-chat"]
        self.assertEqual(set(document["stages"]), {"route", "refresh"})
        self.assertNotIn("evaluate", document["stages"])

    def test_each_owner_survives_extension_free_copy(self) -> None:
        for source in _stage_owners():
            with self.subTest(skill=source.name), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / source.name
                shutil.copytree(source, target)
                self.assertEqual(portable_stages.validate_extension_free(target), [])
                document = portable_stages.load_document(target / "stages.yaml")
                self.assertEqual(document["skill"], source.name)

    def test_stage_rejects_executor_and_profile_fields(self) -> None:
        source = ROOT / "skills" / "public" / "wb-repo" / "stages.yaml"
        payload = json.loads(source.read_text(encoding="utf-8"))
        for field in ("executor", "profile", "reasoning_effort"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                skill_dir = Path(directory) / "wb-repo"
                skill_dir.mkdir()
                mutated = copy.deepcopy(payload)
                mutated["stages"]["investigate"][field] = "forbidden"
                path = skill_dir / "stages.yaml"
                path.write_text(json.dumps(mutated), encoding="utf-8")
                with self.assertRaisesRegex(
                    portable_stages.PortableStageError,
                    "execution-extension keys",
                ):
                    portable_stages.load_document(path)

    def test_hints_are_optional_but_effects_are_business_contract(self) -> None:
        stage = portable_stages.resolve("wb-repo.investigate")
        self.assertEqual(stage["effects"], {"class": "readonly"})
        self.assertEqual(stage["completion"], {"owner_validation": "required"})
        self.assertEqual(stage["execution_hints"]["isolation"], "preferred")
        self.assertNotIn("execution_requirements", stage)

    def test_stage_without_hints_remains_valid(self) -> None:
        source = ROOT / "skills" / "public" / "wb-repo" / "stages.yaml"
        payload = json.loads(source.read_text(encoding="utf-8"))
        payload["stages"]["investigate"].pop("execution_hints")
        with tempfile.TemporaryDirectory() as directory:
            skill_dir = Path(directory) / "wb-repo"
            skill_dir.mkdir()
            path = skill_dir / "stages.yaml"
            path.write_text(json.dumps(payload), encoding="utf-8")
            portable_stages.load_document(path)


if __name__ == "__main__":
    unittest.main()
