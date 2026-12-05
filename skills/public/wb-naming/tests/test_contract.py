from __future__ import annotations

import json
from pathlib import Path
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]


class NamingContractTest(unittest.TestCase):
    def test_bundle_references_resolve(self) -> None:
        self.assertTrue((SKILL_DIR / "references" / "naming-patterns.md").is_file())
        self.assertTrue(
            (SKILL_DIR / "references" / "repository-structure.md").is_file()
        )
        self.assertTrue((SKILL_DIR / "schemas" / "naming-result.schema.json").is_file())
        self.assertTrue((SKILL_DIR / "routing.yaml").is_file())

    def test_result_schema_bounds_shortlist(self) -> None:
        schema = json.loads(
            (SKILL_DIR / "schemas" / "naming-result.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(schema["title"], "Naming Result v1")
        self.assertEqual(schema["properties"]["alternatives"]["maxItems"], 3)
        self.assertEqual(schema["$defs"]["candidate"]["properties"]["score"]["maximum"], 25)

    def test_skill_declares_read_only_default(self) -> None:
        text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("默认只读", text)
        self.assertIn("不自动登记", text)
        self.assertIn("`structure`", text)
        self.assertIn("`audit`", text)
        self.assertIn("不执行这些变更", text)

    def test_engineering_naming_rules_cover_requested_surfaces(self) -> None:
        text = (SKILL_DIR / "references" / "naming-patterns.md").read_text(
            encoding="utf-8"
        )
        for anchor in ("墨子", "司南", "孔明", "观澜", "百工"):
            self.assertIn(anchor, text)
        for surface in ("流程", "目录", "文件", "配置键", "稳定 ID", "集合"):
            self.assertIn(surface, text)
        self.assertIn("共同前缀", text)
        self.assertIn("共同后缀", text)

    def test_structure_contract_requires_evidence_and_annotated_tree(self) -> None:
        text = (SKILL_DIR / "references" / "repository-structure.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("完整 inventory", text)
        self.assertIn("README", text)
        self.assertIn("AGENTS.md", text)
        self.assertIn("带注释", text)
        self.assertIn("不执行迁移", text)

    def test_structure_and_audit_are_discoverable_operations(self) -> None:
        config = (SKILL_DIR / "config" / "workbench.yaml").read_text(
            encoding="utf-8"
        )
        routing = (SKILL_DIR / "routing.yaml").read_text(encoding="utf-8")
        self.assertIn("- structure_design", config)
        self.assertIn("- audit", config)
        self.assertIn("设计项目目录骨架", routing)
        self.assertIn("审计命名和目录结构", routing)
        self.assertIn("wb-repo", routing)
        self.assertIn("wb-work", routing)

    def test_understanding_contract_has_reuse_and_readiness_gates(self) -> None:
        text = (SKILL_DIR / "references" / "repository-structure.md").read_text(encoding="utf-8")
        for marker in ("当前宿主 Agent", "wb-repo understand", "相同 commit", "未跟踪", "ready", "tentative", "blocked"):
            self.assertIn(marker, text)

    def test_evaluation_assets_stay_in_tests(self) -> None:
        tests = SKILL_DIR / "tests"
        self.assertTrue((tests / "structure-cases.md").is_file())
        roots = tests / "fixtures" / "structure"
        self.assertEqual({path.name for path in roots.iterdir() if path.is_dir()}, {"small-cli", "multi-function", "stale-docs"})
        self.assertTrue((tests / "test_structure_fixtures.py").is_file())


if __name__ == "__main__":
    unittest.main()
