from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from apps.agent import agent_task, model_dispatch, portable_stages


class ModelDispatchTest(unittest.TestCase):
    def request(self, stage: str = "sn-learning.review_synthesis") -> dict[str, object]:
        return agent_task.render_model_execution_request(
            stage=stage, prompt="Return one validated result."
        )

    def run_main(self, request: dict[str, object], *args: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(json.dumps(request))):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = model_dispatch.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_request_resolves_quality_then_optional_override(self) -> None:
        resolved = model_dispatch.resolve_request(self.request())
        self.assertEqual(resolved.quality, "strong")
        self.assertEqual(resolved.profile, "cx-spark")
        self.assertTrue(resolved.override_applied)

    def test_unknown_source_uses_generic_quality_profile(self) -> None:
        request = self.request("wb-repo.investigate")
        request["source"] = {"skill": "example", "stage": "analyze"}
        resolved = model_dispatch.resolve_request(request)
        self.assertEqual(resolved.profile, "cx-deep")
        self.assertFalse(resolved.override_applied)

    def test_source_identity_is_not_part_of_content_digest(self) -> None:
        request = self.request()
        request["source"] = {"skill": "example", "stage": "analyze"}
        validated = agent_task.validate_model_execution_request(request)
        self.assertEqual(validated["source"], request["source"])

    def test_tampered_semantic_payload_is_rejected(self) -> None:
        request = self.request()
        request["prompt"] = "changed"
        with self.assertRaisesRegex(agent_task.AgentTaskError, "digest"):
            agent_task.validate_model_execution_request(request)

    def test_unsupported_effect_is_rejected_before_dispatch(self) -> None:
        request = self.request()
        request["effects"] = {"class": "remote_write"}
        semantic = {
            key: request[key]
            for key in ("prompt", "delegation", "execution_hints", "effects", "completion")
        }
        request["content_digest"] = portable_stages.canonical_digest(semantic)
        with self.assertRaisesRegex(model_dispatch.DispatchError, "不支持"):
            model_dispatch.resolve_request(request)

    def test_print_config_does_not_start_provider(self) -> None:
        with mock.patch.object(model_dispatch, "resolve_sn_cli_binary") as resolve:
            code, stdout, stderr = self.run_main(self.request(), "--print-config")
        self.assertEqual(code, 0, stderr)
        self.assertFalse(resolve.called)
        self.assertEqual(json.loads(stdout)["source"]["skill"], "sn-learning")

    def test_print_prompt_returns_closed_request_prompt(self) -> None:
        code, stdout, stderr = self.run_main(self.request(), "--print-prompt")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stdout.strip(), "Return one validated result.")

    def test_invalid_json_fails_closed(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO("not-json")):
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = model_dispatch.main([])
        self.assertEqual(code, 2)
        self.assertIn("ModelExecutionRequest/v1", stderr.getvalue())

    def test_request_file_is_supported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(self.request()), encoding="utf-8")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = model_dispatch.main(["--request-file", str(path), "--print-prompt"])
        self.assertEqual(code, 0)
        self.assertIn("validated result", stdout.getvalue())

    def test_failure_classification_remains_sanitized(self) -> None:
        classified = model_dispatch.classify_profile_failure(
            "provider API returned HTTP 429 secret-body"
        )
        self.assertEqual(classified["reason"], "provider-http")
        self.assertEqual(classified["status"], "429")
        self.assertNotIn("secret-body", json.dumps(classified))

    def test_no_recovery_blocks_replay_even_when_deployment_enables_it(self) -> None:
        resolved = replace(
            model_dispatch.resolve_request(self.request()),
            fallback_profile=None,
            failure_recovery=model_dispatch.skill_execution.FailureRecoverySettings(host_agent="handoff", headless_profile="cx"),
        )
        with mock.patch.object(model_dispatch, "resolve_request", return_value=resolved), \
             mock.patch.object(model_dispatch, "resolve_sn_cli_binary", return_value="sn-cli"), \
             mock.patch.object(model_dispatch, "invoke_profile", side_effect=model_dispatch.DispatchError("uncertain owner write")) as invoke:
            code, _, stderr = self.run_main(self.request(), "--no-fallback", "--no-recovery")
        self.assertEqual(2, code)
        self.assertIn("uncertain owner write", stderr)
        self.assertEqual(1, invoke.call_count)


if __name__ == "__main__":
    unittest.main()
