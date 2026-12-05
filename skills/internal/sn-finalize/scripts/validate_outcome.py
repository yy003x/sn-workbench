#!/usr/bin/env python3
"""Validate the portable sn-finalize TaskOutcome contract."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "task-outcome.schema.json"
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ABSOLUTE_RE = re.compile(r"^(?:/|~|[A-Za-z]:[\\/])")


class ContractError(ValueError):
    pass


def _object(value: Any, path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{path} must be an object")
    return value


def _array(value: Any, path: str) -> list[Any]:
    if not isinstance(value, list):
        raise ContractError(f"{path} must be an array")
    return value


def _shape(
    value: Any,
    path: str,
    *,
    required: set[str],
    optional: set[str] = frozenset(),
) -> dict[str, Any]:
    obj = _object(value, path)
    missing = sorted(required - set(obj))
    unknown = sorted(set(obj) - required - set(optional))
    if missing:
        raise ContractError(f"{path} missing key(s): {', '.join(missing)}")
    if unknown:
        raise ContractError(f"{path} has unknown key(s): {', '.join(unknown)}")
    return obj


def _text(value: Any, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        suffix = "a string" if allow_empty else "a non-empty string"
        raise ContractError(f"{path} must be {suffix}")
    return value


def _enum(value: Any, path: str, allowed: set[str]) -> str:
    if value not in allowed:
        raise ContractError(f"{path} must be one of: {', '.join(sorted(allowed))}")
    return str(value)


def _strings(value: Any, path: str) -> list[str]:
    items = _array(value, path)
    for index, item in enumerate(items):
        _text(item, f"{path}[{index}]")
    if len(items) != len(set(items)):
        raise ContractError(f"{path} must not contain duplicates")
    return items


def _logical_ref(value: Any, path: str) -> str:
    text = _text(value, path)
    if ABSOLUTE_RE.match(text):
        raise ContractError(f"{path} must be a portable logical reference")
    return text


def _digest(value: Any, path: str) -> str:
    text = _text(value, path)
    if not DIGEST_RE.fullmatch(text):
        raise ContractError(f"{path} must be a lowercase sha256 digest")
    return text


def validate(payload: Any) -> None:
    # Reading the schema through __file__ is itself a portability/readback gate.
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if schema.get("$id") != "task-outcome/v1":
        raise ContractError("bundled schema identity is invalid")

    top = _shape(
        payload,
        "$",
        required={
            "schema_version", "identity", "objective", "scope", "inputs", "status", "summary",
            "expectation", "evidence", "actions", "artifacts", "side_effects",
            "feedback", "recovery", "safety", "receipt",
        },
    )
    if top["schema_version"] != "task-outcome/v1":
        raise ContractError("$.schema_version must equal task-outcome/v1")

    identity = _shape(top["identity"], "$.identity", required={"task_id"}, optional={"revision"})
    _text(identity["task_id"], "$.identity.task_id")
    if "revision" in identity and (not isinstance(identity["revision"], int) or identity["revision"] < 1):
        raise ContractError("$.identity.revision must be a positive integer")
    _text(top["objective"], "$.objective")
    scope = _shape(top["scope"], "$.scope", required={"kind", "refs"})
    _enum(scope["kind"], "$.scope.kind", {"user", "workspace", "project", "multi_project", "external"})
    refs = _strings(scope["refs"], "$.scope.refs")
    if scope["kind"] in {"project", "multi_project", "external"} and not refs:
        raise ContractError("$.scope.refs is required for project, multi_project, or external scope")

    inputs = _array(top["inputs"], "$.inputs")
    if not inputs:
        raise ContractError("$.inputs must not be empty")
    for index, raw in enumerate(inputs):
        path = f"$.inputs[{index}]"
        item = _shape(raw, path, required={"kind", "summary", "redacted"}, optional={"ref"})
        _enum(item["kind"], f"{path}.kind", {"user_text", "parsed_attachment", "route_envelope", "owner_handoff"})
        _text(item["summary"], f"{path}.summary")
        if item["redacted"] is not True:
            raise ContractError(f"{path}.redacted must equal true")
        if "ref" in item:
            _logical_ref(item["ref"], f"{path}.ref")

    status = _enum(top["status"], "$.status", {"success", "partial", "failed", "blocked", "unknown"})
    _text(top["summary"], "$.summary")
    expectation = _shape(
        top["expectation"], "$.expectation", required={"source", "status", "summary", "criteria"}
    )
    _enum(expectation["source"], "$.expectation.source", {"explicit", "derived_from_objective", "unavailable"})
    expectation_status = _enum(
        expectation["status"], "$.expectation.status", {"met", "partial", "unmet", "not_evaluated"}
    )
    _text(expectation["summary"], "$.expectation.summary")
    _strings(expectation["criteria"], "$.expectation.criteria")

    evidence_ids: set[str] = set()
    evidence_items = _array(top["evidence"], "$.evidence")
    if not evidence_items:
        raise ContractError("$.evidence must not be empty")
    confirmed_evidence = 0
    for index, raw in enumerate(evidence_items):
        path = f"$.evidence[{index}]"
        item = _shape(raw, path, required={"id", "source", "maturity", "claim"}, optional={"ref"})
        evidence_id = _text(item["id"], f"{path}.id")
        if evidence_id in evidence_ids:
            raise ContractError("$.evidence ids must be unique")
        evidence_ids.add(evidence_id)
        source = _enum(item["source"], f"{path}.source", {"user", "artifact", "validator", "readback", "owner_receipt", "agent_inference"})
        maturity = _enum(item["maturity"], f"{path}.maturity", {"confirmed", "inferred", "unknown"})
        if maturity == "confirmed":
            confirmed_evidence += 1
        if source == "agent_inference" and maturity == "confirmed":
            raise ContractError(f"{path} agent inference cannot be confirmed evidence")
        _text(item["claim"], f"{path}.claim")
        if "ref" in item:
            _logical_ref(item["ref"], f"{path}.ref")

    action_statuses: list[str] = []
    action_items = _array(top["actions"], "$.actions")
    if not action_items:
        raise ContractError("$.actions must not be empty")
    for index, raw in enumerate(action_items):
        path = f"$.actions[{index}]"
        item = _shape(
            raw, path, required={"owner", "why", "action", "how", "status", "result"},
            optional={"stage", "failure_code", "receipt_ref"},
        )
        _text(item["owner"], f"{path}.owner")
        _text(item["why"], f"{path}.why")
        _text(item["action"], f"{path}.action")
        _text(item["how"], f"{path}.how")
        action_status = _enum(item["status"], f"{path}.status", {"completed", "partial", "failed", "skipped"})
        action_statuses.append(action_status)
        _text(item["result"], f"{path}.result")
        if action_status in {"partial", "failed"} and "failure_code" not in item:
            raise ContractError(f"{path}.failure_code is required for partial or failed action")
        for key in ("stage", "failure_code"):
            if key in item:
                _text(item[key], f"{path}.{key}")
        if "receipt_ref" in item:
            _logical_ref(item["receipt_ref"], f"{path}.receipt_ref")

    for index, raw in enumerate(_array(top["artifacts"], "$.artifacts")):
        path = f"$.artifacts[{index}]"
        item = _shape(raw, path, required={"type", "ref", "status"}, optional={"digest"})
        _text(item["type"], f"{path}.type")
        _logical_ref(item["ref"], f"{path}.ref")
        _enum(item["status"], f"{path}.status", {"created", "updated", "unchanged", "missing", "unknown"})
        if "digest" in item:
            _digest(item["digest"], f"{path}.digest")

    unknown_side_effect = False
    for index, raw in enumerate(_array(top["side_effects"], "$.side_effects")):
        path = f"$.side_effects[{index}]"
        item = _shape(raw, path, required={"action", "target", "status", "readback"}, optional={"idempotency_key"})
        _text(item["action"], f"{path}.action")
        _text(item["target"], f"{path}.target")
        effect_status = _enum(item["status"], f"{path}.status", {"applied", "not_applied", "unknown"})
        if effect_status == "unknown":
            unknown_side_effect = True
        if "idempotency_key" in item:
            _text(item["idempotency_key"], f"{path}.idempotency_key")
        readback = _shape(item["readback"], f"{path}.readback", required={"status", "summary"}, optional={"evidence_ref"})
        rb_status = _enum(readback["status"], f"{path}.readback.status", {"passed", "failed", "not_run", "unknown"})
        _text(readback["summary"], f"{path}.readback.summary")
        if "evidence_ref" in readback:
            _logical_ref(readback["evidence_ref"], f"{path}.readback.evidence_ref")
        if effect_status == "applied" and rb_status != "passed":
            raise ContractError(f"{path} applied side effect requires passed readback")

    feedback = _shape(
        top["feedback"], "$.feedback",
        required={"status", "completion", "satisfaction", "routing_quality"},
        optional={"comment", "expected_owner"},
    )
    feedback_status = _enum(feedback["status"], "$.feedback.status", {"not_requested", "pending", "received"})
    _enum(feedback["completion"], "$.feedback.completion", {"completed", "partial", "not_completed", "unknown"})
    _enum(feedback["satisfaction"], "$.feedback.satisfaction", {"satisfied", "partial", "unsatisfied", "unknown"})
    routing_quality = _enum(feedback["routing_quality"], "$.feedback.routing_quality", {"correct", "incorrect", "unknown"})
    if "comment" in feedback:
        _text(feedback["comment"], "$.feedback.comment", allow_empty=True)
    if feedback_status != "received" and "comment" in feedback:
        raise ContractError("$.feedback.comment is only valid when feedback was received")
    if "expected_owner" in feedback:
        _text(feedback["expected_owner"], "$.feedback.expected_owner")
        if feedback_status != "received" or routing_quality != "incorrect":
            raise ContractError("$.feedback.expected_owner requires received incorrect routing feedback")

    recovery = _shape(
        top["recovery"], "$.recovery",
        required={"state", "checkpoint", "completed_steps", "pending_steps", "next_action", "readback_before_retry"},
        optional={"retry_identity"},
    )
    recovery_state = _enum(
        recovery["state"], "$.recovery.state",
        {"not_required", "resumable", "requires_input", "requires_external_change", "unsafe_to_retry"},
    )
    _text(recovery["checkpoint"], "$.recovery.checkpoint", allow_empty=True)
    _strings(recovery["completed_steps"], "$.recovery.completed_steps")
    pending_steps = _strings(recovery["pending_steps"], "$.recovery.pending_steps")
    _text(recovery["next_action"], "$.recovery.next_action", allow_empty=True)
    if not isinstance(recovery["readback_before_retry"], bool):
        raise ContractError("$.recovery.readback_before_retry must be boolean")
    if "retry_identity" in recovery:
        _text(recovery["retry_identity"], "$.recovery.retry_identity")

    if status == "success":
        if recovery_state != "not_required" or pending_steps or recovery["next_action"] or recovery["readback_before_retry"]:
            raise ContractError("success requires an empty not_required recovery")
        if expectation_status != "met" or confirmed_evidence < 1:
            raise ContractError("success requires met expectation and confirmed evidence")
        if any(item in {"partial", "failed"} for item in action_statuses) or unknown_side_effect:
            raise ContractError("success cannot contain incomplete actions or unknown side effects")
    else:
        if recovery_state == "not_required" or not recovery["checkpoint"].strip() or not pending_steps or not recovery["next_action"].strip():
            raise ContractError("non-success outcome requires a concrete recovery checkpoint and pending step")
    if unknown_side_effect and (recovery_state != "unsafe_to_retry" or not recovery["readback_before_retry"]):
        raise ContractError("unknown side effect requires unsafe_to_retry and readback before retry")

    safety = _shape(top["safety"], "$.safety", required={"redacted", "contains_secrets", "contains_transcript"})
    if safety != {"redacted": True, "contains_secrets": False, "contains_transcript": False}:
        raise ContractError("$.safety must attest redaction and absence of secrets/transcript")

    receipt = _shape(
        top["receipt"], "$.receipt",
        required={"input_identity", "outcome_digest", "validation", "incomplete_items", "adapter"},
    )
    _digest(receipt["input_identity"], "$.receipt.input_identity")
    _digest(receipt["outcome_digest"], "$.receipt.outcome_digest")
    validation = _shape(receipt["validation"], "$.receipt.validation", required={"status", "validator"})
    if validation != {"status": "passed", "validator": "sn-finalize/validate-outcome-v1"}:
        raise ContractError("$.receipt.validation is not the portable v1 validator receipt")
    incomplete = _strings(receipt["incomplete_items"], "$.receipt.incomplete_items")
    if status == "success" and incomplete:
        raise ContractError("success receipt cannot contain incomplete items")
    if status != "success" and not incomplete:
        raise ContractError("non-success receipt must list incomplete items")
    adapter = _shape(receipt["adapter"], "$.receipt.adapter", required={"status"}, optional={"target", "digest", "readback"})
    adapter_status = _enum(adapter["status"], "$.receipt.adapter.status", {"not_requested", "not_available", "applied", "failed", "unknown"})
    if "target" in adapter:
        _text(adapter["target"], "$.receipt.adapter.target")
    if "digest" in adapter:
        _digest(adapter["digest"], "$.receipt.adapter.digest")
    if "readback" in adapter:
        _enum(adapter["readback"], "$.receipt.adapter.readback", {"passed", "failed", "not_run", "unknown"})
    if adapter_status == "applied":
        if not adapter.get("target") or adapter.get("digest") != receipt["outcome_digest"] or adapter.get("readback") != "passed":
            raise ContractError("applied adapter requires target, matching digest, and passed readback")
    if adapter_status in {"not_requested", "not_available"} and set(adapter) != {"status"}:
        raise ContractError(f"{adapter_status} adapter cannot claim target, digest, or readback")
    if adapter_status in {"failed", "unknown"} and status == "success":
        raise ContractError(f"success cannot contain {adapter_status} adapter persistence")
    if adapter_status == "unknown" and (
        recovery_state != "unsafe_to_retry" or not recovery["readback_before_retry"]
    ):
        raise ContractError("unknown adapter persistence requires unsafe_to_retry readback recovery")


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
    result = {"status": "pass", "schema": "task-outcome/v1"}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print("PASS: task-outcome/v1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
