#!/usr/bin/env python3
"""Validate observed training cases and derive a deterministic verdict."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any


CASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
KINDS = {"positive", "boundary", "regression"}
OUTCOMES = {"pass", "reject", "unknown"}


class TrainingError(ValueError):
    pass


def _digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _text(value: object, field: str, *, maximum: int = 4000) -> str:
    text = str(value or "").strip()
    if not text:
        raise TrainingError(f"{field} must be non-empty")
    if len(text) > maximum:
        raise TrainingError(f"{field} exceeds {maximum} characters")
    return text


def validate_request(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "schema_version", "run_id", "phase", "candidate", "cases"
    }:
        raise TrainingError("request fields do not match TrainingRequest/v2")
    if value.get("schema_version") != "TrainingRequest/v2":
        raise TrainingError("unsupported request schema_version")
    _text(value.get("run_id"), "run_id", maximum=160)
    if value.get("phase") not in {"pre_change", "post_change"}:
        raise TrainingError("phase must be pre_change or post_change")
    candidate = value.get("candidate")
    if not isinstance(candidate, dict) or set(candidate) != {
        "candidate_id", "revision", "candidate_digest", "target_type", "scope"
    }:
        raise TrainingError("candidate binding fields are invalid")
    _text(candidate.get("candidate_id"), "candidate.candidate_id", maximum=160)
    revision = candidate.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise TrainingError("candidate.revision must be an integer >= 1")
    if not DIGEST_RE.fullmatch(str(candidate.get("candidate_digest") or "")):
        raise TrainingError("candidate.candidate_digest must be sha256")
    _text(candidate.get("target_type"), "candidate.target_type", maximum=80)
    if not isinstance(candidate.get("scope"), dict):
        raise TrainingError("candidate.scope must be an object")

    cases = value.get("cases")
    if not isinstance(cases, list) or not cases:
        raise TrainingError("cases must be a non-empty list")
    seen: set[str] = set()
    for index, case in enumerate(cases):
        if not isinstance(case, dict) or set(case) != {
            "case_id", "kind", "description", "expected", "observation"
        }:
            raise TrainingError(f"cases[{index}] fields are invalid")
        case_id = _text(case.get("case_id"), f"cases[{index}].case_id", maximum=160)
        if not CASE_ID_RE.fullmatch(case_id) or case_id in seen:
            raise TrainingError(f"cases[{index}].case_id is invalid or duplicated")
        seen.add(case_id)
        if case.get("kind") not in KINDS:
            raise TrainingError(f"cases[{index}].kind is invalid")
        _text(case.get("description"), f"cases[{index}].description")
        if case.get("expected") not in {"pass", "reject"}:
            raise TrainingError(f"cases[{index}].expected is invalid")
        observation = case.get("observation")
        if not isinstance(observation, dict) or set(observation) != {
            "outcome", "runner", "evidence_ref", "evidence_digest", "returncode"
        }:
            raise TrainingError(f"cases[{index}].observation fields are invalid")
        if observation.get("outcome") not in OUTCOMES:
            raise TrainingError(f"cases[{index}].observation.outcome is invalid")
        if observation.get("runner") not in {
            "candidate_validator", "scope_validator", "command", "owner_receipt"
        }:
            raise TrainingError(f"cases[{index}].observation.runner is invalid")
        _text(observation.get("evidence_ref"), f"cases[{index}].observation.evidence_ref")
        if not DIGEST_RE.fullmatch(str(observation.get("evidence_digest") or "")):
            raise TrainingError(
                f"cases[{index}].observation.evidence_digest must be sha256"
            )
        returncode = observation.get("returncode")
        if returncode is not None and (
            isinstance(returncode, bool) or not isinstance(returncode, int)
        ):
            raise TrainingError(f"cases[{index}].observation.returncode is invalid")
    return value


def evaluate(value: object) -> dict[str, Any]:
    request = validate_request(value)
    kinds = {case["kind"] for case in request["cases"]}
    errors: list[str] = []
    if kinds != KINDS:
        errors.append("positive, boundary, and regression cases are all required")
    results: list[dict[str, Any]] = []
    unknown = mismatched = matched = 0
    regression_failed = False
    validation_refs: set[str] = set()
    for case in request["cases"]:
        observed = case["observation"]["outcome"]
        is_match = observed == case["expected"]
        if observed == "unknown":
            unknown += 1
        elif is_match:
            matched += 1
        else:
            mismatched += 1
            regression_failed = regression_failed or case["kind"] == "regression"
        validation_refs.add(case["observation"]["evidence_ref"])
        results.append(
            {
                "case_id": case["case_id"],
                "kind": case["kind"],
                "expected": case["expected"],
                "observed": observed,
                "matched": is_match,
                "evidence_ref": case["observation"]["evidence_ref"],
                "evidence_digest": case["observation"]["evidence_digest"],
            }
        )
    if errors:
        status = "insufficient"
    elif regression_failed:
        status = "regression"
    elif unknown:
        status = "blocked"
    elif mismatched:
        status = "failed"
    else:
        status = "pass"
    return {
        "schema_version": "TrainingEvaluation/v2",
        "run_id": request["run_id"],
        "phase": request["phase"],
        "candidate": request["candidate"],
        "input_digest": _digest(request),
        "status": status,
        "counts": {
            "total": len(results),
            "matched": matched,
            "unknown": unknown,
            "mismatched": mismatched,
        },
        "case_results": results,
        "validation_refs": sorted(validation_refs),
        "errors": errors,
    }


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        request = json.loads(Path(args.input).read_text(encoding="utf-8"))
        result = evaluate(request)
        if args.output:
            _atomic_write(Path(args.output), result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "pass" else 1
    except (OSError, json.JSONDecodeError, TrainingError) as exc:
        print(json.dumps({"status": "blocked", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
