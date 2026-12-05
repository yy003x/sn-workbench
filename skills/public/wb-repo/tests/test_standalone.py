#!/usr/bin/env python3
"""Portability and host-continuation tests for the standalone wb-repo skill."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import health  # noqa: E402
import model_stage  # noqa: E402


def valid_health_report() -> str:
    return "\n\n".join(
        ["# 每日扫描 - 2026-08-26"]
        + [f"## {title}\n\n已核对内容。" for title in health.HEALTH_SECTION_TITLES]
    )


def valid_investigation_result(mode: str) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "mode": mode,
            "summary": f"{mode} 结论",
            "findings": [
                {
                    "claim": "当前结论有仓库证据支持",
                    "status": "confirmed",
                    "severity": "high" if mode == "review" else None,
                    "evidence": ["SKILL.md:1"],
                    "counter_evidence": [],
                    "confidence": 0.9,
                    "recommendation": "保持结论与证据引用同步。",
                }
            ],
            "verdict": "accepted" if mode == "feedback" else None,
            "root_cause": "Stage contract 漂移" if mode == "diagnose" else None,
            "causal_chain": ["旧名称", "重复 workflow"] if mode == "diagnose" else [],
            "validation": ["已回读 evidence reference"],
            "open_questions": [],
        },
        ensure_ascii=False,
    )


class StandaloneSkillTest(unittest.TestCase):
    def test_visible_readiness_keeps_investigation_machine_output_strict(self) -> None:
        contract = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("每轮提 3 个问题", contract)
        self.assertIn("不凑数", contract)
        self.assertIn("部分回答", contract)
        self.assertIn("外层用户会话", contract)
        self.assertIn("原请求已含后续实施", contract)
        prompt = model_stage.build_stage_prompt(
            stage="wb-repo.investigate", mode="diagnose", repo=SKILL_DIR,
            user_input="只读确认当前问题，信息不足时追问", prepared_instructions=False,
        )
        self.assertIn("Host 每轮提 3 个问题", prompt)
        self.assertIn("open_questions", prompt)
        self.assertIn("只输出一个 JSON object", prompt)
        self.assertIn("外层用户会话简短展示", prompt)

    def test_executable_sources_do_not_reference_workbench_implementation(self) -> None:
        forbidden = (
            "apps.agent",
            "apps.workspace",
            "con" + "figs/",
            ".bin/" + "agent_python",
            "WB_" + "ROOT",
            "WB_MODEL_RUNNER",
            "WB_MODEL_CALLER",
            "WB_MODEL_HANDOFF",
            "WB_SKILL_EXECUTION_CONFIG",
            "sn-model",
            "sn-cli",
        )
        for path in sorted((SKILL_DIR / "scripts").iterdir()):
            if path.suffix not in {".py", ".sh"}:
                continue
            text = path.read_text(encoding="utf-8")
            for marker in forbidden:
                with self.subTest(path=path.name, marker=marker):
                    self.assertNotIn(marker, text)

    def test_copied_skill_runs_outside_workbench_with_empty_pythonpath(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copied = root / "wb-repo"
            target = root / "target-repository"
            target.mkdir()
            shutil.copytree(SKILL_DIR, copied)
            environment = os.environ.copy()
            environment["PYTHONPATH"] = ""
            commands = (
                [sys.executable, str(copied / "scripts" / "understand.py"), "--print-config"],
                [
                    sys.executable,
                    str(copied / "scripts" / "understand.py"),
                    "--print-prompts",
                ],
                [
                    sys.executable,
                    str(copied / "scripts" / "repo.py"),
                    "health",
                    "--repo",
                    str(target),
                    "--dry-run",
                    "--json",
                ],
                ["bash", str(copied / "scripts" / "inspect.sh"), "--list"],
                [
                    sys.executable,
                    str(copied / "scripts" / "model_stage.py"),
                    "--stage",
                    "wb-repo.investigate",
                    "--mode",
                    "review",
                    "--repo",
                    str(target),
                    "--print-prompt",
                ],
            )
            for command in commands:
                with self.subTest(command=command[1]):
                    result = subprocess.run(
                        command,
                        cwd=target if "understand.py" in command[1] else root,
                        env=environment,
                        input="检查当前改动",
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
            payload = json.loads(
                subprocess.run(
                    commands[2],
                    cwd=root,
                    env=environment,
                    text=True,
                    capture_output=True,
                    check=True,
                ).stdout
            )
            self.assertTrue(payload["prompt_file"].startswith(str(copied.resolve())))
            self.assertTrue(payload["output"].startswith(str(target.resolve())))

    def test_investigate_is_a_digest_bound_subagent_continuation(self) -> None:
        prompt = model_stage.build_stage_prompt(
            stage="wb-repo.investigate",
            mode="review",
            repo=SKILL_DIR,
            user_input="检查当前改动",
            prepared_instructions=False,
        )
        with self.assertRaises(model_stage.SubagentStageRequired) as raised:
            model_stage.invoke_stage(
                stage="wb-repo.investigate",
                mode="review",
                repo=SKILL_DIR,
                prompt=prompt,
            )
        request = raised.exception.request
        self.assertEqual("SubagentRequest/v2", request["schema_version"])
        self.assertEqual(
            {"skill": "wb-repo", "stage": "investigate"},
            request["source"],
        )
        self.assertEqual(
            "repository_investigator",
            request["delegation"]["role"],
        )
        self.assertEqual("preferred", request["execution_hints"]["isolation"])
        self.assertEqual("readonly", request["effects"]["class"])
        with tempfile.TemporaryDirectory() as directory:
            result_file = Path(directory) / "result.json"
            result_file.write_text(
                valid_investigation_result("review"), encoding="utf-8"
            )
            output = model_stage.invoke_stage(
                stage="wb-repo.investigate",
                mode="review",
                repo=SKILL_DIR,
                prompt=prompt,
                host_result_file=result_file,
                content_digest=str(request["content_digest"]),
                host_executor="subagent",
            )
        self.assertEqual("review", json.loads(output)["mode"])

    def test_investigate_modes_share_one_stage_and_result_contract(self) -> None:
        for mode in ("review", "diagnose", "feedback"):
            with self.subTest(mode=mode):
                prompt = model_stage.build_stage_prompt(
                    stage="wb-repo.investigate",
                    mode=mode,
                    repo=SKILL_DIR,
                    user_input="核对当前仓库事实",
                    prepared_instructions=False,
                )
                self.assertIn("task: wb-repo.investigate", prompt)
                self.assertIn(f"investigation_mode: {mode}", prompt)
                with self.assertRaises(model_stage.SubagentStageRequired) as raised:
                    model_stage.invoke_stage(
                        stage="wb-repo.investigate",
                        mode=mode,
                        repo=SKILL_DIR,
                        prompt=prompt,
                    )
                with tempfile.TemporaryDirectory() as directory:
                    result_file = Path(directory) / "result.json"
                    result_file.write_text(
                        valid_investigation_result(mode), encoding="utf-8"
                    )
                    normalized = model_stage.invoke_stage(
                        stage="wb-repo.investigate",
                        mode=mode,
                        repo=SKILL_DIR,
                        prompt=prompt,
                        host_result_file=result_file,
                        content_digest=str(
                            raised.exception.request["content_digest"]
                        ),
                        host_executor="subagent",
                    )
                self.assertEqual(mode, json.loads(normalized)["mode"])

    def test_legacy_stage_names_are_aliases_not_distinct_requests(self) -> None:
        for legacy, mode in (
            ("wb-repo.review", "review"),
            ("wb-repo.diagnosis", "diagnose"),
        ):
            with self.subTest(legacy=legacy):
                canonical, resolved_mode, deprecated = model_stage.resolve_investigation(
                    legacy, None
                )
                self.assertEqual("wb-repo.investigate", canonical)
                self.assertEqual(mode, resolved_mode)
                self.assertTrue(deprecated)
                prompt = model_stage.build_stage_prompt(
                    stage=legacy,
                    repo=SKILL_DIR,
                    user_input="兼容调用",
                    prepared_instructions=False,
                )
                self.assertIn("task: wb-repo.investigate", prompt)
                self.assertNotIn(f"task: {legacy}", prompt)

    def test_investigation_rejects_unstructured_or_unbound_results(self) -> None:
        with self.assertRaisesRegex(model_stage.RepoModelStageError, "合法 JSON"):
            model_stage.normalize_investigation_result(
                "普通文本结论", mode="review", repo=SKILL_DIR
            )
        payload = json.loads(valid_investigation_result("review"))
        payload["findings"][0]["evidence"] = ["missing.py:1"]
        with self.assertRaisesRegex(model_stage.RepoModelStageError, "不存在的路径"):
            model_stage.normalize_investigation_result(
                json.dumps(payload, ensure_ascii=False), mode="review", repo=SKILL_DIR
            )

    def test_diagnose_requires_consistent_causal_evidence(self) -> None:
        payload = json.loads(valid_investigation_result("diagnose"))
        payload["causal_chain"] = []
        with self.assertRaisesRegex(model_stage.RepoModelStageError, "causal_chain"):
            model_stage.normalize_investigation_result(
                json.dumps(payload, ensure_ascii=False), mode="diagnose", repo=SKILL_DIR
            )

        payload = json.loads(valid_investigation_result("diagnose"))
        payload["findings"][0]["status"] = "possible"
        with self.assertRaisesRegex(model_stage.RepoModelStageError, "confirmed/likely"):
            model_stage.normalize_investigation_result(
                json.dumps(payload, ensure_ascii=False), mode="diagnose", repo=SKILL_DIR
            )

    def test_inspect_wrapper_routes_capabilities_without_creating_stage_aliases(self) -> None:
        cases = {
            "review": "review",
            "diagnose": "diagnose",
            "feedback": "feedback",
        }
        for workflow, mode in cases.items():
            with self.subTest(workflow=workflow):
                result = subprocess.run(
                    [
                        "bash",
                        str(SCRIPTS_DIR / "inspect.sh"),
                        "--repo",
                        str(SKILL_DIR),
                        "--print-prompt",
                        workflow,
                        "核对请求",
                    ],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertIn("task: wb-repo.investigate", result.stdout)
                self.assertIn(f"investigation_mode: {mode}", result.stdout)
        for workflow in ("explain-code", "read-doc"):
            with self.subTest(workflow=workflow):
                result = subprocess.run(
                    [
                        "bash",
                        str(SCRIPTS_DIR / "inspect.sh"),
                        "--repo",
                        str(SKILL_DIR),
                        "--print-prompt",
                        workflow,
                        "这个函数或目录是什么？",
                    ],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                self.assertIn("bounded、shallow", result.stdout)
                self.assertNotIn("task: wb-repo.investigate", result.stdout)

    def test_health_validates_before_atomic_write(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            args = argparse.Namespace(
                repo=str(repo),
                project="demo",
                output=None,
                extra="",
                prepared_at="2026-08-26T10:00:00+08:00",
            )
            plan = health.build_plan(args)
            self.assertIn("proactive、repo-wide", plan.prompt)
            self.assertIn("scheduled、CI-triggered", plan.prompt)
            self.assertIn("wb-repo.investigate", plan.prompt)
            waiting = health.run_health(plan)
            self.assertEqual("execution_required", waiting["status"])
            result_file = repo / "host-result.md"
            result_file.write_text(valid_health_report(), encoding="utf-8")
            result = health.run_health(
                plan,
                host_result_file=str(result_file),
                content_digest=str(waiting["execution_request"]["content_digest"]),
                host_executor="host",
                host_fallback_reason="subagent_unavailable_before_start",
            )
            self.assertEqual("success", result["status"])
            report = plan.output_path.read_text(encoding="utf-8")
            self.assertIn('executor: "host"', report)
            self.assertIn("## 风险和不一致", report)


if __name__ == "__main__":
    unittest.main()
