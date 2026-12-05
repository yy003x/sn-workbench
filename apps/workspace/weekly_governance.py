#!/usr/bin/env python3
"""Coordinate the two-phase Workbench weekly governance workflow."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, time, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
from zoneinfo import ZoneInfo

from apps.workspace import project_scope
from apps.workspace.jsonio import read_json, write_json_atomic
from apps.workspace.execution_grant import authorize_execution_intent_owner_from_ref
from apps.workspace.paths import WB_ROOT, agent_python_cmd, display_path
from apps.workspace.workspace_paths import resolve_workspace_dir


TZ = ZoneInfo("Asia/Shanghai")
RESULT_SCHEMA = "wb-weekly-governance-result/v1"
BUNDLE_SCHEMA = "WeeklyEvidenceBundle/v1"
SESSION_INDEX_SCHEMA = "SessionDigestIndex/v1"
PHASES = {"repo-data", "learning"}


class WeeklyGovernanceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Cycle:
    cycle_id: str
    start: datetime
    end: datetime


def _parse_at(value: str | None) -> datetime:
    value = value or os.environ.get("WB_SCHEDULED_AT")
    if not value:
        return datetime.now(TZ).replace(microsecond=0)
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.astimezone(TZ).replace(microsecond=0)


def cycle_for(at: datetime) -> Cycle:
    local = at.astimezone(TZ)
    # 周六 repo-data 与次日周日 learning 共享一个 [上周日, 本周日) 周期，
    # 因而周日学习能够覆盖周六治理本身产生的证据。
    days_until_sunday = (6 - local.weekday()) % 7
    end_date = local.date() + timedelta(days=days_until_sunday)
    end = datetime.combine(end_date, time.min, tzinfo=TZ)
    start = end - timedelta(days=7)
    return Cycle(
        cycle_id=f"{start.date().isoformat()}--{end.date().isoformat()}",
        start=start,
        end=end,
    )


def _digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _command(
    argv: list[str],
    *,
    timeout: int = 7200,
    allowed_codes: set[int] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    proc = subprocess.run(
        argv,
        cwd=WB_ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=timeout,
        env={**os.environ, **(env or {})},
    )
    allowed = allowed_codes or {0}
    stdout = proc.stdout.strip()
    payload: Any = None
    if stdout:
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError:
            payload = None
    result = {
        "argv": argv,
        "returncode": proc.returncode,
        "ok": proc.returncode in allowed,
        "payload": payload,
        "stdout": stdout if payload is None else None,
        "stderr": proc.stderr.strip()[:4000],
    }
    return result


def _owner_env(owner_skill: str) -> dict[str, str]:
    """Authorize one declared workflow child and return its opaque grant env."""

    authorization_ref = os.environ.get("WB_EXECUTION_INTENT_REF", "").strip()
    if not authorization_ref:
        return {}
    project_id = os.environ.get("WB_EXECUTION_PROJECT", "").strip()
    workflow_owner = os.environ.get("WB_EXECUTION_OWNER_SKILL", "").strip()
    if project_id != "global" or workflow_owner != "wb-weekly-governance":
        raise WeeklyGovernanceError(
            "scheduled workflow execution grant must be global and owned by wb-weekly-governance"
        )
    authorize_execution_intent_owner_from_ref(
        authorization_ref,
        project_id=project_id,
        delegating_owner=workflow_owner,
        owner_skill=owner_skill,
    )
    return {
        "WB_EXECUTION_INTENT_REF": authorization_ref,
        "WB_EXECUTION_OWNER_SKILL": owner_skill,
        "WB_EXECUTION_WORKFLOW": "wb-weekly-governance",
        "WB_EXECUTION_PROJECT": project_id,
    }


def _phase_root(cycle: Cycle, phase: str, *, ensure: bool) -> Path:
    return resolve_workspace_dir(
        "wb-weekly-governance",
        bucket="repo_outputs_owner",
        leaf=f"{cycle.cycle_id}/{phase}",
        ensure=ensure,
    ).path


def _repo_data_result_path(cycle: Cycle) -> Path:
    return _phase_root(cycle, "repo-data", ensure=False) / "result.json"


def _health_request(
    output: Path, *, project_ids: list[str], prepared_at: datetime
) -> list[str]:
    covered = ", ".join(project_ids) if project_ids else "无"
    return agent_python_cmd(
        "wb-repo",
        "--project",
        "workbench",
        "health",
        "--repo",
        str(WB_ROOT),
        "--output",
        str(output),
        "--prepared-at",
        prepared_at.isoformat(),
        "--extra",
        (
            "本次是统一周治理扫描。除平台根外，显式覆盖以下已登记项目域："
            f"{covered}。按项目分别指出高信号风险，但不要为每个项目重复整仓结论。"
        ),
        "--json",
    )


def _run_repo_health(
    output: Path,
    *,
    project_ids: list[str],
    prepared_at: datetime,
    dry_run: bool,
) -> dict[str, Any]:
    command = _health_request(
        output, project_ids=project_ids, prepared_at=prepared_at
    )
    owner_env = _owner_env("wb-repo")
    if dry_run:
        return _command([*command, "--dry-run"], env=owner_env)
    return _command(command, timeout=7200, env=owner_env)


def _reusable_repository_health(
    cycle: Cycle,
    *,
    root: Path,
    output: Path,
    project_ids: list[str],
    at: datetime,
) -> list[dict[str, Any]] | None:
    bundle = read_json(root / "bundle.json", {})
    if not isinstance(bundle, dict) or bundle.get("schema_version") != BUNDLE_SCHEMA:
        return None
    expected = dict(bundle)
    digest = str(expected.pop("bundle_digest", ""))
    if digest != _digest(expected):
        return None
    if (
        bundle.get("cycle_id") != cycle.cycle_id
        or bundle.get("generated_at") != at.isoformat()
        or bundle.get("window")
        != {"start": cycle.start.isoformat(), "end": cycle.end.isoformat()}
    ):
        return None
    entries = bundle.get("repository_health")
    if not isinstance(entries, list) or len(entries) != 1:
        return None
    entry = entries[0]
    if not isinstance(entry, dict):
        return None
    result = entry.get("result")
    if not isinstance(result, dict) or result.get("ok") is not True:
        return None
    if "stage" in result or "completed" in result:
        # Read historical bundles without rewriting their digest or shape.
        if result.get("stage") != "complete":
            return None
        completed = result.get("completed")
    else:
        # The Host adapter now returns one ordinary owner command result.
        if result.get("returncode") != 0:
            return None
        completed = result
    payload = completed.get("payload") if isinstance(completed, dict) else None
    if (
        entry.get("project_id") != "workbench"
        or entry.get("covered_projects") != project_ids
        or not isinstance(completed, dict)
        or completed.get("ok") is not True
        or completed.get("returncode", 0) != 0
        or not isinstance(payload, dict)
        or payload.get("status") != "success"
        or payload.get("output") != str(output)
        or not output.is_file()
    ):
        return None
    return [{**entry, "reused": True}]


def _repo_data_phase(cycle: Cycle, *, at: datetime, dry_run: bool) -> dict[str, Any]:
    root = _phase_root(cycle, "repo-data", ensure=not dry_run)
    previous = read_json(root / "result.json", {}) if root.exists() else {}
    if not dry_run and isinstance(previous, dict) and previous.get("status") == "success":
        return {**previous, "reused": True}

    project_ids = project_scope.project_ids()
    output = root / "repository-health" / "workbench.md"
    health = (
        _reusable_repository_health(
            cycle,
            root=root,
            output=output,
            project_ids=project_ids,
            at=at,
        )
        if not dry_run
        else None
    )
    if health is None:
        health = [
            {
                "project_id": "workbench",
                "covered_projects": project_ids,
                "result": _run_repo_health(
                    output,
                    project_ids=project_ids,
                    prepared_at=at,
                    dry_run=dry_run,
                ),
                "reused": False,
            }
        ]
    lifecycle_command = agent_python_cmd(
        "sn-lifecycle",
        "scan" if dry_run else "run",
        *(["--no-persist"] if dry_run else ["--scheduled"]),
        "--at",
        at.isoformat(),
        "--json",
    )
    lifecycle = _command(lifecycle_command, env=_owner_env("sn-lifecycle"))
    errors = [
        f"wb-repo:{item['project_id']}"
        for item in health
        if not item["result"].get("ok")
    ]
    if not lifecycle["ok"]:
        errors.append("sn-lifecycle")
    bundle = {
        "schema_version": BUNDLE_SCHEMA,
        "cycle_id": cycle.cycle_id,
        "window": {"start": cycle.start.isoformat(), "end": cycle.end.isoformat()},
        "generated_at": at.isoformat(),
        "repository_health": health,
        "lifecycle": lifecycle,
        "errors": errors,
    }
    bundle["bundle_digest"] = _digest(bundle)
    result = {
        "schema_version": RESULT_SCHEMA,
        "phase": "repo-data",
        "cycle_id": cycle.cycle_id,
        "status": "dry-run" if dry_run and not errors else "success" if not errors else "failed",
        "window": bundle["window"],
        "bundle_digest": bundle["bundle_digest"],
        "artifacts": ([] if dry_run else [display_path(root / "bundle.json")]),
        "errors": errors,
        "reused": False,
    }
    if not dry_run:
        write_json_atomic(root / "bundle.json", bundle)
        write_json_atomic(root / "result.json", result)
    return result


def _require_repo_bundle(cycle: Cycle) -> dict[str, Any]:
    path = _repo_data_result_path(cycle)
    result = read_json(path, {})
    if not isinstance(result, dict) or result.get("status") != "success":
        raise WeeklyGovernanceError(
            f"repo-data phase is not successful for cycle {cycle.cycle_id}"
        )
    bundle = read_json(path.parent / "bundle.json", {})
    if not isinstance(bundle, dict) or bundle.get("schema_version") != BUNDLE_SCHEMA:
        raise WeeklyGovernanceError("repo-data bundle is missing or invalid")
    expected = dict(bundle)
    digest = str(expected.pop("bundle_digest", ""))
    if digest != _digest(expected):
        raise WeeklyGovernanceError("repo-data bundle digest mismatch")
    if result.get("bundle_digest") != digest:
        raise WeeklyGovernanceError("repo-data result and bundle digest mismatch")
    return bundle


def _learning_phase(cycle: Cycle, *, at: datetime, dry_run: bool) -> dict[str, Any]:
    if not dry_run:
        _require_repo_bundle(cycle)
    root = _phase_root(cycle, "learning", ensure=not dry_run)
    if not dry_run:
        previous = read_json(root / "result.json", {}) if root.exists() else {}
        if isinstance(previous, dict) and previous.get("status") == "success":
            return {**previous, "reused": True}

    input_path = (
        WB_ROOT
        / "runs"
        / "global"
        / "sn-finalize"
        / "session-digests"
        / f"{cycle.cycle_id}.json"
    )
    lifecycle_report = _repo_data_result_path(cycle).parent / "bundle.json"
    skipped = {
        "ok": False,
        "skipped": True,
        "returncode": None,
        "payload": None,
        "stdout": None,
        "stderr": "blocked by earlier weekly-learning stage",
        "argv": [],
    }
    with tempfile.TemporaryDirectory(prefix="wb-weekly-session-index-") as temp:
        effective_input_path = Path(temp) / "session-digests.json" if dry_run else input_path
        session = _command(
            agent_python_cmd(
                "sn-finalize",
                "session-digests",
                "--cycle-id",
                cycle.cycle_id,
                "--from",
                cycle.start.isoformat(),
                "--to",
                cycle.end.isoformat(),
                "--output",
                str(input_path),
                *(
                    []
                    if dry_run
                    else ["--write", "--archive", "--confirm", "ARCHIVE"]
                ),
            ),
            env=_owner_env("sn-finalize"),
        )
        raw_session_payload = session.get("payload")
        if not isinstance(raw_session_payload, dict):
            session_payload = {
                "schema_version": SESSION_INDEX_SCHEMA,
                "cycle_id": cycle.cycle_id,
                "window": {"start": cycle.start.isoformat(), "end": cycle.end.isoformat()},
                "entries": [],
                "archive_receipts": [],
                "errors": ["sn-finalize session export did not return JSON"],
            }
        else:
            session_payload = {
                key: raw_session_payload[key]
                for key in (
                    "schema_version", "cycle_id", "window", "entries",
                    "archive_receipts", "errors"
                )
                if key in raw_session_payload
            }
        session_ok = bool(session["ok"]) and not session_payload.get("errors")
        if dry_run:
            write_json_atomic(effective_input_path, session_payload)
        memory = (
            _command(
                agent_python_cmd(
                    "sn-memory",
                    "sync-index",
                    "--input",
                    str(effective_input_path),
                    *([] if dry_run else ["--allow-write"]),
                    "--json",
                ),
                env=_owner_env("sn-memory"),
            )
            if session_ok
            else dict(skipped)
        )
        learning = (
            _command(
                agent_python_cmd(
                    "sn-learning",
                    "review",
                    "--mode",
                    "scheduled",
                    "--days",
                    "7",
                    "--at",
                    cycle.end.isoformat(),
                    "--session-index",
                    str(effective_input_path),
                    "--lifecycle-report",
                    str(lifecycle_report),
                    *([] if dry_run else ["--write-candidates"]),
                    "--json",
                ),
                allowed_codes={0, 3},
                env=_owner_env("sn-learning"),
            )
            if session_ok and memory["ok"]
            else dict(skipped)
        )
    candidate_listing = (
        _command(
            agent_python_cmd("sn-learning", "candidate", "list", "--json"),
            env=_owner_env("sn-learning"),
        )
        if session_ok and memory["ok"] and learning["ok"]
        else dict(skipped)
    )
    training: list[dict[str, Any]] = []
    listing_payload = candidate_listing.get("payload")
    listed_candidates = (
        listing_payload.get("candidates", [])
        if isinstance(listing_payload, dict)
        else []
    )
    retryable = {"ready_for_training", "blocked", "in_training"}
    for candidate in listed_candidates:
        if not isinstance(candidate, dict):
            continue
        if candidate.get("lifecycle") not in retryable:
            continue
        if candidate.get("cycle_id") != cycle.cycle_id:
            continue
        candidate_path = WB_ROOT / str(candidate.get("path") or "")
        command = agent_python_cmd(
            "sn-training",
            "run",
            "--file",
            str(candidate_path),
            *(["--dry-run"] if dry_run else ["--allow-write"]),
            "--json",
        )
        attempt = _command(command, env=_owner_env("sn-training"))
        training.append(
            attempt.get("payload")
            if isinstance(attempt.get("payload"), dict)
            else {
                "candidate": display_path(candidate_path),
                "status": "blocked",
                "errors": [attempt.get("stderr") or "sn-training returned no JSON"],
            }
        )
    errors = list(session_payload.get("errors") or [])
    if not session["ok"]:
        errors.append("sn-finalize-session-digests")
    if not memory["ok"]:
        errors.append("sn-memory-index")
    if not learning["ok"]:
        errors.append("sn-learning-review")
    if not candidate_listing["ok"]:
        errors.append("sn-learning-candidate-list")
    errors.extend(
        f"sn-training:{item.get('candidate_id') or item.get('candidate')}:{item.get('status')}"
        for item in training
        if item.get("status") not in {"resolved", "planned"}
    )
    result = {
        "schema_version": RESULT_SCHEMA,
        "phase": "learning",
        "cycle_id": cycle.cycle_id,
        "status": "dry-run" if dry_run and not errors else "success" if not errors else "failed",
        "window": session_payload["window"],
        "session_digest_count": len(session_payload.get("entries") or []),
        "session": session,
        "memory": memory,
        "learning": learning,
        "training": training,
        "artifacts": ([] if dry_run else [display_path(input_path)]),
        "errors": errors,
        "reused": False,
    }
    if not dry_run:
        write_json_atomic(root / "result.json", result)
    return result


def status_payload() -> dict[str, Any]:
    root = resolve_workspace_dir(
        "wb-weekly-governance", bucket="repo_outputs_owner", ensure=False
    ).path
    cycles: list[dict[str, Any]] = []
    if root.is_dir():
        for cycle_root in sorted(root.iterdir(), reverse=True):
            if not cycle_root.is_dir():
                continue
            cycles.append(
                {
                    "cycle_id": cycle_root.name,
                    "repo_data": read_json(cycle_root / "repo-data" / "result.json", None),
                    "learning": read_json(cycle_root / "learning" / "result.json", None),
                }
            )
    return {
        "schema_version": "wb-weekly-governance-status/v1",
        "ok": True,
        "output_root": display_path(root),
        "cycles": cycles[:12],
        "errors": [],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--phase", choices=sorted(PHASES), required=True)
    run.add_argument("--at")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--json", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        if args.command == "status":
            payload = status_payload()
        else:
            at = _parse_at(args.at)
            cycle = cycle_for(at)
            payload = (
                _repo_data_phase(cycle, at=at, dry_run=args.dry_run)
                if args.phase == "repo-data"
                else _learning_phase(cycle, at=at, dry_run=args.dry_run)
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") in {None, "success", "dry-run"} else 1
    except (OSError, ValueError, WeeklyGovernanceError, subprocess.TimeoutExpired) as exc:
        print(f"wb-weekly-governance: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
