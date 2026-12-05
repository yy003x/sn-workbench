from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


def load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"wb_chat_{name}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


refresh = load_script("refresh")


class RefreshTests(unittest.TestCase):
    @staticmethod
    def write_config(
        path: Path,
        roots: list[Path],
        *,
        self_skill: str,
        overlays: str = "{}",
    ) -> None:
        root_lines = "\n".join(f"    - {json.dumps(str(root))}" for root in roots)
        text = f"""\
schema_version: 4
self_skill: {self_skill}
skill_registry:
  roots:
{root_lines}
routing_policy:
  thresholds:
    self_accept: 0.78
    model_accept: 0.80
    minimum_margin: 0.15
  limits:
    max_context_messages: 8
    max_message_chars: 2000
    max_input_chars: 12000
    max_alternatives: 3
  lanes:
    answer:
      model: fast
      reasoning: none
    route:
      model: standard
      reasoning: low
routing_overlays: {overlays}
"""
        path.write_text(text, encoding="utf-8")

    @staticmethod
    def write_skill(
        root: Path,
        name: str,
        description: str,
        short: str | None = None,
        routing: str | None = None,
    ) -> Path:
        skill = root / name
        skill.mkdir(parents=True)
        metadata = f'\nmetadata:\n  short-description: "{short}"' if short else ""
        (skill / "SKILL.md").write_text(
            f'---\nname: {name}\ndescription: "{description}"{metadata}\n---\n# {name}\n',
            encoding="utf-8",
        )
        if routing is not None:
            (skill / "routing.yaml").write_text(routing, encoding="utf-8")
        return skill

    def test_refresh_dynamically_discovers_user_root_without_candidate_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            sources = base / "sources"
            projections = base / ".agents" / "skills"
            projections.mkdir(parents=True)
            alpha = self.write_skill(sources, "alpha", "Alpha analysis", "分析能力")
            beta = self.write_skill(sources, "beta", "Beta planning")
            hidden_file = sources / "not-a-skill"
            hidden_file.mkdir()
            (projections / "alpha").symlink_to(alpha)
            (projections / "beta").symlink_to(beta)
            config = base / "config.yaml"
            self.write_config(config, [projections], self_skill="alpha")
            catalog = base / "catalog" / "skills.json"
            manifest = catalog.with_name("manifest.json")

            result = refresh.refresh(config_path=config, catalog_path=catalog, manifest_path=manifest)
            payload = json.loads(catalog.read_text(encoding="utf-8"))

            self.assertEqual(result["status"], "refreshed")
            self.assertEqual([item["name"] for item in payload["skills"]], ["alpha", "beta"])
            self.assertEqual(payload["skills"][0]["short_description"], "分析能力")
            self.assertEqual(payload["skills"][0]["source"], "skill:alpha/SKILL.md")
            self.assertNotIn(str(base), json.dumps(payload, ensure_ascii=False))
            self.assertEqual(
                refresh.refresh(
                    check=True,
                    config_path=config,
                    catalog_path=catalog,
                    manifest_path=manifest,
                )["status"],
                "current",
            )

    def test_explicit_root_can_replace_configured_user_roots(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            configured = base / "configured"
            explicit = base / "explicit"
            self.write_skill(configured, "alpha", "old")
            self.write_skill(explicit, "alpha", "explicit")
            self.write_skill(explicit, "beta", "dynamic peer")
            config = base / "config.yaml"
            self.write_config(config, [configured], self_skill="alpha")

            catalog, _manifest = refresh.compile_catalog(config, roots_override=[explicit])

            self.assertEqual([item["name"] for item in catalog["skills"]], ["alpha", "beta"])
            self.assertEqual(catalog["skills"][0]["description"], "explicit")

    def test_single_skill_directory_is_a_valid_discovery_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            alpha = self.write_skill(base, "alpha", "single")
            config = base / "config.yaml"
            self.write_config(config, [alpha], self_skill="alpha")

            catalog, _manifest = refresh.compile_catalog(config)

            self.assertEqual([item["name"] for item in catalog["skills"]], ["alpha"])

    def test_identical_sources_across_roots_are_deduplicated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = self.write_skill(base / "sources", "alpha", "same")
            first = base / "first"
            second = base / "second"
            first.mkdir()
            second.mkdir()
            (first / "alpha").symlink_to(source)
            (second / "alpha").symlink_to(source)
            config = base / "config.yaml"
            self.write_config(config, [first, second], self_skill="alpha")

            catalog, manifest = refresh.compile_catalog(config)

            self.assertEqual([item["name"] for item in catalog["skills"]], ["alpha"])
            self.assertEqual(len(manifest["sources"]), 1)

    def test_conflicting_sources_preserve_existing_catalog_and_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            first = base / "first"
            second = base / "second"
            self.write_skill(first, "alpha", "first")
            self.write_skill(second, "alpha", "second")
            config = base / "config.yaml"
            self.write_config(config, [first, second], self_skill="alpha")
            catalog = base / "catalog.json"
            manifest = base / "manifest.json"
            catalog.write_text('{"stable": true}\n', encoding="utf-8")
            manifest.write_text('{"stable_manifest": true}\n', encoding="utf-8")

            with self.assertRaisesRegex(refresh.RefreshError, "conflicting"):
                refresh.refresh(config_path=config, catalog_path=catalog, manifest_path=manifest)

            self.assertEqual(json.loads(catalog.read_text(encoding="utf-8")), {"stable": True})
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                {"stable_manifest": True},
            )

    def test_same_source_with_conflicting_routing_metadata_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            first = base / "first"
            second = base / "second"
            self.write_skill(first, "alpha", "same", routing="positive_triggers: [\"one\"]\n")
            self.write_skill(second, "alpha", "same", routing="positive_triggers: [\"two\"]\n")
            config = base / "config.yaml"
            self.write_config(config, [first, second], self_skill="alpha")

            with self.assertRaisesRegex(refresh.RefreshError, "routing metadata"):
                refresh.compile_catalog(config)

    def test_candidate_routing_and_user_overlay_merge_into_one_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            skills = base / "skills"
            self.write_skill(
                skills,
                "alpha",
                "Alpha owner",
                routing="""\
positive_triggers:
  - source positive
negative_triggers:
  - source negative
adjacent_owners:
  - beta
isolated_word_non_triggers:
  - alpha word
""",
            )
            self.write_skill(skills, "beta", "Beta owner")
            config = base / "config.yaml"
            overlay = """\

  alpha:
    positive_triggers:
      - user positive
    negative_triggers:
      - source positive
    adjacent_owners:
      - gamma
    isolated_word_non_triggers:
      - generic alpha
"""
            self.write_config(config, [skills], self_skill="alpha", overlays=overlay)

            catalog, manifest = refresh.compile_catalog(config)
            metadata = catalog["skills"][0]["routing_metadata"]

            self.assertEqual(metadata["positive_triggers"], ["source positive", "user positive"])
            self.assertEqual(metadata["negative_triggers"], ["source negative", "source positive"])
            self.assertEqual(metadata["adjacent_owners"], ["beta", "gamma"])
            self.assertEqual(
                metadata["isolated_word_non_triggers"],
                ["alpha word", "generic alpha"],
            )
            self.assertRegex(manifest["sources"][0]["routing_digest"], r"^sha256:[0-9a-f]{64}$")

    def test_unknown_or_authority_bearing_routing_fields_fail_closed(self) -> None:
        for field in ("unknown", "permissions", "authorization", "effects"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                skills = base / "skills"
                self.write_skill(skills, "alpha", "Alpha", routing=f"{field}: []\n")
                config = base / "config.yaml"
                self.write_config(config, [skills], self_skill="alpha")

                with self.assertRaisesRegex(refresh.RefreshError, "unsupported routing keys"):
                    refresh.compile_catalog(config)

    def test_overlay_unknown_fields_fail_even_for_absent_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            skills = base / "skills"
            self.write_skill(skills, "alpha", "Alpha")
            config = base / "config.yaml"
            overlay = """\

  optional-peer:
    permissions:
      - write
"""
            self.write_config(config, [skills], self_skill="alpha", overlays=overlay)

            with self.assertRaisesRegex(refresh.RefreshError, "unsupported routing keys"):
                refresh.compile_catalog(config)

    def test_absent_overlay_candidate_is_not_a_hard_dependency(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            skills = base / "skills"
            self.write_skill(skills, "alpha", "Alpha")
            config = base / "config.yaml"
            overlay = """\

  optional-peer:
    positive_triggers:
      - optional task
"""
            self.write_config(config, [skills], self_skill="alpha", overlays=overlay)

            catalog, _manifest = refresh.compile_catalog(config)

            self.assertEqual([item["name"] for item in catalog["skills"]], ["alpha"])

    def test_duplicate_or_missing_roots_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "skills"
            self.write_skill(root, "alpha", "Alpha")
            config = base / "config.yaml"
            self.write_config(config, [root, root], self_skill="alpha")
            with self.assertRaisesRegex(refresh.RefreshError, "roots must be unique"):
                refresh.compile_catalog(config)

            self.write_config(config, [base / "missing"], self_skill="alpha")
            with self.assertRaisesRegex(refresh.RefreshError, "not directories"):
                refresh.compile_catalog(config)

    def test_committed_config_uses_dynamic_user_level_discovery(self) -> None:
        config = refresh._load_yaml(ROOT / "config.yaml", "config")

        self.assertEqual(config["schema_version"], 4)
        self.assertEqual(config["skill_registry"], {"roots": ["../../public", ".."]})
        self.assertNotIn("skill_names", config["skill_registry"])
        self.assertEqual(
            set(config["routing_overlays"]["wb-repo"]),
            set(refresh.ROUTING_METADATA_FIELDS),
        )


if __name__ == "__main__":
    unittest.main()
