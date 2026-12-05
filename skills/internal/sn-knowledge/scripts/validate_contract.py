#!/usr/bin/env python3
"""Validate portable sn-knowledge request and result contracts."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MEDIA_TYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$"
)
EXPLICIT_ROOT_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|[A-Za-z][A-Za-z0-9+.-]*://)")
EXPLICIT_LOCATOR_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/]|[A-Za-z][A-Za-z0-9+.-]*:)")
OPERATIONS = {"search", "read", "ingest", "sync", "index", "status", "doctor"}
WRITE_OPERATIONS = {"ingest", "sync", "index"}
SOURCE_OPERATIONS = {"search", "read", "ingest", "sync", "index"}
PROCESSING_MODES = {"single", "batch", "fusion"}


def _object(value: Any, field: str, errors: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(f"{field} must be an object")
        return {}
    return value


def _object_array(value: Any, field: str, errors: list[str]) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        errors.append(f"{field} must be an object array")
        return []
    return value


def _string_array(value: Any, field: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        errors.append(f"{field} must be a string array")
        return []
    return value


def _exact_keys(
    value: dict[str, Any],
    field: str,
    required: set[str],
    errors: list[str],
) -> None:
    missing = sorted(required - set(value))
    unknown = sorted(set(value) - required)
    if missing:
        errors.append(f"{field} missing required field(s): {', '.join(missing)}")
    if unknown:
        errors.append(f"{field} has unknown field(s): {', '.join(unknown)}")


def _non_empty_string(value: Any, field: str, errors: list[str]) -> bool:
    valid = isinstance(value, str) and bool(value.strip())
    if not valid:
        errors.append(f"{field} must be a non-empty string")
    return valid


def _digest(value: Any, field: str, errors: list[str]) -> bool:
    valid = isinstance(value, str) and DIGEST_RE.fullmatch(value) is not None
    if not valid:
        errors.append(f"{field} must be sha256:<64 lowercase hex>")
    return valid


def _date_time(value: Any, field: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field} must be an ISO-8601 date-time")
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{field} must be an ISO-8601 date-time")
        return False
    if parsed.tzinfo is None:
        errors.append(f"{field} must include a timezone")
        return False
    return True


def _safe_relative(value: Any, field: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        errors.append(f"{field} must be a non-empty POSIX relative path")
        return False
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." == value:
        errors.append(f"{field} must stay inside target_root")
        return False
    return True


def _explicit_root(value: Any, field: str, errors: list[str]) -> bool:
    valid = (
        isinstance(value, str)
        and bool(value.strip())
        and EXPLICIT_ROOT_RE.match(value) is not None
    )
    if not valid:
        errors.append(f"{field} must be an explicit absolute path or root URI")
    return valid


SOURCE_KEYS = {
    "contract_version",
    "source_id",
    "locator",
    "media_type",
    "content_sha256",
    "revision",
    "observed_at",
}


def _validate_source(value: Any, field: str, errors: list[str]) -> str | None:
    source = _object(value, field, errors)
    _exact_keys(source, field, SOURCE_KEYS, errors)
    if source.get("contract_version") != "SourceIdentity/v1":
        errors.append(f"{field}.contract_version must be SourceIdentity/v1")
    source_id = source.get("source_id")
    if not isinstance(source_id, str) or IDENTIFIER_RE.fullmatch(source_id) is None:
        errors.append(f"{field}.source_id is invalid")
        source_id = None
    locator = source.get("locator")
    if not isinstance(locator, str) or EXPLICIT_LOCATOR_RE.match(locator) is None:
        errors.append(f"{field}.locator must be an absolute path or explicit URI/adapter locator")
    media_type = source.get("media_type")
    if not isinstance(media_type, str) or MEDIA_TYPE_RE.fullmatch(media_type) is None:
        errors.append(f"{field}.media_type must be a MIME type")
    _digest(source.get("content_sha256"), f"{field}.content_sha256", errors)
    revision = source.get("revision")
    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        errors.append(f"{field}.revision must be null or a non-empty string")
    _date_time(source.get("observed_at"), f"{field}.observed_at", errors)
    return source_id


def _validate_source_set(
    sources: Any,
    operation: Any,
    processing_mode: Any,
    errors: list[str],
) -> set[str]:
    entries = _object_array(sources, "sources", errors)
    ids: list[str] = []
    for index, source in enumerate(entries):
        source_id = _validate_source(source, f"sources[{index}]", errors)
        if source_id is not None:
            ids.append(source_id)
    if len(ids) != len(set(ids)):
        errors.append("source_id values must be unique")
    if operation in SOURCE_OPERATIONS:
        expected = {"single": 1, "batch": 1, "fusion": 2}.get(processing_mode)
        if expected is not None and len(entries) < expected:
            suffix = "exactly one source" if processing_mode == "single" else f"at least {expected} sources"
            errors.append(f"{processing_mode} mode requires {suffix}")
        if processing_mode == "single" and len(entries) != 1:
            errors.append("single mode accepts exactly one source")
    return set(ids)


REQUEST_KEYS = {
    "schema_version",
    "request_id",
    "operation",
    "processing_mode",
    "sources",
    "query",
    "target_root",
    "authorization_ref",
    "options",
}
OPTION_KEYS = {"deduplicate", "conflict_policy", "index_kind", "limit"}


def validate_request(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    request = _object(payload, "request", errors)
    _exact_keys(request, "request", REQUEST_KEYS, errors)
    if request.get("schema_version") != "wb-knowledge-request/v1":
        errors.append("schema_version must be wb-knowledge-request/v1")
    _non_empty_string(request.get("request_id"), "request_id", errors)
    operation = request.get("operation")
    if operation not in OPERATIONS:
        errors.append("operation is invalid")
    mode = request.get("processing_mode")
    if mode not in PROCESSING_MODES:
        errors.append("processing_mode is invalid")
    source_ids = _validate_source_set(request.get("sources"), operation, mode, errors)

    query = request.get("query")
    if query is not None and (not isinstance(query, str) or not query.strip()):
        errors.append("query must be null or a non-empty string")
    if operation == "search" and not isinstance(query, str):
        errors.append("search requires query")

    target_root = request.get("target_root")
    authorization_ref = request.get("authorization_ref")
    if operation in WRITE_OPERATIONS:
        _explicit_root(target_root, "target_root", errors)
        _non_empty_string(authorization_ref, "authorization_ref", errors)
    else:
        if target_root is not None:
            _explicit_root(target_root, "target_root", errors)
        if authorization_ref is not None and (
            not isinstance(authorization_ref, str) or not authorization_ref.strip()
        ):
            errors.append("authorization_ref must be null or a non-empty string")

    options = _object(request.get("options"), "options", errors)
    _exact_keys(options, "options", OPTION_KEYS, errors)
    if not isinstance(options.get("deduplicate"), bool):
        errors.append("options.deduplicate must be boolean")
    if options.get("conflict_policy") not in {"preserve", "block"}:
        errors.append("options.conflict_policy is invalid")
    if options.get("index_kind") not in {"none", "text", "vector", "hybrid"}:
        errors.append("options.index_kind is invalid")
    limit = options.get("limit")
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        errors.append("options.limit must be null or a positive integer")

    return {
        "status": "pass" if not errors else "fail",
        "contract_kind": "request",
        "source_count": len(source_ids),
        "errors": errors,
    }


RESULT_KEYS = {
    "schema_version",
    "request_id",
    "operation",
    "processing_mode",
    "status",
    "target_root",
    "sources",
    "items",
    "matches",
    "fusion_records",
    "writes",
    "validation",
    "receipt",
    "unresolved",
}
ITEM_KEYS = {"source_id", "status", "artifacts", "error"}
ARTIFACT_KEYS = {"relative_path", "sha256", "media_type"}
MATCH_KEYS = {"source_id", "location", "score", "readback"}
FUSION_KEYS = {"record_id", "source_ids", "statement", "provenance", "conflict_status"}
WRITE_KEYS = {"action", "relative_path", "sha256", "readback"}
VALIDATION_KEYS = {"check", "status", "evidence"}
RECEIPT_KEYS = {"input_digest", "actions", "checkpoints", "incomplete"}


def validate_result(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    result = _object(payload, "result", errors)
    _exact_keys(result, "result", RESULT_KEYS, errors)
    if result.get("schema_version") != "wb-knowledge-result/v1":
        errors.append("schema_version must be wb-knowledge-result/v1")
    _non_empty_string(result.get("request_id"), "request_id", errors)
    operation = result.get("operation")
    if operation not in OPERATIONS:
        errors.append("operation is invalid")
    mode = result.get("processing_mode")
    if mode not in PROCESSING_MODES:
        errors.append("processing_mode is invalid")
    status = result.get("status")
    if status not in {"success", "partial", "blocked", "failed"}:
        errors.append("status is invalid")

    source_ids = _validate_source_set(result.get("sources"), operation, mode, errors)
    target_root = result.get("target_root")
    if target_root is not None:
        _explicit_root(target_root, "target_root", errors)

    items = _object_array(result.get("items"), "items", errors)
    item_ids: list[str] = []
    for index, item in enumerate(items):
        field = f"items[{index}]"
        _exact_keys(item, field, ITEM_KEYS, errors)
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or source_id not in source_ids:
            errors.append(f"{field}.source_id must reference sources")
        else:
            item_ids.append(source_id)
        item_status = item.get("status")
        if item_status not in {"success", "skipped", "blocked", "failed"}:
            errors.append(f"{field}.status is invalid")
        artifacts = _object_array(item.get("artifacts"), f"{field}.artifacts", errors)
        for artifact_index, artifact in enumerate(artifacts):
            artifact_field = f"{field}.artifacts[{artifact_index}]"
            _exact_keys(artifact, artifact_field, ARTIFACT_KEYS, errors)
            _safe_relative(artifact.get("relative_path"), f"{artifact_field}.relative_path", errors)
            _digest(artifact.get("sha256"), f"{artifact_field}.sha256", errors)
            media_type = artifact.get("media_type")
            if not isinstance(media_type, str) or MEDIA_TYPE_RE.fullmatch(media_type) is None:
                errors.append(f"{artifact_field}.media_type must be a MIME type")
        error = item.get("error")
        if item_status in {"blocked", "failed"}:
            _non_empty_string(error, f"{field}.error", errors)
        elif error is not None:
            errors.append(f"{field}.error must be null for successful/skipped items")
        if item_status == "success" and operation in {"ingest", "sync"} and not artifacts:
            errors.append(f"{field} successful ingest/sync requires artifacts")
    if len(item_ids) != len(set(item_ids)):
        errors.append("items may reference each source at most once")

    matches = _object_array(result.get("matches"), "matches", errors)
    for index, match in enumerate(matches):
        field = f"matches[{index}]"
        _exact_keys(match, field, MATCH_KEYS, errors)
        if match.get("source_id") not in source_ids:
            errors.append(f"{field}.source_id must reference sources")
        _non_empty_string(match.get("location"), f"{field}.location", errors)
        score = match.get("score")
        if score is not None and (
            isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 1
        ):
            errors.append(f"{field}.score must be null or between 0 and 1")
        if not isinstance(match.get("readback"), bool):
            errors.append(f"{field}.readback must be boolean")
        if status == "success" and match.get("readback") is not True:
            errors.append(f"{field} success requires source readback")

    fusion_records = _object_array(result.get("fusion_records"), "fusion_records", errors)
    record_ids: list[str] = []
    for index, record in enumerate(fusion_records):
        field = f"fusion_records[{index}]"
        _exact_keys(record, field, FUSION_KEYS, errors)
        record_id = record.get("record_id")
        if _non_empty_string(record_id, f"{field}.record_id", errors):
            record_ids.append(record_id)
        record_sources = _string_array(record.get("source_ids"), f"{field}.source_ids", errors)
        if not record_sources:
            errors.append(f"{field}.source_ids must not be empty")
        unknown = sorted(set(record_sources) - source_ids)
        if unknown:
            errors.append(f"{field} references unknown source(s): {', '.join(unknown)}")
        _non_empty_string(record.get("statement"), f"{field}.statement", errors)
        provenance = _string_array(record.get("provenance"), f"{field}.provenance", errors)
        if not provenance:
            errors.append(f"{field}.provenance must not be empty")
        if record.get("conflict_status") not in {"aligned", "conflicting", "unknown"}:
            errors.append(f"{field}.conflict_status is invalid")
    if len(record_ids) != len(set(record_ids)):
        errors.append("fusion record ids must be unique")
    if operation in SOURCE_OPERATIONS and mode == "fusion" and not fusion_records:
        errors.append("fusion mode requires at least one fusion record")

    writes = _object_array(result.get("writes"), "writes", errors)
    for index, write in enumerate(writes):
        field = f"writes[{index}]"
        _exact_keys(write, field, WRITE_KEYS, errors)
        action = write.get("action")
        if action not in {"create", "update", "index", "skip"}:
            errors.append(f"{field}.action is invalid")
        _safe_relative(write.get("relative_path"), f"{field}.relative_path", errors)
        _digest(write.get("sha256"), f"{field}.sha256", errors)
        readback = write.get("readback")
        if readback not in {"match", "mismatch", "not_applicable"}:
            errors.append(f"{field}.readback is invalid")
        if status == "success" and action != "skip" and readback != "match":
            errors.append(f"{field} successful write requires matching readback")
    if operation not in WRITE_OPERATIONS and writes:
        errors.append("read-only operations must not report writes")
    if operation in WRITE_OPERATIONS and status == "success":
        if target_root is None:
            errors.append("successful write operation requires target_root")
        if not writes:
            errors.append("successful write operation requires at least one write receipt")

    validation = _object_array(result.get("validation"), "validation", errors)
    validation_statuses: list[str] = []
    for index, check in enumerate(validation):
        field = f"validation[{index}]"
        _exact_keys(check, field, VALIDATION_KEYS, errors)
        _non_empty_string(check.get("check"), f"{field}.check", errors)
        check_status = check.get("status")
        if check_status not in {"pass", "fail", "not_run"}:
            errors.append(f"{field}.status is invalid")
        else:
            validation_statuses.append(check_status)
        if not isinstance(check.get("evidence"), str):
            errors.append(f"{field}.evidence must be a string")

    receipt = _object(result.get("receipt"), "receipt", errors)
    _exact_keys(receipt, "receipt", RECEIPT_KEYS, errors)
    _digest(receipt.get("input_digest"), "receipt.input_digest", errors)
    actions = _string_array(receipt.get("actions"), "receipt.actions", errors)
    checkpoints = _string_array(receipt.get("checkpoints"), "receipt.checkpoints", errors)
    incomplete = _string_array(receipt.get("incomplete"), "receipt.incomplete", errors)
    if any(not item.strip() for item in actions + checkpoints + incomplete):
        errors.append("receipt arrays must not contain empty strings")
    unresolved = _string_array(result.get("unresolved"), "unresolved", errors)
    if any(not item.strip() for item in unresolved):
        errors.append("unresolved must not contain empty strings")

    if status == "success":
        if unresolved or incomplete:
            errors.append("success requires unresolved and receipt.incomplete to be empty")
        if not validation or any(item != "pass" for item in validation_statuses):
            errors.append("success requires only passing validation")
        if any(item.get("status") in {"blocked", "failed"} for item in items):
            errors.append("success cannot contain blocked or failed items")
    elif status in {"partial", "blocked", "failed"} and not unresolved:
        errors.append(f"{status} requires unresolved details")

    return {
        "status": "pass" if not errors else "fail",
        "contract_kind": "result",
        "source_count": len(source_ids),
        "item_count": len(items),
        "write_count": len(writes),
        "errors": errors,
    }


def _validate_candidate_binding(value: Any, field: str, errors: list[str]) -> None:
    candidate = _object(value, field, errors)
    _exact_keys(
        candidate,
        field,
        {"candidate_id", "revision", "candidate_digest"},
        errors,
    )
    candidate_id = candidate.get("candidate_id")
    if not isinstance(candidate_id, str) or re.fullmatch(
        r"lc-[0-9]{8}-[0-9a-f]{8,16}", candidate_id
    ) is None:
        errors.append(f"{field}.candidate_id is invalid")
    revision = candidate.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        errors.append(f"{field}.revision must be a positive integer")
    _digest(candidate.get("candidate_digest"), f"{field}.candidate_digest", errors)


def validate_knowledge_plan(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    plan = _object(payload, "knowledge_plan", errors)
    fields = {
        "schema_version", "candidate", "project_id", "knowledge_request",
        "target_refs", "validation_refs", "preview_sha256",
    }
    _exact_keys(plan, "knowledge_plan", fields, errors)
    if plan.get("schema_version") != "KnowledgeChangePlan/v1":
        errors.append("schema_version must be KnowledgeChangePlan/v1")
    _validate_candidate_binding(plan.get("candidate"), "candidate", errors)
    project_id = plan.get("project_id")
    if not isinstance(project_id, str) or re.fullmatch(r"[a-z][a-z0-9-]*", project_id) is None:
        errors.append("project_id is invalid")
    request_check = validate_request(plan.get("knowledge_request"))
    errors.extend(f"knowledge_request: {item}" for item in request_check["errors"])
    request = plan.get("knowledge_request") if isinstance(plan.get("knowledge_request"), dict) else {}
    if request.get("operation") not in WRITE_OPERATIONS:
        errors.append("knowledge_request must use a write operation")
    refs = _string_array(plan.get("target_refs"), "target_refs", errors)
    if not refs:
        errors.append("target_refs must not be empty")
    for index, ref in enumerate(refs):
        _safe_relative(ref, f"target_refs[{index}]", errors)
        if isinstance(project_id, str) and not ref.startswith(f"{project_id}/knowledge/"):
            errors.append(f"target_refs[{index}] must stay inside project knowledge root")
    validation_refs = _string_array(plan.get("validation_refs"), "validation_refs", errors)
    if len(validation_refs) < 3 or len(validation_refs) != len(set(validation_refs)):
        errors.append("validation_refs must contain at least three unique refs")
    _digest(plan.get("preview_sha256"), "preview_sha256", errors)
    return {"status": "pass" if not errors else "fail", "contract_kind": "knowledge-plan", "errors": errors}


def validate_knowledge_receipt(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    receipt = _object(payload, "knowledge_receipt", errors)
    fields = {
        "schema_version", "candidate", "project_id", "status",
        "knowledge_result_ref", "knowledge_result_digest", "target_results",
        "index_readback", "errors",
    }
    _exact_keys(receipt, "knowledge_receipt", fields, errors)
    if receipt.get("schema_version") != "KnowledgeChangeReceipt/v1":
        errors.append("schema_version must be KnowledgeChangeReceipt/v1")
    _validate_candidate_binding(receipt.get("candidate"), "candidate", errors)
    project_id = receipt.get("project_id")
    if not isinstance(project_id, str) or re.fullmatch(r"[a-z][a-z0-9-]*", project_id) is None:
        errors.append("project_id is invalid")
    status = receipt.get("status")
    if status not in {"success", "blocked", "failed"}:
        errors.append("status is invalid")
    target_results = _object_array(receipt.get("target_results"), "target_results", errors)
    for index, row in enumerate(target_results):
        field = f"target_results[{index}]"
        _exact_keys(row, field, {"ref", "before_sha256", "after_sha256", "changed", "readback"}, errors)
        _safe_relative(row.get("ref"), f"{field}.ref", errors)
        for digest_field in ("before_sha256", "after_sha256"):
            if row.get(digest_field) is not None:
                _digest(row.get(digest_field), f"{field}.{digest_field}", errors)
        if not isinstance(row.get("changed"), bool) or not isinstance(row.get("readback"), bool):
            errors.append(f"{field}.changed and readback must be boolean")
    result_ref = receipt.get("knowledge_result_ref")
    result_digest = receipt.get("knowledge_result_digest")
    if result_ref is not None and not isinstance(result_ref, str):
        errors.append("knowledge_result_ref must be null or a string")
    if result_digest is not None:
        _digest(result_digest, "knowledge_result_digest", errors)
    reported_errors = _string_array(receipt.get("errors"), "errors", errors)
    if status == "success":
        if not target_results or any(row.get("readback") is not True for row in target_results):
            errors.append("success requires target readback")
        if receipt.get("index_readback") is not True:
            errors.append("success requires index_readback")
        if not isinstance(result_ref, str) or not result_ref.strip() or result_digest is None:
            errors.append("success requires knowledge result ref and digest")
        if reported_errors:
            errors.append("success requires errors to be empty")
    elif not reported_errors:
        errors.append("blocked or failed receipt requires errors")
    return {"status": "pass" if not errors else "fail", "contract_kind": "knowledge-receipt", "errors": errors}


def validate(payload: Any, kind: str) -> dict[str, Any]:
    if kind == "request":
        return validate_request(payload)
    if kind == "result":
        return validate_result(payload)
    if kind == "knowledge-plan":
        return validate_knowledge_plan(payload)
    return validate_knowledge_receipt(payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Contract JSON path, or - for stdin")
    parser.add_argument(
        "--kind",
        choices=("request", "result", "knowledge-plan", "knowledge-receipt"),
        required=True,
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.read() if args.path == "-" else Path(args.path).read_text(encoding="utf-8")
        checked = validate(json.loads(raw), args.kind)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        checked = {"status": "fail", "contract_kind": args.kind, "errors": [str(exc)]}
    if args.json:
        print(json.dumps(checked, ensure_ascii=False, indent=2, sort_keys=True))
    elif checked["status"] == "pass":
        print(f"PASS: sn-knowledge {args.kind}")
    else:
        for error in checked["errors"]:
            print(f"ERROR: {error}", file=sys.stderr)
    return 0 if checked["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
