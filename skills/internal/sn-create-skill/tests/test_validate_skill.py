#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import validate_skill  # noqa: E402


def _write_minimal(root: Path, body: str = "Follow the user's request.\n") -> None:
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {root.name}\ndescription: A minimal portable demo.\n---\n\n{body}",
        encoding="utf-8",
    )


class ValidateSkillTest(unittest.TestCase):
    def test_this_skill_is_valid(self) -> None:
        result = validate_skill.validate(SKILL_DIR)
        self.assertEqual(2, result["schema_version"])
        self.assertEqual("pass", result["status"], result["findings"])
        self.assertEqual("pass", result["profiles"]["compatible"])
        self.assertEqual("pass", result["profiles"]["portable"])
        self.assertEqual("pass", result["profiles"]["verified"])
        schema = json.loads(
            (SKILL_DIR / "schemas" / "skill-validation-result.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(set(schema["required"]), set(result))
        self.assertEqual(
            result["schema_version"], schema["properties"]["schema_version"]["const"]
        )
        self.assertEqual(result["contract"], schema["properties"]["contract"]["const"])
        self.assertEqual("static", result["assurance"])

    def test_minimal_prompt_only_skill_is_compatible_and_portable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root)
            result = validate_skill.validate(root)
            self.assertEqual("pass", result["status"])
            self.assertEqual(["prompt-only"], result["capabilities"])
            self.assertEqual(
                {
                    "compatible": "pass",
                    "portable": "pass",
                    "verified": "not_applicable",
                },
                result["profiles"],
            )

    def test_rejects_missing_reference_and_name_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            root.mkdir()
            (root / "SKILL.md").write_text(
                "---\nname: wrong-name\ndescription: demo\n---\n\n"
                "Read `references/missing.md`.\n",
                encoding="utf-8",
            )
            result = validate_skill.validate(root)
            codes = {finding["code"] for finding in result["findings"]}
            self.assertEqual("fail", result["status"])
            self.assertIn("name_mismatch", codes)
            self.assertIn("missing_reference", codes)

    def test_portable_findings_do_not_block_default_compatible_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root, "Use /Users/example/private-tool when available.\n")

            compatible = validate_skill.validate(root)
            self.assertEqual("pass", compatible["status"])
            self.assertEqual("fail", compatible["profiles"]["portable"])
            self.assertIn(
                "absolute_user_path",
                {warning["code"] for warning in compatible["warnings"]},
            )

            portable = validate_skill.validate(root, required_profile="portable")
            self.assertEqual("fail", portable["status"])
            self.assertIn(
                "absolute_user_path",
                {finding["code"] for finding in portable["findings"]},
            )

    def test_runtime_cache_is_a_portable_finding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root)
            cache = root / "__pycache__"
            cache.mkdir()
            (cache / "tool.pyc").write_bytes(b"cache")
            compatible = validate_skill.validate(root)
            self.assertEqual("pass", compatible["status"])
            self.assertEqual("fail", compatible["profiles"]["portable"])
            portable = validate_skill.validate(root, required_profile="portable")
            self.assertEqual("fail", portable["status"])
            self.assertIn(
                "runtime_artifact",
                {finding["code"] for finding in portable["findings"]},
            )

    def test_script_without_tests_is_not_a_verified_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root)
            (root / "scripts").mkdir()
            (root / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")

            compatible = validate_skill.validate(root)
            self.assertEqual("pass", compatible["status"])
            self.assertEqual("fail", compatible["profiles"]["verified"])
            self.assertIn("bundled-scripts", compatible["capabilities"])

            verified = validate_skill.validate(root, required_profile="verified")
            self.assertEqual("fail", verified["status"])
            self.assertIn(
                "missing_script_tests",
                {finding["code"] for finding in verified["findings"]},
            )

    def test_machine_output_requires_a_valid_json_schema_object(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root)
            (root / "schemas").mkdir()
            (root / "schemas" / "result.schema.json").write_text(
                "not-json\n", encoding="utf-8"
            )
            result = validate_skill.validate(root, required_profile="verified")
            self.assertEqual("fail", result["status"])
            self.assertIn(
                "invalid_output_schema",
                {finding["code"] for finding in result["findings"]},
            )

    def test_risky_and_unknown_capabilities_require_verified_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_minimal(root)
            result = validate_skill.validate(
                root,
                capabilities=["remote-write", "novel-capability"],
            )
            self.assertEqual("pass", result["status"])
            self.assertEqual("review_required", result["profiles"]["verified"])
            self.assertEqual(
                ["novel-capability", "remote-write"],
                result["capabilities"],
            )
            warning_codes = {warning["code"] for warning in result["warnings"]}
            self.assertIn("evidence_review_required", warning_codes)
            self.assertIn("unknown_capability_review_required", warning_codes)

            verified = validate_skill.validate(
                root,
                required_profile="verified",
                capabilities=["remote-write", "novel-capability"],
            )
            self.assertEqual("fail", verified["status"])

    def test_rejects_high_confidence_private_key_material(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            private_key_header = "-----BEGIN " + "PRIVATE KEY-----"
            _write_minimal(root, private_key_header + "\nnot-a-real-key\n")
            result = validate_skill.validate(root)
            self.assertEqual("fail", result["status"])
            self.assertIn(
                "embedded_secret", {item["code"] for item in result["findings"]}
            )

    def test_copied_validator_runs_without_project_imports(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / "sn-create-skill"
            shutil.copytree(SKILL_DIR, copied)
            result = subprocess.run(
                [
                    sys.executable,
                    str(copied / "scripts" / "validate_skill.py"),
                    "--skill-dir",
                    str(copied),
                    "--json",
                ],
                text=True,
                capture_output=True,
                env={"PATH": "", "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(0, result.returncode, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual("pass", payload["status"])
            self.assertEqual("PORTABLE_SKILL_VALIDATION_V2", payload["contract"])

    def test_code_paths_in_nested_references_are_skill_root_relative(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            (root / "references").mkdir(parents=True)
            (root / "scripts").mkdir()
            (root / "tests").mkdir()
            (root / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: demo\n---\n\n"
                "See [details](references/details.md).\n",
                encoding="utf-8",
            )
            (root / "references" / "details.md").write_text(
                "Run `scripts/*.py`.\n", encoding="utf-8"
            )
            (root / "scripts" / "tool.py").write_text("# tool\n", encoding="utf-8")
            (root / "tests" / "test_tool.py").write_text("# smoke\n", encoding="utf-8")
            result = validate_skill.validate(root, required_profile="verified")
            self.assertEqual("pass", result["status"], result["findings"])


if __name__ == "__main__":
    unittest.main()
