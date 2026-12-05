#!/usr/bin/env python3
"""Optional Workbench command adapter for the Public wb-repo skill.

All wb-repo behavior remains under skills/public/wb-repo. This module only gives the
repository command registry a cwd-independent way to start one local entry.
"""

from __future__ import annotations

from pathlib import Path
from datetime import datetime
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile

from apps.agent.host_execution import HostExecutionError, execute_request


ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = ROOT / "skills" / "public" / "wb-repo" / "scripts"
ENTRIES = {
    "repo": SCRIPT_DIR / "repo.py",
    "understand": SCRIPT_DIR / "understand.py",
    "model-stage": SCRIPT_DIR / "model_stage.py",
}


def _public_main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in ENTRIES:
        choices = ", ".join(sorted(ENTRIES))
        print(f"usage: wb_repo_adapter.py <{choices}> [args...]", file=sys.stderr)
        return 2
    entry, rest = args[0], args[1:]
    script = ENTRIES[entry]
    if not script.is_file():
        print(f"wb-repo entry missing: {script}", file=sys.stderr)
        return 2
    previous_argv = list(sys.argv)
    previous_path = list(sys.path)
    sys.path.insert(0, str(SCRIPT_DIR))
    sys.argv = [str(script), *rest]
    try:
        try:
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as exc:
            return int(exc.code or 0) if isinstance(exc.code, (int, type(None))) else 1
    finally:
        sys.argv = previous_argv
        sys.path[:] = previous_path
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not (
        os.environ.get("WB_MODEL_CALLER") == "headless"
        and args[:1] == ["repo"] and "health" in args
        and not any(item.split("=", 1)[0] in {
            "--host-result-file", "--dry-run", "--print-prompt", "--help", "-h"
        } for item in args)
    ):
        return _public_main(args)
    # Prepare and continuation must share the same prompt and output identity,
    # even when the runner spans multiple seconds (or crosses midnight).
    if not any(item.split("=", 1)[0] == "--prepared-at" for item in args):
        args.extend(["--prepared-at", datetime.now().astimezone().isoformat(timespec="seconds")])
    prepared_output = io.StringIO()
    with contextlib.redirect_stdout(prepared_output):
        code = _public_main(args)
    if code != 3:
        print(prepared_output.getvalue(), end="")
        return code
    try:
        prepared = json.loads(prepared_output.getvalue())
        request = {**prepared["execution_request"], "schema_version": "ModelExecutionRequest/v1"}
        execution = execute_request(request)
        if execution["status"] != "succeeded":
            print(json.dumps(execution, ensure_ascii=False))
            return 3
        with tempfile.TemporaryDirectory(prefix="sn-repo-health-") as temp:
            result_path, receipt_path = Path(temp) / "result.md", Path(temp) / "receipt.json"
            result_path.write_text(execution["output"], encoding="utf-8")
            receipt_path.write_text(json.dumps(execution["receipt"]), encoding="utf-8")
            return _public_main([
                *args, "--host-result-file", str(result_path),
                "--content-digest", request["content_digest"],
                "--host-executor", "headless", "--host-receipt-file", str(receipt_path),
            ])
    except (HostExecutionError, OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
