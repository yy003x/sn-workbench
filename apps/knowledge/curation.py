from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path
from typing import Any

from .paths import AGENT_ROOT, KB_ROOT, display_path, resolve_agent_path
from apps.workspace.atomic_fs import write_text_file
from apps.workspace import project_scope, runs_layout

try:
    import yaml
except ImportError:  # pragma: no cover - PyYAML is available in the repo venv.
    yaml = None  # type: ignore[assignment]


STATUS_VALUES = {"active", "needs-review", "archived"}
CONFIDENCE_VALUES = {"verified", "observed", "unverified"}
REQUIRED_FIELDS = ("title", "domain", "slug", "status", "confidence", "modality", "source", "created")
SECTION_TITLES = [
    "背景与目标",
    "适用场景",
    "时间线",
    "渠道分工",
    "用户路径",
    "产品·价格·奖品表",
    "执行动作清单",
    "数据监测指标",
    "风险与待确认项",
    "引用来源与图片资产",
]
DOMAIN_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _extract_frontmatter(text: str) -> tuple[str, str]:
    if not text.startswith("---\n"):
        return "", text
    end = text.find("\n---", 4)
    if end < 0:
        return "", text
    return text[4:end].strip(), text[end + 4 :].lstrip("\n")


def _parse_scalar(value: str) -> object:
    text = value.strip()
    if not text:
        return ""
    if text.startswith("[") and text.endswith("]"):
        raw = text[1:-1].strip()
        if not raw:
            return []
        return [item.strip().strip("\"'") for item in raw.split(",") if item.strip()]
    if text.isdigit():
        return int(text)
    return text.strip("\"'")


def _fallback_parse_frontmatter(raw: str) -> dict[str, object]:
    data: dict[str, object] = {}
    current_key = ""
    current_items: list[object] = []
    for line in raw.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" ") and ":" in line:
            if current_key:
                data[current_key] = current_items
                current_key = ""
                current_items = []
            key, value = line.split(":", 1)
            key = key.strip()
            value = value.strip()
            if value:
                data[key] = _parse_scalar(value)
            else:
                current_key = key
                current_items = []
            continue
        if current_key and line.lstrip().startswith("- "):
            item = line.lstrip()[2:].strip()
            if ":" in item:
                sub_key, sub_value = item.split(":", 1)
                current_items.append({sub_key.strip(): _parse_scalar(sub_value)})
            else:
                current_items.append(item.strip("\"'"))
        elif current_key and current_items and isinstance(current_items[-1], dict) and ":" in line:
            sub_key, sub_value = line.strip().split(":", 1)
            current_items[-1][sub_key.strip()] = _parse_scalar(sub_value)
    if current_key:
        data[current_key] = current_items
    return data


def load_curated_markdown(path: Path) -> tuple[dict[str, object], str, str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    raw_frontmatter, body = _extract_frontmatter(text)
    if not raw_frontmatter:
        return {}, body, text
    data: object
    if yaml is not None:
        loaded = yaml.safe_load(raw_frontmatter) or {}
        data = loaded if isinstance(loaded, dict) else {}
    else:
        data = _fallback_parse_frontmatter(raw_frontmatter)
    return dict(data), body, text


def _as_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _as_list(value: object) -> list[object]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        return [item.strip() for item in text.split(",") if item.strip()]
    return [value]


def _resolve_declared_path(value: object) -> Path:
    text = _as_text(value)
    raw = Path(text).expanduser()
    if raw.is_absolute():
        return raw.resolve(strict=False)
    return resolve_agent_path(raw)


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _source_allowed(path: Path) -> bool:
    allowed_roots = [KB_ROOT / "inbox", KB_ROOT / "mirror"]
    return any(path == root or _is_under(path, root) for root in allowed_roots)


def _asset_allowed(path: Path) -> bool:
    allowed_roots = [KB_ROOT / "inbox", KB_ROOT / "mirror"]
    return any(path == root or _is_under(path, root) for root in allowed_roots)


def _domain_target(domain: str, slug: str) -> Path:
    return KB_ROOT / "domains" / domain / f"{slug}.md"


def _body_section_warnings(body: str) -> list[str]:
    warnings: list[str] = []
    for title in SECTION_TITLES:
        if f"## {title}" not in body:
            warnings.append(f"missing body section: {title}")
    return warnings


def validate_curated_doc(path: str | Path, *, for_commit: bool = False) -> dict[str, object]:
    doc_path = _resolve_declared_path(path)
    errors: list[str] = []
    warnings: list[str] = []
    if not doc_path.exists() or not doc_path.is_file():
        return {
            "ok": False,
            "path": display_path(doc_path),
            "errors": [f"curated doc not found: {display_path(doc_path)}"],
            "warnings": [],
        }
    frontmatter, body, _ = load_curated_markdown(doc_path)
    for key in REQUIRED_FIELDS:
        value = frontmatter.get(key)
        if value in (None, "", []):
            errors.append(f"missing required field: {key}")

    title = _as_text(frontmatter.get("title"))
    domain = _as_text(frontmatter.get("domain"))
    slug = _as_text(frontmatter.get("slug"))
    status = _as_text(frontmatter.get("status"))
    confidence = _as_text(frontmatter.get("confidence"))
    modality = _as_text(frontmatter.get("modality"))
    created = _as_text(frontmatter.get("created"))
    review_after = _as_text(frontmatter.get("review_after"))

    if slug and not SLUG_RE.match(slug):
        errors.append(f"slug must be kebab-case lowercase ASCII: {slug}")
    if domain and not DOMAIN_RE.match(domain):
        errors.append(f"domain must be kebab-case lowercase ASCII: {domain}")
    if status and status not in STATUS_VALUES:
        errors.append(f"invalid status: {status}")
    if confidence and confidence not in CONFIDENCE_VALUES:
        errors.append(f"invalid confidence: {confidence}")
    if modality and modality != "doc":
        errors.append(f"curated doc modality must be doc: {modality}")
    if created and not DATE_RE.match(created):
        errors.append(f"created must be YYYY-MM-DD: {created}")
    if review_after and not DATE_RE.match(review_after):
        errors.append(f"review_after must be YYYY-MM-DD: {review_after}")

    source_items = _as_list(frontmatter.get("source"))
    source_paths: list[str] = []
    for item in source_items:
        source_path = _resolve_declared_path(item)
        source_paths.append(display_path(source_path))
        if not source_path.exists():
            errors.append(f"source path does not exist: {display_path(source_path)}")
        elif not _source_allowed(source_path):
            errors.append(f"source path must be under inbox/ or mirror/: {display_path(source_path)}")

    provenance_items = _as_list(frontmatter.get("provenance"))
    provenance_assets: list[str] = []
    for index, item in enumerate(provenance_items):
        if not isinstance(item, dict):
            warnings.append(f"provenance[{index}] should be an object")
            continue
        asset = item.get("asset")
        claim = item.get("claim")
        page = item.get("page")
        if claim in (None, ""):
            warnings.append(f"provenance[{index}] missing claim")
        if page not in (None, ""):
            try:
                int(str(page))
            except ValueError:
                errors.append(f"provenance[{index}].page must be an integer: {page}")
        if asset in (None, ""):
            continue
        asset_path = _resolve_declared_path(asset)
        provenance_assets.append(display_path(asset_path))
        if not asset_path.exists():
            errors.append(f"provenance asset does not exist: {display_path(asset_path)}")
        elif not _asset_allowed(asset_path):
            errors.append(f"provenance asset must be under inbox/ or mirror/: {display_path(asset_path)}")

    if domain and _is_under(doc_path, KB_ROOT / "domains"):
        try:
            actual_domain = doc_path.relative_to(KB_ROOT / "domains").parts[0]
        except (IndexError, ValueError):
            actual_domain = ""
        if actual_domain and actual_domain != domain:
            errors.append(f"domain mismatch: frontmatter={domain} path={actual_domain}")

    target = _domain_target(domain, slug) if domain and slug else None
    if target and target.exists() and doc_path.resolve(strict=False) != target.resolve(strict=False):
        errors.append(f"target already exists: {display_path(target)}")
    if for_commit and target and doc_path.resolve(strict=False) == target.resolve(strict=False):
        errors.append("commit source already lives at target path")

    warnings.extend(_body_section_warnings(body))
    return {
        "ok": not errors,
        "path": display_path(doc_path),
        "target": display_path(target) if target else "",
        "title": title,
        "domain": domain,
        "slug": slug,
        "status": status,
        "confidence": confidence,
        "source_paths": source_paths,
        "provenance_assets": provenance_assets,
        "errors": errors,
        "warnings": warnings,
    }


def _quote(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _render_scalar_list(values: list[object]) -> str:
    return "[" + ", ".join(_quote(item) for item in values if _as_text(item)) + "]"


def render_frontmatter(data: dict[str, object]) -> str:
    ordered_keys = [
        "title",
        "domain",
        "slug",
        "status",
        "confidence",
        "modality",
        "tags",
        "source",
        "provenance",
        "related",
        "created",
        "review_after",
        "curation_schema",
    ]
    lines = ["---"]
    for key in ordered_keys:
        if key not in data:
            continue
        value = data.get(key)
        if key == "provenance" and isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            lines.append("provenance:")
            for item in value:
                assert isinstance(item, dict)
                lines.append(f"  - claim: {_quote(item.get('claim', ''))}")
                if item.get("asset") not in (None, ""):
                    lines.append(f"    asset: {_quote(item.get('asset'))}")
                if item.get("page") not in (None, ""):
                    lines.append(f"    page: {item.get('page')}")
            continue
        if isinstance(value, list):
            lines.append(f"{key}: {_render_scalar_list(value)}")
        elif value not in (None, ""):
            lines.append(f"{key}: {value}")
        else:
            lines.append(f"{key}:")
    lines.append("---")
    return "\n".join(lines)


def _canonical_metadata(frontmatter: dict[str, object]) -> dict[str, object]:
    return {
        "title": _as_text(frontmatter.get("title")),
        "domain": _as_text(frontmatter.get("domain")),
        "slug": _as_text(frontmatter.get("slug")),
        "status": _as_text(frontmatter.get("status") or "active"),
        "confidence": _as_text(frontmatter.get("confidence") or "observed"),
        "modality": "doc",
        "tags": _as_list(frontmatter.get("tags")),
        "source": _as_list(frontmatter.get("source")),
        "provenance": _as_list(frontmatter.get("provenance")),
        "related": _as_list(frontmatter.get("related")),
        "created": _as_text(frontmatter.get("created") or date.today().isoformat()),
        "review_after": _as_text(frontmatter.get("review_after")),
        "curation_schema": 1,
    }


def _find_source_package(from_ref: str) -> Path | None:
    raw = Path(from_ref)
    if raw.is_absolute() or len(raw.parts) > 1:
        candidate = _resolve_declared_path(from_ref)
        if candidate.exists():
            return candidate
    direct = KB_ROOT / "inbox" / from_ref
    if direct.exists():
        return direct
    inbox_root = KB_ROOT / "inbox"
    if not inbox_root.exists():
        return None
    for index_path in sorted(inbox_root.rglob("index.md")):
        frontmatter, _, _ = load_curated_markdown(index_path)
        if _as_text(frontmatter.get("slug") or index_path.parent.name) == from_ref:
            return index_path.parent
    return None


def _source_title(source: Path) -> str:
    index_path = source / "index.md" if source.is_dir() else source
    if index_path.exists() and index_path.is_file():
        frontmatter, body, text = load_curated_markdown(index_path)
        title = _as_text(frontmatter.get("title"))
        if title:
            return title
        for line in (body or text).splitlines():
            if line.startswith("# "):
                return line[2:].strip()
    return source.stem


def _source_tags(source: Path) -> list[object]:
    index_path = source / "index.md" if source.is_dir() else source
    if not index_path.exists() or not index_path.is_file():
        return []
    frontmatter, _, _ = load_curated_markdown(index_path)
    return _as_list(frontmatter.get("tags"))


def _inferred_project_id() -> str:
    active = project_scope.active_project_id()
    if active and active != "all":
        return active
    try:
        relative = KB_ROOT.resolve().relative_to(AGENT_ROOT.resolve())
    except ValueError:
        return "global"
    if len(relative.parts) >= 2 and relative.parts[1] == "knowledge":
        return relative.parts[0]
    return "global"


def _default_draft_root() -> Path:
    override = os.environ.get("KNOWLEDGE_RUNTIME_RUNS_ROOT", "").strip()
    if override:
        return resolve_agent_path(override)
    project_id = _inferred_project_id()
    try:
        return project_scope.get_project(project_id).knowledge_runs_root
    except Exception:
        return AGENT_ROOT / "runs" / project_id / "knowledge"


def _default_draft_path(slug: str) -> Path:
    root = _default_draft_root() / "curation" / runs_layout.today()
    return root / f"{slug}.md"


def _safe_output_path(value: str | None, slug: str) -> Path:
    path = _resolve_declared_path(value) if value else _default_draft_path(slug)
    if not _is_under(path, AGENT_ROOT):
        raise ValueError(f"output path must stay under workspace root: {path}")
    if _is_under(path, KB_ROOT / "domains"):
        raise ValueError("scaffold output must not write directly to domains; use curate commit")
    return path


def _scaffold_body(title: str, source_path: str, source: Path) -> str:
    assets_dir = source / "assets" if source.is_dir() else source.parent / "assets"
    lines = [f"# {title}", ""]
    for section in SECTION_TITLES:
        lines.append(f"## {section}")
        if section == "引用来源与图片资产":
            lines.append(f"- Source: `{source_path}`")
            if assets_dir.exists():
                lines.append(f"- Assets: `{display_path(assets_dir)}`")
            else:
                lines.append("- Assets: （无 / 待确认）")
        else:
            lines.append("（无 / 待确认）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def scaffold_curated_doc(
    *,
    from_ref: str,
    domain: str,
    slug: str,
    out: str | None = None,
    write: bool = False,
) -> dict[str, object]:
    source = _find_source_package(from_ref)
    if source is None:
        return {"ok": False, "error": f"source package not found: {from_ref}"}
    if not _source_allowed(source):
        return {"ok": False, "error": f"source package must be under inbox/ or mirror/: {display_path(source)}"}
    if not DOMAIN_RE.match(domain):
        return {"ok": False, "error": f"domain must be kebab-case lowercase ASCII: {domain}"}
    if not SLUG_RE.match(slug):
        return {"ok": False, "error": f"slug must be kebab-case lowercase ASCII: {slug}"}
    source_path = display_path(source)
    title = _source_title(source)
    metadata = {
        "title": title,
        "domain": domain,
        "slug": slug,
        "status": "needs-review",
        "confidence": "observed",
        "modality": "doc",
        "tags": _source_tags(source),
        "source": [source_path],
        "provenance": [],
        "related": [],
        "created": date.today().isoformat(),
        "review_after": "",
        "curation_schema": 1,
    }
    content = render_frontmatter(metadata) + "\n\n" + _scaffold_body(title, source_path, source)
    target = _safe_output_path(out, slug)
    payload: dict[str, object] = {
        "ok": True,
        "write": write,
        "source": source_path,
        "draft_path": display_path(target),
        "domain": domain,
        "slug": slug,
        "content": content if not write else "",
    }
    if write:
        write_text_file(target, content)
    return payload


def commit_curated_doc(path: str | Path) -> dict[str, object]:
    doc_path = _resolve_declared_path(path)
    validation = validate_curated_doc(doc_path, for_commit=True)
    if not validation.get("ok"):
        return {"ok": False, "validation": validation, "errors": validation.get("errors", [])}
    frontmatter, body, _ = load_curated_markdown(doc_path)
    metadata = _canonical_metadata(frontmatter)
    domain = _as_text(metadata["domain"])
    slug = _as_text(metadata["slug"])
    target = _domain_target(domain, slug)
    if target.exists():
        return {"ok": False, "error": f"target already exists: {display_path(target)}"}
    rendered = render_frontmatter(metadata) + "\n\n" + body.rstrip() + "\n"
    write_text_file(target, rendered)
    return {
        "ok": True,
        "source": display_path(doc_path),
        "target": display_path(target),
        "domain": domain,
        "slug": slug,
        "validation": validation,
        "index_stale": True,
    }


def validate_curated_tree() -> dict[str, object]:
    domain_root = KB_ROOT / "domains"
    errors: list[str] = []
    warnings: list[str] = []
    checked = 0
    invalid_schema = 0
    if not domain_root.exists():
        return {"ok": True, "checked_count": 0, "invalid_schema_count": 0, "errors": [], "warnings": []}
    for path in sorted(domain_root.rglob("*.md")):
        if path.name.startswith("_"):
            continue
        frontmatter, _, _ = load_curated_markdown(path)
        checked += 1
        if str(frontmatter.get("curation_schema") or "").strip() != "1":
            invalid_schema += 1
            errors.append(f"{display_path(path)}: curation_schema must be 1")
            continue
        result = validate_curated_doc(path)
        errors.extend(f"{display_path(path)}: {error}" for error in result.get("errors", []))
        warnings.extend(f"{display_path(path)}: {warning}" for warning in result.get("warnings", []))
    return {
        "ok": not errors,
        "checked_count": checked,
        "invalid_schema_count": invalid_schema,
        "errors": errors,
        "warnings": warnings,
    }
