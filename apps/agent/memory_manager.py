#!/usr/bin/env python3
"""Workbench project/scope adapter for the portable sn-memory manager."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from apps.agent.learning_store import LearningCandidateStore
from apps.workspace import project_scope
from apps.workspace.execution_grant import ExecutionGrantError, owner_write_grant
from apps.workspace.paths import WB_ROOT, display_path


SKILL_SCRIPT = WB_ROOT / "skills" / "internal" / "sn-memory" / "scripts" / "memory.py"


class MemoryManagerError(ValueError):
    pass


def _portable() -> Any:
    spec = importlib.util.spec_from_file_location("wb_memory_portable", SKILL_SCRIPT)
    if spec is None or spec.loader is None:
        raise MemoryManagerError(f"unable to load sn-memory manager: {SKILL_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def memory_root(project_id: str | None) -> Path:
    return (
        project_scope.get_project(project_id).memory_root
        if project_id
        else (WB_ROOT / "memory").resolve(strict=False)
    )


def _source_digest(payload: object) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _candidate_request(candidate: dict[str, Any]) -> dict[str, Any]:
    if candidate["target"]["type"] != "memory":
        raise MemoryManagerError("sn-memory only accepts memory-target candidates")
    if candidate["lifecycle"]["status"] != "in_training":
        raise MemoryManagerError("memory candidate must be frozen by sn-training")
    kind = (
        "preference"
        if set(candidate["signals"]) & {"stable_preference", "explicit_request"}
        else "method"
    )
    return {
        "schema_version": "wb-memory-request/v1",
        "operation": "upsert_memory",
        "entry": {
            "entry_id": candidate["candidate_id"],
            "kind": kind,
            "title": candidate["topic_key"],
            "summary": candidate["proposal"]["desired_behavior"],
            "scope": candidate["scope"],
            "evidence_refs": sorted({item["ref"] for item in candidate["evidence"]}),
            "source_digest": candidate["candidate_digest"],
            "currentness": "current",
        },
    }


def _git_clean_target(path: Path) -> None:
    if not path.exists():
        return
    try:
        relative = path.resolve(strict=False).relative_to(WB_ROOT.resolve(strict=False))
    except ValueError as exc:
        raise MemoryManagerError("memory target is outside Workbench root") from exc
    proc = subprocess.run(
        ["git", "status", "--porcelain=v1", "--", relative.as_posix()],
        cwd=WB_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise MemoryManagerError(f"unable to inspect memory Git state: {proc.stderr.strip()}")
    if proc.stdout.strip():
        raise MemoryManagerError(f"memory target has pre-existing uncommitted changes: {relative.as_posix()}")


def _apply_request(
    request: dict[str, Any],
    *,
    project_id: str | None,
    allow_write: bool,
    expected_preview_sha256: str | None = None,
) -> dict[str, Any]:
    portable = _portable()
    root = memory_root(project_id)
    preview, _, target = portable.build_preview(root, request)
    if request["operation"] == "upsert_memory":
        _git_clean_target(target)
    if not allow_write:
        return {
            **preview,
            "status": "preview",
            "target_ref": display_path(target),
            "validation_ref": None,
        }
    if expected_preview_sha256 is not None and expected_preview_sha256 != preview["preview_sha256"]:
        raise MemoryManagerError("expected preview hash does not match current request and target")
    with owner_write_grant(
        owner_skill="sn-memory", project_id=project_id or "global", workflow="sn-memory",
        actions=[request["operation"]], targets=[display_path(target)],
        preview={"request": request, "preview": preview},
    ) as grant_receipt:
        receipt = portable.apply(
            root, request, expected_preview_sha256=expected_preview_sha256 or preview["preview_sha256"],
            allow_write=True,
        )
        grant_receipt.update({"status": "success", "owner_receipt": receipt})
    return {
        **receipt,
        "target_ref": display_path(target),
        "validation_ref": display_path(target),
    }


@business_entry("sn-memory", "apply-candidate")
def apply_candidate(
    candidate: str | Path, *, project_id: str | None, allow_write: bool
) -> dict[str, Any]:
    document = LearningCandidateStore().show(candidate)
    scope = document["scope"]
    if scope["kind"] == "repo" and project_id:
        raise MemoryManagerError("repo memory candidate must not select a project")
    if scope["kind"] == "project" and project_id != scope["project_ids"][0]:
        raise MemoryManagerError("memory candidate project does not match --project")
    if scope["kind"] == "multi_project" and project_id not in scope["project_ids"]:
        raise MemoryManagerError("multi-project memory candidate requires one matching --project")
    return _apply_request(
        _candidate_request(document), project_id=project_id, allow_write=allow_write
    )


@business_entry("sn-memory", "apply-request")
def apply_request(
    input_path: str | Path,
    *,
    project_id: str | None,
    allow_write: bool,
    expected_preview_sha256: str | None,
) -> dict[str, Any]:
    request = json.loads(Path(input_path).read_text(encoding="utf-8"))
    return _apply_request(
        request,
        project_id=project_id,
        allow_write=allow_write,
        expected_preview_sha256=expected_preview_sha256,
    )


@business_entry("sn-memory", "sync-index")
def sync_index(input_path: str | Path, *, project_id: str | None, allow_write: bool) -> dict[str, Any]:
    payload = json.loads(Path(input_path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {
        "schema_version", "cycle_id", "window", "entries", "archive_receipts", "errors"
    }:
        raise MemoryManagerError("session index input must be SessionDigestIndex/v1")
    if payload.get("schema_version") != "SessionDigestIndex/v1":
        raise MemoryManagerError("unsupported session index schema_version")
    if payload.get("errors"):
        raise MemoryManagerError("session index contains unresolved source/archive errors")
    receipts = payload.get("archive_receipts")
    if not isinstance(receipts, list) or any(
        not isinstance(row, dict) or row.get("status") != "success"
        or row.get("returncode") != 0 or row.get("readback") is not True
        for row in receipts
    ):
        raise MemoryManagerError("session index contains failed archive receipts")
    entries = payload.get("entries")
    request = {
        "schema_version": "wb-memory-request/v1",
        "operation": "sync_session_index",
        "entries": entries,
    }
    return _apply_request(request, project_id=project_id, allow_write=allow_write)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", default="")
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    candidate = sub.add_parser("apply-candidate")
    group = candidate.add_mutually_exclusive_group(required=True)
    group.add_argument("--candidate")
    group.add_argument("--file", dest="candidate")
    candidate.add_argument("--allow-write", action="store_true")
    candidate.add_argument("--json", action="store_true")
    request = sub.add_parser("apply-request")
    request.add_argument("--input", required=True)
    request.add_argument("--expected-preview-sha256")
    request.add_argument("--allow-write", action="store_true")
    request.add_argument("--json", action="store_true")
    index = sub.add_parser("sync-index")
    index.add_argument("--input", required=True)
    index.add_argument("--allow-write", action="store_true")
    index.add_argument("--json", action="store_true")
    search = sub.add_parser("search")
    search.add_argument("--query", required=True)
    search.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        from apps.agent.stage_entry import enter_cli
        enter_cli("sn-memory", args)
        project_id = args.project or None
        portable = _portable()
        if args.command == "status":
            payload = portable.status(memory_root(project_id))
        elif args.command == "search":
            payload = portable.search(memory_root(project_id), args.query)
        elif args.command == "apply-candidate":
            payload = apply_candidate(
                args.candidate, project_id=project_id, allow_write=args.allow_write
            )
        elif args.command == "apply-request":
            if args.allow_write and not args.expected_preview_sha256:
                raise MemoryManagerError("apply-request write requires --expected-preview-sha256")
            payload = apply_request(
                args.input,
                project_id=project_id,
                allow_write=args.allow_write,
                expected_preview_sha256=args.expected_preview_sha256,
            )
        else:
            payload = sync_index(
                args.input, project_id=project_id, allow_write=args.allow_write
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("ok", True) and payload.get("status") not in {"blocked", "failed"} else 1
    except (OSError, ValueError) as exc:
        print(f"sn-memory: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
