"""agent_python 统一执行入口的行为冒烟（bash 层契约，不测 Python 内部实现）。"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from apps.workspace.paths import WB_ROOT

ENTRY = WB_ROOT / ".bin" / "agent_python"


def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(ENTRY), *args],
        capture_output=True,
        text=True,
        cwd=str(WB_ROOT),
        **kwargs,  # type: ignore[arg-type]
    )


class AgentPythonSmoke(unittest.TestCase):
    def test_self_introspection_json(self) -> None:
        result = run(["--print-json"])
        self.assertEqual(0, result.returncode, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(str(WB_ROOT), payload["root"])
        self.assertEqual(str(WB_ROOT / ".venv" / "bin" / "python3"), payload["python"])

    def test_doctor_reports_hash_gate(self) -> None:
        result = run(["doctor"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("doctor ok", result.stdout)

    def test_python_passthrough_id_is_retired(self) -> None:
        result = run(["python", "-c", "print('should-not-run')"])
        self.assertEqual(1, result.returncode)
        self.assertIn("unknown command", result.stderr)

    def test_module_direct_form(self) -> None:
        result = run(["-m", "apps.workspace.cli.validate_root_layout"])
        self.assertEqual(0, result.returncode, result.stderr)

    def test_command_id_routing(self) -> None:
        result = run(["workspace-path", "--help"])
        self.assertEqual(0, result.returncode, result.stderr)

    def test_registry_rejects_unknown_command(self) -> None:
        result = run(["definitely-not-a-command"])
        self.assertEqual(1, result.returncode)
        self.assertIn("unknown command", result.stderr)

    def test_shell_kind_dispatch(self) -> None:
        result = run(["sh", "-c", "echo shell-ok"])
        self.assertEqual("shell-ok\n", result.stdout)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_wb_root_exported_for_children(self) -> None:
        result = run(["sh", "-c", "printf '%s\\n' \"$WB_ROOT\""])
        self.assertEqual(f"{WB_ROOT}\n", result.stdout)

    def test_launchd_run_discovers_root_and_uses_it_as_cwd(self) -> None:
        env = os.environ.copy()
        env.pop("WB_ROOT", None)
        with tempfile.TemporaryDirectory(prefix=".agent-python-", dir=WB_ROOT / "runs") as temp_dir:
            temp_path = Path(temp_dir)
            stdout_path = temp_path / "stdout.log"
            stderr_path = temp_path / "stderr.log"
            stdout_rel = stdout_path.relative_to(WB_ROOT).as_posix()
            stderr_rel = stderr_path.relative_to(WB_ROOT).as_posix()
            result = subprocess.run(
                [
                    str(ENTRY),
                    "--launchd-run",
                    stdout_rel,
                    stderr_rel,
                    "--",
                    "exec",
                    "--",
                    "/bin/pwd",
                ],
                capture_output=True,
                text=True,
                cwd="/",
                env=env,
            )

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("", result.stdout)
            self.assertEqual(f"{WB_ROOT}\n", stdout_path.read_text(encoding="utf-8"))
            self.assertEqual("", stderr_path.read_text(encoding="utf-8"))

    def test_launchd_run_rejects_log_path_outside_runs(self) -> None:
        result = run(
            [
                "--launchd-run",
                "/tmp/agent-python.out",
                "runs/global/agent-python.err",
                "--",
                "--print-root",
            ]
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("relative path under runs/", result.stderr)

    def test_rejects_mismatched_incoming_wb_root(self) -> None:
        env = os.environ.copy()
        env["WB_ROOT"] = "/tmp"
        result = run(["--print-root"], env=env)
        self.assertEqual(1, result.returncode)
        self.assertIn("WB_ROOT mismatch", result.stderr)

    def test_requirements_hash_gate_blocks_stale_venv(self) -> None:
        hash_file = WB_ROOT / ".venv" / ".requirements-hash"
        original = hash_file.read_text(encoding="utf-8")
        try:
            hash_file.write_text("0" * 64, encoding="utf-8")
            result = run(["-m", "apps.workspace.cli.validate_root_layout"])
            self.assertEqual(1, result.returncode)
            self.assertIn("doctor --fix", result.stderr)
        finally:
            hash_file.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
