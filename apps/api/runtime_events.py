"""Safe event projection, with decimal uint64 cursors and owned upstream closure."""
from __future__ import annotations

import json
import re

from apps.workspace.sn_cli import SnCLIError

MAX_SEQUENCE = 2**64 - 1
EVENT_TYPES = frozenset({
    "run.queued", "run.started", "run.running", "run.completed", "run.failed", "run.cancelled",
    "run.cancel_requested", "run.paused", "run.needs_reconciliation", "run.settled",
    "turn.started", "turn.completed", "turn.failed", "turn.cancelled", "turn.settled",
    "message.created", "model.started", "model.completed", "model.failed", "model.delta",
    "execution.started", "execution.settled", "runtime.invalidate",
})
STATES = frozenset({"queued", "running", "paused", "needs_reconciliation", "completed", "failed", "cancelled"})


def sequence(value: object) -> str:
    text = str(value)
    if not re.fullmatch(r"[0-9]+", text) or len(text) > 20 or int(text) > MAX_SEQUENCE:
        raise ValueError("after_seq must be a decimal uint64")
    return str(int(text))


def request_sequence(request) -> int:
    values = request.query_params.getlist("after_seq")
    if not values:
        values = request.headers.getlist("last-event-id")
    if len(values) > 1:
        raise ValueError("duplicate after_seq/Last-Event-ID")
    return int(sequence(values[0])) if values else 0


def safe_event(event: dict, *, run_id: str = "", session_id: str = "") -> dict:
    event_type = event.get("type")
    safe = {
        "type": event_type if event_type in EVENT_TYPES else "runtime.invalidate",
        "run_id": run_id or str(event.get("run_id") or ""),
        "session_id": session_id or str(event.get("session_id") or ""),
        "sequence": sequence(event.get("sequence", 0)),
    }
    if event.get("state") in STATES:
        safe["state"] = event["state"]
    return safe


async def project_stream(upstream, *, run_id: str = "", session_id: str = "", close_on_settled: bool = False):
    """Never interpret a disconnect as settlement; no raw event/error payload passes."""
    fields: dict[str, str] = {}
    size = 0
    try:
        async for raw in upstream:
            line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            line = line.rstrip("\r\n")
            size += len(line)
            if size > 512 * 1024:
                raise SnCLIError("Runtime event exceeded size limit")
            if line.startswith(":"):
                yield b": keepalive\n\n"
                continue
            if line:
                key, _, value = line.partition(":")
                if key in {"id", "event", "data"}:
                    fields[key] = value.lstrip(" ")
                continue
            size = 0
            if not fields:
                continue
            if fields.get("event") == "error":
                raise SnCLIError("Runtime event connection failed")
            event = json.loads(fields.get("data") or "{}")
            if not isinstance(event, dict):
                raise SnCLIError("Invalid Runtime event DTO")
            event_id = sequence(fields.get("id", event.get("sequence", 0)))
            if event_id != sequence(event.get("sequence", event_id)):
                raise SnCLIError("Runtime event sequence mismatch")
            event["sequence"] = event_id
            safe = safe_event(event, run_id=run_id, session_id=session_id)
            yield (f"id: {event_id}\ndata: {json.dumps(safe, ensure_ascii=False)}\n\n").encode()
            fields = {}
            if close_on_settled and safe["type"] == "run.settled":
                return
    except (SnCLIError, ValueError, OSError):
        # No durable id for transport failures; native EventSource reconnects.
        yield b'event: runtime.error\ndata: {"code":"stream_disconnected","message":"Runtime connection interrupted","retryable":true}\n\n'
    finally:
        await upstream.aclose()
