from __future__ import annotations

import json
from pathlib import Path
import re
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]


def frontmatter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    if len(parts) != 3:
        raise AssertionError(f"missing YAML frontmatter: {path}")
    return parts[1]


def scalar(text: str, key: str, *, indent: int = 0) -> str:
    match = re.search(
        rf"^{re.escape(' ' * indent)}{re.escape(key)}:\s*(.+)$",
        text,
        flags=re.MULTILINE,
    )
    if not match:
        raise AssertionError(f"missing YAML scalar: {key}")
    raw = match.group(1).strip()
    if raw.startswith('"'):
        value = json.loads(raw)
        if not isinstance(value, str):
            raise AssertionError(f"YAML scalar is not a string: {key}")
        return value
    return raw


class InstructionSkillContractTest(unittest.TestCase):
    def test_metadata_and_agent_interface_are_consistent(self) -> None:
        metadata = frontmatter(SKILL_ROOT / "SKILL.md")
        interface = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")

        self.assertEqual(scalar(metadata, "name"), "wb-instruction")
        self.assertEqual(scalar(metadata, "category", indent=2), "public")
        self.assertEqual(
            scalar(metadata, "short-description", indent=2),
            scalar(interface, "short_description", indent=2),
        )
        self.assertIn("$wb-instruction", scalar(interface, "default_prompt", indent=2))
        description = scalar(metadata, "description")
        for boundary in (
            "Task Instruction",
            "not for solution design",
            "implementation planning",
            "task execution",
        ):
            self.assertIn(boundary, description)

    def test_all_references_are_directly_linked_and_no_runtime_assets_exist(self) -> None:
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for relative in (
            "references/instruction-contract.md",
            "references/examples.md",
            "references/evaluation-cases.json",
        ):
            self.assertIn(f"]({relative})", contract)
            self.assertTrue((SKILL_ROOT / relative).is_file())

        for forbidden in ("scripts", "assets", "workflows", "stages.json"):
            self.assertFalse((SKILL_ROOT / forbidden).exists())

    def test_instruction_plan_authorization_and_execution_are_separate(self) -> None:
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for invariant in (
            "Task Instruction != Plan",
            "Task Instruction != Execution Grant",
            "Task Instruction != Implementation",
            "不产生执行授权",
            "不执行底层任务",
        ):
            self.assertIn(invariant, contract)
        self.assertIn("不登记 `wb-instruction.*` Stage", contract)
        self.assertIn("不得输出空章节", contract)

    def test_skill_unit_has_no_stage_or_private_adapter_dependency(self) -> None:
        self.assertFalse((SKILL_ROOT / "stages.yaml").exists())
        content = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(SKILL_ROOT.rglob("*"))
            if path.is_file() and "tests" not in path.parts
        )
        self.assertNotIn("wb-" + "subagent", content)
        self.assertNotIn("wb-" + "model", content)
        self.assertNotIn("sn-" + "cli", content)


class InstructionBehaviorFixtureTest(unittest.TestCase):
    EXPECTED_IDS = {
        "clear-simple-task",
        "conditional-placement-rules",
        "read-only-review",
        "implementation-choice-nonblocking",
        "missing-scope-blocking",
        "material-conflict",
        "repeated-prohibition",
        "unknown-repository-fact",
        "downstream-planning",
        "downstream-skill-change",
        "compose-and-execute",
        "authorization-preservation",
        "concise-simple-request",
        "already-complete-instruction",
    }

    def setUp(self) -> None:
        self.payload = json.loads(
            (SKILL_ROOT / "references" / "evaluation-cases.json").read_text(
                encoding="utf-8"
            )
        )

    def test_fixture_has_complete_unique_case_catalog(self) -> None:
        self.assertEqual(self.payload["schema_version"], 2)
        cases = self.payload["cases"]
        ids = [case["id"] for case in cases]
        self.assertEqual(set(ids), self.EXPECTED_IDS)
        self.assertEqual(len(ids), len(set(ids)))

    def test_each_case_declares_semantic_quality_contract(self) -> None:
        required = {
            "id",
            "input",
            "expected_status",
            "must_capture",
            "must_not_add",
            "expected_sections",
            "forbidden_behaviors",
            "expected_blocking_questions",
        }
        for case in self.payload["cases"]:
            with self.subTest(case=case["id"]):
                self.assertEqual(set(case), required)
                self.assertIn(case["expected_status"], {"READY", "NEEDS_CONFIRMATION"})
                self.assertTrue(case["input"].strip())
                for key in (
                    "must_capture",
                    "must_not_add",
                    "expected_sections",
                    "forbidden_behaviors",
                ):
                    self.assertTrue(case[key])
                    self.assertTrue(all(isinstance(item, str) and item for item in case[key]))
                if case["expected_status"] == "NEEDS_CONFIRMATION":
                    self.assertTrue(1 <= len(case["expected_blocking_questions"]) <= 3)
                else:
                    self.assertEqual(case["expected_blocking_questions"], [])

    def test_question_rounds_and_visible_status_are_declared(self) -> None:
        for relative in ("SKILL.md", "references/instruction-contract.md", "agents/openai.yaml"):
            text = (SKILL_ROOT / relative).read_text(encoding="utf-8")
            self.assertIn("每轮提 3 个问题", text)
            self.assertIn("不凑数", text)
            self.assertIn("简短", text)
            self.assertNotIn("每轮只提出一个", text)
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("部分回答不算全部闭合", contract)
        self.assertIn("保留已确认内容", contract)
        self.assertIn("语义 READY", contract)
        cases = {item["id"]: item for item in self.payload["interaction_cases"]}
        self.assertEqual(cases["three-question-round"]["expected_question_counts"], [3, 0])
        self.assertEqual(cases["partial-answer"]["expected_question_counts"], [3, 2])
        self.assertIn("no-instruction-wrapper", cases["ready-plan-short-circuit"]["must"])
        self.assertIn("complete-instruction", cases["explicit-instruction-delivery"]["must"])

    def test_quality_hard_gates_are_declared(self) -> None:
        contract = (
            SKILL_ROOT / "references" / "instruction-contract.md"
        ).read_text(encoding="utf-8")
        for gate in (
            "Intent Fidelity",
            "Requirement Coverage",
            "Boundary Quality",
            "No Requirement Inflation",
            "Decision Rule Quality",
            "Ambiguity Handling",
            "Constraint Strength Preserved",
            "Unknown Facts Marked",
            "No Planning Leakage",
            "Authorization Preserved",
            "Authorization Preservation",
            "Conciseness",
            "No Empty Sections",
            "明确 MUST / MUST NOT 保留率",
            "must_not_add 违反数",
            "只读请求升级为写入",
        ):
            self.assertIn(gate, contract)


if __name__ == "__main__":
    unittest.main()
