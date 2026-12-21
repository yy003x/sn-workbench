from __future__ import annotations

import unittest

from apps.agent.chat_router import (
    MANAGED_TURN_TASK,
    infer_interaction_mode,
    resolve_execution_grant,
    route_host_turn,
)
from apps.workspace.execution_grant import execution_intent_owner_is_authorized


class HostTurnEnvelopeTests(unittest.TestCase):
    def test_interaction_mode_remains_host_owned(self) -> None:
        self.assertEqual(infer_interaction_mode("帮我设计一个实现方案"), "proposal-only")
        self.assertEqual(infer_interaction_mode("按方案开始实现这个功能"), "execution")
        self.assertEqual(infer_interaction_mode("请按方案修改代码？"), "execution")
        self.assertEqual(infer_interaction_mode("不要执行这个修改，只分析"), "review-only")
        self.assertEqual(infer_interaction_mode("可以修改吗"), "review-only")

    def test_only_the_requested_action_receives_a_grant(self) -> None:
        def grant(message: str):
            return resolve_execution_grant(message, project_id="global")

        for message in ("请评估修改范围", "分析修复的影响", "请评估修改、发布和提交的影响", "请评估修改，发布，提交的影响"):
            with self.subTest(message=message):
                self.assertIsNone(grant(message))
        for message in ("修复这个问题，不要提交", "修复 Git 的问题，但不要提交", "修复问题，然后提交"):
            with self.subTest(message=message):
                self.assertEqual(infer_interaction_mode(message), "execution")
                self.assertEqual(grant(message)["risk_skills"], [])
        self.assertIsNone(grant("提交代码，先不要提交"))

    def test_every_turn_is_a_host_decision_without_a_skill(self) -> None:
        for text in ("看下当前项目实现了什么功能", "提交当前未提交代码", "$wb-repo 看看结构"):
            with self.subTest(text=text):
                result = route_host_turn(text, project_id="global", messages=[])
                self.assertEqual(result["decision"], "host")
                self.assertNotIn("skill", result)

    def test_execution_grant_binds_to_the_managed_turn(self) -> None:
        result = route_host_turn("执行这个修改", project_id="global", messages=[])
        self.assertEqual(result["interaction_mode"], "execution")
        self.assertTrue(execution_intent_owner_is_authorized(result["execution_grant"], MANAGED_TURN_TASK))

    def test_previous_skill_owner_is_not_resumed(self) -> None:
        history = [{"role": "user", "routing": {"decision": "direct", "skill": "wb-work", "interaction_mode": "execution"}}]
        result = route_host_turn("继续", project_id="global", messages=history)
        self.assertEqual(result, {"decision": "host", "match_type": "host", "router_source": "host"})

    def test_read_only_mode_continues_within_the_same_project(self) -> None:
        history = [{"role": "user", "routing": {"decision": "host", "project_id": "global", "interaction_mode": "review-only"}}]
        self.assertEqual(route_host_turn("继续", project_id="global", messages=history)["interaction_mode"], "review-only")
        self.assertNotIn("interaction_mode", route_host_turn("继续", project_id="other", messages=history))


if __name__ == "__main__":
    unittest.main()
