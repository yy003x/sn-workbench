#!/usr/bin/env python3
"""Validate a portable wb-work progress receipt without modifying it."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TASK_RE = re.compile(r"^T[1-9][0-9]*$")


def _safe_relative(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts


def validate(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(payload, dict):
        return {"status": "fail", "errors": ["progress must be an object"]}
    if payload.get("schema_version") != "wb-work-progress/v1":
        errors.append("schema_version must be wb-work-progress/v1")
    digest = payload.get("plan_digest")
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        errors.append("plan_digest must be sha256:<64 lowercase hex>")
    overall = payload.get("status")
    if overall not in {"running", "success", "partial", "failed", "blocked"}:
        errors.append("status is invalid")
    tasks = payload.get("tasks")
    if not isinstance(tasks, list) or not tasks or not all(isinstance(item, dict) for item in tasks):
        errors.append("tasks must be a non-empty object array")
        tasks = []
    ids: list[str] = []
    for index, task in enumerate(tasks):
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not TASK_RE.fullmatch(task_id):
            errors.append(f"tasks[{index}].task_id is invalid")
        else:
            ids.append(task_id)
        status = task.get("status")
        if status not in {"pending", "running", "completed", "skipped", "failed", "blocked"}:
            errors.append(f"tasks[{index}].status is invalid")
        dependencies = task.get("dependencies")
        if not isinstance(dependencies, list) or not all(isinstance(item, str) for item in dependencies):
            errors.append(f"tasks[{index}].dependencies must be a string array")
        paths = task.get("changed_paths")
        if not isinstance(paths, list) or not all(_safe_relative(item) for item in paths):
            errors.append(f"tasks[{index}].changed_paths must stay inside target root")
        validation = task.get("validation")
        if not isinstance(validation, list) or not all(isinstance(item, dict) for item in validation):
            errors.append(f"tasks[{index}].validation must be an object array")
            validation = []
        for check_index, check in enumerate(validation):
            if not isinstance(check.get("command"), str) or not check["command"].strip():
                errors.append(f"tasks[{index}].validation[{check_index}].command is required")
            if check.get("status") not in {"pass", "fail", "not_run"}:
                errors.append(f"tasks[{index}].validation[{check_index}].status is invalid")
        blockers = task.get("blockers")
        if not isinstance(blockers, list) or not all(isinstance(item, str) for item in blockers):
            errors.append(f"tasks[{index}].blockers must be a string array")
            blockers = []
        if status == "completed" and (
            not validation or any(check.get("status") != "pass" for check in validation)
        ):
            errors.append(f"tasks[{index}] completed requires passing validation")
        if status == "skipped" and not isinstance(task.get("skip_evidence"), str):
            errors.append(f"tasks[{index}] skipped requires skip_evidence")
        if status in {"failed", "blocked"} and not blockers:
            errors.append(f"tasks[{index}] {status} requires blockers")
    if len(ids) != len(set(ids)):
        errors.append("task_id values must be unique")
    known = set(ids)
    status_by_id = {
        task.get("task_id"): task.get("status")
        for task in tasks
        if isinstance(task.get("task_id"), str)
    }
    for index, task in enumerate(tasks):
        dependencies = task.get("dependencies")
        if not isinstance(dependencies, list):
            continue
        unknown = sorted(set(dependencies) - known)
        if unknown:
            errors.append(f"tasks[{index}] has unknown dependencies: {', '.join(unknown)}")
        if task.get("status") in {"running", "completed", "skipped"}:
            incomplete = [
                item
                for item in dependencies
                if status_by_id.get(item) not in {"completed", "skipped"}
            ]
            if incomplete:
                errors.append(
                    f"tasks[{index}] started before dependencies completed: {', '.join(incomplete)}"
                )
    terminal_ok = all(task.get("status") in {"completed", "skipped"} for task in tasks)
    if overall == "success" and not terminal_ok:
        errors.append("success requires every task completed or skipped")
    return {
        "status": "pass" if not errors else "fail",
        "task_count": len(tasks),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Progress JSON path, or - for stdin")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read() if args.path == "-" else Path(args.path).read_text(encoding="utf-8")
        result = validate(json.loads(raw))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        result = {"status": "fail", "errors": [str(exc)]}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    elif result["status"] == "pass":
        print("PASS: wb-work progress")
    else:
        for error in result["errors"]:
            print(f"ERROR: {error}", file=sys.stderr)
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
