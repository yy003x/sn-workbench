"""Current-only sn-learning candidate storage and lifecycle."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from apps.agent.finalize import redact_text
from apps.agent.learning_config import TARGET_TYPES, load_learning_policy, load_target_registry
from apps.workspace import run_journal
from apps.workspace.paths import WB_ROOT, display_path

try:
    import fcntl
except ImportError:  # pragma: no cover - Workbench targets Unix-like hosts.
    fcntl = None  # type: ignore[assignment]


DEFAULT_CANDIDATE_ROOT = WB_ROOT / "documents" / "learning"
DEFAULT_LOCK = WB_ROOT / "runs" / "global" / "wb-learning" / "state" / ".learning.lock"


def default_candidate_root() -> Path:
    """candidate/reference 写入根，默认 active project的 documents/learning。"""
    from apps.workspace import project_scope

    project_id = project_scope.active_project_id()
    if project_id:
        return project_scope.get_project(project_id).learning_docs_root
    return DEFAULT_CANDIDATE_ROOT


CANDIDATE_PATTERN = "candidate.*.md"
REQUIRED_HEADINGS = (
    "问题",
    "证据",
    "可迁移能力",
    "不应迁移",
    "晋升目标",
    "影响范围",
    "验证",
)
SIGNAL_TYPES = frozenset(
    {
        "repeated_friction",
        "validated_success",
        "stable_method",
        "stable_preference",
        "explicit_request",
        "routing_mismatch",
    }
)
QUALITY_VALUES = frozenset(
    {
        "native_validated",
        "external_validated",
        "user_confirmed",
        "current_state",
        "historical_backfill",
        "insufficient",
    }
)
FINGERPRINT_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
TOPIC_SLUG_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff-]+")


class CandidateError(ValueError):
    """Candidate data, path, safety or lifecycle transition is invalid."""


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CandidateScope(_StrictModel):
    kind: Literal["repo", "project", "multi_project"]
    project_ids: list[str]

    @field_validator("project_ids")
    @classmethod
    def _project_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("project_ids must not contain duplicates")
        if any(not re.fullmatch(r"[a-z][a-z0-9-]*", item) for item in value):
            raise ValueError("project_ids contain an invalid project id")
        return sorted(value)

    @model_validator(mode="after")
    def _scope_shape(self) -> "CandidateScope":
        count = len(self.project_ids)
        if self.kind == "repo" and count != 0:
            raise ValueError("repo scope requires no project_ids")
        if self.kind == "project" and count != 1:
            raise ValueError("project scope requires exactly one project_id")
        if self.kind == "multi_project" and count < 2:
            raise ValueError("multi_project scope requires at least two project_ids")
        return self


class CandidateEvidence(_StrictModel):
    ref: str = Field(min_length=1, max_length=500)
    fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    signal: Literal[
        "repeated_friction",
        "validated_success",
        "stable_method",
        "stable_preference",
        "explicit_request",
        "routing_mismatch",
    ]
    quality: Literal[
        "native_validated",
        "external_validated",
        "user_confirmed",
        "current_state",
        "historical_backfill",
        "insufficient",
    ]


class CandidateTarget(_StrictModel):
    type: Literal[
        "memory",
        "rule",
        "skill",
        "template",
        "script",
        "code",
        "config",
        "insight",
        "knowledge",
    ]


class CandidateConfirmation(_StrictModel):
    status: Literal["pending", "approved"]
    scope: CandidateScope | None
    approved_at: datetime | None = None
    auto_apply: bool = False

    @field_validator("approved_at", mode="before")
    @classmethod
    def _parse_approved_at(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                return value
        return value

    @model_validator(mode="after")
    def _confirmation_shape(self) -> "CandidateConfirmation":
        if self.status == "pending" and (self.scope is not None or self.approved_at is not None):
            raise ValueError("pending confirmation must not include scope or approved_at")
        if self.status == "pending" and self.auto_apply:
            raise ValueError("pending confirmation must not enable auto_apply")
        if self.status == "approved" and (self.scope is None or self.approved_at is None):
            raise ValueError("approved confirmation requires scope and approved_at")
        return self


class PromotionChild(_StrictModel):
    project_id: str
    status: Literal["pending", "applied", "validated"]
    target_ref: str | None
    validation_ref: str | None


class CandidatePromotion(_StrictModel):
    children: list[PromotionChild]


class CandidateFrontmatter(_StrictModel):
    schema_version: Literal[1]
    candidate_id: str = Field(pattern=r"^lc-[0-9]{8}-[0-9a-f]{8,16}$")
    topic_key: str = Field(min_length=5, max_length=240)
    status: Literal["pending"]
    revision: int = Field(ge=1)
    scope: CandidateScope
    signal_types: list[
        Literal[
            "repeated_friction",
            "validated_success",
            "stable_method",
            "stable_preference",
            "explicit_request",
            "routing_mismatch",
        ]
    ] = Field(min_length=1)
    target: CandidateTarget
    evidence: list[CandidateEvidence] = Field(min_length=1)
    confirmation: CandidateConfirmation
    promotion: CandidatePromotion
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _parse_timestamps(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                return datetime.fromisoformat(value)
            except ValueError:
                return value
        return value

    @field_validator("signal_types")
    @classmethod
    def _unique_signals(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("signal_types must not contain duplicates")
        return sorted(value)

    @field_validator("evidence")
    @classmethod
    def _unique_evidence(cls, value: list[CandidateEvidence]) -> list[CandidateEvidence]:
        fingerprints = [item.fingerprint for item in value]
        if len(fingerprints) != len(set(fingerprints)):
            raise ValueError("evidence fingerprints must not contain duplicates")
        return sorted(value, key=lambda item: item.fingerprint)

    @model_validator(mode="after")
    def _topic_matches_scope(self) -> "CandidateFrontmatter":
        expected = topic_prefix(self.scope, self.target.type)
        if not self.topic_key.startswith(expected):
            raise ValueError(f"topic_key must start with {expected}")
        return self


class CandidateDocument(_StrictModel):
    frontmatter: CandidateFrontmatter
    sections: dict[str, str]
    path: Path

    @field_validator("sections")
    @classmethod
    def _required_sections(cls, value: dict[str, str]) -> dict[str, str]:
        missing = [heading for heading in REQUIRED_HEADINGS if not value.get(heading, "").strip()]
        if missing:
            raise ValueError(f"missing or empty candidate sections: {', '.join(missing)}")
        return value


def _validation_error(exc: ValidationError) -> str:
    details = []
    for item in exc.errors(include_url=False):
        path = ".".join(str(part) for part in item.get("loc", ())) or "<root>"
        details.append(f"{path}: {item.get('msg', 'invalid value')}")
    return "; ".join(details)


def _now() -> datetime:
    return datetime.now(ZoneInfo("Asia/Shanghai")).replace(microsecond=0)


def topic_prefix(scope: CandidateScope, target_type: str) -> str:
    if scope.kind == "repo":
        return f"repo:{target_type}:"
    if scope.kind == "project":
        return f"project:{scope.project_ids[0]}:{target_type}:"
    return f"multi_project:{','.join(scope.project_ids)}:{target_type}:"


def canonical_topic_key(
    *,
    scope: CandidateScope,
    target_type: str,
    topic: str,
) -> str:
    if target_type not in TARGET_TYPES:
        raise CandidateError(f"unknown candidate target type: {target_type}")
    raw = str(topic).strip()
    if not raw:
        raise CandidateError("candidate topic is required")
    prefix = topic_prefix(scope, target_type)
    if raw.startswith(prefix):
        key = raw
    elif ":" in raw:
        raise CandidateError(f"topic_key conflicts with scope or target; expected prefix {prefix}")
    else:
        slug = TOPIC_SLUG_RE.sub("-", raw.lower()).strip("-")
        if not slug:
            raise CandidateError("candidate topic has no usable characters")
        key = f"{prefix}{slug}"
    if len(key) > 240:
        raise CandidateError("candidate topic_key exceeds 240 characters")
    return key


def candidate_filename(topic_key: str, scope: CandidateScope, target_type: str) -> str:
    prefix = topic_prefix(scope, target_type)
    if not topic_key.startswith(prefix):
        raise CandidateError(f"topic_key must start with {prefix}")
    topic = topic_key[len(prefix) :]
    slug = TOPIC_SLUG_RE.sub("-", topic.lower()).strip("-")[:80] or "topic"
    digest = hashlib.sha256(topic_key.encode("utf-8")).hexdigest()[:10]
    if scope.kind == "repo":
        scope_segment = "repo"
    elif scope.kind == "project":
        scope_segment = f"project-{scope.project_ids[0]}"
    else:
        scope_segment = f"multi-{hashlib.sha256(','.join(scope.project_ids).encode()).hexdigest()[:8]}"
    return f"candidate.{scope_segment}.{target_type}.{slug}-{digest}.md"


def _candidate_id(topic_key: str, evidence: list[CandidateEvidence], now: datetime) -> str:
    basis = topic_key + "\0" + "\0".join(sorted(item.fingerprint for item in evidence))
    return f"lc-{now:%Y%m%d}-{hashlib.sha256(basis.encode()).hexdigest()[:12]}"


def _parse_sections(text: str) -> dict[str, str]:
    matches = list(re.finditer(r"(?m)^## ([^\r\n]+)\r?$", text))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        heading = match.group(1).strip()
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections[heading] = text[start:end].strip()
    return sections


def parse_candidate(path: Path) -> CandidateDocument:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CandidateError(f"candidate not found: {display_path(path)}") from exc
    match = FRONTMATTER_RE.match(text)
    if match is None:
        raise CandidateError(
            f"legacy heading-only candidate requires explicit migrate: {display_path(path)}"
        )
    try:
        raw = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise CandidateError(f"invalid candidate frontmatter {display_path(path)}: {exc}") from exc
    if not isinstance(raw, dict):
        raise CandidateError(f"candidate frontmatter must be an object: {display_path(path)}")
    try:
        frontmatter = CandidateFrontmatter.model_validate(raw)
        document = CandidateDocument(
            frontmatter=frontmatter,
            sections=_parse_sections(text[match.end() :]),
            path=path.resolve(strict=False),
        )
    except ValidationError as exc:
        raise CandidateError(
            f"invalid candidate {display_path(path)}: {_validation_error(exc)}"
        ) from exc
    expected_name = candidate_filename(
        frontmatter.topic_key,
        frontmatter.scope,
        frontmatter.target.type,
    )
    if path.name != expected_name:
        raise CandidateError(
            f"candidate filename does not match topic_key: expected {expected_name}, got {path.name}"
        )
    return document


def _render(document: CandidateDocument) -> str:
    frontmatter = document.frontmatter.model_dump(mode="json")
    yaml_text = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    ).strip()
    body = "\n\n".join(
        f"## {heading}\n\n{document.sections[heading].strip()}"
        for heading in REQUIRED_HEADINGS
    )
    return f"---\n{yaml_text}\n---\n\n# 学习候选：{document.frontmatter.topic_key}\n\n{body}\n"


def _reject_sensitive(text: str) -> None:
    redacted, count = redact_text(text)
    if count or redacted != text:
        raise CandidateError("candidate contains credential-shaped or sensitive text")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class CandidateStore:
    def __init__(
        self,
        root: Path | str | None = None,
        *,
        lock_path: Path | str = DEFAULT_LOCK,
        repository_root: Path | str = WB_ROOT,
        check_git_dirty: bool = True,
        use_run_journal: bool = True,
    ) -> None:
        if root is None:
            root = default_candidate_root()
        self.root = Path(root).expanduser().resolve(strict=False)
        self.lock_path = Path(lock_path).expanduser().resolve(strict=False)
        self.repository_root = Path(repository_root).expanduser().resolve(strict=False)
        self.check_git_dirty = check_git_dirty
        self.use_run_journal = use_run_journal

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

    def _ensure_path(self, path: Path) -> Path:
        resolved = path.expanduser().resolve(strict=False)
        if resolved.parent != self.root or not resolved.match(CANDIDATE_PATTERN):
            raise CandidateError("candidate path escapes the configured candidate root")
        return resolved

    def resolve_path(self, value: str | Path) -> Path:
        if isinstance(value, str) and re.fullmatch(
            r"lc-[0-9]{8}-[0-9a-f]{8,16}",
            value,
        ):
            matches = [
                path
                for path in self.list()
                if parse_candidate(path).frontmatter.candidate_id == value
            ]
            if not matches:
                raise CandidateError(f"candidate not found: {value}")
            if len(matches) > 1:
                raise CandidateError(f"candidate_id is not unique: {value}")
            return self._ensure_path(matches[0])
        raw = Path(value).expanduser()
        path = raw if raw.is_absolute() else self.repository_root / raw
        return self._ensure_path(path)

    def _git_dirty(self, path: Path) -> None:
        if not self.check_git_dirty or not path.exists():
            return
        try:
            relative = path.relative_to(self.repository_root)
        except ValueError as exc:
            raise CandidateError("candidate path is outside repository root") from exc
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "--", relative.as_posix()],
            cwd=self.repository_root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            raise CandidateError(f"unable to inspect candidate Git state: {proc.stderr.strip()}")
        dirty_rows = [
            row
            for row in proc.stdout.splitlines()
            if row.strip() and not row.startswith("?? ")
        ]
        if dirty_rows:
            raise CandidateError(
                f"candidate has pre-existing uncommitted changes: {relative.as_posix()}"
            )

    def list(self) -> list[Path]:
        return sorted(path for path in self.root.glob(CANDIDATE_PATTERN) if path.is_file())

    def show(self, value: str | Path) -> CandidateDocument:
        return parse_candidate(self.resolve_path(value))

    def _validate_target_scope(self, target_type: str, scope: CandidateScope) -> None:
        registry = load_target_registry()
        try:
            target = registry.targets[target_type]
        except KeyError as exc:
            raise CandidateError(f"unknown candidate target type: {target_type}") from exc
        if scope.kind not in target.supported_scopes:
            raise CandidateError(
                f"target {target_type} does not support scope {scope.kind}"
            )

    def upsert(
        self,
        *,
        topic: str,
        scope: CandidateScope | dict[str, Any],
        target_type: str,
        signal_types: list[str],
        evidence: list[CandidateEvidence | dict[str, Any]],
        problem: str,
        transferable: str,
        non_transferable: str,
        blast_radius: str,
        validation: str,
        now: datetime | None = None,
        trigger: str = "user",
        link_writer: Callable[[CandidateDocument], Any] | None = None,
    ) -> dict[str, Any]:
        try:
            actual_scope = (
                scope if isinstance(scope, CandidateScope) else CandidateScope.model_validate(scope)
            )
            actual_evidence = [
                item if isinstance(item, CandidateEvidence) else CandidateEvidence.model_validate(item)
                for item in evidence
            ]
        except ValidationError as exc:
            raise CandidateError(_validation_error(exc)) from exc
        if not actual_evidence:
            raise CandidateError("candidate requires at least one evidence item")
        max_evidence = load_learning_policy().candidates.max_evidence_refs
        if len(actual_evidence) > max_evidence:
            raise CandidateError(
                f"candidate evidence exceeds max_evidence_refs={max_evidence}"
            )
        unknown_signals = sorted(set(signal_types) - SIGNAL_TYPES)
        if unknown_signals:
            raise CandidateError(f"unknown signal type(s): {', '.join(unknown_signals)}")
        self._validate_target_scope(target_type, actual_scope)
        topic_key = canonical_topic_key(
            scope=actual_scope,
            target_type=target_type,
            topic=topic,
        )
        path = self._ensure_path(
            self.root / candidate_filename(topic_key, actual_scope, target_type)
        )
        timestamp = (now or _now()).astimezone(ZoneInfo("Asia/Shanghai")).replace(microsecond=0)
        sections = {
            "问题": problem.strip(),
            "证据": "\n".join(f"- `{item.ref}`" for item in actual_evidence),
            "可迁移能力": transferable.strip(),
            "不应迁移": non_transferable.strip(),
            "晋升目标": f"- 类型：`{target_type}`\n- 用户确认：pending",
            "影响范围": blast_radius.strip(),
            "验证": validation.strip(),
        }
        if any(not value for value in sections.values()):
            raise CandidateError("candidate body sections must not be empty")

        with self.locked():
            action = "created"
            previous_content: str | None = None
            if path.exists():
                previous_content = path.read_text(encoding="utf-8")
                self._git_dirty(path)
                existing = parse_candidate(path)
                frontmatter = existing.frontmatter
                if (
                    frontmatter.topic_key != topic_key
                    or frontmatter.scope != actual_scope
                    or frontmatter.target.type != target_type
                ):
                    raise CandidateError(
                        "candidate path collision conflicts with topic, scope or target"
                    )
                evidence_by_fingerprint = {
                    item.fingerprint: item for item in frontmatter.evidence
                }
                before = set(evidence_by_fingerprint)
                for item in actual_evidence:
                    evidence_by_fingerprint.setdefault(item.fingerprint, item)
                sections["证据"] = "\n".join(
                    f"- `{item.ref}`"
                    for item in sorted(
                        evidence_by_fingerprint.values(), key=lambda item: item.fingerprint
                    )
                )
                merged_signals = sorted(set(frontmatter.signal_types) | set(signal_types))
                changed = before != set(evidence_by_fingerprint) or merged_signals != frontmatter.signal_types
                for heading in (
                    "问题",
                    "证据",
                    "可迁移能力",
                    "不应迁移",
                    "影响范围",
                ):
                        if sections[heading] != existing.sections[heading]:
                            existing.sections[heading] = sections[heading]
                            changed = True
                if not changed:
                    document = existing
                    action = "unchanged"
                else:
                    frontmatter = frontmatter.model_copy(
                        update={
                            "revision": frontmatter.revision + 1,
                            "signal_types": merged_signals,
                            "evidence": sorted(
                                evidence_by_fingerprint.values(),
                                key=lambda item: item.fingerprint,
                            ),
                            "updated_at": timestamp,
                        }
                    )
                    document = existing.model_copy(
                        update={"frontmatter": frontmatter}
                    )
                    action = "updated"
            else:
                frontmatter = CandidateFrontmatter(
                    schema_version=1,
                    candidate_id=_candidate_id(topic_key, actual_evidence, timestamp),
                    topic_key=topic_key,
                    status="pending",
                    revision=1,
                    scope=actual_scope,
                    signal_types=signal_types,
                    target=CandidateTarget(type=target_type),
                    evidence=actual_evidence,
                    confirmation=CandidateConfirmation(
                        status="pending",
                        scope=None,
                        approved_at=None,
                    ),
                    promotion=CandidatePromotion(children=[]),
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                document = CandidateDocument(
                    frontmatter=frontmatter,
                    sections=sections,
                    path=path,
                )

            text = _render(document)
            _reject_sensitive(text)
            journal = (
                run_journal.begin_configured_run(
                    skill="sn-learning",
                    trigger=trigger,
                )
                if self.use_run_journal and action != "unchanged"
                else None
            )
            transaction: Any = None
            try:
                if action != "unchanged":
                    _atomic_write(path, text)
                readback = parse_candidate(path)
                if readback.frontmatter != document.frontmatter:
                    raise CandidateError("candidate write readback mismatch")
                if link_writer is not None:
                    transaction = link_writer(readback)
                if journal is not None:
                    journal.record_write(
                        path,
                        action="update" if action == "updated" else "write",
                        metadata={"kind": "learning_candidate"},
                    )
                    journal.finish("success", summary=action)
                if transaction is not None:
                    transaction.commit()
            except BaseException as exc:
                rollback_error: BaseException | None = None
                if transaction is not None:
                    try:
                        transaction.rollback()
                    except BaseException as rollback_exc:
                        rollback_error = rollback_exc
                if rollback_error is None and action != "unchanged":
                    try:
                        if previous_content is None:
                            path.unlink(missing_ok=True)
                        else:
                            _atomic_write(path, previous_content)
                        if previous_content is None:
                            if path.exists():
                                raise CandidateError(
                                    "candidate create compensation failed"
                                )
                        elif path.read_text(encoding="utf-8") != previous_content:
                            raise CandidateError(
                                "candidate update compensation readback mismatch"
                            )
                    except BaseException as candidate_rollback_exc:
                        rollback_error = candidate_rollback_exc
                if journal is not None:
                    try:
                        journal.finish("failed", summary="candidate write failed")
                    except BaseException as journal_exc:
                        rollback_error = rollback_error or journal_exc
                if rollback_error is not None:
                    raise CandidateError(
                        "candidate write failed and compensation was incomplete: "
                        f"{rollback_error}"
                    ) from exc
                raise
            return {
                "schema_version": 1,
                "status": action,
                "path": display_path(path),
                "candidate_id": document.frontmatter.candidate_id,
                "revision": document.frontmatter.revision,
            }

    def approve(
        self,
        value: str | Path,
        *,
        approved_scope: CandidateScope | dict[str, Any],
        auto_apply: bool = False,
        now: datetime | None = None,
        trigger: str = "user",
    ) -> dict[str, Any]:
        try:
            scope = (
                approved_scope
                if isinstance(approved_scope, CandidateScope)
                else CandidateScope.model_validate(approved_scope)
            )
        except ValidationError as exc:
            raise CandidateError(_validation_error(exc)) from exc
        path = self.resolve_path(value)
        timestamp = (now or _now()).astimezone(ZoneInfo("Asia/Shanghai")).replace(microsecond=0)
        with self.locked():
            self._git_dirty(path)
            document = parse_candidate(path)
            if document.frontmatter.scope != scope:
                raise CandidateError("approved scope must exactly match candidate scope")
            if (
                document.frontmatter.confirmation.status == "approved"
                and document.frontmatter.confirmation.auto_apply == auto_apply
            ):
                return {
                    "schema_version": 1,
                    "status": "unchanged",
                    "path": display_path(path),
                    "candidate_id": document.frontmatter.candidate_id,
                }
            confirmation = CandidateConfirmation(
                status="approved",
                scope=scope,
                approved_at=(
                    document.frontmatter.confirmation.approved_at
                    if document.frontmatter.confirmation.status == "approved"
                    else timestamp
                ),
                auto_apply=auto_apply,
            )
            frontmatter = document.frontmatter.model_copy(
                update={
                    "confirmation": confirmation,
                    "revision": document.frontmatter.revision + 1,
                    "updated_at": timestamp,
                }
            )
            sections = dict(document.sections)
            sections["晋升目标"] = (
                f"- 类型：`{frontmatter.target.type}`\n"
                "- 用户确认：approved\n"
                f"- 自动执行：{'true' if auto_apply else 'false'}"
            )
            updated = document.model_copy(
                update={"frontmatter": frontmatter, "sections": sections}
            )
            text = _render(updated)
            _reject_sensitive(text)
            journal = (
                run_journal.begin_configured_run(skill="sn-learning", trigger=trigger)
                if self.use_run_journal
                else None
            )
            try:
                _atomic_write(path, text)
                parse_candidate(path)
                if journal is not None:
                    journal.record_write(
                        path,
                        action="update",
                        metadata={"kind": "learning_candidate", "transition": "approved"},
                    )
                    journal.finish("success", summary="candidate approved")
            except Exception:
                if journal is not None:
                    journal.finish("failed", summary="candidate approval failed")
                raise
            return {
                "schema_version": 1,
                "status": "approved",
                "path": display_path(path),
                "candidate_id": frontmatter.candidate_id,
                "revision": frontmatter.revision,
            }

    def resolve(
        self,
        value: str | Path,
        *,
        decision: Literal["promoted", "rejected"],
        resolution_writer: Callable[[CandidateDocument, str], Any],
        trigger: str = "user",
        allow_dirty: bool = False,
    ) -> dict[str, Any]:
        path = self.resolve_path(value)
        with self.locked():
            if not allow_dirty:
                self._git_dirty(path)
            document = parse_candidate(path)
            original_content = path.read_text(encoding="utf-8")
            if decision == "promoted" and document.frontmatter.confirmation.status != "approved":
                raise CandidateError("candidate must be approved before promotion resolution")
            journal = (
                run_journal.begin_configured_run(skill="sn-learning", trigger=trigger)
                if self.use_run_journal
                else None
            )
            transaction: Any = None
            try:
                transaction = resolution_writer(document, decision)
                if journal is not None:
                    journal.record_event(
                        action="delete",
                        target=path,
                        metadata={"kind": "learning_candidate", "decision": decision},
                    )
                path.unlink()
                if journal is not None:
                    journal.finish("success", summary=f"candidate {decision}")
                if transaction is not None:
                    transaction.commit()
            except BaseException as exc:
                rollback_error: BaseException | None = None
                if transaction is not None:
                    try:
                        transaction.rollback()
                    except BaseException as rollback_exc:
                        rollback_error = rollback_exc
                if rollback_error is None and not path.exists():
                    try:
                        _atomic_write(path, original_content)
                        if path.read_text(encoding="utf-8") != original_content:
                            raise CandidateError(
                                "candidate resolution compensation readback mismatch"
                            )
                    except BaseException as candidate_rollback_exc:
                        rollback_error = candidate_rollback_exc
                if journal is not None:
                    try:
                        journal.finish(
                            "failed",
                            summary="candidate resolution delete failed",
                        )
                    except BaseException as journal_exc:
                        rollback_error = rollback_error or journal_exc
                if rollback_error is not None:
                    raise CandidateError(
                        "candidate resolution failed and compensation was incomplete: "
                        f"{rollback_error}"
                    ) from exc
                raise
            return {
                "schema_version": 1,
                "status": decision,
                "removed": display_path(path),
                "candidate_id": document.frontmatter.candidate_id,
            }

    def mark_promotion_child(
        self,
        value: str | Path,
        *,
        project_id: str,
        expected_project_ids: list[str],
        target_ref: str,
        validation_ref: str,
        now: datetime | None = None,
        trigger: str = "user",
        allow_dirty: bool = False,
    ) -> dict[str, Any]:
        path = self.resolve_path(value)
        timestamp = (now or _now()).astimezone(ZoneInfo("Asia/Shanghai")).replace(
            microsecond=0
        )
        expected = sorted(set(expected_project_ids))
        if len(expected) < 2 or project_id not in expected:
            raise CandidateError(
                "multi-project promotion child must belong to the complete project set"
        )
        with self.locked():
            if not allow_dirty:
                self._git_dirty(path)
            document = parse_candidate(path)
            if document.frontmatter.scope.kind != "multi_project":
                raise CandidateError(
                    "promotion children are only persisted for multi_project candidates"
                )
            if document.frontmatter.scope.project_ids != expected:
                raise CandidateError(
                    "promotion child project set conflicts with candidate scope"
                )
            if document.frontmatter.confirmation.status != "approved":
                raise CandidateError(
                    "candidate must be approved before completing promotion children"
                )
            existing = {
                child.project_id: child
                for child in document.frontmatter.promotion.children
            }
            unknown = sorted(set(existing) - set(expected))
            if unknown:
                raise CandidateError(
                    f"candidate has unknown promotion child project(s): {', '.join(unknown)}"
                )
            selected = existing.get(project_id)
            if selected is not None and selected.status == "validated":
                if (
                    selected.target_ref != target_ref
                    or selected.validation_ref != validation_ref
                ):
                    raise CandidateError(
                        "validated promotion child conflicts with existing refs"
                    )
                return {
                    "schema_version": 1,
                    "status": "unchanged",
                    "path": display_path(path),
                    "candidate_id": document.frontmatter.candidate_id,
                    "project_id": project_id,
                    "all_validated": len(existing) == len(expected)
                    and all(
                        child.status == "validated"
                        for child in existing.values()
                    ),
                }
            children = []
            for child_project in expected:
                if child_project == project_id:
                    children.append(
                        PromotionChild(
                            project_id=child_project,
                            status="validated",
                            target_ref=target_ref,
                            validation_ref=validation_ref,
                        )
                    )
                elif child_project in existing:
                    children.append(existing[child_project])
                else:
                    children.append(
                        PromotionChild(
                            project_id=child_project,
                            status="pending",
                            target_ref=None,
                            validation_ref=None,
                        )
                    )
            promotion = CandidatePromotion(children=children)
            frontmatter = document.frontmatter.model_copy(
                update={
                    "promotion": promotion,
                    "revision": document.frontmatter.revision + 1,
                    "updated_at": timestamp,
                }
            )
            updated = document.model_copy(update={"frontmatter": frontmatter})
            text = _render(updated)
            _reject_sensitive(text)
            journal = (
                run_journal.begin_configured_run(
                    skill="sn-learning",
                    trigger=trigger,
                )
                if self.use_run_journal
                else None
            )
            try:
                _atomic_write(path, text)
                parse_candidate(path)
                if journal is not None:
                    journal.record_write(
                        path,
                        action="update",
                        metadata={
                            "kind": "learning_candidate",
                            "transition": "promotion_child_validated",
                            "project_id": project_id,
                        },
                    )
                    journal.finish(
                        "success",
                        summary=f"promotion child validated: {project_id}",
                    )
            except Exception:
                if journal is not None:
                    journal.finish(
                        "failed",
                        summary="promotion child update failed",
                    )
                raise
            all_validated = all(
                child.status == "validated" for child in children
            )
            return {
                "schema_version": 1,
                "status": "validated",
                "path": display_path(path),
                "candidate_id": frontmatter.candidate_id,
                "project_id": project_id,
                "revision": frontmatter.revision,
                "all_validated": all_validated,
            }

    def check(self) -> dict[str, Any]:
        errors: list[str] = []
        candidates: list[dict[str, Any]] = []
        for path in self.list():
            try:
                document = parse_candidate(path)
            except CandidateError as exc:
                errors.append(str(exc))
                continue
            candidates.append(
                {
                    "path": display_path(path),
                    "candidate_id": document.frontmatter.candidate_id,
                    "topic_key": document.frontmatter.topic_key,
                    "revision": document.frontmatter.revision,
                    "confirmation": document.frontmatter.confirmation.status,
                }
            )
        return {
            "ok": not errors,
            "candidates": candidates,
            "errors": errors,
        }
