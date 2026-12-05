"""Real command-id transport with an isolated fake runner, never a provider."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from apps.agent.agent_task import render_model_execution_request
from apps.agent.host_execution import HostExecutionError, execute_request, text_digest
from apps.workspace.paths import agent_python_cmd


FAKE_RUNNER = r'''
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["TEST_CALLS"], "a") as stream:
    stream.write(json.dumps(args) + "\n")
if args[:3] == ["--json", "profile", "show"]:
    print(json.dumps({"kind": os.environ.get("TEST_KIND", "cli"), "profile": {"command": sys.executable}}))
elif args[0] in {"exec", "req"}:
    sys.stdin.read()
    if os.environ.get("TEST_FAIL"):
        print("sensitive provider body", file=sys.stderr)
        sys.exit(75)
    if os.environ.get("TEST_TIMEOUT"):
        time.sleep(20)
    print(os.environ.get("TEST_OUTPUT", "fixture output"))
else:
    sys.exit(9)
'''


class HostExecutionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runner = self.root / "runner"
        self.runner.write_text(f"#!{sys.executable}\n" + FAKE_RUNNER)
        self.runner.chmod(0o700)
        self.calls = self.root / "calls.jsonl"
        self.env = {**os.environ, "WB_MODEL_CALLER": "headless", "SN_CLI_BIN": str(self.runner), "TEST_CALLS": str(self.calls)}
        self.request = render_model_execution_request(stage="sn-learning.review_synthesis", prompt="Synthetic text only; no business effects.")

    def invocations(self):
        return [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def test_real_command_id_exec_and_req_return_bound_receipts(self):
        for kind, operation in (("cli", "exec"), ("api", "req")):
            with self.subTest(kind=kind):
                self.calls.unlink(missing_ok=True)
                result = execute_request(self.request, env={**self.env, "TEST_KIND": kind}, cwd=self.root, timeout=5)
                receipt = result["receipt"]
                self.assertEqual("succeeded", result["status"])
                self.assertEqual("headless", receipt["executor"])
                self.assertEqual("sn_cli", receipt["runner"])
                self.assertEqual("cx-spark", receipt["profile"])
                self.assertEqual(self.request["content_digest"], receipt["request_digest"])
                self.assertEqual(text_digest(result["output"]), receipt["result_digest"])
                self.assertEqual([operation], [row[0] for row in self.invocations() if row[0] in {"exec", "req"}])

    def test_host_never_probes_or_starts_runner(self):
        with mock.patch("apps.agent.host_execution.subprocess.run") as run:
            result = execute_request(self.request, env={"WB_MODEL_CALLER": "host_agent"})
        self.assertEqual("execution_required", result["status"])
        run.assert_not_called()

    def test_learning_and_training_preserve_host_owned_receipts(self):
        from apps.agent import learning, training
        env = {**self.env, "TEST_OUTPUT": '{"executor":"fake-model-value","candidate_drafts":[]}'}
        with mock.patch.dict(os.environ, env):
            learning_receipts, training_receipts = [], []
            learning._run_synthesis("sn-learning.review_synthesis", "Fixture only", receipts=learning_receipts)
            request = training._model_request(stage="plan", prompt="Fixture only", effect="readonly")
            result = training._dispatch_model(request, receipts=training_receipts)
        self.assertEqual("fake-model-value", result["executor"])
        for receipts in (learning_receipts, training_receipts):
            self.assertEqual(1, len(receipts))
            self.assertEqual("headless", receipts[0]["executor"])
            self.assertEqual("sn_cli", receipts[0]["runner"])
        self.assertEqual({"skill": "sn-training", "stage": "plan"}, training_receipts[0]["source"])

    def test_failure_and_timeout_never_replay(self):
        for setting in ("TEST_FAIL", "TEST_TIMEOUT"):
            with self.subTest(setting=setting):
                self.calls.unlink(missing_ok=True)
                with self.assertRaises(HostExecutionError) as raised:
                    execute_request(self.request, env={**self.env, setting: "1"}, timeout=1)
                self.assertNotIn("sensitive", str(raised.exception))
                self.assertEqual(1, len([row for row in self.invocations() if row[0] in {"exec", "req"}]))

    def test_model_body_cannot_impersonate_receipt(self):
        result = execute_request(self.request, env={**self.env, "TEST_OUTPUT": '{"executor":"host","profile":"fake"}'}, timeout=5)
        self.assertEqual("headless", result["receipt"]["executor"])
        self.assertEqual("cx-spark", result["receipt"]["profile"])

    def test_missing_or_forged_receipt_is_rejected(self):
        def fake_run(command, **kwargs):
            path = Path(command[command.index("--receipt-file") + 1])
            path.write_text(json.dumps({"schema_version": "ModelExecutionReceipt/v1", "executor": "host"}))
            return subprocess.CompletedProcess(command, 0, "text", "")
        with mock.patch("apps.agent.host_execution.subprocess.run", side_effect=fake_run):
            with self.assertRaisesRegex(HostExecutionError, "does not match"):
                execute_request(self.request, env=self.env)

    def test_repo_health_owner_validates_and_persists_real_executor(self):
        titles = ("当前状态", "最近变化", "未提交改动理解", "待完善项", "风险和不一致", "今日建议", "仍需人工判断")
        report = "# 每日扫描 - 2026-09-07\n\n" + "\n\n".join(f"## {title}\n\n临时仓库已核验。" for title in titles)
        command = agent_python_cmd("wb-repo", "health", "--repo", str(self.root), "--output", "health.md", "--json")
        proc = subprocess.run(command, env={**self.env, "TEST_OUTPUT": report}, text=True, capture_output=True, timeout=15)
        self.assertEqual(0, proc.returncode, proc.stderr + proc.stdout)
        text = (self.root / "health.md").read_text()
        self.assertIn('executor: "headless"', text)
        self.assertIn('profile: "cx"', text)
        self.assertIn('runner: "sn_cli"', text)
        before = text
        proc = subprocess.run(command, env={**self.env, "TEST_OUTPUT": "invalid report"}, text=True, capture_output=True, timeout=15)
        self.assertNotEqual(0, proc.returncode)
        self.assertEqual(before, (self.root / "health.md").read_text())


if __name__ == "__main__":
    unittest.main()
