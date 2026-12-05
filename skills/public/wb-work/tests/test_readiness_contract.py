"""Contract/fixture regression only; these tests do not simulate a live model."""

import json
from pathlib import Path
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]


class ReadinessContractTest(unittest.TestCase):
    def test_task_brief_and_plan_are_both_valid_inputs(self) -> None:
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for marker in ("closed task brief", "闭合任务说明", "无 Plan 的简单明确任务", "不强制生成正式 Plan",
                       "信息：", "授权：", "环境：", "不要再调用 `wb-instruction`", "完整读取并校验"):
            self.assertIn(marker, text)
        self.assertNotIn("普通任务引用 `wb-plan`", text)
        self.assertNotIn("它消费用户目标、`wb-plan` 的唯一 ready Plan", text)

    def test_interaction_is_visible_and_preserves_authority(self) -> None:
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for marker in ("被触发后先用 1–2 句", "每轮提 3 个问题", "不凑数", "部分回答", "保留已确认内容",
                       "只读“继续”不升级授权", "准备好不产生执行授权", "不停在 READY", "不重复贴出完整 Plan",
                       "机器 JSON/receipt 保持原格式", "跨会话不能依赖"):
            self.assertIn(marker, text)
        interface = (SKILL_ROOT / "agents/openai.yaml").read_text(encoding="utf-8")
        for marker in ("每轮提 3 个问题", "不凑数", "闭合任务说明", "只要求准备则不改动"):
            self.assertIn(marker, interface)

    def test_scenarios_cover_rounds_readiness_and_negative_boundaries(self) -> None:
        payload = json.loads((SKILL_ROOT / "references/interaction-cases.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["assurance"], "declared-scenarios-not-model-execution")
        cases = {item["id"]: item for item in payload["cases"]}
        self.assertEqual(len(cases), 8)
        self.assertEqual(cases["three-question-rounds"]["expected_question_counts"], [3, 0])
        self.assertEqual(cases["partial-answer-then-ready"]["expected_question_counts"], [3, 1, 0])
        self.assertIn("no-authorization-escalation", cases["prepare-only"]["must"])
        self.assertIn("no-ready-from-summary", cases["cross-session-context-unavailable"]["must"])
        self.assertIn("report-validation-limit", cases["environment-blocked"]["must"])
        for case in cases.values():
            self.assertTrue(case["must"])
            if "expected_question_counts" in case:
                self.assertTrue(all(0 <= value <= 3 for value in case["expected_question_counts"]))
                self.assertEqual(len(case.get("turns", [case.get("input")])), len(case["expected_question_counts"]))


if __name__ == "__main__":
    unittest.main()
