"""Versioned TaskRecord codec and low-level local history storage."""
from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from apps.workspace.paths import WB_ROOT
from apps.workspace.route_envelope import normalize_execution_grant

try:  # macOS/Linux local TUI processes share one task-history write lock.
    import fcntl
except ImportError:  # pragma: no cover - Workbench currently targets Unix-like hosts.
    fcntl = None  # type: ignore[assignment]


CURRENT_SCHEMA_VERSION = 2
TASK_ID_RE = re.compile(r"^task-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
GIT_COMMIT_RE = re.compile(r"^[0-9a-f]{7,64}$")
LEARNING_CANDIDATE_RE = re.compile(r"^lc-[0-9]{8}-[0-9a-f]{8,16}$")
LEARNING_FINGERPRINT_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
SAFE_SEGMENT_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]*$")
CLIENT_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
INPUT_KINDS = {"text", "image_understanding"}
EXPECTATION_SOURCES = {"explicit", "derived_from_goal", "unavailable"}
EXPECTATION_STATUSES = {"met", "partial", "not_met", "unknown"}
CRITERION_STATUSES = {"met", "partial", "not_met", "not_evaluated"}
AUTHORIZATION_SCOPES = {
    "read_only",
    "local_write",
    "git_local",
    "remote_write",
    "mixed",
    "unknown",
}
ROUTING_TRACE_STATUSES = {"recorded", "unavailable", "not_applicable"}
ROUTING_QUALITY_VALUES = {"correct", "incorrect", "unknown"}
SCHEMA_ROOT = WB_ROOT / "apps" / "agent" / "conf" / "task-record"


class TaskHistoryError(ValueError):
    """TaskRecord data or local storage state is invalid."""


def safe_segment(value: str, *, label: str) -> str:
    text = str(value).strip()
    if not SAFE_SEGMENT_RE.fullmatch(text) or text in {".", ".."}:
        raise TaskHistoryError(f"{label} must be a safe path segment: {value!r}")
    return text


def is_portable_path(value: object) -> bool:
    """Return whether a stored path/reference is independent of one machine's checkout root."""
    text = str(value or "").strip()
    if not text:
        return False
    raw = Path(text)
    return not raw.is_absolute() and ".." not in raw.parts


class TaskRecordCodec:
    """Validate and normalize the only supported runtime format, TaskRecord V2."""

    @staticmethod
    def schema_path(version: int) -> Path:
        return SCHEMA_ROOT / f"v{version}.schema.json"

    @classmethod
    def schema_registry_errors(cls) -> list[str]:
        errors: list[str] = []
        for version in (CURRENT_SCHEMA_VERSION,):
            path = cls.schema_path(version)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                errors.append(f"missing TaskRecord schema: {path}")
                continue
            except json.JSONDecodeError as exc:
                errors.append(f"invalid TaskRecord schema JSON: {path}: {exc}")
                continue
            if not isinstance(payload, dict):
                errors.append(f"TaskRecord schema root must be object: {path}")
            elif payload.get("$id") != f"https://sinan.local/schemas/task-record/v{version}":
                errors.append(f"TaskRecord schema has unexpected $id: {path}")
        return errors

    @staticmethod
    def project_ids(record: dict[str, Any]) -> list[str]:
        scope = record.get("scope")
        if isinstance(scope, dict) and isinstance(scope.get("project_ids"), list):
            return [str(item) for item in scope["project_ids"] if isinstance(item, str) and item]
        return []

    @staticmethod
    def effective_outcome(record: dict[str, Any]) -> str:
        """Project the current outcome while preserving the original Agent assessment."""
        assessment = str((record.get("agent_assessment") or {}).get("status") or "unknown")
        feedback = record.get("user_feedback") or {}
        completion = str(feedback.get("completion") or "unknown")
        satisfaction = str(feedback.get("satisfaction") or "unknown")
        if assessment == "success":
            if completion == "not_completed" or satisfaction == "unsatisfied":
                return "failed"
            if completion == "partial" or satisfaction == "partial":
                return "partial"
        return assessment

    @classmethod
    def normalize(cls, record: dict[str, Any]) -> dict[str, Any]:
        version = record.get("schema_version")
        classification = record.get("classification")
        classification = classification if isinstance(classification, dict) else {}
        scope = record.get("scope")
        scope = scope if isinstance(scope, dict) else {}
        expectation = record.get("expectation")
        expectation = expectation if isinstance(expectation, dict) else {}
        expectation_assessment = expectation.get("assessment")
        expectation_assessment = (
            expectation_assessment if isinstance(expectation_assessment, dict) else {}
        )
        routing = record.get("routing_trace")
        routing = routing if isinstance(routing, dict) else {}
        final_owner = routing.get("final_owner")
        final_owner = final_owner if isinstance(final_owner, dict) else {}
        feedback = record.get("user_feedback")
        feedback = feedback if isinstance(feedback, dict) else {}
        return {
            "schema_version": version,
            "task_id": record.get("task_id"),
            "project_id": record.get("project_id"),
            "project_ids": cls.project_ids(record),
            "scope_kind": scope.get("kind"),
            "task_type": classification.get("task_type"),
            "tags": list(classification.get("tags") or []),
            "title": record.get("title"),
            "expectation_source": expectation.get("source"),
            "expectation_status": expectation_assessment.get("status"),
            "routing_status": routing.get("status"),
            "final_owner_skill": final_owner.get("skill"),
            "agent_assessment": (record.get("agent_assessment") or {}).get("status"),
            "effective_outcome": cls.effective_outcome(record),
            "evidence_source": (record.get("evidence_quality") or {}).get("source"),
            "input_completeness": (record.get("evidence_quality") or {}).get("input_completeness"),
            "git_evidence_status": (record.get("git_evidence") or {}).get("status"),
            "lifecycle_status": record.get("lifecycle_status"),
            "feedback_status": feedback.get("status"),
            "user_completion": feedback.get("completion"),
            "user_satisfaction": feedback.get("satisfaction"),
            "user_routing_quality": feedback.get("routing_quality"),
            "user_expected_skill": feedback.get("expected_skill"),
            "finalized_at": record.get("finalized_at"),
            "updated_at": record.get("updated_at"),
        }

    @classmethod
    def validate(cls, record: dict[str, Any]) -> list[str]:
        errors: list[str] = []
        version = record.get("schema_version")
        if version != CURRENT_SCHEMA_VERSION:
            return [f"unsupported schema_version: {version!r}"]
        expected_keys = {
            "schema_version",
            "task_id",
            "project_id",
            "scope",
            "classification",
            "relations",
            "title",
            "goal",
            "expectation",
            "original_inputs",
            "routing_trace",
            "execution_process",
            "agent_assessment",
            "execution_result",
            "evidence_quality",
            "git_evidence",
            "decision_context",
            "user_feedback",
            "learning_signal",
            "extensions",
            "lifecycle_status",
            "provenance",
            "safety",
            "created_at",
            "finalized_at",
            "updated_at",
        }
        unexpected = sorted(set(record) - expected_keys)
        if unexpected:
            errors.append(f"unexpected top-level field(s): {', '.join(unexpected)}")
        required_strings = (
            "task_id",
            "project_id",
            "title",
            "goal",
            "lifecycle_status",
            "created_at",
            "finalized_at",
            "updated_at",
        )
        for key in required_strings:
            if not isinstance(record.get(key), str) or not str(record.get(key)).strip():
                errors.append(f"{key} must be a non-empty string")
        for key in ("created_at", "finalized_at", "updated_at"):
            try:
                datetime.fromisoformat(str(record.get(key)))
            except ValueError:
                errors.append(f"{key} must be an ISO-8601 timestamp")
        task_id = str(record.get("task_id") or "")
        if task_id and not TASK_ID_RE.fullmatch(task_id):
            errors.append("task_id has invalid format")
        try:
            safe_segment(str(record.get("project_id") or ""), label="project_id")
        except TaskHistoryError as exc:
            errors.append(str(exc))
        original_inputs = record.get("original_inputs")
        if not isinstance(original_inputs, list) or not original_inputs:
            errors.append("original_inputs must be a non-empty list")
        else:
            for index, item in enumerate(original_inputs, start=1):
                if not isinstance(item, dict):
                    errors.append(f"original_inputs[{index}] must be an object")
                    continue
                if item.get("sequence") != index:
                    errors.append(f"original_inputs[{index}].sequence must be {index}")
                if item.get("kind") not in INPUT_KINDS:
                    errors.append(f"original_inputs[{index}].kind is invalid")
                if not isinstance(item.get("text"), str) or not item.get("text"):
                    errors.append(f"original_inputs[{index}].text must be non-empty")
                if not isinstance(item.get("redaction_applied"), bool):
                    errors.append(f"original_inputs[{index}].redaction_applied must be boolean")
        for key in (
            "expectation",
            "routing_trace",
            "execution_process",
            "agent_assessment",
            "execution_result",
            "evidence_quality",
            "git_evidence",
            "decision_context",
            "user_feedback",
            "learning_signal",
            "provenance",
            "safety",
        ):
            if not isinstance(record.get(key), dict):
                errors.append(f"{key} must be an object")
        process = record.get("execution_process")
        if isinstance(process, dict) and (not isinstance(process.get("steps"), list) or not process.get("steps")):
            errors.append("execution_process.steps must be a non-empty list")
        elif isinstance(process, dict):
            for index, step in enumerate(process["steps"], start=1):
                if not isinstance(step, dict):
                    errors.append(f"execution_process.steps[{index}] must be an object")
                    continue
                required_step_fields = {
                    "sequence",
                    "skill",
                    "why",
                    "what",
                    "how",
                    "status",
                    "result",
                }
                allowed_step_fields = required_step_fields | {"stage", "failure_code"}
                if not required_step_fields.issubset(step) or set(step) - allowed_step_fields:
                    errors.append(
                        f"execution_process.steps[{index}] has unexpected or missing fields"
                    )
                if step.get("sequence") != index:
                    errors.append(f"execution_process.steps[{index}].sequence must be {index}")
                for key in ("skill", "why", "what", "how"):
                    if not isinstance(step.get(key), str) or not step.get(key):
                        errors.append(f"execution_process.steps[{index}].{key} must be non-empty")
                if step.get("status") not in {"completed", "partial", "failed", "skipped"}:
                    errors.append(f"execution_process.steps[{index}].status is invalid")
                if not isinstance(step.get("result"), str) or not step.get("result").strip():
                    errors.append(f"execution_process.steps[{index}].result must be a non-empty string")
                for key in ("stage", "failure_code"):
                    if key not in step:
                        continue
                    value = step.get(key)
                    if not isinstance(value, str) or not value.strip():
                        errors.append(
                            f"execution_process.steps[{index}].{key} must be a non-empty string"
                        )
                        continue
                    try:
                        safe_segment(value, label=f"execution_process.steps[{index}].{key}")
                    except TaskHistoryError as exc:
                        errors.append(str(exc))

        assessment = record.get("agent_assessment")
        if isinstance(assessment, dict):
            if assessment.get("status") not in {"success", "partial", "failed", "blocked", "unknown"}:
                errors.append("agent_assessment.status is invalid")
            if not isinstance(assessment.get("summary"), str) or not assessment.get("summary"):
                errors.append("agent_assessment.summary must be non-empty")
        feedback = record.get("user_feedback")
        if isinstance(feedback, dict):
            required_feedback = {
                "status",
                "reason",
                "question",
                "completion",
                "satisfaction",
                "routing_quality",
                "expected_skill",
                "comment",
                "responses",
                "received_at",
            }
            allowed_feedback = required_feedback | {"resolution"}
            if not required_feedback.issubset(feedback) or set(feedback) - allowed_feedback:
                errors.append("user_feedback has unexpected or missing fields")
            if feedback.get("status") not in {
                "pending",
                "not_requested",
                "not_applicable",
                "received",
            }:
                errors.append("user_feedback.status is invalid")
            if not isinstance(feedback.get("reason"), str) or not feedback.get("reason"):
                errors.append("user_feedback.reason must be non-empty")
            if feedback.get("question") is not None and (
                not isinstance(feedback.get("question"), str) or not feedback.get("question")
            ):
                errors.append("user_feedback.question must be null or non-empty")
            if feedback.get("completion") not in {"completed", "partial", "not_completed", "unknown"}:
                errors.append("user_feedback.completion is invalid")
            if feedback.get("satisfaction") not in {"satisfied", "partial", "unsatisfied", "unknown"}:
                errors.append("user_feedback.satisfaction is invalid")
            if feedback.get("routing_quality") not in ROUTING_QUALITY_VALUES:
                errors.append("user_feedback.routing_quality is invalid")
            expected_skill = feedback.get("expected_skill")
            if expected_skill is not None and (
                not isinstance(expected_skill, str) or not expected_skill.strip()
            ):
                errors.append("user_feedback.expected_skill must be null or non-empty")
            if not isinstance(feedback.get("comment"), str):
                errors.append("user_feedback.comment must be a string")
            responses = feedback.get("responses")
            if not isinstance(responses, list):
                errors.append("user_feedback.responses must be a list")
            else:
                required_response = {
                    "completion",
                    "satisfaction",
                    "routing_quality",
                    "expected_skill",
                    "comment",
                    "recorded_at",
                }
                for index, response in enumerate(responses, start=1):
                    if not isinstance(response, dict) or set(response) != required_response:
                        errors.append(
                            f"user_feedback.responses[{index}] has unexpected or missing fields"
                        )
                        continue
                    if response.get("completion") not in {
                        "completed",
                        "partial",
                        "not_completed",
                        "unknown",
                    }:
                        errors.append(
                            f"user_feedback.responses[{index}].completion is invalid"
                        )
                    if response.get("satisfaction") not in {
                        "satisfied",
                        "partial",
                        "unsatisfied",
                        "unknown",
                    }:
                        errors.append(
                            f"user_feedback.responses[{index}].satisfaction is invalid"
                        )
                    if response.get("routing_quality") not in ROUTING_QUALITY_VALUES:
                        errors.append(
                            f"user_feedback.responses[{index}].routing_quality is invalid"
                        )
                    response_skill = response.get("expected_skill")
                    if response_skill is not None and (
                        not isinstance(response_skill, str) or not response_skill.strip()
                    ):
                        errors.append(
                            f"user_feedback.responses[{index}].expected_skill is invalid"
                        )
                    if not isinstance(response.get("comment"), str):
                        errors.append(f"user_feedback.responses[{index}].comment must be a string")
                    try:
                        datetime.fromisoformat(str(response.get("recorded_at")))
                    except ValueError:
                        errors.append(
                            f"user_feedback.responses[{index}].recorded_at must be ISO-8601"
                        )
        lifecycle = record.get("lifecycle_status")
        if lifecycle not in {"pending_feedback", "closed"}:
            errors.append("lifecycle_status is invalid")
        if isinstance(feedback, dict):
            status = feedback.get("status")
            assessment_status = (
                assessment.get("status") if isinstance(assessment, dict) else None
            )
            if status == "pending":
                if lifecycle != "pending_feedback":
                    errors.append("pending feedback requires lifecycle_status=pending_feedback")
                if assessment_status == "success":
                    errors.append("success assessment must not remain pending_feedback")
                if not isinstance(feedback.get("question"), str) or not feedback.get("question"):
                    errors.append("pending feedback requires a question")
            elif lifecycle != "closed":
                errors.append("non-pending feedback requires lifecycle_status=closed")
            if status == "not_requested":
                if feedback.get("question") is not None:
                    errors.append("not_requested feedback must not contain a question")
                if assessment_status != "success":
                    errors.append("not_requested feedback requires success assessment")
            if status == "not_applicable":
                if feedback.get("question") is not None:
                    errors.append("not_applicable feedback must not contain a question")
                if any(
                    (
                        feedback.get("completion") != "unknown",
                        feedback.get("satisfaction") != "unknown",
                        feedback.get("routing_quality") != "unknown",
                        feedback.get("expected_skill") is not None,
                        bool(feedback.get("comment")),
                        bool(feedback.get("responses")),
                    )
                ):
                    errors.append(
                        "not_applicable feedback must not contain user feedback values"
                    )
                resolution = feedback.get("resolution")
                if not isinstance(resolution, dict) or set(resolution) != {
                    "kind",
                    "resolved_by_task_id",
                }:
                    errors.append(
                        "not_applicable feedback requires kind/resolved_by_task_id resolution"
                    )
                else:
                    resolution_kind = resolution.get("kind")
                    resolved_by = resolution.get("resolved_by_task_id")
                    if resolution_kind not in {
                        "historical_backfill",
                        "resolved_by_followup",
                    }:
                        errors.append("user_feedback.resolution.kind is invalid")
                    if resolved_by is not None and (
                        not isinstance(resolved_by, str)
                        or not TASK_ID_RE.fullmatch(resolved_by)
                    ):
                        errors.append(
                            "user_feedback.resolution.resolved_by_task_id is invalid"
                        )
                    if resolution_kind == "historical_backfill":
                        tags = (
                            (record.get("classification") or {}).get("tags")
                            if isinstance(record.get("classification"), dict)
                            else []
                        )
                        if "historical-backfill" not in (tags or []):
                            errors.append(
                                "historical_backfill resolution requires historical-backfill tag"
                            )
                        if resolved_by is not None:
                            errors.append(
                                "historical_backfill resolution must not have resolved_by_task_id"
                            )
                    if resolution_kind == "resolved_by_followup":
                        if resolved_by is None:
                            errors.append(
                                "resolved_by_followup resolution requires resolved_by_task_id"
                            )
                        related_ids = (
                            (record.get("relations") or {}).get("related_task_ids")
                            if isinstance(record.get("relations"), dict)
                            else []
                        )
                        if resolved_by not in (related_ids or []):
                            errors.append(
                                "resolved_by_followup task must occur in relations.related_task_ids"
                            )
            if status == "received":
                if not feedback.get("responses") or not feedback.get("received_at"):
                    errors.append("received feedback requires responses and received_at")
                else:
                    try:
                        datetime.fromisoformat(str(feedback.get("received_at")))
                    except ValueError:
                        errors.append("user_feedback.received_at must be ISO-8601")
            elif feedback.get("received_at") is not None:
                errors.append("feedback received_at requires status=received")
            if status != "not_applicable" and "resolution" in feedback:
                errors.append(
                    "user_feedback.resolution requires status=not_applicable"
                )

        errors.extend(cls._validate_v2(record))
        return errors

    @classmethod
    def _validate_v2(cls, record: dict[str, Any]) -> list[str]:
        errors: list[str] = []

        def validate_route_target(value: object, *, label: str) -> None:
            if not isinstance(value, dict) or set(value) != {"skill", "mode", "workflow"}:
                errors.append(f"{label} must contain skill/mode/workflow")
                return
            for key in ("skill", "mode", "workflow"):
                item = value.get(key)
                if item is not None and (not isinstance(item, str) or not item.strip()):
                    errors.append(f"{label}.{key} must be null or non-empty")

        scope = record.get("scope")
        if not isinstance(scope, dict):
            errors.append("scope must be an object")
        else:
            kind = scope.get("kind")
            if kind not in {"global", "project", "multi_project"}:
                errors.append("scope.kind is invalid")
            ids = scope.get("project_ids")
            if not isinstance(ids, list) or not all(isinstance(item, str) and item for item in ids):
                errors.append("scope.project_ids must be a string list")
                ids = []
            for item in ids:
                try:
                    safe_segment(item, label="scope.project_id")
                except TaskHistoryError as exc:
                    errors.append(str(exc))
            if len(ids) != len(set(ids)):
                errors.append("scope.project_ids must not contain duplicates")
            primary = scope.get("primary_project_id")
            if primary is not None and primary not in ids:
                errors.append("scope.primary_project_id must occur in scope.project_ids")
            record_project = record.get("project_id")
            if kind == "global":
                if ids or primary is not None or record_project != "global":
                    errors.append("global scope requires project_id=global and no project references")
            elif kind == "project":
                if len(ids) != 1 or primary != record_project:
                    errors.append("project scope requires one project id matching project_id")
            elif kind == "multi_project":
                if len(ids) < 2 or primary != record_project:
                    errors.append("multi_project scope requires primary_project_id matching project_id")

        classification = record.get("classification")
        if not isinstance(classification, dict):
            errors.append("classification must be an object")
        else:
            try:
                safe_segment(str(classification.get("task_type") or ""), label="classification.task_type")
            except TaskHistoryError as exc:
                errors.append(str(exc))
            tags = classification.get("tags")
            if not isinstance(tags, list) or not all(isinstance(item, str) and item for item in tags):
                errors.append("classification.tags must be a string list")
            elif len(tags) != len(set(tags)):
                errors.append("classification.tags must not contain duplicates")
            else:
                for item in tags:
                    try:
                        safe_segment(item, label="classification.tag")
                    except TaskHistoryError as exc:
                        errors.append(str(exc))

        relations = record.get("relations")
        if not isinstance(relations, dict):
            errors.append("relations must be an object")
        else:
            parent = relations.get("parent_task_id")
            if parent is not None and (not isinstance(parent, str) or not TASK_ID_RE.fullmatch(parent)):
                errors.append("relations.parent_task_id is invalid")
            elif parent == record.get("task_id"):
                errors.append("relations.parent_task_id must not reference the current task")
            for key in ("related_task_ids", "supersedes_task_ids"):
                values = relations.get(key)
                if not isinstance(values, list) or not all(
                    isinstance(item, str) and TASK_ID_RE.fullmatch(item) for item in values
                ):
                    errors.append(f"relations.{key} must be a task id list")
                elif len(values) != len(set(values)):
                    errors.append(f"relations.{key} must not contain duplicates")
                elif record.get("task_id") in values:
                    errors.append(f"relations.{key} must not reference the current task")

        expectation = record.get("expectation")
        if not isinstance(expectation, dict):
            errors.append("expectation must be an object")
        else:
            required_expectation = {
                "summary",
                "source",
                "acceptance_criteria",
                "expected_artifacts",
                "authorization_scope",
                "assessment",
            }
            if set(expectation) != required_expectation:
                errors.append("expectation has unexpected or missing fields")
            if not isinstance(expectation.get("summary"), str) or not expectation.get("summary"):
                errors.append("expectation.summary must be non-empty")
            if expectation.get("source") not in EXPECTATION_SOURCES:
                errors.append("expectation.source is invalid")
            if expectation.get("authorization_scope") not in AUTHORIZATION_SCOPES:
                errors.append("expectation.authorization_scope is invalid")
            criteria = expectation.get("acceptance_criteria")
            if not isinstance(criteria, list):
                errors.append("expectation.acceptance_criteria must be a list")
                criteria = []
            for index, criterion in enumerate(criteria, start=1):
                if not isinstance(criterion, dict) or set(criterion) != {
                    "summary",
                    "status",
                    "evidence_refs",
                }:
                    errors.append(
                        f"expectation.acceptance_criteria[{index}] has unexpected or missing fields"
                    )
                    continue
                if not isinstance(criterion.get("summary"), str) or not criterion.get("summary"):
                    errors.append(
                        f"expectation.acceptance_criteria[{index}].summary must be non-empty"
                    )
                if criterion.get("status") not in CRITERION_STATUSES:
                    errors.append(
                        f"expectation.acceptance_criteria[{index}].status is invalid"
                    )
                refs = criterion.get("evidence_refs")
                if not isinstance(refs, list) or not all(
                    isinstance(item, str) for item in refs or []
                ):
                    errors.append(
                        f"expectation.acceptance_criteria[{index}].evidence_refs must be a string list"
                    )
            expected_artifacts = expectation.get("expected_artifacts")
            if not isinstance(expected_artifacts, list) or not all(
                isinstance(item, dict)
                and set(item) == {"summary"}
                and isinstance(item.get("summary"), str)
                and bool(item.get("summary"))
                for item in expected_artifacts or []
            ):
                errors.append("expectation.expected_artifacts must contain summary objects")
            expectation_assessment = expectation.get("assessment")
            if not isinstance(expectation_assessment, dict) or set(
                expectation_assessment
            ) != {"status", "summary"}:
                errors.append("expectation.assessment must contain status/summary")
            else:
                if expectation_assessment.get("status") not in EXPECTATION_STATUSES:
                    errors.append("expectation.assessment.status is invalid")
                if not isinstance(expectation_assessment.get("summary"), str) or not (
                    expectation_assessment.get("summary")
                ):
                    errors.append("expectation.assessment.summary must be non-empty")

        routing = record.get("routing_trace")
        if not isinstance(routing, dict):
            errors.append("routing_trace must be an object")
        else:
            if set(routing) != {"status", "entries", "final_owner"}:
                errors.append("routing_trace has unexpected or missing fields")
            routing_status = routing.get("status")
            if routing_status not in ROUTING_TRACE_STATUSES:
                errors.append("routing_trace.status is invalid")
            entries = routing.get("entries")
            if not isinstance(entries, list):
                errors.append("routing_trace.entries must be a list")
                entries = []
            if routing_status == "recorded" and not entries:
                errors.append("routing_trace.status=recorded requires entries")
            if routing_status != "recorded" and entries:
                errors.append("routing_trace entries require status=recorded")
            final_owner = routing.get("final_owner")
            if final_owner is not None:
                validate_route_target(final_owner, label="routing_trace.final_owner")
                if isinstance(final_owner, dict) and not final_owner.get("skill"):
                    errors.append("routing_trace.final_owner.skill must be non-empty")
            if routing_status != "recorded" and final_owner is not None:
                errors.append("routing_trace.final_owner requires status=recorded")
            required_entry = {
                "sequence",
                "decision",
                "target",
                "route_id",
                "match_type",
                "router_source",
                "confidence",
                "margin",
                "complexity",
                "interaction_mode",
                "active_owner",
                "pending_handoff",
                "clarification_question",
                "missing_context",
                "reason_codes",
            }
            optional_entry = {
                "execution_grant",
                "client_request_id",
                "intent_family",
            }
            for index, entry in enumerate(entries, start=1):
                if (
                    not isinstance(entry, dict)
                    or not required_entry.issubset(entry)
                    or set(entry) - required_entry - optional_entry
                ):
                    errors.append(
                        f"routing_trace.entries[{index}] has unexpected or missing fields"
                    )
                    continue
                client_request_id = entry.get("client_request_id")
                if client_request_id is not None and (
                    not isinstance(client_request_id, str)
                    or CLIENT_REQUEST_ID_RE.fullmatch(client_request_id) is None
                ):
                    errors.append(
                        f"routing_trace.entries[{index}].client_request_id is invalid"
                    )
                intent_family = entry.get("intent_family")
                if intent_family is not None and intent_family not in {
                    "ask",
                    "design",
                    "work",
                    "operate",
                    "deliver",
                    "learn",
                }:
                    errors.append(
                        f"routing_trace.entries[{index}].intent_family is invalid"
                    )
                execution_grant = entry.get("execution_grant")
                if execution_grant is not None:
                    try:
                        normalized_grant = normalize_execution_grant(execution_grant)
                        record_project_id = str(record.get("project_id") or "")
                        expected_grant_project = (
                            None
                            if record_project_id == "global"
                            else record_project_id
                        )
                        if (normalized_grant.get("project_id") or "global") != (expected_grant_project or "global"):
                            raise ValueError(
                                "execution_grant.project_id does not match TaskRecord project"
                            )
                    except ValueError as exc:
                        errors.append(
                            f"routing_trace.entries[{index}].{exc}"
                        )
                if entry.get("sequence") != index:
                    errors.append(f"routing_trace.entries[{index}].sequence must be {index}")
                decision = entry.get("decision")
                if decision not in {"direct", "chat", "host"}:
                    errors.append(f"routing_trace.entries[{index}].decision is invalid")
                target = entry.get("target")
                if decision == "host":
                    if target is not None:
                        errors.append(f"routing_trace.entries[{index}].target must be null for host")
                    if index == len(entries) and final_owner is not None:
                        errors.append("routing_trace.final_owner must be null for a final host turn")
                else:
                    validate_route_target(target, label=f"routing_trace.entries[{index}].target")
                    if isinstance(target, dict) and not target.get("skill"):
                        errors.append(f"routing_trace.entries[{index}].target.skill must be non-empty")
                for key in (
                    "route_id",
                    "complexity",
                    "interaction_mode",
                    "clarification_question",
                ):
                    value = entry.get(key)
                    if value is not None and (not isinstance(value, str) or not value.strip()):
                        errors.append(
                            f"routing_trace.entries[{index}].{key} must be null or non-empty"
                        )
                for key in ("match_type", "router_source"):
                    if not isinstance(entry.get(key), str) or not entry.get(key):
                        errors.append(
                            f"routing_trace.entries[{index}].{key} must be non-empty"
                        )
                for key in ("confidence", "margin"):
                    value = entry.get(key)
                    if value is not None and (
                        isinstance(value, bool)
                        or not isinstance(value, (int, float))
                        or not 0 <= float(value) <= 1
                    ):
                        errors.append(
                            f"routing_trace.entries[{index}].{key} must be null or within 0..1"
                        )
                active_owner = entry.get("active_owner")
                if active_owner is not None:
                    validate_route_target(
                        active_owner,
                        label=f"routing_trace.entries[{index}].active_owner",
                    )
                pending_handoff = entry.get("pending_handoff")
                if pending_handoff is not None:
                    if not isinstance(pending_handoff, dict) or set(pending_handoff) != {
                        "skill",
                        "mode",
                        "workflow",
                        "gate",
                        "reason",
                    }:
                        errors.append(
                            f"routing_trace.entries[{index}].pending_handoff has unexpected or missing fields"
                        )
                    else:
                        if not isinstance(pending_handoff.get("skill"), str) or not (
                            pending_handoff.get("skill")
                        ):
                            errors.append(
                                f"routing_trace.entries[{index}].pending_handoff.skill must be non-empty"
                            )
                        for key in ("mode", "workflow", "gate", "reason"):
                            value = pending_handoff.get(key)
                            if value is not None and (
                                not isinstance(value, str) or not value.strip()
                            ):
                                errors.append(
                                    f"routing_trace.entries[{index}].pending_handoff.{key} must be null or non-empty"
                                )
                for key in ("missing_context", "reason_codes"):
                    values = entry.get(key)
                    if not isinstance(values, list) or not all(
                        isinstance(item, str) for item in values or []
                    ):
                        errors.append(
                            f"routing_trace.entries[{index}].{key} must be a string list"
                        )

        process = record.get("execution_process")
        if isinstance(process, dict):
            attempts = process.get("attempts")
            if not isinstance(attempts, list) or not attempts:
                errors.append("execution_process.attempts must be a non-empty list")
            else:
                step_count = len(process.get("steps") or [])
                for index, attempt in enumerate(attempts, start=1):
                    if not isinstance(attempt, dict):
                        errors.append(f"execution_process.attempts[{index}] must be an object")
                        continue
                    if attempt.get("sequence") != index:
                        errors.append(f"execution_process.attempts[{index}].sequence must be {index}")
                    if attempt.get("status") not in {"success", "partial", "failed", "blocked", "unknown"}:
                        errors.append(f"execution_process.attempts[{index}].status is invalid")
                    if not isinstance(attempt.get("summary"), str) or not attempt.get("summary"):
                        errors.append(f"execution_process.attempts[{index}].summary must be non-empty")
                    sequences = attempt.get("step_sequences")
                    if not isinstance(sequences, list) or not all(
                        isinstance(item, int) and not isinstance(item, bool) and 1 <= item <= step_count
                        for item in sequences
                    ):
                        errors.append(f"execution_process.attempts[{index}].step_sequences is invalid")
                    elif len(sequences) != len(set(sequences)):
                        errors.append(f"execution_process.attempts[{index}].step_sequences has duplicates")
                    if not isinstance(attempt.get("blockers"), list) or not all(
                        isinstance(item, str) for item in attempt.get("blockers") or []
                    ):
                        errors.append(f"execution_process.attempts[{index}].blockers must be a string list")
        result = record.get("execution_result")
        if isinstance(result, dict):
            if not isinstance(result.get("summary"), str) or not result.get("summary"):
                errors.append("execution_result.summary must be non-empty")
            for key in ("artifacts", "changed_files", "validations", "risks", "next_steps"):
                values = result.get(key)
                if not isinstance(values, list) or not all(isinstance(item, dict) for item in values):
                    errors.append(f"execution_result.{key} must be an object list")
            for index, item in enumerate(result.get("artifacts") or [], start=1):
                if not item.get("kind") or not item.get("ref"):
                    errors.append(f"execution_result.artifacts[{index}] requires kind and ref")
            for index, item in enumerate(result.get("changed_files") or [], start=1):
                if not item.get("path"):
                    errors.append(f"execution_result.changed_files[{index}] requires path")
            for index, item in enumerate(result.get("validations") or [], start=1):
                if not item.get("summary") or not item.get("status"):
                    errors.append(f"execution_result.validations[{index}] requires summary and status")
            for key in ("risks", "next_steps"):
                for index, item in enumerate(result.get(key) or [], start=1):
                    if not item.get("summary"):
                        errors.append(f"execution_result.{key}[{index}] requires summary")

        evidence = record.get("evidence_quality")
        if isinstance(evidence, dict):
            if set(evidence) != {"source", "input_completeness", "validation", "notes"}:
                errors.append("evidence_quality has unexpected or missing fields")
            if evidence.get("source") not in {"native", "derived"}:
                errors.append("evidence_quality.source is invalid")
            if evidence.get("input_completeness") not in {"complete", "partial"}:
                errors.append("evidence_quality.input_completeness is invalid")
            if evidence.get("validation") not in {"recorded", "not_recorded"}:
                errors.append("evidence_quality.validation is invalid")
            if not isinstance(evidence.get("notes"), list) or not all(
                isinstance(item, str) for item in evidence.get("notes") or []
            ):
                errors.append("evidence_quality.notes must be a string list")

        git_evidence = record.get("git_evidence")
        if isinstance(git_evidence, dict):
            if set(git_evidence) != {"status", "repositories"}:
                errors.append("git_evidence has unexpected or missing fields")
            status = git_evidence.get("status")
            repositories = git_evidence.get("repositories")
            if status not in {"not_applicable", "not_recorded", "recorded"}:
                errors.append("git_evidence.status is invalid")
            if not isinstance(repositories, list) or not all(isinstance(item, dict) for item in repositories):
                errors.append("git_evidence.repositories must be an object list")
                repositories = []
            if status == "recorded" and not repositories:
                errors.append("git_evidence.status=recorded requires repositories")
            if status in {"not_applicable", "not_recorded"} and repositories:
                errors.append("git_evidence repositories require status=recorded")
            required_repo = {
                "repository",
                "branch",
                "base_commit",
                "result_commits",
                "related_commits",
                "delivery",
                "changed_paths",
            }
            for index, repo in enumerate(repositories, start=1):
                if set(repo) != required_repo:
                    errors.append(f"git_evidence.repositories[{index}] has unexpected or missing fields")
                    continue
                if not is_portable_path(repo.get("repository")):
                    errors.append(f"git_evidence.repositories[{index}].repository must be portable")
                branch = repo.get("branch")
                if branch is not None and not isinstance(branch, str):
                    errors.append(f"git_evidence.repositories[{index}].branch is invalid")
                base_commit = repo.get("base_commit")
                if base_commit is not None and (
                    not isinstance(base_commit, str) or not GIT_COMMIT_RE.fullmatch(base_commit)
                ):
                    errors.append(f"git_evidence.repositories[{index}].base_commit is invalid")
                commit_groups: dict[str, list[str]] = {}
                for key in ("result_commits", "related_commits"):
                    commits = repo.get(key)
                    if not isinstance(commits, list) or not all(
                        isinstance(item, str) and GIT_COMMIT_RE.fullmatch(item) for item in commits or []
                    ):
                        errors.append(f"git_evidence.repositories[{index}].{key} is invalid")
                        commits = []
                    elif len(commits) != len(set(commits)):
                        errors.append(f"git_evidence.repositories[{index}].{key} has duplicates")
                    commit_groups[key] = commits
                if set(commit_groups["result_commits"]) & set(commit_groups["related_commits"]):
                    errors.append(f"git_evidence.repositories[{index}] commit roles overlap")
                if repo.get("delivery") not in {"unknown", "working_tree", "committed", "pushed"}:
                    errors.append(f"git_evidence.repositories[{index}].delivery is invalid")
                paths = repo.get("changed_paths")
                if not isinstance(paths, list) or not all(is_portable_path(item) for item in paths or []):
                    errors.append(f"git_evidence.repositories[{index}].changed_paths must be portable")
                elif len(paths) != len(set(paths)):
                    errors.append(f"git_evidence.repositories[{index}].changed_paths has duplicates")

        decisions = record.get("decision_context")
        if isinstance(decisions, dict):
            if set(decisions) != {"decisions", "constraints", "contracts"}:
                errors.append("decision_context has unexpected or missing fields")
            decision_rows = decisions.get("decisions")
            constraint_rows = decisions.get("constraints")
            contract_rows = decisions.get("contracts")
            if not isinstance(decision_rows, list) or not all(isinstance(item, dict) for item in decision_rows or []):
                errors.append("decision_context.decisions must be an object list")
                decision_rows = []
            for index, item in enumerate(decision_rows, start=1):
                if set(item) != {"summary", "rationale", "alternatives", "evidence_refs"}:
                    errors.append(f"decision_context.decisions[{index}] has unexpected or missing fields")
                    continue
                if not isinstance(item.get("summary"), str) or not item.get("summary"):
                    errors.append(f"decision_context.decisions[{index}].summary is required")
                if not isinstance(item.get("rationale"), str) or not item.get("rationale"):
                    errors.append(f"decision_context.decisions[{index}].rationale is required")
                for key in ("alternatives", "evidence_refs"):
                    if not isinstance(item.get(key), list) or not all(
                        isinstance(value, str) for value in item.get(key) or []
                    ):
                        errors.append(f"decision_context.decisions[{index}].{key} must be a string list")
            if not isinstance(constraint_rows, list) or not all(
                isinstance(item, dict) and isinstance(item.get("summary"), str) and item.get("summary")
                for item in constraint_rows or []
            ):
                errors.append("decision_context.constraints must contain summary objects")
            if not isinstance(contract_rows, list) or not all(
                isinstance(item, dict)
                and set(item) == {"ref", "summary"}
                and isinstance(item.get("ref"), str)
                and bool(item.get("ref"))
                and isinstance(item.get("summary"), str)
                and bool(item.get("summary"))
                for item in contract_rows or []
            ):
                errors.append("decision_context.contracts must contain ref/summary objects")

        provenance = record.get("provenance")
        if isinstance(provenance, dict):
            required_provenance = {
                "recorder",
                "cwd",
                "cwd_kind",
                "runtime_dependency",
                "record_kind",
                "record_format",
            }
            if not required_provenance.issubset(provenance):
                errors.append("provenance is missing snapshot fields")
            cwd_kind = provenance.get("cwd_kind")
            cwd = provenance.get("cwd")
            if cwd_kind not in {"workspace_relative", "home_relative", "external_absolute"}:
                errors.append("provenance.cwd_kind is invalid")
            if cwd_kind == "workspace_relative" and (
                not is_portable_path(cwd) or str(cwd).startswith("~/")
            ):
                errors.append("provenance.cwd must be portable for workspace_relative")
            if cwd_kind == "home_relative" and (
                not isinstance(cwd, str) or not cwd.startswith("~/") or not is_portable_path(cwd)
            ):
                errors.append("provenance.cwd must use ~/ for home_relative")
            if cwd_kind == "external_absolute" and (not isinstance(cwd, str) or not Path(cwd).is_absolute()):
                errors.append("provenance.cwd must be absolute for external_absolute")
            if provenance.get("record_kind") != "task_semantic_snapshot":
                errors.append("provenance.record_kind must be task_semantic_snapshot")
            if provenance.get("record_format") != "workbench-task-record/v2":
                errors.append("provenance.record_format is invalid")
        if not isinstance(record.get("extensions"), dict):
            errors.append("extensions must be an object")
        else:
            wb_learning = record["extensions"].get("wb_learning")
            if wb_learning is not None:
                if not isinstance(wb_learning, dict):
                    errors.append("extensions.wb_learning must be an object")
                elif set(wb_learning) != {"schema_version", "resolutions"}:
                    errors.append(
                        "extensions.wb_learning has unexpected or missing fields"
                    )
                else:
                    if wb_learning.get("schema_version") != 1:
                        errors.append(
                            "extensions.wb_learning.schema_version must be 1"
                        )
                    resolutions = wb_learning.get("resolutions")
                    if not isinstance(resolutions, list):
                        errors.append(
                            "extensions.wb_learning.resolutions must be a list"
                        )
                        resolutions = []
                    fingerprints: set[str] = set()
                    for index, item in enumerate(resolutions, start=1):
                        context = f"extensions.wb_learning.resolutions[{index}]"
                        if not isinstance(item, dict):
                            errors.append(f"{context} must be an object")
                            continue
                        expected_resolution = {
                            "fingerprint",
                            "candidate_id",
                            "status",
                            "target_ref",
                            "resolved_at",
                        }
                        if set(item) != expected_resolution:
                            errors.append(
                                f"{context} has unexpected or missing fields"
                            )
                            continue
                        fingerprint = item.get("fingerprint")
                        if (
                            not isinstance(fingerprint, str)
                            or not LEARNING_FINGERPRINT_RE.fullmatch(fingerprint)
                        ):
                            errors.append(f"{context}.fingerprint is invalid")
                        elif fingerprint in fingerprints:
                            errors.append(
                                "extensions.wb_learning.resolutions has duplicate fingerprints"
                            )
                        else:
                            fingerprints.add(fingerprint)
                        candidate_id = item.get("candidate_id")
                        if (
                            not isinstance(candidate_id, str)
                            or not LEARNING_CANDIDATE_RE.fullmatch(candidate_id)
                        ):
                            errors.append(f"{context}.candidate_id is invalid")
                        status = item.get("status")
                        target_ref = item.get("target_ref")
                        if status not in {"promoted", "rejected"}:
                            errors.append(f"{context}.status is invalid")
                        if status == "promoted":
                            if not is_portable_path(target_ref):
                                errors.append(
                                    f"{context}.target_ref must be portable for promoted status"
                                )
                        elif target_ref is not None:
                            errors.append(
                                f"{context}.target_ref must be null for rejected status"
                            )
                        resolved_at = item.get("resolved_at")
                        try:
                            parsed_at = datetime.fromisoformat(str(resolved_at))
                        except ValueError:
                            errors.append(
                                f"{context}.resolved_at must be an ISO-8601 timestamp"
                            )
                        else:
                            if parsed_at.tzinfo is None:
                                errors.append(
                                    f"{context}.resolved_at must include timezone"
                                )
        learning = record.get("learning_signal")
        if isinstance(learning, dict):
            for key in ("candidate_refs", "insight_refs"):
                values = learning.get(key)
                if not isinstance(values, list) or not all(isinstance(item, str) and item for item in values):
                    errors.append(f"learning_signal.{key} must be a string list")
        return errors

class TaskRecordStore:
    """Atomic TaskRecord storage with a separate runtime lock root."""

    def __init__(self, root: Path | str, *, lock_root: Path | str | None = None) -> None:
        self.root = Path(root).expanduser().resolve(strict=False)
        runtime_root = Path(lock_root or (self.root / ".runtime")).expanduser().resolve(strict=False)
        self.lock_path = runtime_root / ".task-history.lock"

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def atomic_write(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def read_json(path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise TaskHistoryError(f"task record not found: {path}") from exc
        except json.JSONDecodeError as exc:
            raise TaskHistoryError(f"invalid task record JSON: {path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise TaskHistoryError(f"task record root must be object: {path}")
        return payload

    def derive_pending(self) -> list[dict[str, Any]]:
        """Build the pending-feedback view from canonical, Git-tracked TaskRecords."""
        items: list[dict[str, Any]] = []
        for path in self.task_paths():
            payload = self.read_json(path)
            errors = TaskRecordCodec.validate(payload)
            if errors:
                raise TaskHistoryError(f"{path}: invalid TaskRecord V2: {'; '.join(errors)}")
            if payload.get("lifecycle_status") != "pending_feedback":
                continue
            scope = payload.get("scope") or {}
            feedback = payload.get("user_feedback") or {}
            provenance = payload.get("provenance") or {}
            items.append(
                {
                    "task_id": payload.get("task_id"),
                    "project_id": payload.get("project_id"),
                    "record_schema_version": payload.get("schema_version"),
                    "scope_kind": scope.get("kind"),
                    "project_ids": list(scope.get("project_ids") or []),
                    "cwd": str(provenance.get("cwd") or "."),
                    "record_path": path.relative_to(self.root).as_posix(),
                    "question": feedback.get("question"),
                    "created_at": payload.get("created_at"),
                }
            )
        items.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("task_id") or "")))
        return items

    def task_path(self, *, project_id: str, task_id: str, date_text: str) -> Path:
        return self.root / "tasks" / safe_segment(project_id, label="project_id") / date_text / f"{task_id}.json"

    def find_task_path(self, task_id: str) -> Path:
        if not TASK_ID_RE.fullmatch(task_id):
            raise TaskHistoryError(f"invalid task_id: {task_id}")
        matches = list((self.root / "tasks").glob(f"*/*/{task_id}.json"))
        if not matches:
            for path in self.task_paths():
                payload = self.read_json(path)
                historical = (payload.get("extensions") or {}).get("historical_backfill") or {}
                aliases = historical.get("previous_task_ids") or []
                if isinstance(aliases, list) and task_id in aliases:
                    matches.append(path)
        if not matches:
            raise TaskHistoryError(f"task record not found: {task_id}")
        if len(matches) > 1:
            raise TaskHistoryError(f"multiple task records found: {task_id}")
        return matches[0]

    def task_paths(self) -> list[Path]:
        return sorted((self.root / "tasks").glob("*/*/*.json"), reverse=True)
