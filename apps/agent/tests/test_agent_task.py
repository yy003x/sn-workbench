from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from apps.agent import agent_task


class AgentTaskPromptTest(unittest.TestCase):
    def test_render_cli_accepts_inline_instructions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = io.StringIO()
            with redirect_stdout(output):
                code = agent_task.main(
                    [
                        "render",
                        "--task",
                        "wb-git.commit",
                        "--target-root",
                        directory,
                        "--objective",
                        "提交本地变化。",
                        "--instructions",
                        "只允许本地 Git 提交。",
                        "--input-mode",
                        "repo_discovery",
                        "--side-effects",
                        "user_authorized",
                        "--completion",
                        "返回 commit 与剩余状态。",
                    ]
                )

        self.assertEqual(code, 0)
        self.assertIn("task: wb-git.commit", output.getvalue())
        self.assertIn("只允许本地 Git 提交。", output.getvalue())

    def test_repository_task_contains_canonical_execution_contract(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            prompt = agent_task.render_agent_task(
                task="wb-repo.example",
                target_root=root,
                objective="核验仓库事实。",
                instructions="只输出 JSON。",
                input_mode="repo_discovery",
                side_effects="read_only",
                completion="返回完整结果。",
            )

        self.assertIn("# Agent 任务", prompt)
        self.assertIn("task: wb-repo.example", prompt)
        self.assertIn(
            "target_root: " + json.dumps(str(root), ensure_ascii=False),
            prompt,
        )
        self.assertIn("input_mode: repo_discovery", prompt)
        self.assertIn("side_effects: read_only", prompt)
        self.assertIn("调用端不提供源码、diff 或路径目录正文", prompt)

    def test_artifact_task_requires_absolute_input_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with self.assertRaisesRegex(agent_task.AgentTaskError, "input_paths 必须是绝对路径"):
                agent_task.render_agent_task(
                    task="example.artifact",
                    target_root=root,
                    objective="读取材料。",
                    instructions="只输出 JSON。",
                    input_mode="artifact_paths",
                    side_effects="read_only",
                    input_paths=["relative.json"],
                    completion="返回结果。",
                )

    def test_registered_non_api_cli_stages_have_complete_contracts(self) -> None:
        payload = agent_task.audit_contracts()

        self.assertTrue(payload["ok"], payload["errors"])
        self.assertEqual(52, payload["stage_count"])
        stages = {item["task"]: item for item in payload["stages"]}
        self.assertIn(".bin/commit", stages["wb-git.commit"]["implementation_sources"])
        self.assertEqual(
            ["artifact_paths", "closed_payload", "repo_discovery", "user_turn"],
            payload["input_modes"],
        )

    def test_subagent_request_contains_no_execution_policy(self) -> None:
        request = agent_task.render_subagent_request(
            stage="wb-repo.investigate",
            prompt="Return predictions only.",
            instance_id="routing-1",
        )

        self.assertEqual("SubagentRequest/v2", request["schema_version"])
        self.assertEqual("routing-1", request["instance_id"])
        for field in ("strategy", "model", "reasoning_effort", "profile"):
            self.assertNotIn(field, request)
        self.assertEqual("repository_investigator", request["delegation"]["role"])
        self.assertEqual("strong", request["execution_hints"]["quality"])
        self.assertEqual("readonly", request["effects"]["class"])
        self.assertEqual(
            "subagent",
            agent_task.validate_subagent_result_executor("subagent"),
        )
        self.assertEqual("host", agent_task.validate_subagent_result_executor("host"))
        with self.assertRaisesRegex(agent_task.AgentTaskError, "fallback"):
            agent_task.validate_subagent_result_executor("headless", fallback_reason="subagent_unavailable_before_start")

    def test_model_request_binds_business_semantics_not_source_identity(self) -> None:
        request = agent_task.render_model_execution_request(
            stage="sn-learning.review_synthesis",
            prompt="Return JSON only.",
        )
        self.assertEqual("ModelExecutionRequest/v1", request["schema_version"])
        request["source"] = {"skill": "example", "stage": "synthesize"}
        self.assertEqual(
            request,
            agent_task.validate_model_execution_request(request),
        )

    def test_preferred_inline_result_requires_prelaunch_unavailable_reason(self) -> None:
        self.assertEqual(
            "host",
            agent_task.validate_subagent_result_executor(
                "host",
                fallback_reason="subagent_unavailable_before_start",
            ),
        )

    def test_host_result_rejects_whitespace_only_payload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.txt"
            path.write_text("  \n", encoding="utf-8")
            with self.assertRaisesRegex(agent_task.AgentTaskError, "空白字符"):
                agent_task.read_host_result(path)


if __name__ == "__main__":
    unittest.main()
