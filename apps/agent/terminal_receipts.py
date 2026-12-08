"""Project redacted terminal request receipts from the canonical sn-cli Run index."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from apps.workspace.route_envelope import decode_routed_content
from apps.workspace.sn_cli import SnCLIClient


TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})


def _timestamp(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _run_input(run: dict[str, Any]) -> str:
    request = run.get("request") if isinstance(run.get("request"), dict) else {}
    return str(request.get("input") or run.get("input") or "")


def project_terminal_receipts(
    runs: Iterable[dict[str, Any]],
    *,
    days: int,
    project_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return one redacted receipt per terminal Workbench client request."""

    if days < 1:
        raise ValueError("days must be at least 1")
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        raise ValueError("now must include timezone information")
    cutoff = moment - timedelta(days=days)
    by_request: dict[str, dict[str, Any]] = {}
    for raw in runs:
        if not isinstance(raw, dict):
            continue
        state = str(raw.get("state") or "")
        if state not in TERMINAL_STATES:
            continue
        terminal_at = _timestamp(raw.get("updated_at") or raw.get("created_at"))
        if terminal_at is None or terminal_at < cutoff:
            continue
        _, routing = decode_routed_content(_run_input(raw))
        if not isinstance(routing, dict):
            continue
        request_id = str(routing.get("client_request_id") or "").strip()
        routed_project = str(
            routing.get("project_id") or raw.get("project_id") or ""
        ).strip()
        if not request_id or (project_id and routed_project != project_id):
            continue
        closeout = routing.get("closeout")
        if not isinstance(closeout, dict) or closeout.get("required") is not True or routing.get("decision") != "direct":
            continue
        skill = str(routing.get("skill") or "").strip()
        if not skill or skill in {"sn-chat", "sn-finalize"}:
            continue
        receipt = {
            "schema_version": 1,
            "receipt_type": "workbench_terminal_request",
            "client_request_id": request_id,
            "run_id": str(raw.get("run_id") or raw.get("id") or ""),
            "session_id": str(raw.get("session_id") or ""),
            "project_id": routed_project or None,
            "skill": skill,
            "intent_family": routing.get("intent_family"),
            "state": state,
            "terminal_at": terminal_at.isoformat(),
        }
        previous = by_request.get(request_id)
        if previous is None or receipt["terminal_at"] > previous["terminal_at"]:
            by_request[request_id] = receipt
    receipts = sorted(
        by_request.values(),
        key=lambda item: (str(item["terminal_at"]), str(item["client_request_id"])),
    )
    return {
        "schema_version": 1,
        "source": "sn-cli/run-list",
        "status": "available",
        "days": days,
        "project_id": project_id,
        "eligible_terminal_count": len(receipts),
        "receipts": receipts,
        "reason": None,
    }


def collect_terminal_receipts(
    *,
    days: int,
    project_id: str | None = None,
    runtime: SnCLIClient | None = None,
    limit: int = 1000,
    now: datetime | None = None,
) -> dict[str, Any]:
    runtime = runtime or SnCLIClient()
    try:
        runs = runtime.list_runs(kind="session", limit=limit)
        return project_terminal_receipts(
            runs,
            days=days,
            project_id=project_id,
            now=now,
        )
    except Exception as exc:  # noqa: BLE001 - source availability is reported, not fatal.
        return {
            "schema_version": 1,
            "source": "sn-cli/run-list",
            "status": "unavailable",
            "days": days,
            "project_id": project_id,
            "eligible_terminal_count": None,
            "receipts": [],
            "reason": f"{type(exc).__name__}: {str(exc)[:240]}",
        }
