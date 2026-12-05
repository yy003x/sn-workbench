#!/usr/bin/env python3
"""Deterministically score sn-chat predictions without running a model."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = SKILL_ROOT / "references" / "cases.json"
DEFAULT_PREDICTIONS = SKILL_ROOT / "references" / "predictions.json"
DEFAULT_THRESHOLDS = {"minimum_accuracy": 1.0, "minimum_accepted_precision": 1.0, "minimum_coverage": 0.75}


class EvaluationError(ValueError):
    """Raised when evaluation inputs violate the portable contract."""


def _load(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError) as exc:
        raise EvaluationError(f"{label} is not readable JSON: {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise EvaluationError(f"{label} must be a schema_version=1 object")
    return payload


def load_cases(path: Path) -> dict[str, Any]:
    payload = _load(path, "cases")
    thresholds = payload.setdefault("thresholds", dict(DEFAULT_THRESHOLDS))
    cases = payload.get("cases")
    if not isinstance(thresholds, dict) or not isinstance(cases, list) or not cases:
        raise EvaluationError("cases must contain thresholds and a non-empty cases array")
    for key in ("minimum_accuracy", "minimum_accepted_precision", "minimum_coverage"):
        value = thresholds.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < float(value) <= 1:
            raise EvaluationError(f"thresholds.{key} must be in (0, 1]")
    seen: set[str] = set()
    for item in cases:
        required = {"id", "input", "expected_decision", "expected_skill"}
        if not isinstance(item, dict) or not required <= set(item) or set(item) - required - {"context", "expected_contract"}:
            raise EvaluationError("each case must have id, input, expected_decision, and expected_skill")
        if not isinstance(item["id"], str) or not item["id"] or item["id"] in seen:
            raise EvaluationError(f"case id is empty or duplicate: {item.get('id')!r}")
        seen.add(item["id"])
        if item["expected_decision"] not in {"answer", "direct", "clarify"}:
            raise EvaluationError(f"case {item['id']} has an invalid expected_decision")
        if not isinstance(item["expected_skill"], str) or not item["expected_skill"]:
            raise EvaluationError(f"case {item['id']} has an invalid expected_skill")
        for key in ("context", "expected_contract"):
            if key in item and not isinstance(item[key], dict):
                raise EvaluationError(f"case {item['id']} {key} must be an object")
    return payload


def load_predictions(path: Path) -> dict[str, dict[str, Any]]:
    payload = _load(path, "predictions")
    items = payload.get("predictions")
    if not isinstance(items, list):
        raise EvaluationError("predictions must be an array")
    result: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("result"), dict):
            raise EvaluationError("each prediction must contain string id and object result")
        if item["id"] in result:
            raise EvaluationError(f"duplicate prediction id: {item['id']}")
        decision = item["result"].get("decision")
        primary = item["result"].get("primary")
        if decision not in {"answer", "direct", "clarify"} or not isinstance(primary, dict) or not isinstance(primary.get("skill"), str):
            raise EvaluationError(f"prediction {item['id']} has an invalid route result")
        result[item["id"]] = item["result"]
    return result


def evaluate(cases_payload: dict[str, Any], predictions: dict[str, dict[str, Any]]) -> dict[str, Any]:
    cases = cases_payload["cases"]
    case_ids = {item["id"] for item in cases}
    unknown = sorted(set(predictions) - case_ids)
    if unknown:
        raise EvaluationError("predictions contain unknown case ids: " + ", ".join(unknown))
    rows: list[dict[str, Any]] = []
    for case in cases:
        result = predictions.get(case["id"])
        measured = result is not None
        decision = str(result.get("decision") or "") if measured else ""
        primary = result.get("primary") if measured else None
        skill = str(primary.get("skill") or "") if isinstance(primary, dict) else ""
        correct = bool(measured and decision == case["expected_decision"] and skill == case["expected_skill"])
        accepted = bool(measured and decision in {"answer", "direct"})
        rows.append({
            "id": case["id"],
            "expected_decision": case["expected_decision"],
            "expected_skill": case["expected_skill"],
            "actual_decision": decision or None,
            "actual_skill": skill or None,
            "measured": measured,
            "accepted": accepted if measured else None,
            "correct": correct if measured else None,
        })
    measured = [row for row in rows if row["measured"]]
    accepted = [row for row in measured if row["accepted"]]
    accuracy = sum(bool(row["correct"]) for row in measured) / len(measured) if measured else 0.0
    accepted_precision = sum(bool(row["correct"]) for row in accepted) / len(accepted) if accepted else 0.0
    coverage = len(accepted) / len(rows) if rows else 0.0
    complete = len(measured) == len(rows)
    thresholds = cases_payload["thresholds"]
    passed = bool(complete and accuracy >= float(thresholds["minimum_accuracy"]) and accepted_precision >= float(thresholds["minimum_accepted_precision"]) and coverage >= float(thresholds["minimum_coverage"]))
    return {
        "schema_version": 1,
        "metric": "owner_route_accuracy",
        "case_count": len(rows),
        "measured_count": len(measured),
        "accepted_count": len(accepted),
        "accuracy": accuracy,
        "accepted_precision": accepted_precision,
        "coverage": coverage,
        "complete": complete,
        "passed": passed,
        "thresholds": thresholds,
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score portable sn-chat predictions")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--predictions", default=str(DEFAULT_PREDICTIONS))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = evaluate(load_cases(Path(args.cases).expanduser().resolve()), load_predictions(Path(args.predictions).expanduser().resolve()))
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            status = "PASS" if result["passed"] else "FAIL"
            print(f"{status}: accuracy={result['accuracy']:.2%}, accepted_precision={result['accepted_precision']:.2%}, coverage={result['coverage']:.2%}, measured={result['measured_count']}/{result['case_count']}")
        return 0 if result["passed"] else 1
    except (EvaluationError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
