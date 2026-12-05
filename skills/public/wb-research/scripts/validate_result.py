#!/usr/bin/env python3
"""Deterministically validate a portable wb-research result."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


LEVEL_RANK = {f"L{value}": value for value in range(6)}


def _objects(value: Any, field: str, errors: list[str]) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        errors.append(f"{field} must be an object array")
        return []
    return value


def validate(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(payload, dict):
        return {"status": "fail", "errors": ["result must be an object"], "warnings": []}
    if payload.get("schema_version") != "wb-research-result/v1":
        errors.append("schema_version must be wb-research-result/v1")
    depth = payload.get("depth")
    if depth not in {"quick", "standard", "deep"}:
        errors.append("depth must be quick, standard, or deep")
    if payload.get("research_mode") not in {"source-check", "evidence-pack", "design-input"}:
        errors.append("research_mode is invalid")
    if payload.get("status") not in {"success", "partial", "failed"}:
        errors.append("status is invalid")
    if not isinstance(payload.get("as_of"), str) or not payload["as_of"].strip():
        errors.append("as_of is required")

    sources = _objects(payload.get("sources"), "sources", errors)
    claims = _objects(payload.get("claims"), "claims", errors)
    source_ids: set[str] = set()
    levels: dict[str, str] = {}
    publishers: set[str] = set()
    dated: dict[str, bool] = {}
    for index, source in enumerate(sources):
        source_id = source.get("id")
        if not isinstance(source_id, str) or not source_id:
            errors.append(f"sources[{index}].id is required")
            continue
        if source_id in source_ids:
            errors.append(f"duplicate source id: {source_id}")
        source_ids.add(source_id)
        level = source.get("source_level")
        if level not in LEVEL_RANK:
            errors.append(f"sources[{index}].source_level is invalid")
        else:
            levels[source_id] = level
        publisher = source.get("publisher")
        if isinstance(publisher, str) and publisher.strip():
            publishers.add(publisher.strip().casefold())
        else:
            errors.append(f"sources[{index}].publisher is required")
        accessed = source.get("accessed_at")
        dated[source_id] = bool(
            isinstance(accessed, str)
            and accessed.strip()
            and (source.get("published_at") is None or isinstance(source.get("published_at"), str))
        )

    minimum = {"quick": 1, "standard": 2, "deep": 3}.get(depth, 1)
    if payload.get("status") == "success" and len(sources) < minimum:
        errors.append(f"{depth} success requires at least {minimum} sources")
    if depth == "deep" and len(publishers) < 2:
        errors.append("deep success requires at least two distinct publishers")

    claim_ids: set[str] = set()
    for index, claim in enumerate(claims):
        claim_id = claim.get("id")
        if not isinstance(claim_id, str) or not claim_id:
            errors.append(f"claims[{index}].id is required")
        elif claim_id in claim_ids:
            errors.append(f"duplicate claim id: {claim_id}")
        else:
            claim_ids.add(claim_id)
        evidence = claim.get("evidence_ids")
        if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
            errors.append(f"claims[{index}].evidence_ids must be a string array")
            evidence = []
        unknown = sorted(set(evidence) - source_ids)
        if unknown:
            errors.append(f"claims[{index}] references unknown source(s): {', '.join(unknown)}")
        if claim.get("kind") == "fact" and not evidence:
            errors.append(f"claims[{index}] fact requires evidence")
        if claim.get("critical") and not evidence:
            errors.append(f"claims[{index}] critical claim requires evidence")
        if claim.get("critical") and depth in {"standard", "deep"}:
            if evidence and not any(LEVEL_RANK.get(levels.get(item, "L5"), 5) <= 2 for item in evidence):
                errors.append(f"claims[{index}] critical claim requires L1/L2 evidence")
        if claim.get("time_sensitive") and evidence and not all(dated.get(item, False) for item in evidence):
            errors.append(f"claims[{index}] time-sensitive evidence requires date context")
        if claim.get("confidence") == "high" and evidence:
            if all(LEVEL_RANK.get(levels.get(item, "L5"), 5) >= 3 for item in evidence):
                errors.append(f"claims[{index}] high confidence requires an L0-L2 source")

    review = payload.get("review")
    if not isinstance(review, dict):
        errors.append("review must be an object")
        review = {}
    limitations = review.get("limitations")
    if not isinstance(limitations, list) or not all(isinstance(item, str) for item in limitations):
        errors.append("review.limitations must be a string array")
        limitations = []
    if depth == "deep" and review.get("counter_evidence_searched") is not True:
        errors.append("deep result must search counter evidence")
    if depth == "deep" and not limitations and not any(
        isinstance(claim.get("counter_evidence_ids"), list)
        and claim["counter_evidence_ids"]
        for claim in claims
    ):
        errors.append("deep result must record counter evidence or search limitations")
    if payload.get("status") == "success" and not claims:
        errors.append("success result requires at least one claim")

    return {
        "status": "pass" if not errors else "fail",
        "depth": depth,
        "source_count": len(sources),
        "claim_count": len(claims),
        "errors": errors,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Research result JSON path, or - for stdin")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read() if args.path == "-" else Path(args.path).read_text(encoding="utf-8")
        result = validate(json.loads(raw))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        result = {"status": "fail", "errors": [str(exc)], "warnings": []}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    elif result["status"] == "pass":
        print("PASS: wb-research result")
    else:
        for error in result["errors"]:
            print(f"ERROR: {error}", file=sys.stderr)
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
