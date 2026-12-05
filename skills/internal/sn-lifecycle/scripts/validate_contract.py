#!/usr/bin/env python3
"""Validate portable sn-lifecycle request and receipt contracts."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
WINDOWS_ABSOLUTE_RE = re.compile(r"^[A-Za-z]:[\\/]")
OPERATIONS = {"inventory", "preview", "archive", "restore", "doctor", "cleanup"}
WRITE_OPERATIONS = {"archive", "restore", "cleanup"}
ROLES = {"source", "archive", "quarantine", "state"}
ROLE_ACTIONS = {
    "source": {"inventory", "preview", "archive", "restore", "doctor"},
    "archive": {"inventory", "preview", "archive", "restore", "doctor"},
    "quarantine": {"inventory", "preview", "restore", "doctor", "cleanup"},
    "state": {"inventory", "preview", "doctor", "state_write"},
}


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


def _digest(value: Any, field: str, errors: list[str], *, nullable: bool = False) -> bool:
    if nullable and value is None:
        return True
    valid = isinstance(value, str) and DIGEST_RE.fullmatch(value) is not None
    if not valid:
        suffix = "null or " if nullable else ""
        errors.append(f"{field} must be {suffix}sha256:<64 lowercase hex>")
    return valid


def _safe_relative(value: Any, field: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        errors.append(f"{field} must be a non-empty POSIX relative path")
        return False
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or value == ".":
        errors.append(f"{field} must stay inside its registered root")
        return False
    return True


def _absolute_local_path(value: Any, field: str, errors: list[str]) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{field} must be an absolute local path")
        return None
    candidate = Path(value)
    if not candidate.is_absolute() and WINDOWS_ABSOLUTE_RE.match(value) is None:
        errors.append(f"{field} must be an absolute local path")
        return None
    if WINDOWS_ABSOLUTE_RE.match(value) is not None and not candidate.is_absolute():
        errors.append(f"{field} is not an absolute path on the current host")
        return None
    resolved = candidate.resolve(strict=False)
    anchor = Path(candidate.anchor).resolve(strict=False)
    if resolved == anchor:
        errors.append(f"{field} must not be a filesystem root")
    try:
        home = Path.home().resolve(strict=False)
    except (OSError, RuntimeError):
        home = None
    if home is not None and resolved == home:
        errors.append(f"{field} must not be the user home root")
    if candidate.is_symlink():
        errors.append(f"{field} must not be a symlink")
    if candidate.exists() and not candidate.is_dir():
        errors.append(f"{field} must be a directory")
    return resolved


ROOT_KEYS = {"root_id", "path", "role", "owner", "allowed_actions"}
REQUEST_KEYS = {
    "schema_version",
    "transaction_id",
    "operation",
    "registered_roots",
    "selection",
    "plan_digest",
    "authorization_ref",
    "options",
}
SELECTION_KEYS = {"root_ids", "relative_paths", "archive_id", "period"}
OPTION_KEYS = {"archive_format", "source_disposition", "max_entries", "restore_test", "follow_symlinks"}


def validate_request(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    request = _object(payload, "request", errors)
    _exact_keys(request, "request", REQUEST_KEYS, errors)
    if request.get("schema_version") != "wb-lifecycle-request/v1":
        errors.append("schema_version must be wb-lifecycle-request/v1")
    _non_empty_string(request.get("transaction_id"), "transaction_id", errors)
    operation = request.get("operation")
    if operation not in OPERATIONS:
        errors.append("operation is invalid")

    roots = _object_array(request.get("registered_roots"), "registered_roots", errors)
    if not roots:
        errors.append("registered_roots must not be empty")
    roots_by_id: dict[str, dict[str, Any]] = {}
    resolved_by_id: dict[str, Path] = {}
    for index, root in enumerate(roots):
        field = f"registered_roots[{index}]"
        _exact_keys(root, field, ROOT_KEYS, errors)
        root_id = root.get("root_id")
        if not isinstance(root_id, str) or IDENTIFIER_RE.fullmatch(root_id) is None:
            errors.append(f"{field}.root_id is invalid")
            root_id = None
        elif root_id in roots_by_id:
            errors.append(f"duplicate root_id: {root_id}")
        else:
            roots_by_id[root_id] = root
        resolved = _absolute_local_path(root.get("path"), f"{field}.path", errors)
        if root_id is not None and resolved is not None:
            resolved_by_id[root_id] = resolved
        role = root.get("role")
        if role not in ROLES:
            errors.append(f"{field}.role is invalid")
        _non_empty_string(root.get("owner"), f"{field}.owner", errors)
        actions = _string_array(root.get("allowed_actions"), f"{field}.allowed_actions", errors)
        if not actions:
            errors.append(f"{field}.allowed_actions must not be empty")
        if len(actions) != len(set(actions)):
            errors.append(f"{field}.allowed_actions must be unique")
        if role in ROLE_ACTIONS:
            invalid = sorted(set(actions) - ROLE_ACTIONS[role])
            if invalid:
                errors.append(
                    f"{field}.allowed_actions invalid for {role}: {', '.join(invalid)}"
                )

    resolved_items = sorted(resolved_by_id.items())
    for offset, (left_id, left) in enumerate(resolved_items):
        for right_id, right in resolved_items[offset + 1 :]:
            try:
                nested = left == right or left.is_relative_to(right) or right.is_relative_to(left)
            except (OSError, ValueError):
                nested = False
            if nested:
                errors.append(f"registered roots overlap: {left_id}, {right_id}")

    selection = _object(request.get("selection"), "selection", errors)
    _exact_keys(selection, "selection", SELECTION_KEYS, errors)
    selected_ids = _string_array(selection.get("root_ids"), "selection.root_ids", errors)
    if not selected_ids:
        errors.append("selection.root_ids must not be empty")
    if len(selected_ids) != len(set(selected_ids)):
        errors.append("selection.root_ids must be unique")
    unknown_ids = sorted(set(selected_ids) - set(roots_by_id))
    if unknown_ids:
        errors.append(f"selection references unregistered root(s): {', '.join(unknown_ids)}")
    for root_id in selected_ids:
        root = roots_by_id.get(root_id)
        if root is None or operation not in OPERATIONS:
            continue
        if operation not in set(root.get("allowed_actions", [])):
            errors.append(f"root {root_id} does not allow {operation}")

    relative_paths = _string_array(
        selection.get("relative_paths"), "selection.relative_paths", errors
    )
    if len(relative_paths) != len(set(relative_paths)):
        errors.append("selection.relative_paths must be unique")
    for index, relative in enumerate(relative_paths):
        _safe_relative(relative, f"selection.relative_paths[{index}]", errors)
    if operation in WRITE_OPERATIONS and not relative_paths:
        errors.append(f"{operation} requires an explicit non-empty relative path selection")

    archive_id = selection.get("archive_id")
    if archive_id is not None and (
        not isinstance(archive_id, str) or not archive_id.strip()
    ):
        errors.append("selection.archive_id must be null or a non-empty string")
    if operation in {"restore", "cleanup"} and not isinstance(archive_id, str):
        errors.append(f"{operation} requires selection.archive_id")
    period = selection.get("period")
    if period is not None and (not isinstance(period, str) or not period.strip()):
        errors.append("selection.period must be null or a non-empty string")

    plan_digest = request.get("plan_digest")
    authorization_ref = request.get("authorization_ref")
    if operation in WRITE_OPERATIONS:
        _digest(plan_digest, "plan_digest", errors)
        _non_empty_string(authorization_ref, "authorization_ref", errors)
    else:
        if plan_digest is not None:
            errors.append("read-only operation plan_digest must be null")
        if authorization_ref is not None:
            errors.append("read-only operation authorization_ref must be null")

    options = _object(request.get("options"), "options", errors)
    _exact_keys(options, "options", OPTION_KEYS, errors)
    if options.get("archive_format") not in {"tar.gz", "directory"}:
        errors.append("options.archive_format is invalid")
    disposition = options.get("source_disposition")
    if disposition not in {"keep", "quarantine"}:
        errors.append("options.source_disposition is invalid")
    maximum = options.get("max_entries")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 1:
        errors.append("options.max_entries must be a positive integer")
    if not isinstance(options.get("restore_test"), bool):
        errors.append("options.restore_test must be boolean")
    if options.get("follow_symlinks") is not False:
        errors.append("options.follow_symlinks must be false")

    roles = {root.get("role") for root in roots}
    selected_roles = {
        roots_by_id[root_id].get("role")
        for root_id in selected_ids
        if root_id in roots_by_id
    }
    if operation == "archive":
        if "source" not in selected_roles:
            errors.append("archive selection must contain a source root")
        if "archive" not in roles:
            errors.append("archive requires a registered archive root")
        elif not any(
            root.get("role") == "archive"
            and "archive" in set(root.get("allowed_actions", []))
            for root in roots
        ):
            errors.append("registered archive root does not allow archive")
        if disposition == "quarantine" and "quarantine" not in roles:
            errors.append("quarantine disposition requires a registered quarantine root")
    if operation == "restore":
        if "source" not in selected_roles:
            errors.append("restore selection must contain a source target root")
        if "archive" not in roles:
            errors.append("restore requires a registered archive root")
        elif not any(
            root.get("role") == "archive"
            and "restore" in set(root.get("allowed_actions", []))
            for root in roots
        ):
            errors.append("registered archive root does not allow restore")
    if operation == "cleanup":
        if "quarantine" not in selected_roles:
            errors.append("cleanup selection must contain a quarantine root")
        if "archive" not in roles:
            errors.append("cleanup requires a registered archive root")
        if not any(
            root.get("role") == "quarantine"
            and "cleanup" in set(root.get("allowed_actions", []))
            for root in roots
        ):
            errors.append("registered quarantine root does not allow cleanup")
        if options.get("restore_test") is not True:
            errors.append("cleanup requires options.restore_test=true")

    return {
        "status": "pass" if not errors else "fail",
        "contract_kind": "request",
        "root_count": len(roots_by_id),
        "selected_root_count": len(set(selected_ids)),
        "errors": errors,
    }


SNAPSHOT_KEYS = {"entries", "size_bytes", "sha256"}
TARGET_KEYS = {"root_id", "relative_path", "action", "outcome", "before", "after", "archive_id", "error"}
RESTORE_TEST_KEYS = {"status", "restored_sha256", "error"}
RECONCILE_KEYS = {"status", "observed_sha256", "action", "error"}
ARCHIVE_KEYS = {
    "archive_id",
    "archive_root_id",
    "relative_path",
    "manifest_sha256",
    "payload_sha256",
    "health",
    "restore_test",
    "reconcile",
}
VALIDATION_KEYS = {"check", "status", "evidence"}
RECEIPT_KEYS = {
    "schema_version",
    "transaction_id",
    "operation",
    "status",
    "registry_digest",
    "plan_digest",
    "targets",
    "archives",
    "validation",
    "checkpoints",
    "unresolved",
}


def _validate_snapshot(value: Any, field: str, errors: list[str]) -> dict[str, Any] | None:
    if value is None:
        return None
    snapshot = _object(value, field, errors)
    _exact_keys(snapshot, field, SNAPSHOT_KEYS, errors)
    entries = snapshot.get("entries")
    if isinstance(entries, bool) or not isinstance(entries, int) or entries < 0:
        errors.append(f"{field}.entries must be a non-negative integer")
    size_bytes = snapshot.get("size_bytes")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
        errors.append(f"{field}.size_bytes must be a non-negative integer")
    _digest(snapshot.get("sha256"), f"{field}.sha256", errors)
    return snapshot


def validate_receipt(payload: Any) -> dict[str, Any]:
    errors: list[str] = []
    receipt = _object(payload, "receipt", errors)
    _exact_keys(receipt, "receipt", RECEIPT_KEYS, errors)
    if receipt.get("schema_version") != "wb-lifecycle-receipt/v1":
        errors.append("schema_version must be wb-lifecycle-receipt/v1")
    _non_empty_string(receipt.get("transaction_id"), "transaction_id", errors)
    operation = receipt.get("operation")
    if operation not in OPERATIONS:
        errors.append("operation is invalid")
    status = receipt.get("status")
    if status not in {"success", "baseline", "partial", "blocked", "failed"}:
        errors.append("status is invalid")
    _digest(receipt.get("registry_digest"), "registry_digest", errors)
    plan_digest = receipt.get("plan_digest")
    if operation in WRITE_OPERATIONS | {"preview"}:
        _digest(plan_digest, "plan_digest", errors)
    elif plan_digest is not None:
        errors.append("inventory/doctor plan_digest must be null")

    targets = _object_array(receipt.get("targets"), "targets", errors)
    target_keys: list[tuple[Any, Any, Any]] = []
    target_by_archive: dict[str, list[dict[str, Any]]] = {}
    allowed_actions = {
        "inventory": {"inventory"},
        "preview": {"preview"},
        "archive": {"archive", "quarantine"},
        "restore": {"restore"},
        "doctor": {"doctor"},
        "cleanup": {"cleanup"},
    }.get(operation, set())
    for index, target in enumerate(targets):
        field = f"targets[{index}]"
        _exact_keys(target, field, TARGET_KEYS, errors)
        _non_empty_string(target.get("root_id"), f"{field}.root_id", errors)
        _safe_relative(target.get("relative_path"), f"{field}.relative_path", errors)
        action = target.get("action")
        if action not in {"inventory", "preview", "archive", "quarantine", "restore", "doctor", "cleanup"}:
            errors.append(f"{field}.action is invalid")
        elif action not in allowed_actions:
            errors.append(f"{field}.action does not match operation {operation}")
        outcome = target.get("outcome")
        if outcome not in {"observed", "planned", "applied", "skipped", "blocked", "failed", "rolled_back"}:
            errors.append(f"{field}.outcome is invalid")
        before = _validate_snapshot(target.get("before"), f"{field}.before", errors)
        after = _validate_snapshot(target.get("after"), f"{field}.after", errors)
        archive_id = target.get("archive_id")
        if archive_id is not None and (
            not isinstance(archive_id, str) or not archive_id.strip()
        ):
            errors.append(f"{field}.archive_id must be null or a non-empty string")
        elif isinstance(archive_id, str):
            target_by_archive.setdefault(archive_id, []).append(target)
        error = target.get("error")
        if outcome in {"blocked", "failed", "rolled_back"}:
            _non_empty_string(error, f"{field}.error", errors)
        elif error is not None:
            errors.append(f"{field}.error must be null for {outcome}")
        if action in {"archive", "restore", "cleanup"} and outcome == "applied" and not archive_id:
            errors.append(f"{field} applied action requires archive_id")
        target_keys.append((target.get("root_id"), target.get("relative_path"), action))
        if action == "archive" and outcome == "applied" and before is None:
            errors.append(f"{field} applied archive requires before snapshot")
        if action == "restore" and outcome == "applied" and after is None:
            errors.append(f"{field} applied restore requires after snapshot")
    if len(target_keys) != len(set(target_keys)):
        errors.append("target root/path/action tuples must be unique")

    archives = _object_array(receipt.get("archives"), "archives", errors)
    archives_by_id: dict[str, dict[str, Any]] = {}
    for index, archive in enumerate(archives):
        field = f"archives[{index}]"
        _exact_keys(archive, field, ARCHIVE_KEYS, errors)
        archive_id = archive.get("archive_id")
        if not isinstance(archive_id, str) or not archive_id.strip():
            errors.append(f"{field}.archive_id is required")
            archive_id = None
        elif archive_id in archives_by_id:
            errors.append(f"duplicate archive_id: {archive_id}")
        else:
            archives_by_id[archive_id] = archive
        _non_empty_string(archive.get("archive_root_id"), f"{field}.archive_root_id", errors)
        _safe_relative(archive.get("relative_path"), f"{field}.relative_path", errors)
        manifest_ok = _digest(
            archive.get("manifest_sha256"), f"{field}.manifest_sha256", errors, nullable=True
        )
        payload_ok = _digest(
            archive.get("payload_sha256"), f"{field}.payload_sha256", errors, nullable=True
        )
        health = archive.get("health")
        if health not in {"unverified", "healthy", "degraded", "corrupt", "missing", "orphaned"}:
            errors.append(f"{field}.health is invalid")
        if health == "healthy" and (
            not manifest_ok
            or not payload_ok
            or archive.get("manifest_sha256") is None
            or archive.get("payload_sha256") is None
        ):
            errors.append(f"{field} healthy archive requires manifest and payload digests")

        restore_test = _object(archive.get("restore_test"), f"{field}.restore_test", errors)
        _exact_keys(restore_test, f"{field}.restore_test", RESTORE_TEST_KEYS, errors)
        restore_status = restore_test.get("status")
        if restore_status not in {"not_run", "passed", "failed"}:
            errors.append(f"{field}.restore_test.status is invalid")
        _digest(
            restore_test.get("restored_sha256"),
            f"{field}.restore_test.restored_sha256",
            errors,
            nullable=True,
        )
        restore_error = restore_test.get("error")
        if restore_status == "passed":
            if restore_test.get("restored_sha256") is None:
                errors.append(f"{field} passed restore-test requires restored_sha256")
            if restore_error is not None:
                errors.append(f"{field} passed restore-test error must be null")
        elif restore_status == "failed":
            _non_empty_string(restore_error, f"{field}.restore_test.error", errors)
            if health == "healthy":
                errors.append(f"{field} failed restore-test cannot be healthy")
        elif restore_status == "not_run" and (
            restore_test.get("restored_sha256") is not None or restore_error is not None
        ):
            errors.append(f"{field} not_run restore-test must not claim digest or error")

        reconcile = _object(archive.get("reconcile"), f"{field}.reconcile", errors)
        _exact_keys(reconcile, f"{field}.reconcile", RECONCILE_KEYS, errors)
        reconcile_status = reconcile.get("status")
        if reconcile_status not in {"not_run", "matched", "metadata_repaired", "action_required"}:
            errors.append(f"{field}.reconcile.status is invalid")
        _digest(
            reconcile.get("observed_sha256"),
            f"{field}.reconcile.observed_sha256",
            errors,
            nullable=True,
        )
        reconcile_action = reconcile.get("action")
        reconcile_error = reconcile.get("error")
        if reconcile_status == "matched":
            if reconcile.get("observed_sha256") is None:
                errors.append(f"{field} matched reconcile requires observed_sha256")
            if reconcile_action is not None or reconcile_error is not None:
                errors.append(f"{field} matched reconcile must not claim action or error")
        elif reconcile_status == "metadata_repaired":
            if reconcile.get("observed_sha256") is None:
                errors.append(f"{field} metadata_repaired requires observed_sha256")
            _non_empty_string(reconcile_action, f"{field}.reconcile.action", errors)
            if reconcile_error is not None:
                errors.append(f"{field} metadata_repaired error must be null")
        elif reconcile_status == "action_required":
            _non_empty_string(reconcile_action, f"{field}.reconcile.action", errors)
            _non_empty_string(reconcile_error, f"{field}.reconcile.error", errors)
        elif reconcile_status == "not_run" and any(
            value is not None
            for value in (reconcile.get("observed_sha256"), reconcile_action, reconcile_error)
        ):
            errors.append(f"{field} not_run reconcile must not claim evidence")

    for archive_id in sorted(set(target_by_archive) - set(archives_by_id)):
        errors.append(f"target references unknown archive_id: {archive_id}")

    for archive_id, archive_targets in target_by_archive.items():
        archive = archives_by_id.get(archive_id)
        if archive is None:
            continue
        restored = archive.get("restore_test", {}).get("restored_sha256")
        for target in archive_targets:
            if target.get("action") == "archive" and target.get("outcome") == "applied":
                before = target.get("before")
                if restored is not None and isinstance(before, dict) and restored != before.get("sha256"):
                    errors.append(f"archive {archive_id} restore-test digest differs from source snapshot")
            if target.get("action") == "restore" and target.get("outcome") == "applied":
                after = target.get("after")
                if restored is not None and isinstance(after, dict) and restored != after.get("sha256"):
                    errors.append(f"archive {archive_id} restored target digest differs from restore-test")

    validation = _object_array(receipt.get("validation"), "validation", errors)
    validation_by_name: dict[str, str] = {}
    for index, check in enumerate(validation):
        field = f"validation[{index}]"
        _exact_keys(check, field, VALIDATION_KEYS, errors)
        name = check.get("check")
        if _non_empty_string(name, f"{field}.check", errors):
            if name in validation_by_name:
                errors.append(f"duplicate validation check: {name}")
            else:
                validation_by_name[name] = check.get("status")
        if check.get("status") not in {"pass", "fail", "not_run"}:
            errors.append(f"{field}.status is invalid")
        if not isinstance(check.get("evidence"), str):
            errors.append(f"{field}.evidence must be a string")

    checkpoints = _string_array(receipt.get("checkpoints"), "checkpoints", errors)
    unresolved = _string_array(receipt.get("unresolved"), "unresolved", errors)
    if any(not item.strip() for item in checkpoints + unresolved):
        errors.append("checkpoints and unresolved must not contain empty strings")

    if status in {"success", "baseline"}:
        if unresolved:
            errors.append(f"{status} requires unresolved to be empty")
        if not validation or any(value != "pass" for value in validation_by_name.values()):
            errors.append(f"{status} requires only passing validation")
        if not checkpoints:
            errors.append(f"{status} requires at least one verified checkpoint")
        if any(target.get("outcome") in {"blocked", "failed", "rolled_back"} for target in targets):
            errors.append(f"{status} cannot contain blocked, failed, or rolled_back targets")
    elif status in {"partial", "blocked", "failed"} and not unresolved:
        errors.append(f"{status} requires unresolved details")

    if status == "baseline" and operation != "inventory":
        errors.append("baseline is only valid for inventory")
    if operation == "preview" and status == "success":
        if any(target.get("outcome") != "planned" for target in targets):
            errors.append("preview success may only contain planned targets")
    if operation in {"inventory", "doctor"} and any(
        target.get("outcome") in {"planned", "applied", "rolled_back"} for target in targets
    ):
        errors.append(f"{operation} must not report mutating outcomes")

    if operation == "archive" and status == "success":
        if not archives:
            errors.append("archive success requires archive receipts")
        if any(archive.get("health") != "healthy" for archive in archives):
            errors.append("archive success requires every archive healthy")
        if not any(
            target.get("action") == "archive" and target.get("outcome") in {"applied", "skipped"}
            for target in targets
        ):
            errors.append("archive success requires an applied or skipped archive target")
    if operation == "restore" and status == "success":
        if not archives or any(archive.get("health") != "healthy" for archive in archives):
            errors.append("restore success requires healthy archive receipts")
        if any(archive.get("restore_test", {}).get("status") != "passed" for archive in archives):
            errors.append("restore success requires passed restore-test evidence")
        if validation_by_name.get("restore-readback") != "pass":
            errors.append("restore success requires restore-readback validation")
    if operation == "cleanup" and status == "success":
        required_checks = {"checksum", "restore-test", "reconcile", "cleanup-scope"}
        missing_checks = sorted(
            check for check in required_checks if validation_by_name.get(check) != "pass"
        )
        if missing_checks:
            errors.append(f"cleanup success missing passing checks: {', '.join(missing_checks)}")
        for archive in archives:
            if archive.get("health") != "healthy":
                errors.append("cleanup success requires healthy archives")
            if archive.get("restore_test", {}).get("status") != "passed":
                errors.append("cleanup success requires passed restore-test")
            if archive.get("reconcile", {}).get("status") != "matched":
                errors.append("cleanup success requires matched reconcile")

    return {
        "status": "pass" if not errors else "fail",
        "contract_kind": "receipt",
        "target_count": len(targets),
        "archive_count": len(archives_by_id),
        "errors": errors,
    }


def validate(payload: Any, kind: str) -> dict[str, Any]:
    return validate_request(payload) if kind == "request" else validate_receipt(payload)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="Contract JSON path, or - for stdin")
    parser.add_argument("--kind", choices=("request", "receipt"), required=True)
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
        print(f"PASS: sn-lifecycle {args.kind}")
    else:
        for error in checked["errors"]:
            print(f"ERROR: {error}", file=sys.stderr)
    return 0 if checked["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
