from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.schedule.doctor import executable_diagnostics
from apps.schedule.registry import get_job


class ModelDependenciesTest(unittest.TestCase):
    def job(self):
        return SimpleNamespace(runtime_env={"PATH": "/usr/bin:/bin"}, required_executables=(), model_stages=("sn-training.plan",))

    def test_cli_uses_actual_profile_command_not_name_prefix(self):
        with patch("apps.schedule.doctor.resolve_sn_cli_binary", return_value="/fixture/sn-cli"), patch("apps.schedule.doctor.shutil.which", side_effect=lambda name, **_: "/fixture/" + name.rsplit("/", 1)[-1] if name != "codex-required" else None), patch("apps.agent.skill_execution.resolve_for_caller", return_value=SimpleNamespace(profile="cc-misleading-name")), patch("apps.agent.model_dispatch.inspect_profile", return_value={"kind": "cli", "command": "codex-required"}), patch("apps.schedule.doctor.subprocess.run") as run:
            detail = executable_diagnostics(self.job())[-1]
        self.assertFalse(detail["available"])
        self.assertEqual("codex-required", detail["executable"])
        run.assert_not_called()

    def test_api_and_profile_check_are_distinct_from_cli_presence(self):
        for ok in (True, False):
            with self.subTest(ok=ok), patch("apps.schedule.doctor.resolve_sn_cli_binary", return_value="/bin/sh"), patch("apps.agent.skill_execution.resolve_for_caller", return_value=SimpleNamespace(profile="cx-api-kind")), patch("apps.agent.model_dispatch.inspect_profile", return_value={"kind": "api", "command": None}), patch("apps.schedule.doctor.subprocess.run", return_value=subprocess.CompletedProcess([], 0, json.dumps({"ok": ok}), "")) as run:
                detail = executable_diagnostics(self.job())[-1]
            self.assertEqual(ok, detail["available"])
            self.assertNotIn("executable", detail)
            self.assertEqual(["--json", "profile", "check", "cx-api-kind"], run.call_args.args[0][1:])

    def test_non_model_job_does_not_probe_runner(self):
        with patch("apps.agent.model_dispatch.inspect_profile") as inspect:
            result = executable_diagnostics(SimpleNamespace(runtime_env={}, required_executables=(), model_stages=()))
        self.assertEqual([], result)
        inspect.assert_not_called()

    def test_two_weekly_jobs_keep_separate_business_and_model_dependencies(self):
        scan, learn = get_job("weekly-governance-job"), get_job("weekly-learning-job")
        self.assertEqual(("codex",), scan.required_executables)  # Session evidence export, not a model guess.
        self.assertEqual(("wb-repo.health_scan",), scan.model_stages)
        self.assertEqual((), learn.required_executables)
        self.assertEqual({"sn-learning.review_synthesis", "sn-learning.session_review_synthesis", "sn-training.plan", "sn-training.owner_payload", "sn-training.training_apply"}, set(learn.model_stages))


if __name__ == "__main__":
    unittest.main()
