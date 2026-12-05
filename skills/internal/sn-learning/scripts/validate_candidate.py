#!/usr/bin/env python3
"""Validate a portable LearningCandidate/v2 and its evidence gate."""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "learning-candidate.schema.json"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ID_RE = re.compile(r"^lc-[0-9]{8}-[0-9a-f]{8,16}$")
TOPIC_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ABSOLUTE_RE = re.compile(r"^(?:/|~|[A-Za-z]:[\\/])")
SIGNALS = {
    "repeated_friction", "validated_success", "stable_method",
    "stable_preference", "explicit_request", "routing_mismatch",
}
SEMANTIC_CLASSES = {
    "preference", "method", "failure_prevention", "routing",
    "domain_knowledge", "tooling", "governance",
}
TARGETS = {"memory", "rule", "skill", "code", "config", "knowledge"}
GATE_REQUIREMENTS = {
    "repeated_friction": (2, "corroborated"),
    "validated_success": (2, "validated"),
    "stable_method": (2, "corroborated"),
    "stable_preference": (1, "user_confirmed"),
    "explicit_request": (1, "user_confirmed"),
    "routing_mismatch": (2, "corroborated"),
}
QUALIFYING = {
    "corroborated": {"corroborated", "validated"},
    "validated": {"validated"},
    "user_confirmed": {"user_confirmed"},
}
TOP_FIELDS = {
    "schema_version", "candidate_id", "topic_key", "revision",
    "candidate_digest", "cycle_id", "semantic_class", "scope", "target",
    "signals", "evidence", "gate", "proposal", "safety", "lifecycle",
}


class ContractError(ValueError):
    pass


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def candidate_digest(payload: dict[str, Any]) -> str:
    material = {
        key: value
        for key, value in payload.items()
        if key not in {"candidate_digest", "lifecycle"}
    }
    return "sha256:" + hashlib.sha256(_canonical(material)).hexdigest()


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{path} must be an object")
    return value


def _shape(value: Any, path: str, *, required: set[str], optional: set[str] | None = None) -> dict[str, Any]:
    item = _object(value, path)
    optional = optional or set()
    missing = sorted(required - set(item))
    unknown = sorted(set(item) - required - optional)
    if missing:
        raise ContractError(f"{path} missing key(s): {', '.join(missing)}")
    if unknown:
        raise ContractError(f"{path} has unknown key(s): {', '.join(unknown)}")
    return item


def _text(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ContractError(f"{path} must be a non-empty string")
    return value


def _strings(value: Any, path: str, *, nonempty: bool = False) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ContractError(f"{path} must be a string array")
    if nonempty and not value:
        raise ContractError(f"{path} must not be empty")
    if len(value) != len(set(value)):
        raise ContractError(f"{path} must be unique")
    return value


def _logical_ref(value: Any, path: str) -> str:
    result = _text(value, path)
    if ABSOLUTE_RE.match(result) or "\\" in result or ".." in Path(result).parts:
        raise ContractError(f"{path} must be a portable logical reference")
    return result


def _digest(value: Any, path: str) -> str:
    result = _text(value, path)
    if not DIGEST_RE.fullmatch(result):
        raise ContractError(f"{path} must be a lowercase sha256 digest")
    return result


def _timestamp(value: Any, path: str) -> datetime:
    result = _text(value, path)
    try:
        parsed = datetime.fromisoformat(result.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError(f"{path} must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ContractError(f"{path} must include timezone")
    return parsed


def validate(payload: Any) -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if schema.get("$id") != "LearningCandidate/v2":
        raise ContractError("bundled schema identity is invalid")
    top = _shape(payload, "$", required=TOP_FIELDS)
    if top["schema_version"] != "LearningCandidate/v2":
        raise ContractError("$.schema_version must equal LearningCandidate/v2")
    if not ID_RE.fullmatch(_text(top["candidate_id"], "$.candidate_id")):
        raise ContractError("$.candidate_id is invalid")
    if not TOPIC_RE.fullmatch(_text(top["topic_key"], "$.topic_key")):
        raise ContractError("$.topic_key must be a lowercase hyphenated key")
    if type(top["revision"]) is not int or top["revision"] < 1:
        raise ContractError("$.revision must be a positive integer")
    _text(top["cycle_id"], "$.cycle_id")
    if top["semantic_class"] not in SEMANTIC_CLASSES:
        raise ContractError("$.semantic_class is invalid")

    scope = _shape(top["scope"], "$.scope", required={"kind", "project_ids"})
    kind = scope["kind"]
    if kind not in {"repo", "project", "multi_project"}:
        raise ContractError("$.scope.kind is invalid")
    projects = _strings(scope["project_ids"], "$.scope.project_ids")
    if projects != sorted(projects):
        raise ContractError("$.scope.project_ids must be sorted")
    if kind == "repo" and projects:
        raise ContractError("repo scope must not have project_ids")
    if kind == "project" and len(projects) != 1:
        raise ContractError("project scope requires one project_id")
    if kind == "multi_project" and len(projects) < 2:
        raise ContractError("multi_project scope requires at least two project_ids")

    target = _shape(top["target"], "$.target", required={"type"})
    if target["type"] not in TARGETS:
        raise ContractError("$.target.type is invalid")
    if target["type"] == "knowledge" and kind != "project":
        raise ContractError("knowledge target requires project scope")

    signals = _strings(top["signals"], "$.signals", nonempty=True)
    if signals != sorted(signals) or any(signal not in SIGNALS for signal in signals):
        raise ContractError("$.signals must be sorted supported signals")
    if "stable_preference" in signals and top["semantic_class"] != "preference":
        raise ContractError("stable_preference requires preference semantic_class")
    if "routing_mismatch" in signals and top["semantic_class"] != "routing":
        raise ContractError("routing_mismatch requires routing semantic_class")

    evidence_rows = top["evidence"]
    if not isinstance(evidence_rows, list) or not evidence_rows:
        raise ContractError("$.evidence must be a non-empty array")
    evidence: dict[str, dict[str, Any]] = {}
    independence: dict[str, set[str]] = {signal: set() for signal in signals}
    for index, raw in enumerate(evidence_rows):
        path = f"$.evidence[{index}]"
        row = _shape(
            raw, path,
            required={"ref", "fingerprint", "independence_key", "signal", "source", "maturity", "current", "claim"},
            optional={"validation_ref"},
        )
        _logical_ref(row["ref"], f"{path}.ref")
        fingerprint = _digest(row["fingerprint"], f"{path}.fingerprint")
        if fingerprint in evidence:
            raise ContractError("$.evidence fingerprints must be unique")
        signal = row["signal"]
        if signal not in signals:
            raise ContractError(f"{path}.signal is not declared")
        source = row["source"]
        maturity = row["maturity"]
        if source not in {"task_record", "session_digest", "user_statement"}:
            raise ContractError(f"{path}.source is invalid")
        if maturity not in {"observed", "corroborated", "validated", "user_confirmed"}:
            raise ContractError(f"{path}.maturity is invalid")
        if maturity == "user_confirmed" and source != "user_statement":
            raise ContractError(f"{path} user_confirmed evidence must come from user_statement")
        if maturity == "validated" and "validation_ref" not in row:
            raise ContractError(f"{path}.validation_ref is required for validated evidence")
        if "validation_ref" in row:
            _logical_ref(row["validation_ref"], f"{path}.validation_ref")
        if not isinstance(row["current"], bool):
            raise ContractError(f"{path}.current must be boolean")
        _text(row["independence_key"], f"{path}.independence_key")
        _text(row["claim"], f"{path}.claim")
        evidence[fingerprint] = row
        independence[signal].add(row["independence_key"])

    gate = _shape(top["gate"], "$.gate", required={"status", "checks"})
    if gate["status"] != "passed" or not isinstance(gate["checks"], list):
        raise ContractError("$.gate must contain passed checks")
    if len(gate["checks"]) != len(signals):
        raise ContractError("$.gate.checks must contain one check per signal")
    checked: set[str] = set()
    for index, raw in enumerate(gate["checks"]):
        path = f"$.gate.checks[{index}]"
        check = _shape(raw, path, required={"signal", "required_maturity", "min_independent_evidence", "evidence_fingerprints", "status"})
        signal = check["signal"]
        if signal not in signals or signal in checked:
            raise ContractError(f"{path}.signal is invalid or duplicated")
        checked.add(signal)
        minimum, maturity = GATE_REQUIREMENTS[signal]
        if check["required_maturity"] != maturity or check["min_independent_evidence"] != minimum or check["status"] != "passed":
            raise ContractError(f"{path} does not match the deterministic gate policy")
        fingerprints = _strings(check["evidence_fingerprints"], f"{path}.evidence_fingerprints", nonempty=True)
        keys: set[str] = set()
        for fingerprint in fingerprints:
            row = evidence.get(fingerprint)
            if row is None or row["signal"] != signal or row["current"] is not True:
                raise ContractError(f"{path} selects invalid evidence")
            if row["maturity"] not in QUALIFYING[maturity]:
                raise ContractError(f"{path} selects evidence below {maturity}")
            keys.add(row["independence_key"])
        if len(keys) < minimum:
            raise ContractError(f"{path} does not have {minimum} independent evidence items")

    proposal = _shape(
        top["proposal"], "$.proposal",
        required={"problem", "desired_behavior", "change_outline", "constraints", "exclusions", "acceptance_cases", "recovery_expectations"},
    )
    _text(proposal["problem"], "$.proposal.problem")
    _text(proposal["desired_behavior"], "$.proposal.desired_behavior")
    _strings(proposal["change_outline"], "$.proposal.change_outline", nonempty=True)
    _strings(proposal["constraints"], "$.proposal.constraints")
    _strings(proposal["exclusions"], "$.proposal.exclusions")
    _strings(proposal["recovery_expectations"], "$.proposal.recovery_expectations", nonempty=True)
    cases = proposal["acceptance_cases"]
    if not isinstance(cases, list) or len(cases) < 3:
        raise ContractError("$.proposal.acceptance_cases requires at least three cases")
    case_ids: set[str] = set()
    case_kinds: set[str] = set()
    for index, raw in enumerate(cases):
        path = f"$.proposal.acceptance_cases[{index}]"
        case = _shape(raw, path, required={"case_id", "kind", "objective", "oracle"})
        case_id = _text(case["case_id"], f"{path}.case_id")
        if case_id in case_ids or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", case_id):
            raise ContractError(f"{path}.case_id is invalid or duplicated")
        case_ids.add(case_id)
        if case["kind"] not in {"positive", "boundary", "regression"}:
            raise ContractError(f"{path}.kind is invalid")
        case_kinds.add(case["kind"])
        _text(case["objective"], f"{path}.objective")
        _text(case["oracle"], f"{path}.oracle")
    if case_kinds != {"positive", "boundary", "regression"}:
        raise ContractError("acceptance cases must cover positive, boundary, and regression")

    safety = _shape(
        top["safety"], "$.safety",
        required={"risk_class", "required_owner", "forbidden_changes", "redacted", "contains_raw_transcript", "contains_secrets", "contains_personal_identity"},
    )
    if safety["risk_class"] not in {"low", "medium", "high"}:
        raise ContractError("$.safety.risk_class is invalid")
    _text(safety["required_owner"], "$.safety.required_owner")
    _strings(safety["forbidden_changes"], "$.safety.forbidden_changes")
    if {key: safety[key] for key in ("redacted", "contains_raw_transcript", "contains_secrets", "contains_personal_identity")} != {
        "redacted": True,
        "contains_raw_transcript": False,
        "contains_secrets": False,
        "contains_personal_identity": False,
    }:
        raise ContractError("$.safety must attest redaction and absence of raw sensitive content")

    lifecycle = _shape(
        top["lifecycle"], "$.lifecycle",
        required={"status", "created_at", "updated_at"},
        optional={"supersedes", "training_run_ref", "resolution_ref", "blocked_reason"},
    )
    status = lifecycle["status"]
    if status not in {"ready_for_training", "in_training", "resolved", "superseded", "blocked"}:
        raise ContractError("$.lifecycle.status is invalid")
    created = _timestamp(lifecycle["created_at"], "$.lifecycle.created_at")
    updated = _timestamp(lifecycle["updated_at"], "$.lifecycle.updated_at")
    if updated < created:
        raise ContractError("$.lifecycle.updated_at precedes created_at")
    if status == "in_training" and "training_run_ref" not in lifecycle:
        raise ContractError("in_training requires training_run_ref")
    if status == "resolved" and "resolution_ref" not in lifecycle:
        raise ContractError("resolved requires resolution_ref")
    if status == "blocked" and "blocked_reason" not in lifecycle:
        raise ContractError("blocked requires blocked_reason")
    for key in ("training_run_ref", "resolution_ref"):
        if key in lifecycle:
            _logical_ref(lifecycle[key], f"$.lifecycle.{key}")
    if "blocked_reason" in lifecycle:
        _text(lifecycle["blocked_reason"], "$.lifecycle.blocked_reason")

    actual_digest = _digest(top["candidate_digest"], "$.candidate_digest")
    expected_digest = candidate_digest(top)
    if actual_digest != expected_digest:
        raise ContractError("$.candidate_digest does not match canonical candidate content")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
        validate(payload)
    except (OSError, json.JSONDecodeError, ContractError) as exc:
        result = {"status": "fail", "error": str(exc)}
        if args.json:
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        else:
            print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    result = {"status": "pass", "schema": "LearningCandidate/v2", "candidate_digest": payload["candidate_digest"]}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print("PASS: LearningCandidate/v2")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
