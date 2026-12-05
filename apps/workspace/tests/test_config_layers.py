from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from apps.workspace.config_layers import (
    ConfigLayerError,
    load_document,
    load_effective_config,
)
from apps.workspace.yaml_lite import loads as load_yaml_lite


class ConfigLayersTest(unittest.TestCase):
    def _fixture(self, root: Path) -> None:
        configs = root / "configs"
        configs.mkdir()
        (configs / "demo.yaml").write_text(
            "profile: medium\n"
            "runtime:\n"
            "  timeout_seconds: 30\n"
            "  enabled: true\n"
            "models: [small, large]\n",
            encoding="utf-8",
        )
        local = configs / "local"
        local.mkdir()
        (local / "demo.yaml").write_text(
            "runtime:\n  timeout_seconds: 60\nmodels: [large]\n",
            encoding="utf-8",
        )
        projects = configs / "projects"
        projects.mkdir()
        (projects / "shuheng.yaml").write_text(
            "id: shuheng\ndemo:\n  profile: high\n",
            encoding="utf-8",
        )

    def test_priority_array_replace_and_source_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)

            effective = load_effective_config(
                "demo",
                project_id="shuheng",
                root=root,
                environment_override={"runtime": {"enabled": False}},
                cli_override={"runtime": {"timeout_seconds": 90}},
            )

        self.assertEqual(effective.data["profile"], "high")
        self.assertEqual(effective.data["models"], ["large"])
        self.assertFalse(effective.data["runtime"]["enabled"])
        self.assertEqual(effective.data["runtime"]["timeout_seconds"], 90)
        self.assertEqual(
            [source.layer for source in effective.sources],
            ["shared", "project", "local", "environment", "cli"],
        )
        self.assertTrue(all(len(source.sha256) == 64 for source in effective.sources))

    def test_unknown_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            (root / "configs" / "local" / "demo.yaml").write_text("unknown: true\n", encoding="utf-8")

            with self.assertRaisesRegex(ConfigLayerError, "unknown config key"):
                load_effective_config("demo", root=root)

    def test_null_and_type_change_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            local_path = root / "configs" / "local" / "demo.yaml"
            local_path.write_text("profile: null\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigLayerError, "null is not allowed"):
                load_effective_config("demo", root=root)

            local_path.write_text("runtime:\n  timeout_seconds: fast\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigLayerError, "type mismatch"):
                load_effective_config("demo", root=root)

    def test_duplicate_yaml_key_is_rejected_with_both_loaders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "duplicate.yaml"
            path.write_text("profile: medium\nprofile: high\n", encoding="utf-8")

            with self.assertRaisesRegex(ConfigLayerError, "duplicate YAML key"):
                load_document(path)
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                load_yaml_lite(path.read_text(encoding="utf-8"))

    def test_malformed_yaml_is_wrapped_as_config_layer_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "malformed.yaml"
            path.write_text("skills: [", encoding="utf-8")

            with self.assertRaisesRegex(ConfigLayerError, "invalid config file"):
                load_document(path)

    def test_all_project_selector_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)

            with self.assertRaisesRegex(ConfigLayerError, "independently"):
                load_effective_config("demo", project_id="all", root=root)


if __name__ == "__main__":
    unittest.main()
