from __future__ import annotations

import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from apps.agent.skill_router import load_config
from apps.agent.tests.routing_fixtures import published_routing
from apps.api import workbench


class SessionContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = TemporaryDirectory()
        cls.addClassCleanup(root.cleanup)
        routing, catalog = published_routing(Path(root.name), set())
        cls.enterClassContext(patch.object(workbench, "load_skill_routing_config", partial(load_config, routing, catalog_path=catalog)))

    def test_pending_state_comes_from_runtime_attempts(self) -> None:
        view = {
            "attempts": [
                {"run_id": "turn-old", "state": "done"},
                {"run_id": "turn-current", "state": "running"},
            ],
            "executions": [{"execution_id": "exec", "state": "running"}],
        }

        pending = workbench._pending_from_history(view)

        self.assertEqual([item["run_id"] for item in pending], ["turn-current"])

    def test_managed_cli_execution_is_pending_without_run_attempt(self) -> None:
        view = {
            "attempts": [],
            "executions": [{
                "execution_id": "execution-1",
                "kind": "cli",
                "execution_state": "spawn_intent",
                "state": "spawn_intent",
            }],
        }

        pending = workbench._pending_from_history(view)

        self.assertEqual(pending[0]["execution_id"], "execution-1")

    def test_get_session_and_add_message_use_sn_cli_client(self) -> None:
        class FakeSnCLI:
            def __init__(self) -> None:
                self.submitted = []

            def show(self, session_id: str) -> dict:
                return {
                    "session": {
                        "session_id": session_id, "project_id": "global", "profile_id": "cx",
                        "state": "done", "title": "会话", "capture_quality": "structured",
                    },
                    "messages": [{"message_id": "m1", "role": "assistant", "content": "完成"}],
                    "events": [{"event_id": "e1", "type": "run.completed", "data": {"state": "done"}}],
                    "attempts": [{"run_id": "turn-1", "state": "done", "profile": "cx"}],
                    "executions": [{"execution_id": "exec-1", "kind": "cli_managed", "state": "done"}],
                }

            def logs(self, session_id: str, max_bytes: int = 40_000) -> dict:
                return {"ok": True, "text": "log"}

            def runtime_run_status(self, session_id: str) -> dict:
                return {
                    "run_id": "turn-1", "session_id": session_id, "state": "done",
                    "profile_id": "cx",
                }

            def submit_turn(self, session_id: str, **kwargs) -> dict:
                self.submitted.append({"session_id": session_id, **kwargs})
                return {"run_id": "turn-2", "turn_id": "turn-record-2", "state": "pending"}

        history = FakeSnCLI()
        with patch.object(workbench, "HISTORY_RUNTIME", history), patch.object(
            workbench, "workbench_config", return_value={"chat_provider": "cli", "chat_profile": "cx"},
        ), patch.object(
            workbench,
            "route_semantically",
            return_value={
                "decision": "chat",
                "skill": "sn-chat",
                "mode": "triage",
                "match_type": "semantic-model-fallback",
            },
        ):
            detail = workbench.get_session("chat-abc123abc123")
            submission = workbench.add_message(
                "chat-abc123abc123",
                "继续",
                profile="cx-deep",
            )

        self.assertEqual(detail["messages"][0]["content"], "完成")
        self.assertEqual(detail["runtime_status"]["run_id"], "turn-1")
        visible, routed = workbench.decode_routed_content(history.submitted[0]["content"])
        self.assertEqual(visible, "继续")
        self.assertEqual(routed["project_id"], "global")
        self.assertEqual(routed["agent_task"]["task"], "workbench.managed_session_turn")
        self.assertEqual(routed["agent_task"]["side_effects"], "read_only")
        self.assertNotIn("runtime", history.submitted[0])
        self.assertEqual(routed["decision"], "host")
        self.assertEqual(submission["runtime"]["run_id"], "turn-2")
        self.assertNotIn("skill", submission["routing"])

    def test_exact_route_is_injected_for_provider_but_hidden_from_history_view(self) -> None:
        routing = {
            "decision": "direct",
            "skill": "wb-work",
            "mode": "inspect",
            "workflow": "understand",
            "route_id": "repository-understand",
            "match_type": "exact-phrase",
        }
        original = "看下当前项目实现了什么功能"

        routed = workbench._routed_content(original, routing)
        normalized = workbench._normalize_history_message(
            {"message_id": "m1", "role": "user", "content": routed}
        )

        self.assertTrue(routed.startswith(workbench.ROUTED_CONTENT_PREFIX))
        self.assertIn('"skill":"wb-work"', routed)
        self.assertEqual(normalized["content"], original)
        self.assertEqual(normalized["routing"]["workflow"], "understand")
        self.assertNotIn("closeout", normalized["routing"])
        self.assertNotIn("record-result", routed)

    def test_retired_exact_phrase_reaches_the_host_before_runtime_submission(self) -> None:
        class FakeSnCLI:
            def __init__(self) -> None:
                self.content = ""
                self.memory = []

            def show(self, session_id: str) -> dict:
                messages = []
                if self.content:
                    messages.append(
                        {
                            "message_id": "m-user",
                            "role": "user",
                            "content": self.content,
                        }
                    )
                return {
                    "session": {
                        "session_id": session_id,
                        "project_id": "global",
                        "profile_id": "cx",
                    },
                    "messages": messages,
                    "events": [],
                }

            def submit_turn(self, session_id: str, **kwargs) -> dict:
                del session_id
                self.content = kwargs["content"]
                return {"run_id": "turn-route", "state": "pending"}

        history = FakeSnCLI()
        original = "看下当前项目实现了什么功能"
        with patch.object(workbench, "HISTORY_RUNTIME", history), patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_provider": "cli", "chat_profile": "cx"},
        ), patch.object(
            workbench,
            "route_semantically",
            side_effect=AssertionError("exact route 不应调用语义模型"),
        ):
            result = workbench.add_message(
                "chat-route",
                original,
                project="global",
            )

        visible, routed = workbench.decode_routed_content(history.content)
        self.assertEqual(visible, original)
        self.assertEqual(routed["decision"], "host")
        self.assertEqual(routed["project_id"], "global")
        self.assertNotIn("workflow", result["routing"])
        self.assertEqual(result["messages"][0]["content"], original)

    def test_retired_operator_and_previous_work_owner_are_not_resumed(self) -> None:
        messages = [
            {
                "role": "user",
                "content": "实现这个需求",
                "routing": {
                    "decision": "direct",
                    "skill": "wb-work",
                    "active_owner": {
                        "skill": "wb-work",
                        "mode": "implement",
                        "workflow": None,
                    },
                },
            }
        ]
        with patch.object(
            workbench,
            "route_semantically",
            side_effect=AssertionError("exact operator route 不应进入 continuation/semantic"),
        ):
            result = workbench._route_message(
                "提交当前未提交代码",
                "global",
                messages,
            )

        self.assertEqual(result["decision"], "host")
        self.assertNotIn("skill", result)

    def test_add_message_preserves_history_and_skips_retired_semantic_router(self) -> None:
        prior = workbench._routed_content(
            "先给方案",
            {
                "decision": "direct",
                "skill": "wb-plan",
                "interaction_mode": "proposal-only",
                "match_type": "semantic-model",
            },
        )

        class FakeSnCLI:
            def __init__(self) -> None:
                self.submitted = ""
                self.memory = []

            def show(self, session_id: str) -> dict:
                messages = [
                    {"message_id": "m-prior", "role": "user", "content": prior}
                ]
                if self.submitted:
                    messages.append(
                        {
                            "message_id": "m-current",
                            "role": "user",
                            "content": self.submitted,
                        }
                    )
                return {
                    "session": {
                        "session_id": session_id,
                        "project_id": "global",
                        "profile_id": "cx",
                    },
                    "messages": messages,
                    "events": [],
                }

            def submit_turn(self, session_id: str, **kwargs) -> dict:
                del session_id
                self.submitted = kwargs["content"]
                return {"run_id": "turn-semantic", "state": "pending"}

        semantic_result = {
            "decision": "direct",
            "skill": "wb-work",
            "mode": "implement",
            "match_type": "semantic-model",
            "router_source": "cx-adv",
            "confidence": 0.96,
            "margin": 0.70,
            "interaction_mode": "execution",
            "active_owner": {
                "skill": "wb-work",
                "mode": "implement",
                "workflow": None,
            },
        }
        history = FakeSnCLI()
        with patch.object(workbench, "HISTORY_RUNTIME", history), patch.object(
            workbench,
            "workbench_config",
            return_value={"chat_provider": "cli", "chat_profile": "cx"},
        ), patch.object(
            workbench,
            "route_semantically",
            return_value=semantic_result,
        ) as semantic_route:
            result = workbench.add_message(
                "chat-semantic",
                "按照上面的方案开始编码",
                project="global",
            )

        semantic_route.assert_not_called()
        self.assertEqual(workbench.decode_routed_content(prior)[1]["skill"], "wb-plan")
        self.assertNotIn("skill", result["routing"])
        visible, routed = workbench.decode_routed_content(history.submitted)
        self.assertEqual(visible, "按照上面的方案开始编码")
        self.assertEqual(routed["router_source"], "host")
        self.assertEqual(routed["project_id"], "global")

    def test_create_session_submits_first_turn_and_exposes_latest_context(self) -> None:
        class FakeSnCLI:
            def __init__(self) -> None:
                self.created = {}

            def create_session(self, **kwargs) -> dict:
                self.created = kwargs
                return {
                    "session_id": "session_runtime_generated",
                    "run_id": "run_runtime_generated",
                    "state": "pending",
                }

            def show(self, session_id: str) -> dict:
                return {
                    "session": {
                        "session_id": session_id,
                        "project_id": "agent",
                        "profile_id": "cx",
                        "cwd": "/workspace",
                    },
                    "messages": [],
                    "events": [],
                    "latest_context": {
                        "context_window_tokens": 32768,
                        "estimated_input_tokens": 128,
                        "capacity_source": "conservative_default",
                    },
                }

        runtime = FakeSnCLI()
        scope = type("Scope", (), {"id": "agent", "title": "司南"})()
        workspace = {
            "workspace_cwd": "/workspace",
            "workspace_name": "司南",
            "project_id": "agent",
            "project_title": "司南",
            "overlay": "project",
            "config_status": {"files": []},
            "presets": [],
        }
        with patch.object(workbench, "HISTORY_RUNTIME", runtime), patch.object(
            workbench, "workbench_config", return_value={"chat_provider": "cli", "chat_profile": "cx"},
        ), patch.object(
            workbench, "_conversation_workspace", return_value=workspace,
        ), patch.object(workbench.projects, "resolve_project", return_value=scope), patch.object(
            workbench.projects, "project_info", return_value={"root": "/workspace"},
        ), patch.object(
            workbench,
            "route_semantically",
            return_value={
                "decision": "chat",
                "skill": "sn-chat",
                "mode": "answer",
                "match_type": "semantic-model",
            },
        ):
            detail = workbench.create_session(
                first_message="第一轮原始输入",
                profile="cx",
            )

        visible, routed = workbench.decode_routed_content(runtime.created["content"])
        self.assertEqual(visible, "第一轮原始输入")
        self.assertEqual(routed["decision"], "host")
        self.assertEqual(routed["project_id"], "agent")
        self.assertEqual(
            routed["agent_task"],
            {
                "task": "workbench.managed_session_turn",
                "target_root": "/workspace",
                "input_mode": "user_turn",
                "side_effects": "read_only",
                "objective": "在当前项目中完成本轮用户明确要求的任务。",
                "completion": "返回实际结果、验证情况或准确的阻塞原因，不依赖执行器隐含上下文。",
            },
        )
        self.assertNotIn("session_id", runtime.created)
        self.assertEqual(detail["messages"][0]["content"], "第一轮原始输入")
        self.assertEqual(detail["latest_context"]["capacity_source"], "conservative_default")

    def test_execution_route_carries_grant_and_authorized_side_effects(self) -> None:
        routing = workbench._route_message("执行这个修改", "global", [])
        self.assertEqual(routing["interaction_mode"], "execution")
        self.assertEqual(routing["execution_grant"]["project_id"], "global")
        self.assertEqual(routing["decision"], "host")
        self.assertFalse(workbench.execution_intent_owner_is_authorized(routing["execution_grant"], "wb-work"))

        routed_content = workbench._routed_content(
            "执行这个修改",
            routing,
            "global",
            target_root="/workspace",
        )
        visible, routed = workbench.decode_routed_content(routed_content)

        self.assertEqual(visible, "执行这个修改")
        self.assertEqual(routed["agent_task"]["side_effects"], "user_authorized")
        self.assertEqual(
            routed["execution_grant"]["authorization_ref"],
            routing["execution_grant"]["authorization_ref"],
        )

    def test_review_questions_and_negated_actions_stay_read_only(self) -> None:
        for text in (
            "上次提交是几点？",
            "上次提交时间",
            "昨天发布成功了吗",
            "谁删除了这个文件",
            "删除文件后如何找回",
            "提交代码的步骤",
            "提交代码后就会生效？",
            "可以修改吗",
            "能帮忙执行吗",
            "只分析怎么修复",
            "不要实际发布，只预览",
            "先不提交，检查一下",
            "无需写入，只输出建议",
        ):
            with self.subTest(text=text):
                routing = workbench._route_message(text, "global", [])
                self.assertEqual("review-only", routing.get("interaction_mode"))
                self.assertNotIn("execution_grant", routing)
                routed_content = workbench._routed_content(
                    text,
                    routing,
                    "global",
                    target_root="/workspace",
                )
                _, routed = workbench.decode_routed_content(routed_content)
                self.assertEqual("read_only", routed["agent_task"]["side_effects"])

    def test_host_continues_only_its_registered_grant_in_the_same_project(self) -> None:
        original = workbench._route_message("按方案修改代码", "global", [])
        first = original["execution_grant"]
        history = [{"role": "user", "routing": dict(original, project_id="global")}]
        result = workbench._route_message("继续", "global", history)
        _, envelope = workbench.decode_routed_content(workbench._routed_content("继续", result, "global", target_root="/workspace"))
        self.assertEqual(envelope["execution_grant"], first)
        self.assertEqual(envelope["agent_task"]["side_effects"], "user_authorized")
        self.assertNotIn("skill", result)
        for text, project, previous in (
            ("继续", "books", history),
            ("继续", "global", []),
            ("继续，换成另一个项目", "global", history),
            ("继续分析", "global", history),
            ("继续", "global", [*history, {"role": "user", "content": "看看状态"}]),
            ("继续", "global", [{"role": "user", "routing": dict(original, decision="direct", skill="wb-work")}]),
            ("继续", "global", [{"role": "user", "routing": dict(original, execution_grant=dict(first, objective="另一个目标"))}]),
        ):
            with self.subTest(text=text, project=project):
                self.assertNotIn("execution_grant", workbench._route_message(text, project, previous))

    def test_normalized_assistant_message_exposes_turn_model_summary_and_artifacts(self) -> None:
        normalized = workbench._normalize_history_message({
            "message_id": "message-1",
            "role": "assistant",
            "content": "完整答复",
            "metadata": {
                "runtime": "api",
                "profile": "api-cx",
                "provider": "openai",
                "model": "gpt-example",
                "summary": "短摘要",
                "artifacts": [{"type": "document", "path": "outputs/report.md"}],
            },
        })

        self.assertEqual(normalized["model"], "gpt-example")
        self.assertEqual(normalized["summary"], "短摘要")
        self.assertEqual(normalized["artifacts"][0]["path"], "outputs/report.md")


if __name__ == "__main__":
    unittest.main()
