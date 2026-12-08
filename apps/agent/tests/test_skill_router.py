from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.agent.skill_router import (
    DEFAULT_CONFIG,
    DEFAULT_SOURCE_CONFIG,
    RoutingConfigError,
    configured_available_skills,
    load_config,
    resolve_request_context,
    route_text,
)
from apps.agent.routing_normalization import normalize_phrase
from apps.agent.tests.routing_fixtures import published_routing
from apps.workspace.config_layers import load_document


ROOT = Path(__file__).resolve().parents[3]


class SkillRouterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.published_path, _ = published_routing(Path(directory.name))
        cls.config = load_config(cls.published_path)

    def test_repository_understand_exact_phrase_routes_directly(self) -> None:
        result = route_text("看下当前项目实现了什么功能", self.config)
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")
        self.assertEqual(result["mode"], "context")
        self.assertEqual(result["workflow"], "understand")
        self.assertEqual(result["router_source"], "exact")
        self.assertEqual(result["intent_family"], "ask")

    def test_six_user_intent_families_are_complete_and_stable(self) -> None:
        families = self.config["_intent_families"]

        self.assertEqual(
            [item["id"] for item in families],
            ["ask", "design", "work", "operate", "deliver", "learn"],
        )
        self.assertEqual(
            self.config["_intent_family_by_skill"]["wb-instruction"],
            "design",
        )
        self.assertNotIn("sn-create-skill", self.config["_intent_family_by_skill"])
        self.assertEqual(self.config["_intent_family_by_skill"]["wb-naming"], "design")
        self.assertNotIn("wb-design", self.config["_intent_family_by_skill"])
        self.assertEqual(self.config["_explicit_only_skills"], set())
        self.assertEqual(self.config["_automatic_skills"], {"sn-finalize"})
        self.assertNotIn("sn-lifecycle", self.config["_intent_family_by_skill"])

    def test_planning_depths_route_to_one_general_owner(self) -> None:
        decision = route_text("评估这个方案", self.config)
        contract = route_text("帮我设计实现方案", self.config)

        self.assertEqual(
            (decision["skill"], decision["mode"], decision["intent_family"]),
            ("wb-plan", "decide", "design"),
        )
        self.assertEqual(
            (contract["skill"], contract["mode"], contract["intent_family"]),
            ("wb-plan", "design", "design"),
        )

    def test_skill_object_does_not_use_wb_chat_as_a_lifecycle_router(self) -> None:
        for text in (
            "帮我设计 sn-chat 的 owner 和 stage",
            "优化 wb-plan 的 SKILL.md",
            "重新设计 wb-repo",
        ):
            with self.subTest(text=text):
                result = route_text(text, self.config)
                self.assertEqual(result["decision"], "chat")
                self.assertEqual(result["skill"], "sn-chat")
                self.assertEqual(result["match_type"], "fallback")

    def test_task_instruction_artifact_routes_without_stealing_adjacent_work(self) -> None:
        instruction = route_text("把这段需求整理成任务指令", self.config)
        plan = route_text("给这个需求出执行计划", self.config)
        skill_change = route_text("优化 wb-plan 的 SKILL.md", self.config)
        work = route_text("修改当前项目", self.config)

        self.assertEqual(
            (instruction["skill"], instruction["intent_family"]),
            ("wb-instruction", "design"),
        )
        self.assertEqual(plan["skill"], "wb-plan")
        self.assertEqual(skill_change["skill"], "sn-chat")
        self.assertEqual(work["skill"], "wb-work")

    def test_retired_design_cannot_be_invoked(self) -> None:
        explicit = route_text("$wb-design 帮我设计一个普通缓存方案", self.config)
        ordinary = route_text("帮我设计一个普通缓存方案", self.config)

        self.assertEqual(explicit["skill"], "sn-chat")
        self.assertEqual(explicit["match_type"], "fallback")
        self.assertEqual(ordinary["skill"], "sn-chat")

    def test_one_objective_has_no_second_design_planning_route(self) -> None:
        route_targets = {route["target"]["skill"] for route in self.config["routes"]}
        self.assertNotIn("wb-design", route_targets)
        self.assertNotIn("wb-design", self.config["_intent_family_by_skill"])
        self.assertEqual(self.config["_explicit_only_skills"], set())

        general = route_text("给这个需求出执行计划", self.config)
        skill_object = route_text("重新设计 wb-repo", self.config)
        self.assertEqual(general["skill"], "wb-plan")
        self.assertEqual(skill_object["skill"], "sn-chat")

    def test_daily_six_intents_have_deterministic_examples(self) -> None:
        examples = {
            "看下当前项目实现了什么功能": ("wb-repo", "ask"),
            "评估这个方案": ("wb-plan", "design"),
            "修改当前项目": ("wb-work", "work"),
            "查看 sn-cli session": ("sn-cli-ops", "operate"),
            "提交当前改动": ("wb-git", "deliver"),
            "查看 learning candidates": ("sn-learning", "learn"),
        }

        for text, expected in examples.items():
            with self.subTest(text=text):
                result = route_text(text, self.config)
                self.assertEqual((result["skill"], result["intent_family"]), expected)

    def test_source_mode_matches_generated_router_policy(self) -> None:
        source = load_config(DEFAULT_SOURCE_CONFIG)
        generated = load_config(DEFAULT_CONFIG)
        for key in (
            "routes",
            "fallback_skill",
            "intent_families",
            "automatic_skills",
            "explicit_only_skills",
            "semantic_only_skills",
            "quality_gate",
            "semantic_routing",
            "_aliases",
            "_known_skills",
            "_root_routable_skills",
            "_internal_skills",
            "_skill_policies",
        ):
            with self.subTest(key=key):
                self.assertEqual(source[key], generated[key])

    def test_retired_deployment_leaves_daily_requests_to_the_host(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            routing, catalog = published_routing(Path(directory), set())
            config = load_config(routing, catalog_path=catalog)
        self.assertEqual(configured_available_skills(config, project_id="global"), set())
        self.assertEqual(config["routes"], [])
        self.assertIsNone(config["fallback_skill"])
        for text in ("看下当前项目实现了什么功能", "$wb-plan", "$sn-chat", "继续"):
            with self.subTest(text=text):
                result = route_text(text, config, available_skills={"wb-plan", "sn-chat"})
                self.assertEqual(result["decision"], "host")
                self.assertNotIn("skill", result)

    def test_republishing_one_skill_restores_only_its_routes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            routing, catalog = published_routing(Path(directory), {"wb-plan"})
            config = load_config(routing, catalog_path=catalog)
        self.assertEqual(configured_available_skills(config, project_id="global"), {"wb-plan"})
        self.assertEqual(route_text("评估这个方案", config)["skill"], "wb-plan")
        self.assertEqual(route_text("$wb-repo", config)["decision"], "host")
        self.assertIsNone(config["fallback_skill"])
        blocked = route_text("$wb-plan", config, available_skills=set())
        self.assertEqual(blocked["mode"], "clarify")
        self.assertIsNone(blocked["skill"])

    def test_safe_lifecycle_inspection_is_exact_and_vague_slimming_stays_chat(self) -> None:
        for text in ("预览可归档数据", "扫描项目历史数据", "查看项目瘦身状态"):
            with self.subTest(text=text):
                result = route_text(text, self.config)
                self.assertEqual(result["decision"], "direct")
                self.assertEqual(result["skill"], "sn-lifecycle")
                self.assertEqual(result["route_kind"], "operator")

        vague = route_text("项目瘦身", self.config)
        self.assertEqual(vague["decision"], "chat")
        self.assertEqual(vague["skill"], "sn-chat")

    def test_unicode_normalization_is_shared_shape(self) -> None:
        fullwidth = "".join(
            chr(ord(char) + 0xFEE0) if 33 <= ord(char) <= 126 else char
            for char in "查看 sn-cli session"
        )

        self.assertEqual(
            normalize_phrase(fullwidth),
            normalize_phrase("查看 sn-cli session"),
        )

    def test_normalization_allows_whitespace_and_terminal_punctuation(self) -> None:
        result = route_text("  看下当前项目实现了什么功能？！  ", self.config)
        self.assertEqual(result["route_id"], "repository-understand")

    def test_short_but_unknown_input_stays_in_chat(self) -> None:
        result = route_text("看看项目", self.config)
        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["skill"], "sn-chat")

    def test_long_input_containing_alias_stays_in_chat(self) -> None:
        result = route_text("看下当前项目实现了什么功能，然后修复发现的全部问题", self.config)
        self.assertEqual(result["decision"], "chat")

    def test_one_explicit_skill_has_highest_priority(self) -> None:
        result = route_text("请用$wb-repo看下当前项目实现了什么功能", self.config)
        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")
        self.assertEqual(result["match_type"], "explicit-skill")
        self.assertEqual(result["router_source"], "explicit")

    def test_shell_variable_is_not_treated_as_explicit_skill(self) -> None:
        result = route_text("CLAUDE_CONFIG_DIR=$HOME/.claude", self.config)

        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["match_type"], "fallback")
        self.assertEqual(result["router_source"], "deterministic")

    def test_shell_variable_does_not_hide_registered_explicit_skill(self) -> None:
        result = route_text(
            "CLAUDE_CONFIG_DIR=$HOME/.claude，请用 $wb-repo 看下",
            self.config,
        )

        self.assertEqual(result["decision"], "direct")
        self.assertEqual(result["skill"], "wb-repo")

    def test_unregistered_dollar_token_uses_normal_semantic_fallback(self) -> None:
        result = route_text("请用 $wb-missing 处理", self.config)

        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["match_type"], "fallback")

    def test_multiple_explicit_skills_require_chat_clarification(self) -> None:
        result = route_text("$wb-repo 和 $wb-work 都处理一下", self.config)
        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["mode"], "clarify")

    def test_duplicate_normalized_phrase_is_rejected(self) -> None:
        payload = load_document(self.published_path)
        payload["routes"][1]["exact_phrases"].append("看下当前项目实现了什么功能。")
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "routing.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(RoutingConfigError, "归一化短语重复"):
                load_config(path)

    def test_missing_intent_family_assignment_is_rejected(self) -> None:
        payload = load_document(self.published_path)
        payload["intent_families"][4]["skills"] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "routing.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(RoutingConfigError, "必须是非空"):
                load_config(path)

    def test_unknown_target_is_rejected(self) -> None:
        payload = load_document(self.published_path)
        payload["routes"][0]["target"]["skill"] = "wb-missing"
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "routing.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(RoutingConfigError, "target skill 未注册"):
                load_config(path)

    def test_every_user_facing_skill_requires_a_mapping(self) -> None:
        payload = load_document(self.published_path)
        payload["routes"] = [
            route for route in payload["routes"] if route["target"]["skill"] != "wb-plan"
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "routing.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(RoutingConfigError, "wb-plan"):
                load_config(path)

    def test_operator_route_is_explicitly_classified(self) -> None:
        result = route_text("提交当前未提交代码", self.config)

        self.assertEqual(result["skill"], "wb-git")
        self.assertEqual(result["route_kind"], "operator")

    def test_explicit_skill_precedes_exact_phrase_content(self) -> None:
        result = route_text("$wb-plan 提交之前先设计一下方案", self.config)

        self.assertEqual(result["skill"], "wb-plan")
        self.assertEqual(result["router_source"], "explicit")

    def test_session_requires_a_host_runtime_object_for_exact_routing(self) -> None:
        for text in ("当前会话怎么样", "查看当前 session", "Lark 会话有问题", "HTTP session 丢失"):
            with self.subTest(text=text):
                self.assertEqual(route_text(text, self.config)["skill"], "sn-chat")
        for text in (
            "查看 sn-cli session",
            "查看 sn-cli run",
            "tmux 里的 sn-cli task 卡住了",
            "Workbench API 服务起来了吗",
        ):
            with self.subTest(text=text):
                result = route_text(text, self.config)
                self.assertEqual(result["skill"], "sn-cli-ops")
                self.assertEqual(result["route_kind"], "operator")

    def test_session_explicit_invocation_is_not_cwd_scoped(self) -> None:
        result = route_text("$sn-cli-ops run list", self.config, project_id=None)

        self.assertEqual(result["skill"], "sn-cli-ops")
        self.assertEqual(result["match_type"], "explicit-skill")

    def test_resolved_context_is_distinct_from_skill_scope(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            host = resolve_request_context(
                self.config,
                text="查看 sn-cli run",
                cwd=Path(temp_dir),
            )
            unscoped = resolve_request_context(
                self.config,
                text="HTTP session 丢失",
                cwd=Path(temp_dir),
            )

        self.assertEqual(host.kind, "host")
        self.assertEqual(host.source, "object_gate")
        self.assertIsNone(host.project_id)
        self.assertEqual(unscoped.kind, "unscoped")

    def test_knowledge_explicit_invocation_requires_allowed_project(self) -> None:
        denied = route_text("$sn-knowledge 查一下", self.config, project_id=None)
        allowed = route_text("$sn-knowledge 查一下", self.config, project_id="global")

        self.assertEqual(denied["skill"], "sn-chat")
        self.assertEqual(denied["match_type"], "explicit-skill-out-of-scope")
        self.assertEqual(allowed["skill"], "sn-knowledge")

    def test_project_skill_requires_matching_project_scope(self) -> None:
        out_of_scope = route_text("拉取今天的会议纪要", self.config, project_id=None)
        in_scope = route_text("拉取今天的会议纪要", self.config, project_id="global")

        self.assertEqual(out_of_scope["decision"], "chat")
        self.assertEqual(in_scope["decision"], "chat")
        self.assertNotIn("candidate_skill", in_scope)

    def test_normal_surface_combines_global_and_current_project_skills(self) -> None:
        available = configured_available_skills(
            self.config,
            project_id="global",
        )

        self.assertIn("sn-chat", available)
        self.assertIn("wb-instruction", available)
        self.assertNotIn("sn-create-skill", available)
        self.assertIn("sn-knowledge", available)
        self.assertNotIn("lark-meeting", available)
        self.assertIn("wb-repo", available)
        self.assertIn("wb-work", available)
        self.assertNotIn("book-profile", available)
        self.assertNotIn("sn-model", available)

    def test_missing_active_surface_falls_back_to_chat(self) -> None:
        result = route_text(
            "提交当前改动",
            self.config,
            available_skills={"sn-chat", "wb-repo"},
        )

        self.assertEqual(result["decision"], "chat")
        self.assertEqual(result["candidate_skill"], "wb-git")
        self.assertIn("加载面", result["reason"])

    def test_internal_skill_cannot_be_user_direct_target(self) -> None:
        for text, skill in (
            ("请用 $sn-model 直接跑一下", "sn-model"),
        ):
            with self.subTest(skill=skill):
                result = route_text(text, self.config)
                self.assertEqual(result["decision"], "chat")
                self.assertEqual(result["candidate_skill"], skill)
                self.assertEqual(result["match_type"], "explicit-skill-internal")

    def test_semantic_only_skill_does_not_require_exact_phrase(self) -> None:
        payload = load_document(self.published_path)
        payload["routes"] = [
            route for route in payload["routes"] if route["target"]["skill"] != "wb-git"
        ]
        payload["semantic_only_skills"] = sorted(
            set(payload.get("semantic_only_skills") or []) | {"wb-git"}
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "routing.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

            config = load_config(path)

        self.assertIn("wb-git", config["semantic_only_skills"])

    def test_index_rejects_invalid_structural_scope(self) -> None:
        payload = load_document(self.published_path)
        index_payload = json.loads(
            (ROOT / "skills" / "index.json").read_text(encoding="utf-8")
        )
        wb_git = next(item for item in index_payload["skills"] if item["name"] == "wb-git")
        wb_git["scope"] = "internal"
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "routing.json"
            index_path = Path(temp_dir) / "index.json"
            config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            index_path.write_text(json.dumps(index_payload, ensure_ascii=False), encoding="utf-8")

            with self.assertRaisesRegex(
                RoutingConfigError,
                "无效结构 Scope",
            ):
                load_config(config_path, index_path)


if __name__ == "__main__":
    unittest.main()
