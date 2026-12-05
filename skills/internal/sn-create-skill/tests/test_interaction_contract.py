"""Ensure the lifecycle owner follows its own bounded interaction contract."""

from pathlib import Path
import unittest


class LifecycleInteractionContractTest(unittest.TestCase):
    def test_question_rounds_status_and_authorization(self) -> None:
        text = (Path(__file__).resolve().parents[1] / "SKILL.md").read_text(encoding="utf-8")
        for marker in ("每轮提 3 个问题", "不凑数", "部分回答", "已确认内容", "触发后先简短说明",
                       "默认不输出完整计划", "分别判断信息、授权和环境", "不等第二次执行口令",
                       "只要求准备时不修改 Source", "机器 JSON/receipt 不混入用户提示"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main()
