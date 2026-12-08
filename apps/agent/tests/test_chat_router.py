from __future__ import annotations

import json
import copy
from pathlib import Path
import tempfile
import unittest

from apps.agent.chat_router import (
    attach_execution_grant,
    available_skill_catalog,
    build_route_context,
    infer_interaction_mode,
    resolve_execution_grant,
    parse_model_result,
    render_semantic_prompt,
    route_locally,
    route_semantically,
    _portable_catalog,
)
from apps.agent.skill_router import configured_available_skills, load_config
from apps.agent.tests.routing_fixtures import published_routing


class ChatRouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        routing, catalog = published_routing(Path(directory.name))
        cls.config = load_config(routing, catalog_path=catalog)
        cls.available = configured_available_skills(cls.config, project_id="global")

    @staticmethod
    def _model_result(skill: str, *, decision: str = "direct", score: float = 0.96, runner_score: float = 0.20, mode: str | None = None) -> str:
        return json.dumps({
            "schema_version": 1,
            "decision": decision,
            "lane": {"name": "answer" if decision == "answer" else "route", "model": "fast" if decision == "answer" else "standard", "reasoning": "none" if decision == "answer" else "low"},
            "complexity": "complex",
            "interaction_mode": None,
            "primary": {"skill": skill, "score": score, "mode": mode, "workflow": None},
            "alternatives": [] if skill == "sn-chat" else [{"skill": "sn-chat", "score": runner_score, "mode": None, "workflow": None}],
            "needs_clarification": decision == "clarify",
            "clarification_question": "你希望处理哪个对象？" if decision == "clarify" else None,
            "missing_context": ["target"] if decision == "clarify" else [],
            "reason_codes": ["owner-match"],
            "answer": None,
            "prompt": None,
        }, ensure_ascii=False)

    def test_lightweight_chat_uses_portable_fast_lane_without_model(self) -> None:
        def fail_runner(prompt: str, stage: str, timeout: int) -> str:
            raise AssertionError((prompt, stage, timeout))

        result = route_semantically("什么是幂等", self.config, project_id="global", available_skills=self.available, model_runner=fail_runner)

        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["mode"], "answer")
        self.assertEqual(result["router_source"], "self")

    def test_active_owner_continuation_is_preserved_by_host_adapter(self) -> None:
        messages = [{"role": "user", "content": "看仓库", "routing": {"decision": "direct", "skill": "wb-repo"}}]
        result = route_semantically("继续", self.config, project_id="global", available_skills=self.available, messages=messages)
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")
        self.assertEqual(result["match_type"], "semantic-active-owner")
        self.assertIsNone(result["mode"])

    def test_gated_owner_readonly_continuation_keeps_scope_without_write_grant(self) -> None:
        messages = [{"role": "user", "content": "只读查看 sn-cli 状态", "routing": {
            "decision": "direct", "skill": "sn-cli-ops", "interaction_mode": "review-only",
        }}]
        result = route_semantically("继续", self.config, project_id="global",
                                    available_skills=self.available, messages=messages)
        self.assertEqual(result["skill"], "sn-cli-ops")
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["interaction_mode"], "review-only")
        self.assertIsNone(result.get("execution_grant"))


    def test_catalog_metadata_routes_clear_owner_without_model(self) -> None:
        def fail_runner(prompt: str, stage: str, timeout: int) -> str:
            raise AssertionError((prompt, stage, timeout))

        result = route_semantically(
            "调查一下具体失败原因",
            self.config,
            project_id="global",
            available_skills=self.available,
            model_runner=fail_runner,
        )
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")
        self.assertEqual(result["router_source"], "self")
        self.assertIn("routing-positive-trigger", result["reason_codes"])

    def test_ambiguous_request_uses_route_stage_and_model_cannot_choose_target_stage(self) -> None:
        calls: list[tuple[str, str, int]] = []

        def runner(prompt: str, stage: str, timeout: int) -> str:
            calls.append((prompt, stage, timeout))
            return self._model_result("wb-repo")

        result = route_semantically("分析下这个问题", self.config, project_id="global", available_skills=self.available, model_runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], "sn-chat.route")
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")
        self.assertIsNone(result["mode"])
        self.assertIsNone(result["workflow"])

    def test_invalid_target_mode_fails_closed(self) -> None:
        result = route_semantically(
            "分析下这个问题",
            self.config,
            project_id="global",
            available_skills=self.available,
            model_runner=lambda *_: self._model_result("wb-repo", mode="diagnose"),
        )
        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["mode"], "clarify")
        self.assertEqual(result["router_source"], "host_agent")
        self.assertEqual(result["missing_context"], ["valid_model_result"])
        self.assertIn("invalid-model-result", result["reason_codes"])

    def test_named_write_owner_requires_and_receives_execution_grant(self) -> None:
        result = route_semantically("请由 wb-work 执行这个修改", self.config, project_id="global", available_skills=self.available)
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-work")
        self.assertEqual(result["interaction_mode"], "execution")
        self.assertEqual(result["execution_grant"]["project_id"], "global")

    def test_named_write_owner_without_execution_intent_is_blocked(self) -> None:
        result = route_semantically("请由 wb-work 分析这个想法", self.config, project_id="global", available_skills=self.available)
        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["mode"], "clarify")
        self.assertEqual(result["pending_handoff"]["skill"], "wb-work")

    def test_context_no_longer_reads_task_history(self) -> None:
        context = build_route_context(text="看看", project_id="global", messages=[{"role": "assistant", "content": "ok"}], routing_config=self.config)
        self.assertNotIn("recent_tasks", context)
        self.assertEqual(context["recent_messages"], [{"role": "assistant", "content": "ok"}])

    def test_catalog_filters_internal_and_keeps_descriptions(self) -> None:
        catalog = available_skill_catalog(self.config, self.available)
        names = {item["name"] for item in catalog}
        self.assertIn("sn-chat", names)
        self.assertIn("wb-repo", names)
        self.assertTrue(all(item["description"] for item in catalog))
        self.assertFalse(names & set(self.config["_internal_skills"]))

    def test_prompt_and_parser_are_delegated_to_skill_runtime(self) -> None:
        prompt = render_semantic_prompt(text="调查问题", context={}, routing_config=self.config, available_skills=self.available)
        self.assertIn('"name": "wb-repo"', prompt)
        parsed = parse_model_result(self._model_result("wb-repo"), available_skills=self.available, routing_config=self.config)
        self.assertEqual(parsed["decision"], "direct")
        self.assertEqual(parsed["primary"]["skill"], "wb-repo")

    def test_interaction_mode_remains_host_owned(self) -> None:
        self.assertEqual(infer_interaction_mode("帮我设计一个实现方案"), "proposal-only")
        self.assertEqual(infer_interaction_mode("按方案开始实现这个功能"), "execution")
        self.assertEqual(infer_interaction_mode("请按方案修改代码？"), "execution")
        self.assertEqual(infer_interaction_mode("不要执行这个修改，只分析"), "review-only")
        self.assertEqual(infer_interaction_mode("可以修改吗"), "review-only")

    def test_live_semantic_router_ignores_retired_continuations(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        routing, catalog = published_routing(Path(directory.name), set())
        config = load_config(routing, catalog_path=catalog)
        available = {"wb-work", "sn-chat"}
        messages = [{"role": "user", "routing": {"decision": "direct", "skill": "wb-work"}}]
        self.assertEqual(available_skill_catalog(config, available), [])
        result = route_semantically("继续", config, project_id="global", available_skills=available, messages=messages)
        self.assertEqual(result["decision"], "host")
        self.assertNotIn("execution_grant", result)

    def test_just_published_router_can_receive_an_empty_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, empty = published_routing(Path(tmp), set())
            config = {**self.config, "_catalog_path": empty}
            args = dict(project_id="global", available_skills=self.available)
            for router in (route_locally, route_semantically):
                self.assertEqual(router("你好", config, **args)["decision"], "host")
            self.assertEqual(render_semantic_prompt(text="你好", context={}, routing_config=config, available_skills=self.available), "")

    def test_partial_retirement_preserves_the_other_history_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            routing, catalog = published_routing(Path(tmp), {"wb-repo", "sn-chat"},
                                                roots=[".", "../../public/wb-repo", "../../public/wb-work"])
            config = load_config(routing, catalog_path=catalog)
            self.assertEqual({row["name"] for row in json.loads(catalog.read_text())["skills"]}, {"sn-chat", "wb-repo"})
            owners = {"active_owner": {"skill": "wb-repo"}, "pending_handoff": {"skill": "wb-work"}}
            messages = [{"role": "user", "routing": owners}]
            result = route_semantically("继续", config, project_id="global", available_skills={"sn-chat", "wb-repo"}, messages=messages)
            self.assertEqual(result["skill"], "wb-repo")
            self.assertNotIn("execution_grant", result)
            for owner in ("wb-work", "wb-repo"):
                grant = resolve_execution_grant("按方案修改代码", project_id="global", routing_config=config)
                previous = attach_execution_grant({"decision": "direct", "skill": owner}, grant)
                continuation = route_semantically("继续", config, project_id="global", available_skills={"sn-chat", "wb-repo"},
                                                  messages=[{"role": "user", "routing": {**previous, **owners}}])
                self.assertEqual(continuation["skill"], "wb-repo")
                self.assertEqual(continuation.get("execution_grant"), grant if owner == "wb-repo" else None)
            owners.update(active_owner={"skill": "wb-work"}, pending_handoff={"skill": "wb-repo"})
            context = build_route_context(text="确认", project_id="global", messages=messages, routing_config=config)
            self.assertIsNone(context["active_owner"])
            self.assertEqual(context["pending_handoff"]["skill"], "wb-repo")

    def test_every_project_candidate_has_current_source_and_strict_scope(self) -> None:
        for project in ("global",):
            available = configured_available_skills(self.config, project_id=project)
            catalog = _portable_catalog(available, self.config, text="只读分析", project_id=project)
            records = {item["name"]: item for item in catalog["skills"]}
            expected = {name for name, item in self.config["_skill_records"].items()
                        if item.get("project") == project and item.get("visibility") != "hidden"}
            self.assertTrue(expected <= records.keys(), project)
            for name, item in self.config["_skill_records"].items():
                if item.get("project") and item.get("project") != project:
                    self.assertNotIn(name, records)
            self.assertNotIn("lark", records)
            for name in expected:
                self.assertEqual(records[name]["digest"], self.config["_skill_records"][name]["digest"])
            for item in records.values():
                self.assertTrue(set(item["routing_metadata"]["adjacent_owners"]) <= records.keys())

    def test_each_project_skill_can_route_from_source_owned_trigger(self) -> None:
        for name, record in self.config["_skill_records"].items():
            if record.get("scope") != "project" or record.get("visibility") == "hidden":
                continue
            with self.subTest(skill=name):
                project = record["project"]
                text = "只读分析：" + record["routing_metadata"]["positive_triggers"][0]
                result = route_semantically(text, self.config, project_id=project,
                    available_skills=configured_available_skills(self.config, project_id=project))
                self.assertEqual((result["decision"], result["skill"]), ("direct", name))
                self.assertEqual(result["interaction_mode"], "review-only")

    def test_natural_research_request_can_reach_model_and_owner(self) -> None:
        available = configured_available_skills(self.config, project_id="global")
        calls = []
        def runner(prompt, *_):
            calls.append(prompt)
            self.assertIn('"name": "wb-research"', prompt)
            self.assertNotIn('"name": "stock"', prompt)
            return self._model_result("wb-research")
        result = route_semantically("请结合几个公开来源梳理现状和证据", self.config,
            project_id="global", available_skills=available, model_runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["skill"], "wb-research")

    def test_host_threshold_overrides_portable_default(self) -> None:
        config = copy.deepcopy(self.config)
        config["_semantic_routing"]["self_accept_threshold"] = 1.0
        catalog = _portable_catalog(self.available, config)
        self.assertEqual(catalog["schema_version"], 2)
        self.assertEqual(catalog["routing_policy"]["thresholds"]["self_accept"], 1.0)
        result = route_semantically("只读分析：生成活动文案", config, project_id="global",
            available_skills=self.available)
        self.assertEqual(result["router_source"], "host_agent_required")

    def test_model_cannot_select_retired_or_implicit_high_risk_owner(self) -> None:
        for project, target in (("global", "stock"), ("global", "wb-git")):
            result = route_semantically("分析下这个问题", self.config, project_id=project,
                available_skills=configured_available_skills(self.config, project_id=project),
                model_runner=lambda *_, target=target: self._model_result(target))
            self.assertEqual(result["decision"], "chat")
            self.assertEqual(result["mode"], "clarify")

    def test_naming_is_a_public_semantic_owner(self) -> None:
        result = route_semantically("给这个工程起一个项目名字", self.config,
            project_id="global", available_skills=configured_available_skills(self.config, project_id="global"),
            model_runner=lambda *_: self._model_result("wb-naming"))
        self.assertEqual(result["skill"], "wb-naming")
        self.assertEqual(result["intent_family"], "design")

    def test_only_the_requested_action_receives_a_grant(self) -> None:
        def grant(message):
            return resolve_execution_grant(message, project_id="global", routing_config=self.config)
        for message in ("请评估修改范围", "分析修复的影响", "请评估修改、发布和提交的影响", "请评估修改，发布，提交的影响"):
            with self.subTest(message=message):
                self.assertIsNone(grant(message))
        for message in ("修复这个问题，不要提交", "修复这个问题不要提交", "修复 Git 的问题，但不要提交", "修复并提交，但不要提交"):
            with self.subTest(message=message):
                self.assertEqual(infer_interaction_mode(message), "execution")
                self.assertNotIn("wb-git", grant(message)["risk_skills"])
        self.assertIn("wb-git", grant("修复问题，然后提交")["risk_skills"])
        self.assertIsNone(grant("提交代码，先不要提交"))


if __name__ == "__main__":
    unittest.main()

