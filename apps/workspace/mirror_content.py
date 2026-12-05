from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path


TITLE_TAG_RE = re.compile(r"^\s*<title>(.*?)</title>\s*", re.IGNORECASE | re.DOTALL)
H1_RE = re.compile(r"^\s*#\s+([^\n]+)\s*(?:\n|$)")
FAILED_MARKER = "本次同步正文导出失败"
UNSUPPORTED_MARKERS = (
    "暂未同步该类型的正文内容",
    "正文未进入本地知识库",
)
EMPTY_MARKER = "（空文档）"


@dataclass(frozen=True)
class ContentAssessment:
    kind: str
    indexable: bool
    content_chars: int
    body_chars: int


@dataclass(frozen=True)
class MirrorIndexDecision:
    include_catalog: bool
    assessment: ContentAssessment
    obj_type: str


def _normalized_title(value: str) -> str:
    return " ".join(value.strip().strip("#").split()).casefold()


def markdown_body_without_document_title(content: str, title: str = "") -> str:
    body = content.strip()
    title_match = TITLE_TAG_RE.match(body)
    effective_title = title
    if title_match:
        effective_title = effective_title or title_match.group(1)
        body = body[title_match.end() :].lstrip()

    heading_match = H1_RE.match(body)
    if heading_match and effective_title:
        if _normalized_title(heading_match.group(1)) == _normalized_title(effective_title):
            body = body[heading_match.end() :].lstrip()
    return body.strip()


def assess_docx_markdown(content: str, title: str = "") -> ContentAssessment:
    normalized = content.strip()
    if FAILED_MARKER in normalized:
        kind = "failed"
        indexable = False
        body = ""
    elif any(marker in normalized for marker in UNSUPPORTED_MARKERS):
        kind = "unsupported"
        indexable = False
        body = ""
    else:
        body = markdown_body_without_document_title(normalized, title)
        if not body or body == EMPTY_MARKER:
            kind = "empty"
            indexable = False
            body = ""
        else:
            kind = "full"
            indexable = True
    return ContentAssessment(
        kind=kind,
        indexable=indexable,
        content_chars=len(normalized),
        body_chars=len(body),
    )


def _node_metadata(content_path: Path) -> dict:
    node_path = content_path.parent / "node.json"
    try:
        payload = json.loads(node_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def assess_mirror_path(path: Path, content: str) -> MirrorIndexDecision:
    if path.name == "sync-summary.md":
        return MirrorIndexDecision(
            include_catalog=False,
            assessment=ContentAssessment("sync-metadata", False, len(content.strip()), 0),
            obj_type="",
        )

    if path.name != "content.md":
        assessment = assess_docx_markdown(content)
        return MirrorIndexDecision(
            include_catalog=assessment.indexable,
            assessment=assessment,
            obj_type="docx" if assessment.indexable else "",
        )

    node = _node_metadata(path)
    obj_type = str(node.get("obj_type") or "")
    if obj_type != "docx":
        return MirrorIndexDecision(
            include_catalog=False,
            assessment=ContentAssessment("unsupported", False, len(content.strip()), 0),
            obj_type=obj_type,
        )

    assessment = assess_docx_markdown(content, str(node.get("title") or ""))
    return MirrorIndexDecision(
        include_catalog=True,
        assessment=assessment,
        obj_type=obj_type,
    )
