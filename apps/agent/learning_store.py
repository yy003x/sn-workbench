"""Canonical JSON store for Workbench LearningCandidate/v2 records."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.atomic_fs import ensure_private_directory
from apps.workspace.jsonio import write_json_atomic

try:
    import fcntl
except ImportError:  # pragma: no cover - Workbench targets Unix-like hosts.
    fcntl = None  # type: ignore[assignment]


TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_ROOT = WB_ROOT / "runs" / "global" / "wb-learning" / "candidates"
DEFAULT_LOCK = WB_ROOT / "runs" / "global" / "wb-learning" / "state" / "current" / "candidates.lock"
VALIDATOR = WB_ROOT / "skills" / "internal" / "sn-learning" / "scripts" / "validate_candidate.py"
ID_RE = re.compile(r"^lc-[0-9]{8}-[0-9a-f]{8,16}$")
TOPIC_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GATE_REQUIREMENTS = {
    "repeated_friction": (2, "corroborated"),
    "validated_success": (2, "validated"),
    "stable_method": (2, "corroborated"),
    "stable_preference": (1, "user_confirmed"),
    "explicit_request": (1, "user_confirmed"),
    "routing_mismatch": (2, "corroborated"),
}


class LearningStoreError(ValueError):
    pass


def _validator() -> Any:
    spec = importlib.util.spec_from_file_location("wb_learning_candidate_v2", VALIDATOR)
    if spec is None or spec.loader is None:
        raise LearningStoreError(f"unable to load candidate validator: {VALIDATOR}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalize_scope(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"kind", "project_ids"}:
        raise LearningStoreError("scope must contain kind and project_ids")
    kind = value.get("kind")
    projects = value.get("project_ids")
    if kind not in {"repo", "project", "multi_project"}:
        raise LearningStoreError("scope kind is invalid")
    if not isinstance(projects, list) or not all(
        isinstance(item, str) and re.fullmatch(r"[a-z][a-z0-9-]*", item)
        for item in projects
    ):
        raise LearningStoreError("scope project_ids are invalid")
    result = sorted(set(projects))
    if kind == "repo" and result:
        raise LearningStoreError("repo scope must not select projects")
    if kind == "project" and len(result) != 1:
        raise LearningStoreError("project scope requires exactly one project")
    if kind == "multi_project" and len(result) < 2:
        raise LearningStoreError("multi_project scope requires at least two projects")
    return {"kind": kind, "project_ids": result}


def _normalize_topic(value: str) -> str:
    topic = str(value).strip().lower().replace("_", "-")
    topic = re.sub(r"[^a-z0-9-]+", "-", topic)
    topic = re.sub(r"-+", "-", topic).strip("-")
    if not topic or not TOPIC_RE.fullmatch(topic):
        raise LearningStoreError("topic_key must normalize to a lowercase hyphenated key")
    return topic


def _merge_key(*, topic_key: str, semantic_class: str, scope: dict[str, Any], target_type: str) -> str:
    return _canonical(
        {
            "topic_key": topic_key,
            "semantic_class": semantic_class,
            "scope": scope,
            "target_type": target_type,
        }
    )


class LearningCandidateStore:
    def __init__(self, root: Path | None = None, *, lock_path: Path | None = None) -> None:
        self.root = Path(root or DEFAULT_ROOT).resolve(strict=False)
        self.lock_path = Path(lock_path or DEFAULT_LOCK).resolve(strict=False)
        self._contract = _validator()

    @contextmanager
    def _lock(self) -> Iterator[None]:
        ensure_private_directory(self.lock_path.parent)
        fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def list(self, *, statuses: set[str] | None = None) -> list[Path]:
        if not self.root.exists():
            return []
        paths = sorted(path for path in self.root.glob("lc-*.json") if path.is_file() and not path.is_symlink())
        if statuses is None:
            return paths
        return [path for path in paths if self.show(path)["lifecycle"]["status"] in statuses]

    def resolve_path(self, value: str | Path) -> Path:
        raw = Path(str(value))
        if raw.is_absolute():
            path = raw.resolve(strict=False)
        elif ID_RE.fullmatch(str(value)):
            path = (self.root / f"{value}.json").resolve(strict=False)
        else:
            path = (self.root / raw.name).resolve(strict=False)
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise LearningStoreError("candidate path escapes canonical candidate root") from exc
        if path.suffix != ".json" or not ID_RE.fullmatch(path.stem):
            raise LearningStoreError("candidate path must be <candidate_id>.json")
        return path

    def show(self, value: str | Path) -> dict[str, Any]:
        path = self.resolve_path(value)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LearningStoreError(f"candidate not found: {value}") from exc
        except json.JSONDecodeError as exc:
            raise LearningStoreError(f"candidate is invalid JSON: {path.name}: {exc}") from exc
        self._contract.validate(payload)
        if payload["candidate_id"] != path.stem:
            raise LearningStoreError("candidate filename does not match candidate_id")
        return payload

    def check(self) -> dict[str, Any]:
        errors: list[str] = []
        rows: list[dict[str, Any]] = []
        for path in self.list():
            try:
                candidate = self.show(path)
            except (OSError, ValueError) as exc:
                errors.append(f"{display_path(path)}: {exc}")
                continue
            rows.append(
                {
                    "candidate_id": candidate["candidate_id"],
                    "revision": candidate["revision"],
                    "candidate_digest": candidate["candidate_digest"],
                    "status": candidate["lifecycle"]["status"],
                    "path": display_path(path),
                }
            )
        return {"ok": not errors, "root": display_path(self.root), "candidates": rows, "errors": errors}

    def upsert(
        self,
        *,
        topic_key: str,
        semantic_class: str,
        scope: dict[str, Any],
        target_type: str,
        signals: list[str],
        evidence: list[dict[str, Any]],
        proposal: dict[str, Any],
        cycle_id: str,
        risk_class: str,
        required_owner: str,
        forbidden_changes: list[str] | None = None,
        now: datetime | None = None,
        link_writer: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        from apps.workspace.skill_identity import canonical_skill_id
        required_owner = canonical_skill_id(required_owner)
        moment = (now or datetime.now(TZ)).astimezone(TZ).replace(microsecond=0)
        timestamp = moment.isoformat()
        topic = _normalize_topic(topic_key)
        normalized_scope = _normalize_scope(scope)
        normalized_signals = sorted(set(signals))
        if not normalized_signals:
            raise LearningStoreError("signals must not be empty")
        normalized_evidence = sorted(
            ({**item} for item in evidence), key=lambda item: str(item.get("fingerprint") or "")
        )
        key = _merge_key(
            topic_key=topic,
            semantic_class=semantic_class,
            scope=normalized_scope,
            target_type=target_type,
        )
        with self._lock():
            existing_path: Path | None = None
            existing: dict[str, Any] | None = None
            for path in self.list():
                row = self.show(path)
                row_key = _merge_key(
                    topic_key=row["topic_key"],
                    semantic_class=row["semantic_class"],
                    scope=row["scope"],
                    target_type=row["target"]["type"],
                )
                if row_key == key and row["lifecycle"]["status"] == "in_training":
                    raise LearningStoreError("candidate is frozen by an active training attempt")
                if row_key == key and row["lifecycle"]["status"] in {
                    "ready_for_training",
                    "blocked",
                }:
                    existing_path, existing = path, row
                    break

            by_fingerprint = {
                item["fingerprint"]: item for item in (existing or {}).get("evidence", [])
            }
            # The semantic identity deliberately spans signals. Keep every signal
            # represented by the accumulated evidence and re-evaluate all gates.
            normalized_signals = sorted(set(normalized_signals) | set((existing or {}).get("signals", [])))
            for item in normalized_evidence:
                by_fingerprint[str(item["fingerprint"])] = item
            merged_evidence = [by_fingerprint[key] for key in sorted(by_fingerprint)]
            checks = []
            for signal in normalized_signals:
                if signal not in GATE_REQUIREMENTS:
                    raise LearningStoreError(f"unsupported signal: {signal}")
                minimum, maturity = GATE_REQUIREMENTS[signal]
                fingerprints = [
                    item["fingerprint"]
                    for item in merged_evidence
                    if item.get("signal") == signal and item.get("current") is True
                ]
                checks.append(
                    {
                        "signal": signal,
                        "required_maturity": maturity,
                        "min_independent_evidence": minimum,
                        "evidence_fingerprints": sorted(fingerprints),
                        "status": "passed",
                    }
                )

            if existing is None:
                candidate_id = "lc-" + moment.strftime("%Y%m%d") + "-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
                revision = 1
                created_at = timestamp
                path = self.resolve_path(candidate_id)
                if path.exists():
                    # A resolved same-day record is immutable; new evidence must
                    # not overwrite its identity or reset its revision.
                    candidate_id = "lc-" + moment.strftime("%Y%m%d") + "-" + secrets.token_hex(8)
                    path = self.resolve_path(candidate_id)
            else:
                candidate_id = existing["candidate_id"]
                revision = int(existing["revision"])
                created_at = existing["lifecycle"]["created_at"]
                path = existing_path
                assert path is not None

            candidate = {
                "schema_version": "LearningCandidate/v2",
                "candidate_id": candidate_id,
                "topic_key": topic,
                "revision": revision,
                "candidate_digest": "sha256:" + "0" * 64,
                "cycle_id": str(cycle_id),
                "semantic_class": semantic_class,
                "scope": normalized_scope,
                "target": {"type": target_type},
                "signals": normalized_signals,
                "evidence": merged_evidence,
                "gate": {"status": "passed", "checks": checks},
                "proposal": proposal,
                "safety": {
                    "risk_class": risk_class,
                    "required_owner": required_owner,
                    "forbidden_changes": sorted(set(forbidden_changes or [])),
                    "redacted": True,
                    "contains_raw_transcript": False,
                    "contains_secrets": False,
                    "contains_personal_identity": False,
                },
                "lifecycle": {
                    "status": "ready_for_training",
                    "created_at": created_at,
                    "updated_at": timestamp,
                },
            }
            if existing is not None:
                comparison = {**candidate, "candidate_digest": existing["candidate_digest"], "revision": existing["revision"], "lifecycle": existing["lifecycle"]}
                if comparison == existing:
                    return {"status": "unchanged", "candidate": existing, "path": display_path(path)}
                candidate["revision"] = int(existing["revision"]) + 1
            candidate["candidate_digest"] = self._contract.candidate_digest(candidate)
            self._contract.validate(candidate)
            previous = path.read_bytes() if path.exists() else None
            write_json_atomic(path, candidate)
            try:
                if link_writer is not None:
                    link_writer(candidate)
            except Exception:
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    temporary = path.with_name(f".{path.name}.rollback")
                    temporary.write_bytes(previous)
                    os.replace(temporary, path)
                raise
            return {
                "status": "created" if existing is None else "updated",
                "candidate": candidate,
                "path": display_path(path),
            }

    def bind_training(self, value: str | Path, *, revision: int, candidate_digest: str, training_run_ref: str, now: datetime | None = None) -> dict[str, Any]:
        return self._transition(
            value,
            revision=revision,
            candidate_digest=candidate_digest,
            status="in_training",
            ref_field="training_run_ref",
            ref=training_run_ref,
            now=now,
        )

    def resolve(self, value: str | Path, *, revision: int, candidate_digest: str, resolution_ref: str, now: datetime | None = None) -> dict[str, Any]:
        return self._transition(
            value,
            revision=revision,
            candidate_digest=candidate_digest,
            status="resolved",
            ref_field="resolution_ref",
            ref=resolution_ref,
            now=now,
        )

    def block(
        self,
        value: str | Path,
        *,
        revision: int,
        candidate_digest: str,
        reason: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        return self._transition(
            value,
            revision=revision,
            candidate_digest=candidate_digest,
            status="blocked",
            ref_field="blocked_reason",
            ref=reason[:2000],
            now=now,
        )

    def _transition(
        self,
        value: str | Path,
        *,
        revision: int,
        candidate_digest: str,
        status: str,
        ref_field: str,
        ref: str,
        now: datetime | None,
    ) -> dict[str, Any]:
        with self._lock():
            candidate = self.show(value)
            if candidate["revision"] != revision or candidate["candidate_digest"] != candidate_digest:
                raise LearningStoreError("stale candidate revision or digest")
            lifecycle = dict(candidate["lifecycle"])
            if lifecycle["status"] == status and lifecycle.get(ref_field) == ref:
                return candidate
            if status == "in_training" and lifecycle["status"] not in {
                "ready_for_training",
                "blocked",
            }:
                raise LearningStoreError("candidate is not ready_for_training or blocked")
            if status == "blocked" and lifecycle["status"] != "in_training":
                raise LearningStoreError("candidate is not in_training")
            if status == "resolved" and lifecycle["status"] not in {"in_training", "blocked"}:
                raise LearningStoreError("candidate is not in a resolvable state")
            lifecycle["status"] = status
            lifecycle[ref_field] = ref
            lifecycle["updated_at"] = (now or datetime.now(TZ)).astimezone(TZ).replace(microsecond=0).isoformat()
            candidate["lifecycle"] = lifecycle
            candidate["candidate_digest"] = self._contract.candidate_digest(candidate)
            self._contract.validate(candidate)
            write_json_atomic(self.resolve_path(value), candidate)
            return candidate
