"""Public Codex app-server adapter for weekly redacted SessionDigest records."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
from typing import Any, Callable
from zoneinfo import ZoneInfo

from apps.workspace.paths import WB_ROOT
from apps.workspace.execution_grant import ExecutionGrantError, owner_write_grant


TZ = ZoneInfo("Asia/Shanghai")
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END .*?-----", re.DOTALL),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*\S+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"https?://[^\s<>\]\[(){}\"']+", re.IGNORECASE),
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
    re.compile(r"\b(?:\+?86[- ]?)?1[3-9]\d{9}\b"),
)
SKILL_RE = re.compile(r"\b(?:wb|sn|lark|stock|book|campaign)-[a-z0-9-]+\b")
RECENT_TURN_LIMIT = 12
SUMMARY_LIMIT = 1200


class SessionHistoryError(ValueError):
    pass


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value: object) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _iso_epoch(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SessionHistoryError("thread timestamp is invalid")
    return datetime.fromtimestamp(value, tz=TZ).replace(microsecond=0).isoformat()


def _redact(text: str, *, maximum: int) -> str:
    value = text.replace(str(Path.home()), "<HOME>")
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("<REDACTED>", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:maximum]


def _summary_excerpt(texts: list[str]) -> str:
    source = " ".join(texts[-2:])
    source = re.sub(r"```.*?```", " ", source, flags=re.DOTALL)
    source = re.sub(r":::writing\b.*?:::", " ", source, flags=re.DOTALL)
    redacted = _redact(source, maximum=SUMMARY_LIMIT * 2)
    segments = [
        item.strip()
        for item in re.split(r"(?<=[。！？!?])\s+|\s+(?=- )", redacted)
        if item.strip()
    ]
    selected: list[str] = []
    length = 0
    for segment in segments:
        if segment in selected:
            continue
        remaining = SUMMARY_LIMIT - length
        if remaining <= 0:
            break
        selected.append(segment[:remaining])
        length += len(selected[-1]) + 1
        if len(selected) >= 6:
            break
    summary = " ".join(selected).strip()
    return summary or "该会话未提供可提取的文本摘要。"


class CodexAppServerClient:
    """Minimal JSON-RPC client; never reads Codex private storage paths."""

    def __init__(self, binary: str = "codex", *, timeout_seconds: int = 30) -> None:
        self.timeout_seconds = timeout_seconds
        self.process = subprocess.Popen(
            [binary, "app-server", "--stdio"],
            cwd=WB_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self._next_id = 1
        self._initialize()

    def __enter__(self) -> "CodexAppServerClient":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)

    def _request(self, method: str, params: dict[str, Any]) -> Any:
        if self.process.stdin is None or self.process.stdout is None:
            raise SessionHistoryError("Codex app-server pipes are unavailable")
        request_id = self._next_id
        self._next_id += 1
        self.process.stdin.write(
            json.dumps({"id": request_id, "method": method, "params": params}) + "\n"
        )
        self.process.stdin.flush()
        selector = selectors.DefaultSelector()
        selector.register(self.process.stdout, selectors.EVENT_READ)
        try:
            while True:
                if not selector.select(self.timeout_seconds):
                    raise SessionHistoryError(f"Codex app-server timeout: {method}")
                line = self.process.stdout.readline()
                if not line:
                    stderr = self.process.stderr.read() if self.process.stderr else ""
                    raise SessionHistoryError(
                        f"Codex app-server exited during {method}: {stderr.strip()[:1000]}"
                    )
                try:
                    response = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if response.get("id") != request_id:
                    continue
                if "error" in response:
                    raise SessionHistoryError(
                        f"Codex app-server {method} failed: {response['error']}"
                    )
                return response.get("result")
        finally:
            selector.close()

    def _initialize(self) -> None:
        self._request(
            "initialize",
            {
                "clientInfo": {"name": "ai-workbench-session-history", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )

    def list_threads(self, *, archived: bool) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            result = self._request(
                "thread/list",
                {
                    "archived": archived,
                    "cursor": cursor,
                    "limit": 100,
                    "sortKey": "updated_at",
                    "sortDirection": "desc",
                    "sourceKinds": [],
                },
            )
            if not isinstance(result, dict) or not isinstance(result.get("data"), list):
                raise SessionHistoryError("Codex thread/list response is invalid")
            rows.extend(item for item in result["data"] if isinstance(item, dict))
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return rows

    def read_thread(self, thread_id: str) -> dict[str, Any]:
        result = self._request(
            "thread/read", {"threadId": thread_id, "includeTurns": False}
        )
        thread = result.get("thread") if isinstance(result, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != thread_id:
            raise SessionHistoryError("Codex thread/read response is invalid")
        turns_result = self._request(
            "thread/turns/list",
            {
                "threadId": thread_id,
                "cursor": None,
                "limit": RECENT_TURN_LIMIT,
                "sortDirection": "desc",
                "itemsView": "full",
            },
        )
        turns = turns_result.get("data") if isinstance(turns_result, dict) else None
        if not isinstance(turns, list) or not all(isinstance(item, dict) for item in turns):
            raise SessionHistoryError("Codex thread/turns/list response is invalid")
        return {**thread, "turns": list(reversed(turns))}

    def archived_readback(self, thread_id: str) -> bool:
        return any(item.get("id") == thread_id for item in self.list_threads(archived=True))


def _message_evidence(thread: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    messages: list[dict[str, str]] = []
    tool_names: set[str] = set()
    for turn in thread.get("turns") or []:
        if not isinstance(turn, dict):
            continue
        for item in turn.get("items") or []:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "userMessage":
                text = " ".join(
                    str(part.get("text") or "")
                    for part in item.get("content") or []
                    if isinstance(part, dict) and part.get("type") == "text"
                )
                if text.strip():
                    messages.append({"role": "user", "text": text})
            elif item_type == "agentMessage" and str(item.get("text") or "").strip():
                messages.append({"role": "assistant", "text": str(item["text"])})
            elif isinstance(item.get("name"), str):
                tool_names.add(str(item["name"]))
    return messages, sorted(tool_names)


def digest_thread(thread: dict[str, Any], *, cycle_id: str, archived: bool) -> dict[str, Any]:
    thread_id = str(thread.get("id") or "")
    if not thread_id:
        raise SessionHistoryError("thread id is required")
    messages, tools = _message_evidence(thread)
    user_texts = [item["text"] for item in messages if item["role"] == "user"]
    assistant_texts = [item["text"] for item in messages if item["role"] == "assistant"]
    preview = str(thread.get("name") or thread.get("preview") or "")
    topic = _redact(preview or (user_texts[0] if user_texts else thread_id), maximum=500)
    summary_parts = assistant_texts[-2:] or user_texts[-2:]
    summary = _summary_excerpt(summary_parts)
    searchable = " ".join(user_texts + assistant_texts)
    skill_ids = sorted(set(SKILL_RE.findall(searchable)))
    status = thread.get("status") if isinstance(thread.get("status"), dict) else {}
    source_digest = _digest(
        {"thread_id": thread_id, "messages": messages, "updatedAt": thread.get("updatedAt")}
    )
    return {
        "entry_id": f"codex-{thread_id}",
        "cycle_id": cycle_id,
        "task_id": f"codex-{thread_id}",
        "project_ids": [str(thread["projectId"])] if thread.get("projectId") else [],
        "topic": topic,
        "summary": summary,
        "skill_ids": skill_ids,
        "artifact_refs": [],
        "source_ref": f"codex-thread:{thread_id}",
        "source_digest": source_digest,
        "archive_ref": f"codex-thread:{thread_id}?archived=true" if archived else "",
        "finalized_at": _iso_epoch(thread.get("updatedAt")),
        "source_status": str(status.get("type") or "unknown"),
        "redacted": True,
        "contains_raw_transcript": False,
        "tool_names": tools,
    }


def collect_session_digests(
    *,
    cycle_id: str,
    start: datetime,
    end: datetime,
    allow_archive: bool,
    client: Any,
    archive_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> dict[str, Any]:
    selected: list[tuple[dict[str, Any], bool]] = []
    for archived in (False, True):
        for metadata in client.list_threads(archived=archived):
            try:
                updated = datetime.fromtimestamp(int(metadata["updatedAt"]), tz=TZ)
            except (KeyError, TypeError, ValueError, OSError):
                continue
            if start <= updated < end:
                selected.append((metadata, archived))
    entries: list[dict[str, Any]] = []
    archive_receipts: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: set[str] = set()
    for metadata, was_archived in selected:
        thread_id = str(metadata.get("id") or "")
        if not thread_id or thread_id in seen:
            continue
        seen.add(thread_id)
        try:
            thread = client.read_thread(thread_id)
            status = thread.get("status") if isinstance(thread.get("status"), dict) else {}
            archive_ok = was_archived
            if allow_archive and not was_archived and status.get("type") == "notLoaded":
                try:
                    with owner_write_grant(
                        owner_skill="sn-finalize", project_id="global", workflow="session-digests",
                        actions=["session.archive"], targets=[f"codex:thread:{thread_id}"],
                        preview={"cycle_id": cycle_id, "thread_id": thread_id,
                                 "updated_at": thread.get("updatedAt"), "source_status": status.get("type")},
                        side_effects=["session_archive"],
                    ) as grant_receipt:
                        proc = archive_runner(
                            ["codex", "archive", thread_id], cwd=WB_ROOT, text=True,
                            capture_output=True, check=False, timeout=60,
                        )
                        archive_ok = proc.returncode == 0 and client.archived_readback(thread_id)
                        receipt = {"thread_id": thread_id, "returncode": proc.returncode,
                                   "readback": archive_ok, "status": "success" if archive_ok else "failed"}
                        archive_receipts.append(receipt)
                        if not archive_ok:
                            raise SessionHistoryError("command_failed" if proc.returncode else "readback_failed")
                        grant_receipt.update(receipt)
                except (ExecutionGrantError, SessionHistoryError, OSError, subprocess.TimeoutExpired) as exc:
                    archive_ok = False
                    reason = str(exc) if isinstance(exc, SessionHistoryError) else type(exc).__name__
                    errors.append(f"session archive failed: {thread_id}: {reason}")
            entry = digest_thread(thread, cycle_id=cycle_id, archived=archive_ok)
            entries.append(entry)
        except (OSError, SessionHistoryError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{thread_id}: {exc}")
    return {
        "schema_version": "SessionDigestIndex/v1",
        "cycle_id": cycle_id,
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "entries": sorted(entries, key=lambda item: (item["finalized_at"], item["entry_id"])),
        "archive_receipts": archive_receipts,
        "errors": errors,
    }
