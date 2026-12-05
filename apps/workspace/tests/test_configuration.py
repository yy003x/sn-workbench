from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.workspace import configuration


class ConfigurationContractTest(unittest.TestCase):
    def test_repository_environment_catalog_matches_example(self) -> None:
        payload = configuration.load_environment_catalog()

        self.assertEqual(configuration._validate_catalog(payload), [])
        with tempfile.TemporaryDirectory() as tmp:
            missing_local_dotenv = Path(tmp) / ".env"
            with patch.object(configuration, "ROOT_DOTENV_PATH", missing_local_dotenv):
                self.assertEqual(configuration._validate_dotenv_contract(payload), [])

    def test_normalize_preserves_existing_values_without_materializing_defaults(self) -> None:
        catalog = {
            "schema_version": 1,
            "groups": [
                {
                    "id": "test",
                    "title": "测试配置",
                    "variables": [
                        {
                            "name": "TEST_SECRET",
                            "type": "secret",
                            "default": "",
                            "sensitive": True,
                            "description": "测试专用占位配置。",
                        },
                        {
                            "name": "TEST_FLAG",
                            "type": "boolean",
                            "default": "false",
                            "sensitive": False,
                            "description": "测试专用布尔配置。",
                        },
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "environment.json"
            example_path = root / ".env.example"
            dotenv_path = root / ".env"
            catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
            example_path.write_text("TEST_SECRET=\nTEST_FLAG=false\n", encoding="utf-8")
            dotenv_path.write_text("TEST_SECRET=TEST_ONLY_VALUE\n", encoding="utf-8")
            with (
                patch.object(configuration, "CATALOG_PATH", catalog_path),
                patch.object(configuration, "ROOT_DOTENV_EXAMPLE_PATH", example_path),
                patch.object(configuration, "ROOT_DOTENV_PATH", dotenv_path),
            ):
                result = configuration.normalize_root_dotenv(apply=True)

            normalized = dotenv_path.read_text(encoding="utf-8")

        self.assertTrue(result["ok"])
        self.assertTrue(result["applied"])
        self.assertIn("TEST_SECRET=TEST_ONLY_VALUE", normalized)
        self.assertNotIn("TEST_FLAG=", normalized)

    def test_normalize_adds_explicit_updates(self) -> None:
        catalog = {
            "schema_version": 1,
            "groups": [
                {
                    "id": "test",
                    "title": "测试配置",
                    "variables": [
                        {
                            "name": "TEST_FLAG",
                            "type": "boolean",
                            "default": "false",
                            "sensitive": False,
                            "description": "测试专用布尔配置。",
                        },
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "environment.yaml"
            example_path = root / ".env.example"
            dotenv_path = root / ".env"
            catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
            example_path.write_text("TEST_FLAG=false\n", encoding="utf-8")
            with (
                patch.object(configuration, "CATALOG_PATH", catalog_path),
                patch.object(configuration, "ROOT_DOTENV_EXAMPLE_PATH", example_path),
                patch.object(configuration, "ROOT_DOTENV_PATH", dotenv_path),
            ):
                result = configuration.normalize_root_dotenv(
                    apply=True,
                    updates={"TEST_FLAG": "true"},
                )

            normalized = dotenv_path.read_text(encoding="utf-8")

        self.assertTrue(result["ok"])
        self.assertTrue(result["applied"])
        self.assertIn("TEST_FLAG=true", normalized)

    def test_normalize_replaces_explicit_value_only_when_authorized(self) -> None:
        catalog = {
            "schema_version": 1,
            "groups": [
                {
                    "id": "test",
                    "title": "测试配置",
                    "variables": [
                        {
                            "name": "TEST_SECRET",
                            "type": "secret",
                            "default": "",
                            "sensitive": True,
                            "description": "测试专用凭据。",
                        }
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog_path = root / "environment.yaml"
            example_path = root / ".env.example"
            dotenv_path = root / ".env"
            catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
            example_path.write_text("TEST_SECRET=\n", encoding="utf-8")
            dotenv_path.write_text("TEST_SECRET=old\n", encoding="utf-8")
            with (
                patch.object(configuration, "CATALOG_PATH", catalog_path),
                patch.object(configuration, "ROOT_DOTENV_EXAMPLE_PATH", example_path),
                patch.object(configuration, "ROOT_DOTENV_PATH", dotenv_path),
            ):
                result = configuration.normalize_root_dotenv(
                    apply=True,
                    updates={"TEST_SECRET": "new"},
                    replace_existing=True,
                )

            normalized = dotenv_path.read_text(encoding="utf-8")

        self.assertTrue(result["ok"])
        self.assertTrue(result["applied"])
        self.assertIn("TEST_SECRET=new", normalized)
        self.assertNotIn("TEST_SECRET=old", normalized)

    def test_tracked_config_scan_accepts_placeholders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "local.example.json"
            payload = {"open_id": "<local-open-id>", "app_secret_env": "TEST_APP_SECRET"}

            issues = list(configuration._walk_tracked_config(payload, file=path))

        self.assertEqual(issues, [])

    def test_layer_layout_accepts_central_yaml_and_app_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configs").mkdir()
            (root / "configs" / "projects").mkdir()
            (root / "configs" / "projects" / "demo.yaml").write_text(
                "# 用途：测试项目配置。\ntitle: Demo\ndomain: test\n", encoding="utf-8"
            )
            (root / "apps" / "sample" / "conf").mkdir(parents=True)
            (root / "apps" / "sample" / "app.json").write_text(
                json.dumps({"id": "sample", "config_root": "apps/sample/conf"}),
                encoding="utf-8",
            )
            (root / "apps" / "sample" / "conf" / "schema.json").write_text("{}", encoding="utf-8")

            self.assertEqual(configuration._validate_layer_layout(root), [])

    def test_layer_layout_rejects_legacy_and_schema_version_in_human_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "configs").mkdir()
            (root / "configs" / "projects").mkdir()
            (root / "configs" / "projects" / "demo.yaml").write_text(
                "# 用途：测试项目配置。\nschema_version: 1\ntitle: Demo\ndomain: test\n", encoding="utf-8"
            )
            (root / "apps" / "demo" / "conf").mkdir(parents=True)
            (root / "apps" / "demo" / "app.json").write_text(
                json.dumps({"id": "demo", "config_root": "apps/demo/conf"}),
                encoding="utf-8",
            )
            (root / "apps" / "demo" / "conf" / "base.json").write_text("{}", encoding="utf-8")

            issues = configuration._validate_layer_layout(root)

        self.assertTrue(any("legacy root config" in issue["message"] for issue in issues))
        self.assertTrue(any("must not declare schema_version" in issue["message"] for issue in issues))

    def test_layer_layout_requires_purpose_comment_for_tracked_human_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configs").mkdir()
            (root / "configs" / "projects").mkdir()
            (root / "configs" / "projects" / "demo.yaml").write_text(
                "title: Demo\ndomain: test\n", encoding="utf-8"
            )
            (root / "apps" / "demo" / "conf").mkdir(parents=True)
            (root / "apps" / "demo" / "app.json").write_text(
                json.dumps({"id": "demo", "config_root": "apps/demo/conf"}),
                encoding="utf-8",
            )

            issues = configuration._validate_layer_layout(root)

        self.assertTrue(any("must start with '# 用途：'" in issue["message"] for issue in issues))


if __name__ == "__main__":
    unittest.main()
