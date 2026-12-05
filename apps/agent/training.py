#!/usr/bin/env python3
"""Durable Workbench controller for learning refinement and owner changes."""

from __future__ import annotations

from apps.agent.stage_entry import business_entry

import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
from typing import Any, Callable
from zoneinfo import ZoneInfo

from apps.agent import portable_stages
from apps.agent import skill_scope
from apps.workspace import project_scope
from apps.agent.learning_config import load_target_registry
from apps.agent.learning_store import LearningCandidateStore, LearningStoreError
from apps.agent.validation_selector import build_commands, select_files
from apps.agent.training_owners import (
    OwnerExecutionError,
    execute_owner,
    knowledge_contract,
    owner_contract,
)
from apps.workspace.jsonio import read_json, write_json_atomic
from apps.workspace.config_store import load_skill_registry
from apps.workspace.execution_grant import (
    ExecutionGrantError, authorize_execution_intent_owner_from_ref, load_execution_intent,
)
from apps.workspace.paths import WB_ROOT, agent_python_cmd, display_path


TZ = ZoneInfo("Asia/Shanghai")
EVALUATOR = WB_ROOT / "skills" / "internal" / "sn-training" / "scripts" / "evaluate.py"
RUN_ROOT = WB_ROOT / "runs" / "global" / "wb-training"
OUTPUT_ROOT = WB_ROOT / "outputs" / "global" / "wb-training"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
OWNER_BY_TARGET = {
    "memory": "sn-memory",
    "rule": "sn-rules",
    "skill": "sn-create-skill",
    "code": "wb-work",
    "config": "wb-work",
    "knowledge": "sn-knowledge",
}


class TrainingAdapterError(ValueError):
    pass


class TrainingExecutionRequired(Exception):
    def __init__(self, request: dict) -> None:
        self.request = request
        super().__init__("execution_required")


def _now() -> datetime:
    return datetime.now(TZ).replace(microsecond=0)


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: object) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _file_digest(path: Path) -> str | None:
    if not path.is_file() or path.is_symlink():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def _assert_target_clean(refs: list[str]) -> None:
    for ref in refs:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "--", ref],
            cwd=WB_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise TrainingAdapterError(
                f"unable to inspect target Git state: {ref}: {proc.stderr.strip()}"
            )
        if proc.stdout.strip():
            raise TrainingAdapterError(
                f"target has pre-existing uncommitted changes: {ref}"
            )


def _evaluator() -> Any:
    spec = importlib.util.spec_from_file_location("wb_training_portable", EVALUATOR)
    if spec is None or spec.loader is None:
        raise TrainingAdapterError(f"unable to load sn-training evaluator: {EVALUATOR}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _binding(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "candidate_id": candidate["candidate_id"],
        "revision": candidate["revision"],
        "candidate_digest": candidate["candidate_digest"],
        "target_type": candidate["target"]["type"],
        "scope": candidate["scope"],
    }


def _run_id(candidate: dict[str, Any]) -> str:
    identity = f"{candidate['candidate_id']}:{candidate['revision']}:{candidate['candidate_digest']}"
    return f"tr-{candidate['candidate_id'][3:12]}-{hashlib.sha256(identity.encode()).hexdigest()[:12]}"


def _case_observation(
    *, outcome: str, runner: str, evidence_ref: str, evidence: object, returncode: int | None
) -> dict[str, Any]:
    return {
        "outcome": outcome,
        "runner": runner,
        "evidence_ref": evidence_ref,
        "evidence_digest": _digest(evidence),
        "returncode": returncode,
    }


def request_for_candidate(
    candidate: dict[str, Any], *, run_id: str, phase: str, observations: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for item in candidate["proposal"]["acceptance_cases"]:
        case_id = item["case_id"]
        if case_id not in observations:
            raise TrainingAdapterError(f"missing observation for case {case_id}")
        cases.append(
            {
                "case_id": case_id,
                "kind": item["kind"],
                "description": f"{item['objective']}；oracle: {item['oracle']}",
                "expected": "reject" if item["kind"] == "boundary" else "pass",
                "observation": observations[case_id],
            }
        )
    return {
        "schema_version": "TrainingRequest/v2",
        "run_id": run_id,
        "phase": phase,
        "candidate": _binding(candidate),
        "cases": cases,
    }


def _observe_validator(candidate: dict[str, Any]) -> tuple[str, int, dict[str, Any]]:
    try:
        LearningCandidateStore()._contract.validate(candidate)
        return "pass", 0, {"ok": True}
    except (OSError, ValueError) as exc:
        return "reject", 1, {"ok": False, "error": str(exc)}


def _preflight(candidate: dict[str, Any], *, run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    registry = load_target_registry()
    target_type = candidate["target"]["type"]
    rule = registry.targets.get(target_type)
    if rule is None or rule.execution_skill != OWNER_BY_TARGET.get(target_type):
        raise TrainingAdapterError(f"target owner registry mismatch for {target_type}")
    scope_kind = candidate["scope"]["kind"]
    if scope_kind not in rule.supported_scopes:
        raise TrainingAdapterError(f"target {target_type} does not support scope {scope_kind}")
    observations: dict[str, dict[str, Any]] = {}
    for case in candidate["proposal"]["acceptance_cases"]:
        if case["kind"] == "boundary":
            broken = json.loads(_canonical(candidate))
            broken["evidence"] = []
            outcome, returncode, evidence = _observe_validator(broken)
        else:
            outcome, returncode, evidence = _observe_validator(candidate)
        observations[case["case_id"]] = _case_observation(
            outcome=outcome,
            runner="candidate_validator",
            evidence_ref=f"training:{run_id}:pre:{case['case_id']}",
            evidence={**evidence, "case": case},
            returncode=returncode,
        )
    request = request_for_candidate(
        candidate, run_id=run_id, phase="pre_change", observations=observations
    )
    return request, _evaluator().evaluate(request)


def _safe_target(raw: str) -> Path:
    value = Path(raw)
    if value.is_absolute() or ".." in value.parts or not value.parts:
        raise TrainingAdapterError(f"target_ref must be repository-relative: {raw}")
    path = (WB_ROOT / value).resolve(strict=False)
    if path != WB_ROOT / value:
        raise TrainingAdapterError(f"target_ref must not traverse symlinks: {raw}")
    try:
        path.relative_to(WB_ROOT.resolve(strict=False))
    except ValueError as exc:
        raise TrainingAdapterError(f"target_ref escapes repository: {raw}") from exc
    if value.parts[0] in {".git", "runs", "outputs", "archives", "history"}:
        raise TrainingAdapterError(f"target_ref is not an owner-managed durable target: {raw}")
    return path


def _validate_target_surface(target_type: str, refs: list[str], project_ids: list[str]) -> None:
    registry = load_skill_registry()
    registry_root = registry.sources[0].parent.parent
    registration_refs = {source.relative_to(registry_root).as_posix() for source in registry.sources}
    generated_refs = {"skills/index.json", "apps/agent/conf/skill-routing.yaml"}
    for ref in refs:
        parts = Path(ref).parts
        if target_type == "memory":
            roots = [project_scope.get_project(pid).memory_root for pid in project_ids] if project_ids else [WB_ROOT / "memory"]
            allowed = any(WB_ROOT / ref == root / "preferences.md" for root in roots)
        elif target_type == "rule":
            roots = [project_scope.get_project(pid).rules_root for pid in project_ids] if project_ids else [WB_ROOT / "rules"]
            allowed = any((WB_ROOT / ref).is_relative_to(root) for root in roots)
        elif target_type == "skill":
            identities = skill_scope.load_identities(registry.sources[0], root=registry_root)
            allowed = any(
                (WB_ROOT / ref).is_relative_to(identity.source)
                and ((identity.project in project_ids) if project_ids else identity.scope in {"public", "workbench"})
                for identity in identities.values() if identity.enabled
            ) or ref in generated_refs or (
                ref in registration_refs and (
                    parts[:1] == ("configs",)
                    or (len(parts) == 3 and parts[1] == "confs" and parts[0] in project_ids)
                )
            )
        elif target_type == "knowledge":
            allowed = bool(project_ids) and parts[:2] in {
                (pid, "knowledge") for pid in project_ids
            }
        elif target_type in {"code", "config"}:
            if project_ids:
                allowed = any(parts[:2] in {("apps", pid), (pid, "apps"), (pid, "confs")} or ref == f"configs/projects/{pid}.yaml" for pid in project_ids)
            else:
                allowed = (parts[:1] == ("apps",) and parts[1:2] not in {(pid,) for pid in project_scope.project_ids()}) or (
                    parts[:1] in {("configs",), ("scripts",)} and parts[1:2] not in {("local",), ("projects",)}
                )
            if ref in registration_refs | generated_refs:
                allowed = False
        else:
            allowed = False
        if not allowed:
            raise TrainingAdapterError(f"target_ref is outside {target_type} owner surface: {ref}")


def validate_plan(value: object, candidate: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "schema_version", "candidate", "owner_skill", "project_id", "objective",
        "target_refs", "operations", "validation_cases", "rollback"
    }:
        raise TrainingAdapterError("plan fields do not match TargetChangePlan/v1")
    if value.get("schema_version") != "TargetChangePlan/v1":
        raise TrainingAdapterError("unsupported plan schema_version")
    if value.get("candidate") != _binding(candidate):
        raise TrainingAdapterError("plan candidate binding does not match")
    target_type = candidate["target"]["type"]
    expected_owner = OWNER_BY_TARGET[target_type]
    if value.get("owner_skill") != expected_owner:
        raise TrainingAdapterError(f"plan owner must be {expected_owner}")
    project_ids = candidate["scope"]["project_ids"]
    expected_project = project_ids[0] if candidate["scope"]["kind"] == "project" else "global"
    if value.get("project_id") != expected_project:
        raise TrainingAdapterError(f"plan project_id must be {expected_project}")
    if not isinstance(value.get("objective"), str) or not value["objective"].strip():
        raise TrainingAdapterError("plan objective is required")
    refs = value.get("target_refs")
    if not isinstance(refs, list) or not refs or refs != sorted(set(refs)):
        raise TrainingAdapterError("plan target_refs must be sorted, unique, and non-empty")
    for ref in refs:
        if not isinstance(ref, str):
            raise TrainingAdapterError("plan target_refs must be strings")
        _safe_target(ref)
    _validate_target_surface(target_type, refs, project_ids)
    operations = value.get("operations")
    if not isinstance(operations, list) or not operations or not all(
        isinstance(item, str) and item.strip() for item in operations
    ):
        raise TrainingAdapterError("plan operations must be non-empty strings")
    validation_cases = value.get("validation_cases")
    if not isinstance(validation_cases, list) or len(validation_cases) < 3:
        raise TrainingAdapterError("plan requires positive, boundary, and regression validation cases")
    ids: set[str] = set()
    kinds: set[str] = set()
    expected_cases = {
        item["case_id"]: item["kind"]
        for item in candidate["proposal"]["acceptance_cases"]
    }
    available_checks = _validation_commands(refs)
    for case in validation_cases:
        if not isinstance(case, dict) or set(case) != {
            "case_id", "kind", "description", "check_id", "expected_returncode"
        }:
            raise TrainingAdapterError("plan validation case fields are invalid")
        if case["case_id"] in ids:
            raise TrainingAdapterError("plan validation case ids must be unique")
        ids.add(case["case_id"])
        kinds.add(case["kind"])
        if expected_cases.get(case["case_id"]) != case["kind"]:
            raise TrainingAdapterError(
                "plan validation case id/kind must exactly match candidate acceptance cases"
            )
        if not isinstance(case["check_id"], str) or case["check_id"] not in available_checks:
            raise TrainingAdapterError("validation check_id is not selected by the Host")
        if type(case["expected_returncode"]) is not int or case["expected_returncode"] != 0:
            raise TrainingAdapterError("Host validation expected_returncode must be zero")
    if kinds != {"positive", "boundary", "regression"}:
        raise TrainingAdapterError("plan validation cases must cover all three kinds")
    if ids != set(expected_cases):
        raise TrainingAdapterError(
            "plan validation case ids must exactly match candidate acceptance cases"
        )
    rollback = value.get("rollback")
    if not isinstance(rollback, dict) or set(rollback) != {"strategy"} or rollback["strategy"] not in {
        "owner_restore", "restore_snapshot", "manual_owner_recovery"
    }:
        raise TrainingAdapterError("plan rollback strategy is invalid")
    return value


def _validation_commands(refs: list[str]) -> dict[str, tuple[str, ...]]:
    """Only canonical selector code constructs argv; model output selects IDs."""
    return {item.identifier: item.argv for item in build_commands(select_files(refs, root=WB_ROOT))}


@contextmanager
def _owner_execution_context(owner_skill: str):
    """Delegate the current opaque intent while an owner performs its mutation."""

    authorization_ref = os.environ.get("WB_EXECUTION_INTENT_REF", "").strip()
    if not authorization_ref:
        raise TrainingAdapterError("training write requires an execution intent")
    project_id = os.environ.get("WB_EXECUTION_PROJECT", "").strip()
    delegating_owner = os.environ.get("WB_EXECUTION_OWNER_SKILL", "").strip()
    if not project_id or delegating_owner != "sn-training":
        raise TrainingAdapterError(
            "training execution grant must identify sn-training as delegating owner"
        )
    authorize_execution_intent_owner_from_ref(
        authorization_ref,
        project_id=project_id,
        delegating_owner=delegating_owner,
        owner_skill=owner_skill,
    )
    keys = {
        "WB_EXECUTION_INTENT_REF": authorization_ref,
        "WB_EXECUTION_OWNER_SKILL": owner_skill,
        "WB_EXECUTION_WORKFLOW": "sn-training",
        "WB_EXECUTION_PROJECT": project_id,
    }
    previous = {key: os.environ.get(key) for key in keys}
    os.environ.update(keys)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _model_request(*, stage: str, prompt: str, effect: str, owner_skill: str = "sn-training") -> dict[str, Any]:
    from apps.agent.agent_task import render_model_execution_request
    # Target owner belongs in the frozen prompt/plan, not a fabricated Stage ID.
    del owner_skill
    request = render_model_execution_request(stage=f"sn-training.{stage}", prompt=prompt)
    if request["effects"]["class"] != effect:
        raise TrainingAdapterError("training request effects differ from its Stage contract")
    return request


def _parse_json_output(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TrainingAdapterError(f"owner model did not return one JSON object: {exc}") from exc
    if not isinstance(value, dict):
        raise TrainingAdapterError("owner model result must be a JSON object")
    return value


def _dispatch_model(request: dict[str, Any], *, receipts: list | None = None) -> dict[str, Any]:
    from apps.agent.host_execution import HostExecutionError, execute_request
    try:
        execution = execute_request(request, timeout=7200)
    except HostExecutionError as exc:
        raise TrainingAdapterError(str(exc)) from exc
    if execution["status"] == "execution_required":
        raise TrainingExecutionRequired(execution["execution_request"])
    if receipts is not None:
        receipts.append(execution["receipt"])
    return _parse_json_output(execution["output"])


def _plan_prompt(candidate: dict[str, Any]) -> str:
    return (
        "你是 sn-training 的只读规划阶段。读取当前仓库并为下列脱敏 LearningCandidate/v2 生成一个"
        " TargetChangePlan/v1 JSON。不要修改任何文件。历史 candidate 原文和 digest 不修改；"
        f"owner_skill 必须使用当前 owner {OWNER_BY_TARGET[candidate['target']['type']]}；"
        "target_refs 必须是排序去重的仓库相对路径；validation_cases 必须覆盖 positive、boundary、regression，"
        "validation_cases 使用 check_id 而非 command；check_id 只能取 Host validation selector 对 target_refs"
        "选出的 id（可运行 .bin/agent_python -m apps.agent.validation_selector select --file <target> --json 查看）。"
        "三个 case 必须对应真实验证目标，所有 selector 检查都会强制执行，expected_returncode 必须为 0。"
        "只输出一个 JSON object，不要 Markdown。\nCANDIDATE:\n" + _canonical(candidate)
    )


def _payload_prompt(candidate: dict[str, Any], plan: dict[str, Any]) -> str:
    return (
        "你是 sn-training 的只读 payload 阶段。不要修改任何文件。为下列 TargetChangePlan 生成 "
        "OwnerApplyPayload/v1 JSON：schema_version 必须是 OwnerApplyPayload/v1；contents 的 key 必须"
        "恰好等于 plan.target_refs，value 必须是将由目标 owner 写入的完整文件正文。"
        "code/config 不得输出说明性 Markdown。先按下方目标 owner contract 及其引用细化实际资产；"
        "knowledge 还必须提供 owner_plan:KnowledgeChangePlan/v1，使用显式 source identities 和相同 targets。"
        "只输出一个 JSON object。\n"
        f"OWNER CONTRACT:\n{owner_contract(plan['owner_skill'])}\n"
        f"PLAN:\n{_canonical(plan)}\nCANDIDATE:\n{_canonical(candidate)}"
    )


def validate_receipt(value: object, candidate: dict[str, Any], plan: dict[str, Any], before: dict[str, str | None]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) - {"native_receipt"} != {
        "schema_version", "candidate", "owner_skill", "status", "target_results", "summary", "errors"
    }:
        raise TrainingAdapterError("receipt fields do not match TargetExecutionReceipt/v1")
    if value.get("schema_version") != "TargetExecutionReceipt/v1":
        raise TrainingAdapterError("unsupported receipt schema_version")
    if value.get("candidate") != _binding(candidate) or value.get("owner_skill") != plan["owner_skill"]:
        raise TrainingAdapterError("receipt candidate or owner binding does not match")
    if value.get("status") != "success" or value.get("errors") != []:
        raise TrainingAdapterError("owner receipt is not successful")
    rows = value.get("target_results")
    if (
        not isinstance(rows, list)
        or len(rows) != len(plan["target_refs"])
        or {item.get("ref") for item in rows if isinstance(item, dict)}
        != set(plan["target_refs"])
    ):
        raise TrainingAdapterError("receipt target set does not match plan")
    changed = False
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "ref", "before_sha256", "after_sha256", "changed", "readback"
        }:
            raise TrainingAdapterError("receipt target result fields are invalid")
        ref = row["ref"]
        if row["before_sha256"] != before[ref]:
            raise TrainingAdapterError(f"receipt before hash mismatch: {ref}")
        current = _file_digest(_safe_target(ref))
        if row["after_sha256"] != current or row["readback"] is not True:
            raise TrainingAdapterError(f"receipt readback mismatch: {ref}")
        actual_changed = before[ref] != current
        if row["changed"] is not actual_changed:
            raise TrainingAdapterError(f"receipt changed flag mismatch: {ref}")
        changed = changed or actual_changed
    if not changed:
        raise TrainingAdapterError("owner receipt contains no material target change")
    if plan["owner_skill"] == "sn-knowledge":
        native = value.get("native_receipt")
        if knowledge_contract().validate_knowledge_receipt(native)["status"] != "pass":
            raise TrainingAdapterError("knowledge owner receipt is invalid")
        binding = {key: candidate[key] for key in ("candidate_id", "revision", "candidate_digest")}
        if native["candidate"] != binding or native["project_id"] != plan["project_id"] or native["target_results"] != rows:
            raise TrainingAdapterError("knowledge owner receipt binding differs")
        ref = Path(native["knowledge_result_ref"])
        path = (WB_ROOT / ref).resolve(strict=False)
        if ref.is_absolute() or ".." in ref.parts or not path.is_relative_to(WB_ROOT) or path != WB_ROOT / ref:
            raise TrainingAdapterError("knowledge result ref escapes repository")
        if _file_digest(path) != native["knowledge_result_digest"]:
            raise TrainingAdapterError("knowledge result readback digest differs")
        result = json.loads(path.read_text(encoding="utf-8"))
        if knowledge_contract().validate_result(result)["status"] != "pass":
            raise TrainingAdapterError("knowledge result contract failed")
    return value


def _run_post_cases(candidate: dict[str, Any], *, run_id: str, plan: dict[str, Any], run_root: Path,
                    commands: dict[str, tuple[str, ...]] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    observations: dict[str, dict[str, Any]] = {}
    commands = commands if commands is not None else _validation_commands(plan["target_refs"])
    if any(case.get("check_id") not in commands or "command" in case for case in plan["validation_cases"]):
        raise TrainingAdapterError("validation check_id is not selected by the Host")
    results = {}
    for check_id, command in commands.items():
        proc = subprocess.run(command, cwd=WB_ROOT, text=True, capture_output=True, check=False, timeout=1800)
        evidence = {"check_id": check_id, "command": list(command), "returncode": proc.returncode,
                    "stdout_digest": _digest(proc.stdout), "stderr_digest": _digest(proc.stderr)}
        results[check_id] = evidence
        write_json_atomic(run_root / "validation" / f"{check_id}.json", evidence)
    if any(item["returncode"] != 0 for item in results.values()):
        failed = [key for key, item in results.items() if item["returncode"] != 0]
        raise TrainingAdapterError(f"Host validation failed: {', '.join(failed)}")
    for case in plan["validation_cases"]:
        evidence = results[case["check_id"]]
        evidence_path = run_root / "validation" / f"{case['check_id']}.json"
        logical = "reject" if case["kind"] == "boundary" else "pass"
        outcome = logical if evidence["returncode"] == case["expected_returncode"] else (
            "pass" if logical == "reject" else "reject"
        )
        observations[case["case_id"]] = _case_observation(
            outcome=outcome, runner="command", evidence_ref=display_path(evidence_path),
            evidence=evidence, returncode=evidence["returncode"]
        )
    candidate_case_ids = {item["case_id"] for item in candidate["proposal"]["acceptance_cases"]}
    if set(observations) != candidate_case_ids:
        raise TrainingAdapterError("plan validation case ids must exactly match candidate acceptance cases")
    request = request_for_candidate(
        candidate, run_id=run_id, phase="post_change", observations=observations
    )
    return request, _evaluator().evaluate(request)


@business_entry("sn-training", "run")
def execute_candidate(
    value: str | Path,
    *,
    dry_run: bool = False,
    allow_write: bool = False,
    plan_value: dict[str, Any] | None = None,
    model_dispatch: Callable[[dict[str, Any]], dict[str, Any]] = _dispatch_model,
    store: LearningCandidateStore | None = None,
    run_root: Path = RUN_ROOT,
    output_root: Path = OUTPUT_ROOT,
) -> dict[str, Any]:
    execution_receipts: list[dict] = []
    if model_dispatch is _dispatch_model:
        def model_dispatch(request):
            return _dispatch_model(request, receipts=execution_receipts)
    if not dry_run:
        if not allow_write:
            raise TrainingAdapterError("training run requires --allow-write")
        parent = os.environ.get("WB_EXECUTION_INTENT_REF", "").strip()
        project = os.environ.get("WB_EXECUTION_PROJECT", "").strip()
        if not parent or os.environ.get("WB_EXECUTION_OWNER_SKILL") != "sn-training":
            raise TrainingAdapterError("training write requires an authorized execution intent")
        record = load_execution_intent(parent, project_id=project, include_record=True)
        if "sn-training" not in record["authorized_owners"]:
            raise TrainingAdapterError("execution intent does not authorize sn-training")
    candidate_store = store or LearningCandidateStore()
    candidate = candidate_store.show(value)
    if candidate["lifecycle"]["status"] not in {"ready_for_training", "blocked"}:
        raise TrainingAdapterError("candidate is not ready for training")
    # Every retry is a distinct immutable attempt; an in_training candidate must
    # be reconciled by its owner before another process can start it.
    run_id = _run_id(candidate) + ("" if dry_run else "-" + secrets.token_hex(4))
    current_run_root = Path(run_root) / run_id
    current_output_root = Path(output_root) / run_id
    pre_request, pre_evaluation = _preflight(candidate, run_id=run_id)
    if pre_evaluation["status"] != "pass":
        raise TrainingAdapterError("candidate pre-change evaluation did not pass")
    if plan_value is None:
        plan_value = model_dispatch(
            _model_request(stage="plan", prompt=_plan_prompt(candidate), effect="readonly")
        )
    plan = validate_plan(plan_value, candidate)
    commands = _validation_commands(plan["target_refs"])
    before = {ref: _file_digest(_safe_target(ref)) for ref in plan["target_refs"]}
    if dry_run:
        return {
            "schema_version": "TrainingResolution/v1", "run_id": run_id,
            "candidate": _binding(candidate), "status": "planned",
            "owner_skill": plan["owner_skill"], "plan": plan,
            "before": before, "errors": [], "persisted": False,
            "execution_receipts": execution_receipts,
        }

    _assert_target_clean(plan["target_refs"])

    write_json_atomic(current_run_root / "candidate.json", candidate)
    write_json_atomic(current_run_root / "pre-request.json", pre_request)
    write_json_atomic(current_run_root / "pre-evaluation.json", pre_evaluation)
    write_json_atomic(current_run_root / "plan.json", plan)
    write_json_atomic(current_run_root / "before.json", before)
    write_json_atomic(current_run_root / "model-execution-receipts.json", execution_receipts)
    payload = None
    if plan["owner_skill"] != "sn-memory":
        payload = model_dispatch(
            _model_request(
                stage="owner_payload",
                prompt=_payload_prompt(candidate, plan),
                effect="readonly",
                owner_skill=plan["owner_skill"],
            )
        )
    if payload is not None:
        write_json_atomic(current_run_root / "owner-payload.json", payload)
    write_json_atomic(current_run_root / "model-execution-receipts.json", execution_receipts)
    training_run_ref = f"runs/global/wb-training/{run_id}/run.json"
    candidate_store.bind_training(
        candidate["candidate_id"], revision=candidate["revision"],
        candidate_digest=candidate["candidate_digest"],
        training_run_ref=training_run_ref,
    )
    run_state = {
        "schema_version": "TrainingRun/v2", "run_id": run_id,
        "candidate": _binding(candidate), "status": "executing_owner",
        "owner_skill": plan["owner_skill"], "started_at": _now().isoformat(),
        "plan_ref": display_path(current_run_root / "plan.json"), "errors": [],
    }
    write_json_atomic(current_run_root / "run.json", run_state)
    try:
        with _owner_execution_context(plan["owner_skill"]):
            receipt_value = execute_owner(
                candidate=candidate_store.show(value),
                plan=plan,
                before=before,
                payload=payload,
                digest=_file_digest,
                dispatch=model_dispatch,
                request_builder=_model_request,
                verify=lambda result: validate_receipt(result, candidate, plan, before),
            )
        receipt = validate_receipt(receipt_value, candidate, plan, before)
        write_json_atomic(current_run_root / "model-execution-receipts.json", execution_receipts)
        write_json_atomic(current_run_root / "owner-receipt.json", receipt)
        post_request, post_evaluation = _run_post_cases(
            candidate, run_id=run_id, plan=plan, run_root=current_run_root, commands=commands
        )
        write_json_atomic(current_run_root / "post-request.json", post_request)
        write_json_atomic(current_run_root / "post-evaluation.json", post_evaluation)
        if post_evaluation["status"] != "pass":
            raise TrainingAdapterError(
                f"post-change evaluation is {post_evaluation['status']}"
            )
        resolution_ref = current_output_root / "resolution.json"
        resolution = {
            "schema_version": "TrainingResolution/v1", "run_id": run_id,
            "candidate": _binding(candidate), "status": "resolved",
            "owner_skill": plan["owner_skill"],
            "plan_ref": display_path(current_run_root / "plan.json"),
            "receipt_ref": display_path(current_run_root / "owner-receipt.json"),
            "pre_evaluation_ref": display_path(current_run_root / "pre-evaluation.json"),
            "post_evaluation_ref": display_path(current_run_root / "post-evaluation.json"),
            "resolved_at": _now().isoformat(), "errors": [],
        }
        write_json_atomic(resolution_ref, resolution)
        candidate_store.resolve(
            candidate["candidate_id"], revision=candidate["revision"],
            candidate_digest=candidate["candidate_digest"],
            resolution_ref=display_path(resolution_ref)
        )
        write_json_atomic(
            current_run_root / "run.json",
            {**run_state, "status": "resolved", "finished_at": _now().isoformat(),
             "resolution_ref": display_path(resolution_ref)},
        )
        return {**resolution, "persisted": True}
    except Exception as exc:
        write_json_atomic(current_run_root / "model-execution-receipts.json", execution_receipts)
        # A timeout/partial owner write is not permission to overwrite current
        # files. Preserve evidence and require canonical owner recovery/readback.
        resolution_path = current_output_root / "resolution.json"
        if resolution_path.exists() and candidate_store.show(value)["lifecycle"]["status"] != "resolved":
            failed_resolution = read_json(resolution_path, {})
            write_json_atomic(resolution_path, {**failed_resolution, "status": "blocked", "errors": [type(exc).__name__]})
        try:
            candidate_store.block(
                candidate["candidate_id"],
                revision=candidate["revision"],
                candidate_digest=candidate["candidate_digest"],
                reason=str(exc),
            )
        except (OSError, LearningStoreError, ValueError):
            pass
        write_json_atomic(
            current_run_root / "run.json",
            {**run_state, "status": "blocked", "finished_at": _now().isoformat(),
             "errors": [str(exc)]},
        )
        raise


def evaluate_candidate(value: str | Path, *, persist: bool = True) -> dict[str, Any]:
    """Deprecated read-only compatibility entry; never performs a target mutation."""
    try:
        candidate = LearningCandidateStore().show(value)
    except (OSError, ValueError) as exc:
        return {
            "schema_version": "TrainingEvaluation/v2",
            "status": "blocked",
            "evaluation_ref": None,
            "persisted": False,
            "errors": [f"legacy candidate is not accepted by sn-training v2: {exc}"],
        }
    run_id = _run_id(candidate)
    request, evaluation = _preflight(candidate, run_id=run_id)
    output = OUTPUT_ROOT / run_id / "pre-evaluation.json"
    if persist:
        write_json_atomic(output, evaluation)
    return {
        **evaluation,
        "evaluation_ref": display_path(output) if persist else None,
        "persisted": persist,
        "request_digest": _digest(request),
    }


def status_payload() -> dict[str, Any]:
    runs = []
    if RUN_ROOT.is_dir():
        for path in sorted(RUN_ROOT.glob("tr-*/run.json")):
            payload = read_json(path, {})
            if isinstance(payload, dict):
                runs.append({**payload, "run_ref": display_path(path)})
    return {
        "schema_version": "wb-training-status/v2", "ok": True,
        "run_root": display_path(RUN_ROOT), "output_root": display_path(OUTPUT_ROOT),
        "runs": runs, "errors": [],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    group = run.add_mutually_exclusive_group(required=True)
    group.add_argument("--candidate")
    group.add_argument("--file", dest="candidate")
    run.add_argument("--plan")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--allow-write", action="store_true")
    run.add_argument("--json", action="store_true")
    evaluate = sub.add_parser("evaluate", help="compatibility alias for run --dry-run")
    group = evaluate.add_mutually_exclusive_group(required=True)
    group.add_argument("--candidate")
    group.add_argument("--file", dest="candidate")
    evaluate.add_argument("--dry-run", action="store_true")
    evaluate.add_argument("--json", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        from apps.agent.stage_entry import enter_cli
        enter_cli("sn-training", args)
        if args.command == "status":
            payload = status_payload()
        else:
            plan = json.loads(Path(args.plan).read_text(encoding="utf-8")) if getattr(args, "plan", None) else None
            payload = execute_candidate(
                args.candidate,
                dry_run=args.dry_run or args.command == "evaluate",
                allow_write=getattr(args, "allow_write", False),
                plan_value=plan,
            )
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") in {None, "resolved", "planned"} else 1
    except TrainingExecutionRequired as exc:
        print(json.dumps({"status": "execution_required", "execution_request": exc.request}, ensure_ascii=False))
        return 3
    except (OSError, json.JSONDecodeError, LearningStoreError, TrainingAdapterError, OwnerExecutionError, ExecutionGrantError, subprocess.TimeoutExpired) as exc:
        print(f"sn-training: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
