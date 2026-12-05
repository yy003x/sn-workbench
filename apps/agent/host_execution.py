"""One Workbench Host boundary for closed, noninteractive model requests.

Public owners do not import this module. A receipt is execution evidence, not
business success or authorization. The owner still validates and persists.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Mapping

from apps.agent import skill_execution
from apps.agent.agent_task import validate_model_execution_request
from apps.workspace.paths import WB_ROOT, agent_python_cmd


class HostExecutionError(RuntimeError):
    pass


def text_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def execute_request(
    request: dict,
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path = WB_ROOT,
    timeout: int | None = None,
) -> dict:
    request = validate_model_execution_request(request)
    values = dict(os.environ if env is None else env)
    source = request["source"]
    execution = skill_execution.resolve_for_caller(
        f"{source['skill']}.{source['stage']}", env=values
    )
    if execution.executor == skill_execution.EXECUTOR_HOST_AGENT:
        return {"status": "execution_required", "execution_request": request}
    deadline = timeout or execution.timeout_seconds or skill_execution.DEFAULT_MODEL_TIMEOUT_SECONDS
    # The child owns process-group termination. The outer deadline allows its
    # profile lookup and bounded termination to finish, and never retries.
    with tempfile.TemporaryDirectory(prefix="sn-model-host-") as temp:
        receipt_path = Path(temp) / "receipt.json"
        command = agent_python_cmd(
            "sn-model", "--receipt-file", str(receipt_path),
            "--timeout-seconds", str(deadline), "--no-fallback", "--no-recovery",
        )
        try:
            proc = subprocess.run(
                command, input=json.dumps(request, ensure_ascii=False),
                cwd=cwd, env=values, text=True, capture_output=True,
                timeout=deadline + 45, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HostExecutionError(
                f"headless invocation failed ({type(exc).__name__}); no replay; owner readback required"
            ) from exc
        if proc.returncode != 0:
            raise HostExecutionError(
                f"headless invocation failed (exit={proc.returncode}, "
                f"diagnostic={text_digest(proc.stderr)}); no replay"
            )
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HostExecutionError("headless execution receipt missing or invalid") from exc
        if not isinstance(receipt, dict) or any((
            receipt.get("schema_version") != "ModelExecutionReceipt/v1",
            receipt.get("executor") != "headless",
            receipt.get("runner") != "sn_cli",
            receipt.get("status") != "succeeded",
            receipt.get("request_digest") != request["content_digest"],
            receipt.get("result_digest") != text_digest(proc.stdout),
            receipt.get("source") != source,
            not receipt.get("profile"),
            not receipt.get("attempt_id"),
            not proc.stdout.strip(),
        )):
            raise HostExecutionError("headless execution receipt does not match request/result")
    return {"status": "succeeded", "output": proc.stdout, "receipt": receipt}
