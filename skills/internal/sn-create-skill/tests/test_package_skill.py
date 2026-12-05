#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


SKILL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import package_skill  # noqa: E402


def _write_skill(root: Path, *, with_contract_assets: bool = False) -> None:
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text(
        f"---\nname: {root.name}\ndescription: A package fixture.\n---\n\n"
        "Follow the request and return the result.\n",
        encoding="utf-8",
    )
    if with_contract_assets:
        (root / "scripts").mkdir()
        (root / "scripts" / "run.py").write_text("print('ok')\n", encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests" / "test_run.py").write_text("# smoke\n", encoding="utf-8")
        (root / "schemas").mkdir()
        (root / "schemas" / "result.schema.json").write_text(
            '{"type":"object"}\n', encoding="utf-8"
        )


class PackageSkillTest(unittest.TestCase):
    def test_deterministic_prompt_only_bundle_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            output = base / "release"
            _write_skill(root)
            (root / "__pycache__").mkdir()
            (root / "__pycache__" / "ignored.pyc").write_bytes(b"cache")

            first = package_skill.package_release(
                root,
                output,
                publisher="example",
                version="1.0.0",
                license_name="MIT",
                repository="https://example.invalid/demo",
                tags=["demo", "portable", "demo"],
            )
            second = package_skill.package_release(
                root,
                output,
                publisher="example",
                version="1.0.0",
                license_name="MIT",
                repository="https://example.invalid/demo",
                tags=["portable", "demo"],
            )

            self.assertEqual(["bundle", "metadata"], first["changed"])
            self.assertEqual([], second["changed"])
            self.assertEqual(first["bundle"]["sha256"], second["bundle"]["sha256"])
            bundle = Path(first["bundle"]["path"])
            with zipfile.ZipFile(bundle) as archive:
                self.assertEqual(["SKILL.md"], archive.namelist())
                self.assertEqual(
                    (1980, 1, 1, 0, 0, 0), archive.getinfo("SKILL.md").date_time
                )

            metadata = json.loads(
                Path(first["metadata"]["path"]).read_text(encoding="utf-8")
            )
            self.assertEqual("PORTABLE_SKILL_RELEASE_V1", metadata["contract"])
            self.assertEqual(["demo", "portable"], metadata["release"]["tags"])
            self.assertEqual(["prompt-only"], metadata["release"]["capabilities"])
            self.assertEqual(first["bundle"]["sha256"], metadata["artifact"]["sha256"])
            self.assertEqual(
                "not_applicable", metadata["validation"]["profiles"]["verified"]
            )
            schema = json.loads(
                (SKILL_DIR / "schemas" / "skill-release.schema.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(set(schema["required"]), set(metadata))
            self.assertEqual(
                metadata["contract"], schema["properties"]["contract"]["const"]
            )
            for section in ("skill", "release", "artifact"):
                self.assertEqual(
                    set(schema["properties"][section]["required"]),
                    set(metadata[section]),
                )

    def test_script_and_schema_skill_can_meet_static_verified_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            _write_skill(root, with_contract_assets=True)
            result = package_skill.package_release(
                root,
                base / "release",
                publisher="example",
                version="2",
                license_name="Apache-2.0",
                required_profile="verified",
            )
            self.assertEqual("pass", result["validation"]["profiles"]["verified"])
            self.assertEqual(
                ["bundled-scripts", "machine-output"],
                result["validation"]["capabilities"],
            )

    def test_verified_release_refuses_high_risk_capability_without_evidence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            _write_skill(root)
            with self.assertRaises(package_skill.PackageError) as raised:
                package_skill.package_release(
                    root,
                    base / "release",
                    publisher="example",
                    version="1",
                    license_name="MIT",
                    capabilities=["remote-write"],
                    required_profile="verified",
                )
            self.assertEqual("validation_failed", raised.exception.code)
            self.assertEqual(
                "review_required", raised.exception.validation["profiles"]["verified"]
            )

    def test_same_version_with_changed_source_is_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            output = base / "release"
            _write_skill(root)
            package_skill.package_release(
                root,
                output,
                publisher="example",
                version="1",
                license_name="MIT",
            )
            (root / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: changed\n---\n\nChanged.\n",
                encoding="utf-8",
            )
            with self.assertRaises(package_skill.PackageError) as raised:
                package_skill.package_release(
                    root,
                    output,
                    publisher="example",
                    version="1",
                    license_name="MIT",
                )
            self.assertEqual("immutable_release_conflict", raised.exception.code)

    def test_packaging_refuses_symlink_even_when_validator_accepts_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            _write_skill(root)
            (root / "alias.md").symlink_to(root / "SKILL.md")
            with self.assertRaises(package_skill.PackageError) as raised:
                package_skill.package_release(
                    root,
                    base / "release",
                    publisher="example",
                    version="1",
                    license_name="MIT",
                )
            self.assertEqual("symlink_not_packaged", raised.exception.code)

    def test_packaging_requires_source_directory_instead_of_projection_symlink(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "demo-skill"
            projection = base / "projected-skill"
            _write_skill(root)
            projection.symlink_to(root, target_is_directory=True)
            with self.assertRaises(package_skill.PackageError) as raised:
                package_skill.package_release(
                    projection,
                    base / "release",
                    publisher="example",
                    version="1",
                    license_name="MIT",
                )
            self.assertEqual("source_symlink", raised.exception.code)

    def test_packaging_refuses_output_inside_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "demo-skill"
            _write_skill(root)
            with self.assertRaises(package_skill.PackageError) as raised:
                package_skill.package_release(
                    root,
                    root / "release",
                    publisher="example",
                    version="1",
                    license_name="MIT",
                )
            self.assertEqual("invalid_output_dir", raised.exception.code)

    def test_internal_packager_runs_via_workbench_and_packages_external_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            copied = base / "sn-create-skill"
            target = base / "demo-skill"
            shutil.copytree(SKILL_DIR, copied)
            _write_skill(target)
            result = subprocess.run(
                [
                    str(SKILL_DIR.parents[2] / ".bin/agent_python"),
                    "-m", "skills.internal.sn-create-skill.scripts.package_skill",
                    "--skill-dir",
                    str(target),
                    "--output-dir",
                    str(base / "release"),
                    "--publisher",
                    "example",
                    "--version",
                    "1",
                    "--license",
                    "MIT",
                    "--json",
                ],
                text=True,
                capture_output=True,
                env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("pass", json.loads(result.stdout)["status"])


if __name__ == "__main__":
    unittest.main()
