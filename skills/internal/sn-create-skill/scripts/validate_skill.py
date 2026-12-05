#!/usr/bin/env python3
"""Statically validate one portable Agent Skill at a requested quality profile."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Iterable, Sequence
from urllib.parse import urlparse


CONTRACT = "PORTABLE_SKILL_VALIDATION_V2"
PROFILES = ("compatible", "portable", "verified")
PROFILE_RANK = {profile: index for index, profile in enumerate(PROFILES)}
FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?", re.DOTALL)
FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):[ \t]*(.*?)[ \t]*$")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
CODE_PATH_RE = re.compile(
    r"`((?:references|prompts|schemas|scripts|tests|assets)/[^`\s]+)`"
)
VALID_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
VALID_CAPABILITY_RE = VALID_NAME_RE
ABSOLUTE_USER_PATH_RE = re.compile(r"(?:/" + r"Users/|/" + r"home/)[^\s`]+")
HIGH_CONFIDENCE_SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh(?:p|o|u|s|r)_[A-Za-z0-9]{36,255}\b")),
)
PORTABILITY_TEXT_SUFFIXES = {
    ".md",
    ".py",
    ".sh",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
}
CACHE_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
CACHE_FILES = {".DS_Store"}
RISK_CAPABILITIES = {
    "delete",
    "filesystem-write",
    "git-write",
    "network",
    "publish",
    "remote-write",
}
KNOWN_CAPABILITIES = RISK_CAPABILITIES | {
    "bundled-scripts",
    "machine-output",
    "prompt-only",
}


def _issue(
    profile: str,
    code: str,
    path: str,
    message: str,
    *,
    severity: str = "error",
) -> dict[str, str]:
    return {
        "profile": profile,
        "severity": severity,
        "code": code,
        "path": path,
        "message": message,
    }


def _frontmatter(text: str) -> tuple[dict[str, str], str] | None:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None
    fields: dict[str, str] = {}
    pending_block: str | None = None
    pending_lines: list[str] = []
    for line in match.group(1).splitlines():
        if pending_block is not None:
            if line.startswith((" ", "\t")):
                pending_lines.append(line.strip())
                continue
            fields[pending_block] = " ".join(item for item in pending_lines if item)
            pending_block = None
            pending_lines = []
        field = FIELD_RE.match(line)
        if not field:
            continue
        key, raw_value = field.groups()
        value = raw_value.strip()
        if value in {"|", ">", "|-", ">-", "|+", ">+"}:
            pending_block = key
            continue
        fields[key] = value.strip("\"'")
    if pending_block is not None:
        fields[pending_block] = " ".join(item for item in pending_lines if item)
    return fields, text[match.end() :]


def _local_references(text: str) -> Iterable[tuple[str, bool]]:
    """Yield ``(path, root_relative)`` references from one Markdown file."""

    for raw in MARKDOWN_LINK_RE.findall(text):
        target = raw.strip().split(maxsplit=1)[0].strip("<>")
        parsed = urlparse(target)
        if parsed.scheme or target.startswith("#"):
            continue
        local_path = target.split("#", 1)[0]
        if local_path:
            yield local_path, False
    for target in CODE_PATH_RE.findall(text):
        yield target.rstrip(".,;:"), True


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _has_files(root: Path, directory: str, suffix: str | None = None) -> bool:
    candidate = root / directory
    if not candidate.is_dir():
        return False
    for path in candidate.rglob("*"):
        if (
            path.is_file()
            and not path.is_symlink()
            and (suffix is None or path.suffix == suffix)
        ):
            return True
    return False


def _files(root: Path, directory: str, suffix: str | None = None) -> list[Path]:
    candidate = root / directory
    if not candidate.is_dir():
        return []
    return [
        path
        for path in sorted(candidate.rglob("*"))
        if path.is_file()
        and not path.is_symlink()
        and (suffix is None or path.suffix == suffix)
    ]


def _normalized_capabilities(
    root: Path, requested: Sequence[str]
) -> tuple[list[str], list[dict[str, str]]]:
    issues: list[dict[str, str]] = []
    capabilities: set[str] = set()
    for raw in requested:
        capability = raw.strip().lower()
        if not VALID_CAPABILITY_RE.fullmatch(capability):
            issues.append(
                _issue(
                    "compatible",
                    "invalid_capability",
                    "<argument>",
                    f"capability 必须使用小写连字符格式: {raw}",
                )
            )
        else:
            capabilities.add(capability)
    if root.is_dir() and _has_files(root, "scripts"):
        capabilities.add("bundled-scripts")
    if root.is_dir() and _has_files(root, "schemas", ".json"):
        capabilities.add("machine-output")
    if not capabilities:
        capabilities.add("prompt-only")
    if "prompt-only" in capabilities and len(capabilities) > 1:
        issues.append(
            _issue(
                "verified",
                "contradictory_capabilities",
                "<capabilities>",
                "prompt-only 不能与其它 capability 同时声明",
            )
        )
    return sorted(capabilities), issues


def validate(
    skill_dir: Path,
    *,
    required_profile: str = "compatible",
    capabilities: Sequence[str] = (),
) -> dict[str, object]:
    """Return a deterministic, non-executing validation result."""

    if required_profile not in PROFILE_RANK:
        raise ValueError(f"unknown profile: {required_profile}")

    root = skill_dir.resolve()
    issues: list[dict[str, str]] = []
    entry = root / "SKILL.md"
    name = skill_dir.name
    body = ""
    if not root.is_dir():
        issues.append(
            _issue("compatible", "missing_root", str(skill_dir), "Skill 目录不存在")
        )
    elif not entry.is_file() or entry.is_symlink():
        issues.append(
            _issue("compatible", "missing_entry", "SKILL.md", "缺少普通文件 SKILL.md")
        )
    else:
        try:
            text = entry.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            issues.append(
                _issue(
                    "compatible",
                    "invalid_entry_text",
                    "SKILL.md",
                    "SKILL.md 必须是 UTF-8 文本",
                )
            )
        else:
            parsed = _frontmatter(text)
            if parsed is None:
                issues.append(
                    _issue(
                        "compatible",
                        "invalid_frontmatter",
                        "SKILL.md",
                        "缺少合法 YAML frontmatter",
                    )
                )
            else:
                fields, body = parsed
                name = fields.get("name", "")
                description = fields.get("description", "")
                if not name:
                    issues.append(
                        _issue(
                            "compatible",
                            "missing_name",
                            "SKILL.md",
                            "frontmatter 缺少 name",
                        )
                    )
                elif len(name) > 64 or not VALID_NAME_RE.fullmatch(name):
                    issues.append(
                        _issue(
                            "compatible",
                            "invalid_name",
                            "SKILL.md",
                            "name 必须为不超过 64 字符的小写连字符格式",
                        )
                    )
                elif name != skill_dir.name:
                    issues.append(
                        _issue(
                            "compatible",
                            "name_mismatch",
                            "SKILL.md",
                            "frontmatter name 必须与目录名一致",
                        )
                    )
                if not description:
                    issues.append(
                        _issue(
                            "compatible",
                            "missing_description",
                            "SKILL.md",
                            "frontmatter 缺少 description",
                        )
                    )
                elif len(description) > 1024:
                    issues.append(
                        _issue(
                            "compatible",
                            "description_too_long",
                            "SKILL.md",
                            "description 不能超过 1024 字符",
                        )
                    )

    normalized_capabilities, capability_issues = _normalized_capabilities(
        root, capabilities
    )
    issues.extend(capability_issues)

    if root.is_dir():
        seen_cache_roots: set[str] = set()
        for path in sorted(root.rglob("*")):
            relative_path = path.relative_to(root)
            relative = relative_path.as_posix()
            if path.is_symlink():
                try:
                    resolved = path.resolve(strict=True)
                except (FileNotFoundError, OSError):
                    issues.append(
                        _issue(
                            "compatible",
                            "broken_symlink",
                            relative,
                            "symlink target 不存在",
                        )
                    )
                    continue
                if not resolved.is_relative_to(root):
                    issues.append(
                        _issue(
                            "compatible",
                            "escaping_symlink",
                            relative,
                            "symlink 逃逸 Skill 根",
                        )
                    )
                continue

            cache_part = next(
                (part for part in relative_path.parts if part in CACHE_DIRS), None
            )
            if cache_part:
                marker_index = relative_path.parts.index(cache_part)
                cache_root = Path(*relative_path.parts[: marker_index + 1]).as_posix()
                if cache_root not in seen_cache_roots:
                    seen_cache_roots.add(cache_root)
                    issues.append(
                        _issue(
                            "portable",
                            "runtime_artifact",
                            cache_root,
                            "Source 包含缓存或运行态目录；发布 bundle 会排除它",
                        )
                    )
                continue
            if path.name in CACHE_FILES or path.suffix == ".pyc":
                issues.append(
                    _issue(
                        "portable",
                        "runtime_artifact",
                        relative,
                        "Source 包含缓存或构建残留；发布 bundle 会排除它",
                    )
                )
            if not path.is_file():
                continue

            text = _read_text(path)
            if text is not None:
                for secret_type, pattern in HIGH_CONFIDENCE_SECRET_PATTERNS:
                    if pattern.search(text):
                        issues.append(
                            _issue(
                                "compatible",
                                "embedded_secret",
                                relative,
                                f"检测到高置信度敏感内容: {secret_type}",
                            )
                        )
                if (
                    "tests" not in relative_path.parts
                    and path.suffix.lower() in PORTABILITY_TEXT_SUFFIXES
                    and ABSOLUTE_USER_PATH_RE.search(text)
                ):
                    issues.append(
                        _issue(
                            "portable",
                            "absolute_user_path",
                            relative,
                            "内容包含不可移植的用户绝对路径",
                        )
                    )

            if path.suffix.lower() != ".md" or text is None:
                continue
            for reference, root_relative in _local_references(text):
                base = root if root_relative else path.parent
                if any(marker in reference for marker in ("*", "?", "[")):
                    try:
                        matches = list(base.glob(reference))
                    except (OSError, ValueError):
                        matches = []
                    if not matches:
                        issues.append(
                            _issue(
                                "compatible", "missing_reference", relative, reference
                            )
                        )
                    elif any(
                        not match.resolve().is_relative_to(root) for match in matches
                    ):
                        issues.append(
                            _issue(
                                "compatible", "escaping_reference", relative, reference
                            )
                        )
                    continue
                target = (base / reference).resolve()
                if not target.is_relative_to(root):
                    issues.append(
                        _issue("compatible", "escaping_reference", relative, reference)
                    )
                elif not target.exists():
                    issues.append(
                        _issue("compatible", "missing_reference", relative, reference)
                    )

    if not body.strip():
        issues.append(
            _issue(
                "portable",
                "empty_body",
                "SKILL.md",
                "SKILL.md 正文为空，缺少可执行指令",
            )
        )

    has_tests = root.is_dir() and _has_files(root, "tests")
    schema_files = _files(root, "schemas", ".json") if root.is_dir() else []
    has_schemas = bool(schema_files)
    if "bundled-scripts" in normalized_capabilities and not has_tests:
        issues.append(
            _issue(
                "verified",
                "missing_script_tests",
                "tests/",
                "bundled-scripts 的 Verified candidate 需要适用测试或 smoke",
            )
        )
    if "machine-output" in normalized_capabilities and not has_schemas:
        issues.append(
            _issue(
                "verified",
                "missing_output_schema",
                "schemas/",
                "machine-output 的 Verified candidate 需要 versioned JSON schema",
            )
        )
    for schema_path in schema_files:
        relative = schema_path.relative_to(root).as_posix()
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            issues.append(
                _issue(
                    "verified",
                    "invalid_output_schema",
                    relative,
                    "JSON schema 必须是合法 UTF-8 JSON object",
                )
            )
            continue
        if not isinstance(schema, dict):
            issues.append(
                _issue(
                    "verified",
                    "invalid_output_schema",
                    relative,
                    "JSON schema 根必须是 object",
                )
            )
    risky = sorted(RISK_CAPABILITIES & set(normalized_capabilities))
    if risky:
        issues.append(
            _issue(
                "verified",
                "evidence_review_required",
                "<capabilities>",
                "高风险 capability 需要隔离测试或人工 evidence review: "
                + ", ".join(risky),
                severity="review",
            )
        )
    unknown = sorted(set(normalized_capabilities) - KNOWN_CAPABILITIES)
    if unknown:
        issues.append(
            _issue(
                "verified",
                "unknown_capability_review_required",
                "<capabilities>",
                "未知 capability 已保留；Verified 前需要定义 evidence: "
                + ", ".join(unknown),
                severity="review",
            )
        )

    compatible_failed = any(
        issue["profile"] == "compatible" and issue["severity"] == "error"
        for issue in issues
    )
    portable_failed = compatible_failed or any(
        issue["profile"] == "portable" and issue["severity"] == "error"
        for issue in issues
    )
    verified_error = any(
        issue["profile"] == "verified" and issue["severity"] == "error"
        for issue in issues
    )
    verified_review = any(
        issue["profile"] == "verified" and issue["severity"] == "review"
        for issue in issues
    )
    if portable_failed or verified_error:
        verified_status = "fail"
    elif verified_review:
        verified_status = "review_required"
    elif normalized_capabilities == ["prompt-only"] and not has_tests:
        verified_status = "not_applicable"
    else:
        verified_status = "pass"

    profile_statuses = {
        "compatible": "fail" if compatible_failed else "pass",
        "portable": "fail" if portable_failed else "pass",
        "verified": verified_status,
    }
    required_rank = PROFILE_RANK[required_profile]
    findings = [
        issue
        for issue in issues
        if PROFILE_RANK[issue["profile"]] <= required_rank
        and issue["severity"] in {"error", "review"}
    ]
    warnings = [issue for issue in issues if issue not in findings]
    required_status = profile_statuses[required_profile]
    if required_profile == "verified" and required_status == "not_applicable":
        findings.append(
            _issue(
                "verified",
                "verified_not_applicable",
                "<profile>",
                "该 prompt-only Skill 没有 Verified evidence；请选择较低门禁或提供 evaluation",
            )
        )
    status = "pass" if required_status == "pass" else "fail"

    return {
        "schema_version": 2,
        "contract": CONTRACT,
        "assurance": "static",
        "skill": name or skill_dir.name,
        "required_profile": required_profile,
        "capabilities": normalized_capabilities,
        "status": status,
        "profiles": profile_statuses,
        "findings": findings,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skill-dir", type=Path, required=True)
    parser.add_argument("--require-profile", choices=PROFILES, default="compatible")
    parser.add_argument("--capability", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = validate(
        args.skill_dir,
        required_profile=args.require_profile,
        capabilities=args.capability,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(
            f"{result['status']}: {result['skill']} (required={result['required_profile']})"
        )
        profiles = result["profiles"]
        print(
            "profiles: "
            + ", ".join(f"{profile}={profiles[profile]}" for profile in PROFILES)
        )
        for label in ("findings", "warnings"):
            for finding in result[label]:
                print(
                    f"- {label[:-1]} [{finding['profile']}/{finding['severity']}] "
                    f"{finding['code']} {finding['path']}: {finding['message']}"
                )
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
