"""Host-issued, preview-bound execution grants for concrete side effects.

Routing grants express a user's execution intent across owner handoffs.  A
bound grant is narrower: one exact, already-previewed command scope, stored in
the host-owned runtime registry and claimed once immediately before the side
effect.  Runtimes receive only the opaque reference.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from apps.workspace import runs_layout

try:
    import fcntl
except ImportError:  # pragma: no cover - Workbench currently targets Unix-like hosts.
    fcntl = None  # type: ignore[assignment]


INTENT_REF_RE = re.compile(r"^eg1_[0-9a-f]{16}_[0-9a-f]{32}$")
BOUND_REF_RE = re.compile(r"^eg2_[0-9a-f]{32}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SCOPE_FIELDS = {
    "project_id",
    "workflow",
    "actions",
    "targets",
    "data_boundaries",
    "audiences",
    "actors",
    "side_effects",
    "content_type",
    "preview_sha256",
}
RECORD_FIELDS = {
    "schema_version",
    "authorization_ref",
    "source",
    "parent_authorization_ref",
    "objective",
    "owner_skill",
    "scope",
    "issued_at",
    "expires_at",
    "nonce",
    "status",
    "claim",
    "receipt",
    "record_signature",
}
DEFAULT_TTL_SECONDS = 900
INTENT_TTL_SECONDS = 86_400
SIGNING_KEY_ENV = "WB_EXECUTION_GRANT_SIGNING_KEY"


class ExecutionGrantError(ValueError):
    """Raised when an execution grant is missing, invalid, or out of scope."""


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_time(value: object, *, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ExecutionGrantError(f"{label} must be ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ExecutionGrantError(f"{label} must include timezone")
    return parsed.astimezone(timezone.utc)


def _signing_key_path() -> Path:
    return runs_layout.state_file(None, "execution-grants", "signing.key")


def _signing_key() -> bytes:
    configured = os.environ.get(SIGNING_KEY_ENV, "").strip()
    if configured:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", configured):
            raise ExecutionGrantError(
                f"{SIGNING_KEY_ENV} must contain exactly 64 hexadecimal characters"
            )
        return bytes.fromhex(configured)

    path = _signing_key_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(secrets.token_hex(32) + "\n")
    try:
        raw = path.read_text(encoding="ascii").strip()
    except OSError as exc:
        raise ExecutionGrantError(f"cannot read execution-grant signing key: {exc}") from exc
    if not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise ExecutionGrantError("execution-grant signing key is invalid")
    return bytes.fromhex(raw)


def sign_execution_intent_ref(
    payload: dict[str, Any], *, nonce: str | None = None
) -> str:
    """Return a non-deterministic, signed intent reference.

    The first component is a per-intent nonce, not a content digest.  This
    keeps identical objectives in separate sessions from sharing registry
    state while preserving the compact ``eg1_*`` wire format.
    """

    nonce = nonce or secrets.token_hex(8)
    if not re.fullmatch(r"[0-9a-f]{16}", nonce):
        raise ExecutionGrantError("execution intent nonce is invalid")
    encoded = _canonical_json(payload).encode("utf-8")
    signature = hmac.new(
        _signing_key(), nonce.encode("ascii") + b"\0" + encoded, hashlib.sha256
    ).hexdigest()[:32]
    return f"eg1_{nonce}_{signature}"


def verify_execution_intent_ref(reference: object, payload: dict[str, Any]) -> bool:
    if not isinstance(reference, str) or not INTENT_REF_RE.fullmatch(reference):
        return False
    nonce = reference.split("_", 2)[1]
    return hmac.compare_digest(
        reference,
        sign_execution_intent_ref(payload, nonce=nonce),
    )


def _string_list(value: object, *, label: str, allow_empty: bool = True) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and bool(item.strip()) for item in value
    ):
        raise ExecutionGrantError(f"execution scope {label} must be a string list")
    normalized = sorted({item.strip() for item in value})
    if not allow_empty and not normalized:
        raise ExecutionGrantError(f"execution scope {label} must not be empty")
    if normalized != value:
        raise ExecutionGrantError(
            f"execution scope {label} must be sorted, unique, and normalized"
        )
    return normalized


def execution_scope_payload(
    *,
    project_id: str,
    workflow: str,
    actions: list[str],
    targets: list[str],
    data_boundaries: list[str],
    audiences: list[str],
    actors: list[str],
    side_effects: list[str],
    content_type: str,
) -> dict[str, Any]:
    """Build one canonical scope and bind its preview digest to every field."""

    base = {
        "project_id": project_id,
        "workflow": workflow,
        "actions": sorted(set(actions)),
        "targets": sorted(set(targets)),
        "data_boundaries": sorted(set(data_boundaries)),
        "audiences": sorted(set(audiences)),
        "actors": sorted(set(actors)),
        "side_effects": sorted(set(side_effects)),
        "content_type": content_type,
    }
    base["preview_sha256"] = hashlib.sha256(
        _canonical_json(base).encode("utf-8")
    ).hexdigest()
    return normalize_execution_scope(base)


def normalize_execution_scope(
    value: object,
    *,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != SCOPE_FIELDS:
        raise ExecutionGrantError("execution scope fields are invalid")
    project_id = value.get("project_id")
    if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
        raise ExecutionGrantError("execution scope project_id is invalid")
    if expected_project_id is not None and project_id != expected_project_id:
        raise ExecutionGrantError("execution scope project_id does not match")
    workflow = value.get("workflow")
    if not isinstance(workflow, str) or not workflow.strip():
        raise ExecutionGrantError("execution scope workflow is invalid")
    content_type = value.get("content_type")
    if not isinstance(content_type, str) or not content_type.strip():
        raise ExecutionGrantError("execution scope content_type is invalid")
    result = {
        "project_id": project_id,
        "workflow": workflow.strip(),
        "actions": _string_list(value.get("actions"), label="actions", allow_empty=False),
        "targets": _string_list(value.get("targets"), label="targets", allow_empty=False),
        "data_boundaries": _string_list(
            value.get("data_boundaries"), label="data_boundaries"
        ),
        "audiences": _string_list(value.get("audiences"), label="audiences"),
        "actors": _string_list(value.get("actors"), label="actors", allow_empty=False),
        "side_effects": _string_list(
            value.get("side_effects"), label="side_effects", allow_empty=False
        ),
        "content_type": content_type.strip(),
        "preview_sha256": value.get("preview_sha256"),
    }
    preview_sha256 = result["preview_sha256"]
    if not isinstance(preview_sha256, str) or not SHA256_RE.fullmatch(preview_sha256):
        raise ExecutionGrantError("execution scope preview_sha256 is invalid")
    expected_preview = hashlib.sha256(
        _canonical_json({key: result[key] for key in result if key != "preview_sha256"}).encode(
            "utf-8"
        )
    ).hexdigest()
    if not hmac.compare_digest(preview_sha256, expected_preview):
        raise ExecutionGrantError("execution scope preview_sha256 does not match")
    return result


def _registry_dir(project_id: str, registry_root: Path | None = None) -> Path:
    if registry_root is not None:
        root = Path(registry_root)
    else:
        root = runs_layout.current_state_dir(project_id, "execution-grants")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    return root


def _record_path(
    authorization_ref: str,
    *,
    project_id: str,
    registry_root: Path | None = None,
) -> Path:
    if not BOUND_REF_RE.fullmatch(authorization_ref):
        raise ExecutionGrantError("bound authorization_ref is invalid")
    return _registry_dir(project_id, registry_root) / f"{authorization_ref}.json"


def _intent_record_path(
    authorization_ref: str,
    *,
    project_id: str,
    registry_root: Path | None = None,
) -> Path:
    if not INTENT_REF_RE.fullmatch(authorization_ref):
        raise ExecutionGrantError("execution intent authorization_ref is invalid")
    return _registry_dir(project_id, registry_root) / f"{authorization_ref}.intent.json"


def _record_signature(record: dict[str, Any]) -> str:
    unsigned = {key: value for key, value in record.items() if key != "record_signature"}
    return hmac.new(
        _signing_key(),
        _canonical_json(unsigned).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _write_record(path: Path, record: dict[str, Any], *, exclusive: bool) -> None:
    payload = _canonical_json(record) + "\n"
    if exclusive:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise ExecutionGrantError("bound authorization_ref collision") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        return
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


@contextmanager
def _record_lock(path: Path):
    lock_path = path.with_name(f".{path.name}.lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def register_execution_intent(
    grant: object,
    *,
    ttl_seconds: int = INTENT_TTL_SECONDS,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist one signed host intent so a later owner process can bind it."""

    from apps.workspace.route_envelope import normalize_execution_grant

    try:
        normalized = normalize_execution_grant(grant, require_trusted_ref=True)
    except ValueError as exc:
        raise ExecutionGrantError(f"execution intent is invalid: {exc}") from exc
    project_id = normalized.get("project_id")
    if not isinstance(project_id, str):
        raise ExecutionGrantError("bound side effects require a project-scoped intent")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 1 <= ttl_seconds <= 604_800:
        raise ExecutionGrantError("intent ttl_seconds must be within 1..604800")
    moment = (now or _utc_now()).astimezone(timezone.utc)
    record = {
        "schema_version": 1,
        "authorization_ref": normalized["authorization_ref"],
        "source": "workbench-host-execution-intent",
        "grant": normalized,
        "issued_at": _iso(moment),
        "expires_at": _iso(moment + timedelta(seconds=ttl_seconds)),
        "authorized_owners": [],
        "record_signature": "",
    }
    record["record_signature"] = _record_signature(record)
    path = _intent_record_path(
        normalized["authorization_ref"],
        project_id=project_id,
        registry_root=registry_root,
    )
    _write_record(path, record, exclusive=True)
    return record


def authorize_execution_intent_owner(
    grant: object,
    owner_skill: str,
    *,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Bind a routed intent to the concrete owner selected by the host router."""

    if not isinstance(owner_skill, str) or not owner_skill.strip():
        raise ExecutionGrantError("execution intent owner_skill is required")
    if not isinstance(grant, dict):
        raise ExecutionGrantError("execution intent grant must be an object")
    project_id = grant.get("project_id")
    authorization_ref = grant.get("authorization_ref")
    if not isinstance(project_id, str) or not isinstance(authorization_ref, str):
        raise ExecutionGrantError("execution intent is not project scoped")
    path = _intent_record_path(
        authorization_ref,
        project_id=project_id,
        registry_root=registry_root,
    )
    with _record_lock(path):
        stored = load_execution_intent(
            authorization_ref,
            project_id=project_id,
            registry_root=registry_root,
            now=now,
            include_record=True,
        )
        if stored["grant"] != grant:
            raise ExecutionGrantError("execution intent does not match its registry record")
        owners = sorted(set(stored["authorized_owners"]) | {owner_skill.strip()})
        stored["authorized_owners"] = owners
        stored["record_signature"] = _record_signature(stored)
        _write_record(path, stored, exclusive=False)
        return stored


def authorize_execution_intent_owner_from_ref(
    authorization_ref: str,
    *,
    project_id: str,
    delegating_owner: str,
    owner_skill: str,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delegate one registered intent to a child owner without exposing its grant.

    A workflow process receives only the opaque intent reference.  It may add a
    concrete child owner only when the host already authorized the workflow
    owner and the signed intent remains explicitly delegable.
    """

    if not isinstance(delegating_owner, str) or not delegating_owner.strip():
        raise ExecutionGrantError("delegating_owner is required")
    if not isinstance(owner_skill, str) or not owner_skill.strip():
        raise ExecutionGrantError("owner_skill is required")
    stored = load_execution_intent(
        authorization_ref,
        project_id=project_id,
        registry_root=registry_root,
        now=now,
        include_record=True,
    )
    if delegating_owner.strip() not in stored["authorized_owners"]:
        raise ExecutionGrantError(
            f"execution intent is not authorized for delegating owner {delegating_owner}"
        )
    grant = stored["grant"]
    if grant.get("delegable") is not True:
        raise ExecutionGrantError("execution intent is not delegable")
    return authorize_execution_intent_owner(
        grant,
        owner_skill.strip(),
        registry_root=registry_root,
        now=now,
    )


def execution_intent_is_registered(
    grant: object,
    *,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> bool:
    if not isinstance(grant, dict):
        return False
    reference = grant.get("authorization_ref")
    project_id = grant.get("project_id")
    if not isinstance(reference, str) or not isinstance(project_id, str):
        return False
    try:
        stored = load_execution_intent(
            reference,
            project_id=project_id,
            registry_root=registry_root,
            now=now,
        )
    except ExecutionGrantError:
        return False
    return stored == grant


def execution_intent_owner_is_authorized(
    grant: object,
    owner_skill: str,
    *,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> bool:
    if not isinstance(grant, dict) or not isinstance(owner_skill, str):
        return False
    reference = grant.get("authorization_ref")
    project_id = grant.get("project_id")
    if not isinstance(reference, str) or not isinstance(project_id, str):
        return False
    try:
        record = load_execution_intent(
            reference,
            project_id=project_id,
            registry_root=registry_root,
            now=now,
            include_record=True,
        )
    except ExecutionGrantError:
        return False
    return record.get("grant") == grant and owner_skill in record.get(
        "authorized_owners", []
    )


def load_execution_intent(
    authorization_ref: str,
    *,
    project_id: str,
    registry_root: Path | None = None,
    now: datetime | None = None,
    include_record: bool = False,
) -> dict[str, Any]:
    from apps.workspace.route_envelope import normalize_execution_grant

    path = _intent_record_path(
        authorization_ref,
        project_id=project_id,
        registry_root=registry_root,
    )
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExecutionGrantError("execution intent was not found") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ExecutionGrantError(f"execution intent cannot be read: {exc}") from exc
    expected_fields = {
        "schema_version",
        "authorization_ref",
        "source",
        "grant",
        "issued_at",
        "expires_at",
        "authorized_owners",
        "record_signature",
    }
    if not isinstance(record, dict) or set(record) != expected_fields:
        raise ExecutionGrantError("execution intent record fields are invalid")
    if record.get("schema_version") != 1 or record.get("source") != "workbench-host-execution-intent":
        raise ExecutionGrantError("execution intent record protocol is invalid")
    if record.get("authorization_ref") != authorization_ref:
        raise ExecutionGrantError("execution intent reference does not match")
    try:
        grant = normalize_execution_grant(
            record.get("grant"),
            expected_project_id=project_id,
            require_trusted_ref=True,
        )
    except ValueError as exc:
        raise ExecutionGrantError(f"execution intent grant is invalid: {exc}") from exc
    issued = _parse_time(record.get("issued_at"), label="issued_at")
    expires = _parse_time(record.get("expires_at"), label="expires_at")
    moment = (now or _utc_now()).astimezone(timezone.utc)
    if expires <= issued or moment >= expires:
        raise ExecutionGrantError("execution intent is expired")
    authorized_owners = _string_list(
        record.get("authorized_owners"),
        label="authorized_owners",
    )
    signature = record.get("record_signature")
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        raise ExecutionGrantError("execution intent signature is invalid")
    if not hmac.compare_digest(signature, _record_signature(record)):
        raise ExecutionGrantError("execution intent signature does not match")
    normalized_record = {
        **record,
        "grant": grant,
        "authorized_owners": authorized_owners,
    }
    return normalized_record if include_record else grant


@contextmanager
def owner_write_grant(
    *, owner_skill: str, project_id: str, workflow: str,
    actions: list[str], targets: list[str], preview: object,
    side_effects: list[str] | None = None,
    registry_root: Path | None = None,
):
    """Host adapter gate for a previewed owner mutation and its readback.

    The caller supplies business scope; the existing host registry verifies the
    opaque intent. This is the same-UID audit boundary, not a code sandbox.
    """
    parent = os.environ.get("WB_EXECUTION_INTENT_REF", "").strip()
    context_owner = os.environ.get("WB_EXECUTION_OWNER_SKILL", "").strip()
    context_project = os.environ.get("WB_EXECUTION_PROJECT", "").strip()
    if not parent or context_owner != owner_skill:
        raise ExecutionGrantError("owner write requires an authorized execution intent")
    if context_project not in {project_id, "global"}:
        raise ExecutionGrantError("owner write project does not match execution intent")
    preview_digest = hashlib.sha256(_canonical_json(preview).encode("utf-8")).hexdigest()
    scope = execution_scope_payload(
        project_id=context_project, workflow=workflow, actions=actions,
        targets=targets,
        data_boundaries=[f"project:{project_id}", f"preview-sha256:{preview_digest}"],
        audiences=[], actors=[owner_skill],
        side_effects=side_effects or ["local_write"], content_type="owner-preview-json",
    )
    grant = issue_bound_execution_grant_from_ref(
        parent, scope, owner_skill=owner_skill, registry_root=registry_root,
    )
    claim = claim_bound_execution_grant(
        grant["authorization_ref"], scope, owner_skill=owner_skill, registry_root=registry_root,
    )
    receipt = {"authorization_ref": grant["authorization_ref"], "claim_id": claim["claim_id"]}
    try:
        yield receipt
    except BaseException as exc:
        record_execution_receipt(
            grant["authorization_ref"], project_id=context_project,
            claim_id=claim["claim_id"], returncode=1,
            receipt={"status": "failed", "error_type": type(exc).__name__},
            registry_root=registry_root,
        )
        raise
    else:
        record_execution_receipt(
            grant["authorization_ref"], project_id=context_project,
            claim_id=claim["claim_id"], returncode=0, receipt=receipt,
            registry_root=registry_root,
        )


def issue_bound_execution_grant_from_ref(
    parent_authorization_ref: str,
    scope: object,
    *,
    owner_skill: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    normalized_scope = normalize_execution_scope(scope)
    intent_record = load_execution_intent(
        parent_authorization_ref,
        project_id=normalized_scope["project_id"],
        registry_root=registry_root,
        now=now,
        include_record=True,
    )
    if owner_skill not in intent_record["authorized_owners"]:
        raise ExecutionGrantError(
            f"execution intent is not authorized for owner {owner_skill}"
        )
    return issue_bound_execution_grant(
        intent_record["grant"],
        normalized_scope,
        owner_skill=owner_skill,
        ttl_seconds=ttl_seconds,
        registry_root=registry_root,
        now=now,
    )


def issue_bound_execution_grant(
    parent_grant: object,
    scope: object,
    *,
    owner_skill: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Internal issuer for one owner-bound, previewed command scope.

    Production callers must use :func:`issue_bound_execution_grant_from_ref`,
    which verifies the registered intent and its host-selected owner first.
    """

    from apps.workspace.route_envelope import normalize_execution_grant

    normalized_scope = normalize_execution_scope(scope)
    try:
        parent = normalize_execution_grant(
            parent_grant,
            expected_project_id=normalized_scope["project_id"],
            require_trusted_ref=True,
        )
    except ValueError as exc:
        raise ExecutionGrantError(f"parent execution grant is invalid: {exc}") from exc
    if not isinstance(owner_skill, str) or not owner_skill.strip():
        raise ExecutionGrantError("bound execution grant owner_skill is required")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool) or not 1 <= ttl_seconds <= 3600:
        raise ExecutionGrantError("ttl_seconds must be within 1..3600")
    moment = (now or _utc_now()).astimezone(timezone.utc)
    authorization_ref = f"eg2_{secrets.token_hex(16)}"
    record = {
        "schema_version": 2,
        "authorization_ref": authorization_ref,
        "source": "workbench-host-bound-preview",
        "parent_authorization_ref": parent["authorization_ref"],
        "objective": parent["objective"],
        "owner_skill": owner_skill.strip(),
        "scope": normalized_scope,
        "issued_at": _iso(moment),
        "expires_at": _iso(moment + timedelta(seconds=ttl_seconds)),
        "nonce": secrets.token_hex(16),
        "status": "active",
        "claim": None,
        "receipt": None,
        "record_signature": "",
    }
    record["record_signature"] = _record_signature(record)
    path = _record_path(
        authorization_ref,
        project_id=normalized_scope["project_id"],
        registry_root=registry_root,
    )
    _write_record(path, record, exclusive=True)
    return record


def load_bound_execution_grant(
    authorization_ref: str,
    *,
    project_id: str,
    registry_root: Path | None = None,
    now: datetime | None = None,
    _allow_expired_settlement: bool = False,
) -> dict[str, Any]:
    path = _record_path(
        authorization_ref,
        project_id=project_id,
        registry_root=registry_root,
    )
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExecutionGrantError("bound execution grant was not found") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ExecutionGrantError(f"bound execution grant cannot be read: {exc}") from exc
    if not isinstance(record, dict) or set(record) != RECORD_FIELDS:
        raise ExecutionGrantError("bound execution grant record fields are invalid")
    if record.get("schema_version") != 2:
        raise ExecutionGrantError("bound execution grant schema_version is invalid")
    if record.get("authorization_ref") != authorization_ref:
        raise ExecutionGrantError("bound execution grant reference does not match")
    if record.get("source") != "workbench-host-bound-preview":
        raise ExecutionGrantError("bound execution grant source is invalid")
    if not isinstance(record.get("parent_authorization_ref"), str) or not INTENT_REF_RE.fullmatch(
        record["parent_authorization_ref"]
    ):
        raise ExecutionGrantError("bound execution grant parent reference is invalid")
    if not isinstance(record.get("objective"), str) or not record["objective"].strip():
        raise ExecutionGrantError("bound execution grant objective is invalid")
    if not isinstance(record.get("owner_skill"), str) or not record["owner_skill"].strip():
        raise ExecutionGrantError("bound execution grant owner_skill is invalid")
    scope = normalize_execution_scope(
        record.get("scope"), expected_project_id=project_id
    )
    if record.get("status") not in {"active", "claimed", "consumed"}:
        raise ExecutionGrantError("bound execution grant status is invalid")
    if not isinstance(record.get("nonce"), str) or not re.fullmatch(
        r"[0-9a-f]{32}", record["nonce"]
    ):
        raise ExecutionGrantError("bound execution grant nonce is invalid")
    issued = _parse_time(record.get("issued_at"), label="issued_at")
    expires = _parse_time(record.get("expires_at"), label="expires_at")
    moment = (now or _utc_now()).astimezone(timezone.utc)
    if expires <= issued or (moment >= expires and not _allow_expired_settlement):
        raise ExecutionGrantError("bound execution grant is expired")
    signature = record.get("record_signature")
    if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
        raise ExecutionGrantError("bound execution grant signature is invalid")
    if not hmac.compare_digest(signature, _record_signature(record)):
        raise ExecutionGrantError("bound execution grant signature does not match")
    return {**record, "scope": scope}


def claim_bound_execution_grant(
    authorization_ref: str,
    required_scope: object,
    *,
    owner_skill: str,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Atomically claim an exact grant before the first external side effect."""

    scope = normalize_execution_scope(required_scope)
    path = _record_path(
        authorization_ref,
        project_id=scope["project_id"],
        registry_root=registry_root,
    )
    with _record_lock(path):
        record = load_bound_execution_grant(
            authorization_ref,
            project_id=scope["project_id"],
            registry_root=registry_root,
            now=now,
        )
        if record["status"] != "active" or record.get("claim") is not None:
            raise ExecutionGrantError("bound execution grant is already claimed or consumed")
        if record["scope"] != scope:
            raise ExecutionGrantError("bound execution grant does not match the required scope")
        if record["owner_skill"] != owner_skill:
            raise ExecutionGrantError("bound execution grant owner does not match")
        moment = (now or _utc_now()).astimezone(timezone.utc)
        claim_id = f"claim_{secrets.token_hex(12)}"
        record["status"] = "claimed"
        record["claim"] = {
            "claim_id": claim_id,
            "claimed_at": _iso(moment),
            "owner_skill": owner_skill,
        }
        record["record_signature"] = _record_signature(record)
        _write_record(path, record, exclusive=False)
    return {"authorization_ref": authorization_ref, "claim_id": claim_id, "scope": scope}


def record_execution_receipt(
    authorization_ref: str,
    *,
    project_id: str,
    claim_id: str,
    returncode: int,
    receipt: dict[str, Any] | None = None,
    registry_root: Path | None = None,
    now: datetime | None = None,
    finalize: bool = True,
) -> dict[str, Any]:
    if isinstance(returncode, bool) or not isinstance(returncode, int):
        raise ExecutionGrantError("execution receipt returncode must be an integer")
    path = _record_path(
        authorization_ref,
        project_id=project_id,
        registry_root=registry_root,
    )
    with _record_lock(path):
        record = load_bound_execution_grant(
            authorization_ref,
            project_id=project_id,
            registry_root=registry_root,
            now=now,
            # Expiry limits admission, not readback for a mutation already
            # claimed in time. A slow owner must still settle its exact claim.
            _allow_expired_settlement=True,
        )
        claim = record.get("claim")
        if (
            record["status"] != "claimed"
            or not isinstance(claim, dict)
            or claim.get("claim_id") != claim_id
        ):
            raise ExecutionGrantError("execution grant claim does not match")
        moment = (now or _utc_now()).astimezone(timezone.utc)
        receipt_item = {
            "recorded_at": _iso(moment),
            "returncode": returncode,
            "ok": returncode == 0,
            "details": receipt or {},
        }
        previous_receipt = record.get("receipt")
        receipt_items = (
            list(previous_receipt.get("items") or [])
            if isinstance(previous_receipt, dict)
            else []
        )
        receipt_items.append(receipt_item)
        record["receipt"] = {"items": receipt_items}
        record["status"] = "consumed" if finalize else "claimed"
        record["record_signature"] = _record_signature(record)
        _write_record(path, record, exclusive=False)
    return record


def finalize_execution_claim(
    authorization_ref: str,
    *,
    project_id: str,
    claim_id: str,
    receipt: dict[str, Any] | None = None,
    registry_root: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Consume a claimed grant after the owner completes readback/closeout."""

    return record_execution_receipt(
        authorization_ref,
        project_id=project_id,
        claim_id=claim_id,
        returncode=0,
        receipt={"event": "workflow-finalize", **(receipt or {})},
        registry_root=registry_root,
        now=now,
        finalize=True,
    )
