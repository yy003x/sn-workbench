"""内容产物的共享契约、来源摘要与发布前确定性门禁。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from apps.workspace.paths import display_path


ARTIFACT_SCHEMA = "content-artifact.v1"
CONTENT_PRODUCER_SKILLS = (
    "content-compliance-review",
    "content-generate",
    "content-package",
)
CONTENT_KINDS = frozenset(
    {
        "content-draft",
        "content-plan",
        "assembled-media",
        "deterministic-card",
        "content-review",
        "content-package",
    }
)
# 按 kind（产物类型）的合法状态契约：(data_status, review_status)。
KIND_STATE_CONTRACT = {
    "content-draft": (frozenset({"drafted"}), frozenset({"pending"})),
    "content-plan": (frozenset({"drafted"}), frozenset({"pending"})),
    "assembled-media": (frozenset({"drafted"}), frozenset({"pending"})),
    "deterministic-card": (frozenset({"drafted"}), frozenset({"pending"})),
    "content-review": (frozenset({"checked"}), frozenset({"pass", "revise", "blocked"})),
    "content-package": (frozenset({"checked"}), frozenset({"pass"})),
}
DATA_STATUSES = {"drafted", "checked"}
REVIEW_STATUSES = {"pending", "pass", "revise", "blocked"}
CUSTOMER_VERSION_KINDS = {
    "content-draft",
    "content-package",
}
URL_RE = re.compile(r"https?://[^\s<>'\"\])}]+", re.IGNORECASE)
RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})$"
)
SENSITIVE_QUERY_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "cookie",
    "code",
    "credential",
    "jwt",
    "key",
    "password",
    "session",
    "sessionid",
    "secret",
    "sig",
    "signature",
    "token",
}


class ContentArtifactError(ValueError):
    """内容产物不满足共享契约或发布前门禁。"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_pending_items(values: Iterable[Any] | None) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for index, value in enumerate(values or [], start=1):
        if isinstance(value, str):
            summary = value.strip()
            if summary:
                result.append(
                    {
                        "id": f"pending-{index}",
                        "summary": summary,
                        "severity": "blocking",
                        "status": "open",
                    }
                )
            continue
        if not isinstance(value, dict):
            raise ContentArtifactError("pending_items 只能包含字符串或对象")
        summary = str(value.get("summary") or value.get("message") or "").strip()
        if not summary:
            raise ContentArtifactError("pending_items 项缺少 summary")
        severity = str(value.get("severity") or "blocking").strip()
        status = str(value.get("status") or "open").strip()
        if severity not in {"blocking", "warning"}:
            raise ContentArtifactError(f"pending_items severity 无效：{severity}")
        if status not in {"open", "resolved"}:
            raise ContentArtifactError(f"pending_items status 无效：{status}")
        result.append(
            {
                "id": str(value.get("id") or f"pending-{index}"),
                "summary": summary,
                "severity": severity,
                "status": status,
            }
        )
    return result


def version_matrix(
    segments: Iterable[str] | None = None,
    *,
    single_version_reason: str | None = None,
    status: str = "ready",
) -> list[dict[str, str]]:
    selected = list(dict.fromkeys(segments or ("preschool", "primary")))
    result = [{"segment": segment, "status": status} for segment in selected]
    if single_version_reason:
        for item in result:
            item["applicability_reason"] = single_version_reason.strip()
    return result


def artifact_payload(
    *,
    producer_skill: str,
    kind: str,
    data_status: str,
    review_status: str,
    sources: Iterable[dict[str, Any]] | None = None,
    pending_items: Iterable[Any] | None = None,
    versions: Iterable[dict[str, Any]] | None = None,
    single_version_reason: str | None = None,
    project_id: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        **extra,
        "artifact_schema": ARTIFACT_SCHEMA,
        "schema_version": 1,
        "project_id": project_id,
        "producer_skill": producer_skill,
        "kind": kind,
        "data_status": data_status,
        "review_status": review_status,
        "sources": list(sources or []),
        "pending_items": normalize_pending_items(pending_items),
        "version_matrix": list(versions or []),
        "created_at": now_iso(),
    }
    if single_version_reason:
        payload["single_version_reason"] = single_version_reason.strip()
    validate_artifact(payload)
    return payload


def _source_locator(source: dict[str, Any]) -> str:
    for key in ("path", "source_path", "url", "from", "file"):
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pending_issues(payload: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]]]:
    values = payload.get("pending_items")
    if not isinstance(values, list):
        return ["pending_items 必须是数组"], []
    issues: list[str] = []
    canonical: list[dict[str, Any]] = []
    for index, item in enumerate(values, start=1):
        if not isinstance(item, dict):
            issues.append(f"pending_items[{index}] 必须是对象")
            continue
        for field in ("id", "summary"):
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                issues.append(f"pending_items[{index}] 缺少非空字符串 {field}")
        if item.get("severity") not in {"blocking", "warning"}:
            issues.append(f"pending_items[{index}] severity 必须为 blocking 或 warning")
        if item.get("status") not in {"open", "resolved"}:
            issues.append(f"pending_items[{index}] status 必须为 open 或 resolved")
        canonical.append(item)
    return issues, canonical


def _version_issues(payload: dict[str, Any], *, require_ready: bool) -> list[str]:
    kind = str(payload.get("kind") or "")
    matrix = payload.get("version_matrix")
    if not isinstance(matrix, list):
        return ["version_matrix 必须是数组"]
    if kind in CUSTOMER_VERSION_KINDS and not matrix:
        return ["version_matrix 不能为空"]
    segments: list[str] = []
    issues: list[str] = []
    for index, item in enumerate(matrix, start=1):
        if not isinstance(item, dict):
            issues.append(f"version_matrix[{index}] 必须是对象")
            continue
        raw_segment = item.get("segment")
        if not isinstance(raw_segment, str) or not raw_segment.strip():
            issues.append(f"version_matrix[{index}] 缺少非空字符串 segment")
            continue
        segment = raw_segment
        segments.append(segment)
        status = item.get("status")
        if status not in {"pending", "ready"}:
            issues.append(f"version_matrix[{index}] status 必须为 pending 或 ready")
        if require_ready and status != "ready":
            issues.append(f"version_matrix[{index}] 尚未 ready")
    if len(set(segments)) != len(segments):
        issues.append("version_matrix segment 重复")
    raw_reason = payload.get("single_version_reason")
    if "single_version_reason" in payload and (
        not isinstance(raw_reason, str) or not raw_reason.strip()
    ):
        issues.append("single_version_reason 必须是非空字符串")
    if kind not in CUSTOMER_VERSION_KINDS:
        return issues
    reason = raw_reason.strip() if isinstance(raw_reason, str) else ""
    expected = {"preschool", "primary"}
    actual = set(segments)
    if reason:
        if len(actual & expected) != 1 or len(actual) != 1:
            issues.append("single_version_reason 只能对应一个学前或小学版本")
    elif not expected.issubset(actual):
        issues.append("默认必须同时包含 preschool 与 primary；单版本需记录 single_version_reason")
    return issues


def artifact_issues(
    payload: Any,
    *,
    expected_skill: str | None = None,
    require_ready: bool = False,
) -> list[str]:
    if not isinstance(payload, dict):
        return ["产物根节点必须是对象"]
    issues: list[str] = []
    if payload.get("artifact_schema") != ARTIFACT_SCHEMA:
        issues.append(f"artifact_schema 必须为 {ARTIFACT_SCHEMA}")
    if type(payload.get("schema_version")) is not int or payload.get("schema_version") != 1:
        issues.append("schema_version 必须为 1")
    project = payload.get("project_id")
    if "project_id" not in payload or (project is not None and (not isinstance(project, str) or not project.strip())):
        issues.append("project_id 必须为非空项目标识或 null")
    raw_created_at = payload.get("created_at")
    created_at = raw_created_at.strip() if isinstance(raw_created_at, str) else ""
    if not created_at or not RFC3339_RE.fullmatch(created_at):
        issues.append("created_at 必须是带时区的 ISO 时间")
    else:
        try:
            parsed_created_at = datetime.fromisoformat(
                created_at.replace("Z", "+00:00").replace("z", "+00:00")
            )
        except ValueError:
            issues.append("created_at 必须是带时区的 ISO 时间")
        else:
            if parsed_created_at.tzinfo is None:
                issues.append("created_at 必须是带时区的 ISO 时间")
    skill = str(payload.get("producer_skill") or "")
    if skill not in CONTENT_PRODUCER_SKILLS:
        issues.append(f"producer_skill 必须为 9 个领域 skill 之一：{skill or '<missing>'}")
    kind = payload.get("kind")
    if kind not in CONTENT_KINDS:
        issues.append(f"kind 无效或不属于 content 域：{kind or '<missing>'}")
    if expected_skill and skill != expected_skill:
        issues.append(f"producer_skill 应为 {expected_skill}，实际为 {skill or '<missing>'}")
    if payload.get("data_status") not in DATA_STATUSES:
        issues.append("data_status 必须为 drafted 或 checked")
    if payload.get("review_status") not in REVIEW_STATUSES:
        issues.append("review_status 必须为 pending、pass、revise 或 blocked")
    state_contract = KIND_STATE_CONTRACT.get(kind)
    if state_contract:
        allowed_data, allowed_review = state_contract
        if payload.get("data_status") not in allowed_data:
            issues.append(f"kind={kind} 的 data_status 必须为 {'、'.join(sorted(allowed_data))}")
        if payload.get("review_status") not in allowed_review:
            issues.append(f"kind={kind} 的 review_status 必须为 {'、'.join(sorted(allowed_review))}")

    sources = payload.get("sources")
    if not isinstance(sources, list):
        issues.append("sources 必须是数组")
    else:
        for index, source in enumerate(sources, start=1):
            if not isinstance(source, dict) or not _source_locator(source):
                issues.append(f"sources[{index}] 缺少 path/source_path/url/from/file")

    pending_issues, pending = _pending_issues(payload)
    issues.extend(pending_issues)
    if require_ready:
        blocking = [
            item for item in pending
            if item.get("severity") == "blocking" and item.get("status") == "open"
        ]
        if blocking:
            issues.append(f"仍有 {len(blocking)} 个 blocking pending item")
        if payload.get("kind") in CUSTOMER_VERSION_KINDS | {"content-review"} and not sources:
            issues.append("发布链路产物必须包含至少一个来源")
    issues.extend(_version_issues(payload, require_ready=require_ready))
    credential_urls = sensitive_urls(payload)
    if credential_urls:
        issues.append("产物包含带凭证参数的外链：" + ", ".join(credential_urls[:3]))
    return issues


def validate_artifact(
    payload: Any,
    *,
    expected_skill: str | None = None,
    require_ready: bool = False,
) -> dict[str, Any]:
    issues = artifact_issues(payload, expected_skill=expected_skill, require_ready=require_ready)
    if issues:
        raise ContentArtifactError("；".join(issues))
    return payload


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_strings(item)


def sensitive_urls(value: Any) -> list[str]:
    found: list[str] = []
    for text in _walk_strings(value):
        for url in URL_RE.findall(text):
            parsed = urlsplit(url)
            keys = {key.lower() for key, _ in parse_qsl(parsed.query, keep_blank_values=True)}
            sensitive = {
                key for key in keys
                if key in SENSITIVE_QUERY_KEYS
                or key.startswith(("x-amz-", "x-goog-"))
                or key.endswith(("_token", "_secret", "_signature"))
            }
            if sensitive:
                found.append(
                    urlunsplit(
                        (
                            parsed.scheme,
                            parsed.netloc,
                            parsed.path,
                            "&".join(f"{key}=<redacted>" for key in sorted(sensitive)),
                            "",
                        )
                    )
                )
    return list(dict.fromkeys(found))


def scan_target_sensitive_urls(target: Path) -> list[str]:
    paths = [target] if target.is_file() else sorted(path for path in target.rglob("*") if path.is_file())
    found: list[str] = []
    for path in paths:
        if path.suffix.lower() not in {".json", ".md", ".txt", ".csv", ".yaml", ".yml"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found.extend(sensitive_urls(text))
    return list(dict.fromkeys(found))


def load_target_artifact(target: Path) -> tuple[Path, dict[str, Any]]:
    candidates = (
        [target]
        if target.is_file()
        else [
            target / "package-manifest.json",
            target / "render-manifest.json",
            target / "manifest.json",
            target / "profile.json",
            target / "draft.json",
            target / "_meta.json",
        ]
    )
    for path in candidates:
        if not path.is_file() or path.suffix.lower() != ".json":
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ContentArtifactError(f"产物 JSON 无法解析：{display_path(path)}") from exc
        if isinstance(payload, dict) and payload.get("artifact_schema") == ARTIFACT_SCHEMA:
            return path, payload
    raise ContentArtifactError("审核目标缺少符合 content-artifact.v1 的 manifest")
