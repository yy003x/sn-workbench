"""Shared Workbench route-envelope protocol helpers."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from apps.workspace.execution_grant import (
    sign_execution_intent_ref,
    verify_execution_intent_ref,
)


ROUTED_CONTENT_PREFIX = "[[WORKBENCH_ROUTE_V1]]\n"
ROUTED_CONTENT_SEPARATOR = "\n[[USER_INPUT]]\n"
EXECUTION_GRANT_FIELDS = {
    "schema_version",
    "authorization_ref",
    "source",
    "project_id",
    "objective",
    "scope_binding",
    "risk_skills",
    "delegable",
}
LEGACY_EXECUTION_GRANT_REF_RE = re.compile(r"^eg_[0-9a-f]{24}$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def execution_grant_ref(
    *,
    project_id: str | None,
    objective: str,
    risk_skills: list[str],
    source: str = "explicit-user-input",
) -> str:
    payload = {
        "source": source,
        "project_id": project_id,
        "objective": objective,
        "risk_skills": risk_skills,
    }
    return sign_execution_intent_ref(payload)


def _legacy_execution_grant_ref(
    *,
    project_id: str | None,
    objective: str,
    risk_skills: list[str],
) -> str:
    payload = json.dumps(
        {
            "project_id": project_id,
            "objective": objective,
            "risk_skills": risk_skills,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "eg_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def normalize_execution_grant(
    value: object,
    *,
    expected_project_id: str | None | object = ...,
    allowed_risk_skills: set[str] | None = None,
    require_trusted_ref: bool = False,
) -> dict[str, Any]:
    """Validate and normalize a host-created scope-bound execution grant."""

    if not isinstance(value, dict) or set(value) != EXECUTION_GRANT_FIELDS:
        raise ValueError("execution_grant fields are invalid")
    if value.get("schema_version") != 1:
        raise ValueError("execution_grant.schema_version must be 1")
    source = value.get("source")
    if source not in {"explicit-user-input", "configured-schedule"}:
        raise ValueError("execution_grant.source is invalid")
    expected_scope_binding = (
        "exact-user-input-and-canonical-contract"
        if source == "explicit-user-input"
        else "exact-enabled-schedule-and-canonical-contract"
    )
    if value.get("scope_binding") != expected_scope_binding:
        raise ValueError("execution_grant.scope_binding is invalid")
    if value.get("delegable") is not True:
        raise ValueError("execution_grant.delegable must be true")
    project_id = value.get("project_id")
    if project_id is not None and (
        not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id)
    ):
        raise ValueError("execution_grant.project_id is invalid")
    if expected_project_id is not ... and (project_id or "global") != (expected_project_id or "global"):
        raise ValueError("execution_grant.project_id does not match current project")
    objective = value.get("objective")
    if (
        not isinstance(objective, str)
        or not objective.strip()
        or len(objective) > 1000
    ):
        raise ValueError("execution_grant.objective is invalid")
    risk_skills = value.get("risk_skills")
    if (
        not isinstance(risk_skills, list)
        or risk_skills != sorted(set(risk_skills))
        or not all(isinstance(item, str) and item for item in risk_skills)
    ):
        raise ValueError("execution_grant.risk_skills is invalid")
    if allowed_risk_skills is not None and any(
        item not in allowed_risk_skills for item in risk_skills
    ):
        raise ValueError("execution_grant.risk_skills contains an unregistered risk")
    authorization_ref = value.get("authorization_ref")
    intent_payload = {
        "source": source,
        "project_id": project_id,
        "objective": objective,
        "risk_skills": risk_skills,
    }
    trusted_ref = verify_execution_intent_ref(authorization_ref, intent_payload)
    legacy_ref = (
        isinstance(authorization_ref, str)
        and LEGACY_EXECUTION_GRANT_REF_RE.fullmatch(authorization_ref) is not None
        and authorization_ref
        == _legacy_execution_grant_ref(
            project_id=project_id,
            objective=objective,
            risk_skills=risk_skills,
        )
    )
    if not trusted_ref and not (legacy_ref and not require_trusted_ref):
        raise ValueError("execution_grant.authorization_ref is invalid")
    return {
        "schema_version": 1,
        "authorization_ref": authorization_ref,
        "source": source,
        "project_id": project_id,
        "objective": objective,
        "scope_binding": expected_scope_binding,
        "risk_skills": list(risk_skills),
        "delegable": True,
    }


def decode_routed_content(content: str) -> tuple[str, dict[str, Any] | None]:
    """Return visible user text and its route payload when an envelope is present."""
    if not content.startswith(ROUTED_CONTENT_PREFIX):
        return content, None
    header, separator, original = content.partition(ROUTED_CONTENT_SEPARATOR)
    if not separator:
        return content, None
    try:
        routing = json.loads(header.removeprefix(ROUTED_CONTENT_PREFIX))
    except json.JSONDecodeError:
        return content, None
    if not isinstance(routing, dict):
        return content, None
    return original, routing
