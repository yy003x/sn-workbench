#!/usr/bin/env python3
"""Run sharded evidence extraction and report synthesis for repository understanding."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

from runtime import (
    ConfigLayerError,
    read_host_result,
    render_agent_task,
    render_subagent_request,
    validate_subagent_result_executor,
)
from runtime import load_document


SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = SKILL_DIR / "config" / "understand.json"
DEFAULT_PROMPT_DIR = SKILL_DIR / "prompts"
EVIDENCE_EXECUTION_STAGE = "wb-repo.understand_evidence"
REPORT_EXECUTION_STAGE = "wb-repo.understand_report"
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
REPOSITORY_KEYS = {"root", "branch", "commit", "project_types", "languages"}
REQUIRED_EVIDENCE_KEYS = {
    "schema_version",
    "repository",
    "document_sources",
    "components",
    "capabilities",
    "services",
    "usage",
    "document_code_conflicts",
    "coverage",
    "open_questions",
}
EVIDENCE_LIST_KEYS = {
    "document_sources",
    "components",
    "capabilities",
    "services",
    "document_code_conflicts",
    "open_questions",
}
DOCUMENT_SOURCE_KEYS = {"path", "purpose", "claims_to_verify"}
COMPONENT_KEYS = {"name", "path", "kind", "entrypoints", "evidence", "coverage"}
COMPONENT_COVERAGE = {"covered", "partial", "unread"}
CAPABILITY_KEYS = {
    "id",
    "name",
    "audience",
    "status",
    "description",
    "entrypoints",
    "call_flow",
    "document_evidence",
    "code_evidence",
    "test_evidence",
    "usage_refs",
    "uncertainties",
}
CAPABILITY_LIST_KEYS = {
    "entrypoints",
    "call_flow",
    "document_evidence",
    "code_evidence",
    "test_evidence",
    "usage_refs",
    "uncertainties",
}
CAPABILITY_STATUSES = {"implemented", "partial", "stub", "docs-only", "unknown"}
SERVICE_KEYS = {"name", "type", "entrypoint", "interfaces", "evidence"}
SERVICE_TYPES = {
    "HTTP",
    "RPC",
    "CLI",
    "event",
    "queue",
    "schedule",
    "SDK",
    "library",
    "worker",
    "other",
}
USAGE_KEYS = {"install", "configure", "build", "run", "call", "test"}
COVERAGE_LIST_KEYS = {"covered_paths", "excluded_paths", "unread_relevant_paths"}
REPORT_SECTION_TITLES = (
    "项目定位",
    "主要功能与实现文件",
    "服务与接口",
    "核心调用链",
    "如何使用",
    "实现边界",
    "文档与代码差异",
    "覆盖范围与未确认项",
    "关键文件索引",
)
INVENTORY_EXCLUDED_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".cache",
    ".mypy_cache",
    ".pytest_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "outputs",
    "runs",
    "target",
    "vendor",
    "venv",
}
INVENTORY_SECRET_SUFFIXES = {".key", ".p12", ".pem", ".pfx"}
INVENTORY_ENV_TEMPLATE_NAMES = {
    ".env.dist",
    ".env.example",
    ".env.sample",
    ".env.template",
}
INVENTORY_DOC_SUFFIXES = {".adoc", ".md", ".mdx", ".rst"}
INVENTORY_MANIFEST_NAMES = {
    "build.gradle",
    "build.gradle.kts",
    "cargo.toml",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
    "dockerfile",
    "go.mod",
    "makefile",
    "package.json",
    "pom.xml",
    "pyproject.toml",
    "requirements.txt",
}
INVENTORY_SAMPLE_LIMIT = 300
INVENTORY_DOCUMENT_LIMIT = 120
INVENTORY_MANIFEST_LIMIT = 80
INVENTORY_SOURCE_LIMIT = 220
DEFAULT_COMPLETE_MAX_FILES = 2000
DEFAULT_COMPLETE_MAX_COMPONENT_ROOTS = 80
EVIDENCE_COMPONENTS_PER_SHARD = 8
EVIDENCE_FILE_MAX_FILES = 40
EVIDENCE_FILE_MAX_BYTES = 96_000
EVIDENCE_FILE_MAX_BYTES_PER_FILE = 8_000
REPORT_EVIDENCE_MAX_CHARS = 48_000
REPORT_EVIDENCE_STRING_MAX_CHARS = 500
INVENTORY_SOURCE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".cs",
    ".dart",
    ".ex",
    ".exs",
    ".go",
    ".h",
    ".hpp",
    ".java",
    ".js",
    ".jsx",
    ".kt",
    ".kts",
    ".lua",
    ".m",
    ".mm",
    ".php",
    ".proto",
    ".py",
    ".rb",
    ".rs",
    ".scala",
    ".sh",
    ".sql",
    ".swift",
    ".ts",
    ".tsx",
    ".vue",
}
INVENTORY_SOURCE_NAMES = {"makefile", "rakefile", "justfile"}
INVENTORY_COMPONENT_CONTAINERS = {
    "apps",
    "cmd",
    "components",
    "crates",
    "packages",
    "plugins",
    "services",
    "skills",
}
INVENTORY_COMPONENT_MARKER_NAMES = {
    "app.json",
    "project.yaml",
    "skill.md",
}


class UnderstandError(RuntimeError):
    """Raised when an understand stage cannot produce a valid result."""


class UnderstandSubagentStageRequired(UnderstandError):
    def __init__(self, request: dict[str, object]) -> None:
        super().__init__(f"{request.get('source')} requires semantic execution")
        self.request = request


def _host_result_map(args: argparse.Namespace) -> dict[str, dict[str, str]]:
    paths = list(args.host_result_file or [])
    digests = list(args.content_digest or [])
    instances = list(args.host_stage_instance or [])
    executors = list(args.host_executor or [])
    fallback_reasons = list(args.host_fallback_reason or [])
    if not paths and not digests and not instances and not executors and not fallback_reasons:
        return {}
    if not fallback_reasons:
        fallback_reasons = [""] * len(paths)
    if not (
        len(paths)
        == len(digests)
        == len(instances)
        == len(executors)
        == len(fallback_reasons)
    ):
        raise UnderstandError(
            "host continuation requires matching --host-result-file, "
            "--content-digest, --host-stage-instance, --host-executor and optional "
            "--host-fallback-reason counts"
        )
    result: dict[str, dict[str, str]] = {}
    for index, instance in enumerate(instances):
        key = str(instance).strip()
        if not key or key in result:
            raise UnderstandError(f"host stage instance is empty or duplicated: {key!r}")
        result[key] = {
            "path": paths[index],
            "digest": digests[index],
            "executor": executors[index],
            "fallback_reason": fallback_reasons[index],
        }
    return result


def _host_stage_output(
    *,
    stage: str,
    instance_id: str,
    prompt: str,
    results: dict[str, dict[str, str]],
) -> str:
    request = render_subagent_request(
        stage=stage,
        prompt=prompt,
        instance_id=instance_id,
    )
    supplied = results.get(instance_id)
    if supplied is None:
        raise UnderstandSubagentStageRequired(request)
    if supplied["digest"] != request["content_digest"]:
        raise UnderstandError(
            f"host result does not match current task instance: {instance_id}"
        )
    validate_subagent_result_executor(
        supplied["executor"],
        fallback_reason=supplied["fallback_reason"] or None,
    )
    return read_host_result(supplied["path"])


@dataclass(frozen=True)
class UnderstandConfig:
    complete_max_files: int = DEFAULT_COMPLETE_MAX_FILES
    complete_max_component_roots: int = DEFAULT_COMPLETE_MAX_COMPONENT_ROOTS

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "complete_coverage": {
                "max_files": self.complete_max_files,
                "max_component_roots": self.complete_max_component_roots,
            },
        }


def _positive_int(value: object, field: str, default: int) -> int:
    raw = default if value is None else value
    try:
        parsed = int(raw)
    except (TypeError, ValueError) as exc:
        raise UnderstandError(f"{field} 必须是正整数") from exc
    if parsed <= 0:
        raise UnderstandError(f"{field} 必须是正整数")
    return parsed


def load_config(path: Path) -> UnderstandConfig:
    try:
        payload = load_document(path)
    except FileNotFoundError as exc:
        raise UnderstandError(f"配置文件不存在: {path}") from exc
    except ConfigLayerError as exc:
        if "config file not found" in str(exc):
            raise UnderstandError(f"配置文件不存在: {path}") from exc
        if "config root must be object" in str(exc):
            raise UnderstandError("配置根节点必须是 object") from exc
        raise UnderstandError(f"配置文件无效: {path}: {exc}") from exc

    if not isinstance(payload, dict):
        raise UnderstandError("配置根节点必须是 object")
    coverage = payload.get("complete_coverage", {})
    if not isinstance(coverage, dict):
        raise UnderstandError("complete_coverage 必须是 JSON object")
    return UnderstandConfig(
        complete_max_files=_positive_int(
            coverage.get("max_files"),
            "complete_coverage.max_files",
            DEFAULT_COMPLETE_MAX_FILES,
        ),
        complete_max_component_roots=_positive_int(
            coverage.get("max_component_roots"),
            "complete_coverage.max_component_roots",
            DEFAULT_COMPLETE_MAX_COMPONENT_ROOTS,
        ),
    )


def _read_prompt(prompt_dir: Path, name: str) -> str:
    path = prompt_dir / name
    try:
        return path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise UnderstandError(f"prompt 文件不存在: {path}") from exc


def _is_inventory_safe_path(relative_path: str) -> bool:
    path = Path(relative_path)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return False
    if any(part in INVENTORY_EXCLUDED_DIRS for part in path.parts[:-1]):
        return False
    name = path.name.lower()
    if (name == ".env" or name.startswith(".env.")) and name not in INVENTORY_ENV_TEMPLATE_NAMES:
        return False
    if name in {"id_dsa", "id_ecdsa", "id_ed25519", "id_rsa"}:
        return False
    return path.suffix.lower() not in INVENTORY_SECRET_SUFFIXES


def _filesystem_inventory_paths(root: Path) -> list[str]:
    paths: list[str] = []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name not in INVENTORY_EXCLUDED_DIRS)
        current_path = Path(current)
        for filename in sorted(filenames):
            relative = (current_path / filename).relative_to(root).as_posix()
            if _is_inventory_safe_path(relative):
                paths.append(relative)
    return paths


def _git_repository_identity(root: Path) -> tuple[str, str]:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "status",
                "--porcelain=v2",
                "--branch",
                "--untracked-files=no",
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError:
        return ("", "")
    if result.returncode != 0:
        return ("", "")
    branch = ""
    commit = ""
    for line in result.stdout.splitlines():
        if line.startswith("# branch.head "):
            value = line.removeprefix("# branch.head ").strip()
            branch = "" if value == "(detached)" else value
        elif line.startswith("# branch.oid "):
            value = line.removeprefix("# branch.oid ").strip()
            commit = "" if value == "(initial)" else value
    return (branch, commit)


def _stratified_paths(paths: list[str], limit: int) -> list[str]:
    """Round-robin top-level groups so one large directory cannot consume the sample."""
    buckets: dict[str, list[str]] = {}
    for path in paths:
        key = path.split("/", 1)[0] if "/" in path else "(root)"
        buckets.setdefault(key, []).append(path)
    selected: list[str] = []
    positions = {key: 0 for key in buckets}
    while len(selected) < limit:
        changed = False
        for key in sorted(buckets):
            index = positions[key]
            if index >= len(buckets[key]):
                continue
            selected.append(buckets[key][index])
            positions[key] = index + 1
            changed = True
            if len(selected) >= limit:
                break
        if not changed:
            break
    return selected


def _scope_roots(paths: list[str], manifests: list[str], sources: list[str]) -> list[dict[str, object]]:
    candidates: set[str] = set()
    for path in paths:
        parts = Path(path).parts
        if len(parts) > 1:
            candidates.add(parts[0])
            if parts[0] in INVENTORY_COMPONENT_CONTAINERS and len(parts) > 2:
                candidates.add("/".join(parts[:2]))
    for manifest in manifests:
        parent = Path(manifest).parent.as_posix()
        if parent != ".":
            candidates.add(parent)

    result: list[dict[str, object]] = []
    for candidate in sorted(candidates):
        prefix = f"{candidate}/"
        member_paths = [path for path in paths if path == candidate or path.startswith(prefix)]
        manifest_paths = [path for path in manifests if path.startswith(prefix)]
        source_count = sum(1 for path in sources if path.startswith(prefix))
        marker_paths = [
            path
            for path in member_paths
            if Path(path).name.lower() in INVENTORY_COMPONENT_MARKER_NAMES
        ]
        result.append(
            {
                "path": candidate,
                "file_count": len(member_paths),
                "source_file_count": source_count,
                "manifest_paths": manifest_paths[:10],
                "component_marker_paths": marker_paths[:10],
            }
        )
    return result


def _component_roots(scope_roots: list[dict[str, object]]) -> list[dict[str, object]]:
    return [
        item
        for item in scope_roots
        if int(item.get("source_file_count") or 0) > 0
        or bool(item.get("manifest_paths"))
        or bool(item.get("component_marker_paths"))
    ]


def build_repository_inventory(
    root: Path,
    *,
    complete_max_files: int = DEFAULT_COMPLETE_MAX_FILES,
    complete_max_component_roots: int = DEFAULT_COMPLETE_MAX_COMPONENT_ROOTS,
) -> dict[str, object]:
    """Build a path-only first-party inventory without adding a model call."""

    root = root.resolve()
    if not root.is_dir():
        raise UnderstandError(f"仓库目录不存在: {root}")

    source = "filesystem-walk"
    paths: list[str] = []
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
                "--",
                ".",
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except OSError:
        result = None
    if result is not None and result.returncode == 0:
        source = "git-ls-files"
        paths = [
            item
            for item in result.stdout.split("\0")
            if item
            and _is_inventory_safe_path(item)
            and ((root / item).exists() or (root / item).is_symlink())
        ]
    else:
        paths = _filesystem_inventory_paths(root)

    paths = sorted(set(paths))
    documentation = [path for path in paths if Path(path).suffix.lower() in INVENTORY_DOC_SUFFIXES]
    manifests = [path for path in paths if Path(path).name.lower() in INVENTORY_MANIFEST_NAMES]
    sources = [
        path
        for path in paths
        if Path(path).suffix.lower() in INVENTORY_SOURCE_SUFFIXES
        or Path(path).name.lower() in INVENTORY_SOURCE_NAMES
    ]
    scope_roots = _scope_roots(paths, manifests, sources)
    component_roots = _component_roots(scope_roots)
    priority_paths = list(
        dict.fromkeys(
            [
                *_stratified_paths(documentation, 80),
                *_stratified_paths(manifests, 50),
                *_stratified_paths(sources, 150),
                *_stratified_paths(paths, INVENTORY_SAMPLE_LIMIT),
            ]
        )
    )
    sample_paths = priority_paths[:INVENTORY_SAMPLE_LIMIT]
    branch, commit = _git_repository_identity(root)
    top_level_counts = Counter(path.split("/", 1)[0] if "/" in path else "(root)" for path in paths)
    complete_eligible = (
        len(paths) <= complete_max_files
        and len(component_roots) <= complete_max_component_roots
    )
    reasons: list[str] = []
    if len(paths) > complete_max_files:
        reasons.append(f"file_count={len(paths)} exceeds max_files={complete_max_files}")
    if len(component_roots) > complete_max_component_roots:
        reasons.append(
            f"component_root_count={len(component_roots)} exceeds "
            f"max_component_roots={complete_max_component_roots}"
        )
    return {
        "root": str(root),
        "branch": branch,
        "commit": commit,
        "source": source,
        "file_count": len(paths),
        "top_level_counts": dict(sorted(top_level_counts.items())),
        "documentation_candidates": documentation[:INVENTORY_DOCUMENT_LIMIT],
        "documentation_truncated": len(documentation) > INVENTORY_DOCUMENT_LIMIT,
        "manifest_candidates": manifests[:INVENTORY_MANIFEST_LIMIT],
        "manifest_truncated": len(manifests) > INVENTORY_MANIFEST_LIMIT,
        "source_candidates": _stratified_paths(sources, INVENTORY_SOURCE_LIMIT),
        "source_truncated": len(sources) > INVENTORY_SOURCE_LIMIT,
        "component_roots": component_roots,
        "scope_roots": scope_roots,
        "sample_paths": sample_paths,
        "sample_truncated": len(priority_paths) > len(sample_paths),
        "excluded_directory_names": sorted(INVENTORY_EXCLUDED_DIRS),
        "complete_coverage_eligible": complete_eligible,
        "complete_coverage_reason": "; ".join(reasons),
        "_all_paths": paths,
        "_component_root_paths": [item["path"] for item in component_roots],
        "_scope_root_paths": [item["path"] for item in scope_roots],
    }


def build_evidence_prompt(
    prompt_dir: Path,
    user_task: str,
    inventory: dict[str, object],
) -> str:
    template = _read_prompt(prompt_dir, "understand-evidence.md")
    public_inventory = {
        key: inventory.get(key)
        for key in (
            "root",
            "branch",
            "commit",
            "source",
            "file_count",
            "component_roots",
            "scope_roots",
            "excluded_directory_names",
            "complete_coverage_eligible",
            "complete_coverage_reason",
            "shard",
        )
        if inventory.get(key) is not None
    }
    inventory_json = json.dumps(public_inventory, ensure_ascii=False, indent=2)
    shard = inventory.get("shard")
    shard_instruction = ""
    if isinstance(shard, dict):
        shard_instruction = (
            "\n\n## 当前 Evidence 分片\n\n"
            f"这是第 {shard.get('index')}/{shard.get('count')} 个分片，"
            f"范围为 {', '.join(str(item) for item in shard.get('scope_prefixes', [])) or '共享根级范围'}。"
            "只分析本分片清单中的路径；不要扩展到其它分片。"
            "本分片的 coverage.complete 必须为 false，后续由确定性 merge 汇总。"
        )
    instructions = (
        f"{template}\n\n## Deterministic scope snapshot\n\n"
        "以下只读快照只用于限定本任务范围和调用前状态，不是源码证据。"
        "必须进入 target_root 后自行读取真实文件并核验；不得从目录名猜测功能。\n\n"
        f"{inventory_json}{shard_instruction}\n\n## 用户目标\n\n{user_task.strip()}\n"
    )
    return render_agent_task(
        task=EVIDENCE_EXECUTION_STAGE,
        target_root=str(inventory["root"]),
        objective="基于当前仓库真实实现提取可由路径和符号复核的结构化功能证据。",
        instructions=instructions,
        input_mode="repo_discovery",
        side_effects="read_only",
        completion="完成当前 scope 的只读核验，一次返回通过 evidence schema 和路径快照校验的 JSON object。",
    )


def _report_target_root(evidence: str) -> Path:
    try:
        payload = json.loads(evidence)
        repository = payload.get("repository") if isinstance(payload, dict) else None
        root = repository.get("root") if isinstance(repository, dict) else None
    except json.JSONDecodeError as exc:
        raise UnderstandError("report evidence 不是合法 JSON") from exc
    path = Path(str(root or "")).expanduser()
    if not path.is_absolute():
        raise UnderstandError("report evidence 缺少绝对 repository.root")
    return path.resolve(strict=False)


def build_report_prompt(
    prompt_dir: Path,
    user_task: str,
    evidence: str,
    *,
    target_root: str | Path | None = None,
) -> str:
    template = _read_prompt(prompt_dir, "understand-report.md")
    instructions = (
        f"{template}\n\n## 用户任务\n\n{user_task.strip()}\n\n"
        f"## Repository Evidence Pack\n\n{evidence.strip()}\n"
    )
    return render_agent_task(
        task=REPORT_EXECUTION_STAGE,
        target_root=(
            Path(target_root).expanduser().resolve(strict=False)
            if target_root is not None
            else _report_target_root(evidence)
        ),
        objective="把已校验的仓库 evidence 整理为包含主要功能实现文件的完整中文报告。",
        instructions=instructions,
        input_mode="closed_payload",
        side_effects="read_only",
        completion="一次返回通过章节、顺序和 evidence 引用校验的 Markdown 报告，不补造 evidence 外事实。",
    )


def _clip_report_value(value: object) -> object:
    if isinstance(value, str):
        if len(value) <= REPORT_EVIDENCE_STRING_MAX_CHARS:
            return value
        return value[: REPORT_EVIDENCE_STRING_MAX_CHARS - 1] + "…"
    if isinstance(value, list):
        return [_clip_report_value(item) for item in value[:8]]
    if isinstance(value, dict):
        return {
            str(key): _clip_report_value(item)
            for key, item in value.items()
        }
    return value


def _spread_indices(size: int, count: int) -> list[int]:
    if size <= 0 or count <= 0:
        return []
    if count >= size:
        return list(range(size))
    return [(index * size) // count for index in range(count)]


def _prioritized_report_sample(
    values: list[object],
    *,
    limit: int,
    preserve: int,
) -> list[object]:
    selected_indices = _spread_indices(len(values), min(limit, len(values)))
    preserved_indices = _spread_indices(len(values), min(preserve, len(values)))
    ordered_indices = [
        *preserved_indices,
        *[index for index in selected_indices if index not in set(preserved_indices)],
    ]
    return [
        _clip_report_value(values[index])
        for index in ordered_indices[:limit]
    ]


def project_evidence_for_report(
    evidence: str,
    *,
    max_chars: int = REPORT_EVIDENCE_MAX_CHARS,
) -> str:
    if max_chars <= 0:
        raise UnderstandError("report evidence 字符预算必须是正整数")
    try:
        source = json.loads(evidence)
    except json.JSONDecodeError as exc:
        raise UnderstandError(f"report evidence 不是合法 JSON: {exc}") from exc
    if not isinstance(source, dict):
        raise UnderstandError("report evidence 必须是 JSON object")

    list_limits = {
        "document_sources": 30,
        "components": 60,
        "capabilities": 50,
        "services": 30,
        "document_code_conflicts": 20,
        "open_questions": 20,
    }
    minimum_counts = {
        "document_sources": 8,
        "components": 20,
        "capabilities": 12,
        "services": 8,
        "document_code_conflicts": 2,
        "open_questions": 5,
    }
    projected: dict[str, object] = {
        "schema_version": source.get("schema_version"),
        "projection": {
            "schema_version": 1,
            "input_closed": True,
            "max_chars": max_chars,
            "original_counts": {},
            "omitted_counts": {},
            "truncated": False,
        },
        "repository": _clip_report_value(source.get("repository", {})),
    }
    bindings: dict[str, list[object]] = {}
    binding_minimums: dict[str, int] = {}
    original_counts: dict[str, int] = {}
    for key, limit in list_limits.items():
        raw = source.get(key)
        values = raw if isinstance(raw, list) else []
        minimum = minimum_counts[key] if max_chars >= REPORT_EVIDENCE_MAX_CHARS else 0
        projected_values = _prioritized_report_sample(
            values,
            limit=limit,
            preserve=minimum,
        )
        projected[key] = projected_values
        bindings[key] = projected_values
        binding_minimums[key] = min(minimum, len(projected_values))
        original_counts[key] = len(values)

    raw_usage = source.get("usage")
    usage_source = raw_usage if isinstance(raw_usage, dict) else {}
    projected_usage: dict[str, list[object]] = {}
    for key in sorted(USAGE_KEYS):
        raw = usage_source.get(key)
        values = raw if isinstance(raw, list) else []
        minimum = 2 if max_chars >= REPORT_EVIDENCE_MAX_CHARS else 0
        projected_values = _prioritized_report_sample(
            values,
            limit=20,
            preserve=minimum,
        )
        projected_usage[key] = projected_values
        binding_key = f"usage.{key}"
        bindings[binding_key] = projected_values
        binding_minimums[binding_key] = min(minimum, len(projected_values))
        original_counts[binding_key] = len(values)
    projected["usage"] = projected_usage

    raw_coverage = source.get("coverage")
    coverage_source = raw_coverage if isinstance(raw_coverage, dict) else {}
    projected_coverage: dict[str, object] = {
        "complete": bool(coverage_source.get("complete", False)),
    }
    for key in sorted(COVERAGE_LIST_KEYS):
        raw = coverage_source.get(key)
        values = raw if isinstance(raw, list) else []
        minimum = 20 if max_chars >= REPORT_EVIDENCE_MAX_CHARS else 0
        projected_values = _prioritized_report_sample(
            values,
            limit=100,
            preserve=minimum,
        )
        projected_coverage[key] = projected_values
        binding_key = f"coverage.{key}"
        bindings[binding_key] = projected_values
        binding_minimums[binding_key] = min(minimum, len(projected_values))
        original_counts[binding_key] = len(values)
    projected["coverage"] = projected_coverage

    projection = projected["projection"]
    assert isinstance(projection, dict)

    def render() -> str:
        omitted_counts = {
            key: original_counts[key] - len(values)
            for key, values in bindings.items()
            if original_counts[key] > len(values)
        }
        projection["original_counts"] = original_counts
        projection["omitted_counts"] = omitted_counts
        projection["truncated"] = bool(omitted_counts)
        if omitted_counts:
            projected_coverage["complete"] = False
        return json.dumps(
            projected,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    rendered = render()
    preservation_degraded = False
    while len(rendered) > max_chars:
        reducible = [
            (key, values)
            for key, values in bindings.items()
            if len(values) > binding_minimums[key]
        ]
        if not reducible:
            reducible = [
                (key, values)
                for key, values in bindings.items()
                if values
            ]
            preservation_degraded = True
        if not reducible:
            raise UnderstandError(
                f"report evidence 无法压缩到字符预算: {len(rendered)} > {max_chars}"
            )
        _, largest = max(
            reducible,
            key=lambda item: len(
                json.dumps(item[1][-1], ensure_ascii=False, separators=(",", ":"))
            ),
        )
        largest.pop()
        projection["preservation_degraded"] = preservation_degraded
        rendered = render()
    return rendered


def _path_matches_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _evidence_path_priority(path: str) -> tuple[int, str]:
    candidate = Path(path)
    name = candidate.name.lower()
    if name in {"agents.md", "claude.md"}:
        return (0, path)
    if name.startswith(("readme", "architecture", "development", "contributing")):
        return (1, path)
    if name in INVENTORY_MANIFEST_NAMES:
        return (2, path)
    if candidate.suffix.lower() in INVENTORY_DOC_SUFFIXES:
        return (3, path)
    if (
        candidate.suffix.lower() in INVENTORY_SOURCE_SUFFIXES
        or name in INVENTORY_SOURCE_NAMES
    ):
        return (4, path)
    return (5, path)


def _evidence_candidate_paths(
    inventory: dict[str, object],
    *,
    limit: int = EVIDENCE_FILE_MAX_FILES,
) -> list[str]:
    raw_paths = inventory.get("_all_paths")
    if not isinstance(raw_paths, list) or limit <= 0:
        return []
    paths = sorted(
        {
            str(item)
            for item in raw_paths
            if str(item).strip() and _is_inventory_safe_path(str(item))
        },
        key=_evidence_path_priority,
    )
    raw_roots = inventory.get("_component_root_paths")
    roots = (
        sorted({str(item) for item in raw_roots if str(item).strip()})
        if isinstance(raw_roots, list)
        else []
    )

    buckets: dict[str, list[str]] = {}
    for path in paths:
        matching_roots = [root for root in roots if _path_matches_prefix(path, root)]
        if matching_roots:
            key = max(matching_roots, key=len)
        else:
            key = path.split("/", 1)[0] if "/" in path else "(root)"
        buckets.setdefault(key, []).append(path)

    selected: list[str] = []
    positions = {key: 0 for key in buckets}
    while len(selected) < limit:
        changed = False
        for key in sorted(buckets):
            index = positions[key]
            if index >= len(buckets[key]):
                continue
            selected.append(buckets[key][index])
            positions[key] = index + 1
            changed = True
            if len(selected) >= limit:
                break
        if not changed:
            break
    return selected


def build_file_evidence(
    inventory: dict[str, object],
    *,
    max_files: int = EVIDENCE_FILE_MAX_FILES,
    max_total_bytes: int = EVIDENCE_FILE_MAX_BYTES,
    max_file_bytes: int = EVIDENCE_FILE_MAX_BYTES_PER_FILE,
) -> dict[str, object]:
    root = Path(str(inventory.get("root") or "")).resolve()
    if not root.is_dir():
        raise UnderstandError(f"evidence 仓库目录不存在: {root}")
    if max_files <= 0 or max_total_bytes <= 0 or max_file_bytes <= 0:
        raise UnderstandError("evidence 文件数与字节预算必须是正整数")

    records: list[dict[str, object]] = []
    used_bytes = 0
    skipped_binary = 0
    skipped_unreadable = 0
    candidates = _evidence_candidate_paths(inventory, limit=max_files)
    for relative in candidates:
        if used_bytes >= max_total_bytes:
            break
        path = root / relative
        try:
            resolved = path.resolve(strict=True)
            resolved.relative_to(root)
            if path.is_symlink() or not resolved.is_file():
                skipped_unreadable += 1
                continue
            read_limit = min(max_file_bytes, max_total_bytes - used_bytes)
            with resolved.open("rb") as handle:
                raw = handle.read(read_limit + 1)
        except (OSError, ValueError):
            skipped_unreadable += 1
            continue
        if b"\0" in raw:
            skipped_binary += 1
            continue
        truncated = len(raw) > read_limit
        content_bytes = raw[:read_limit]
        used_bytes += len(content_bytes)
        content = content_bytes.decode("utf-8", errors="replace")
        numbered = "\n".join(
            f"{line_number}: {line}"
            for line_number, line in enumerate(content.splitlines(), start=1)
        )
        records.append(
            {
                "path": relative,
                "truncated": truncated,
                "content": numbered,
            }
        )

    return {
        "schema_version": 1,
        "input_closed": True,
        "limits": {
            "max_files": max_files,
            "max_total_bytes": max_total_bytes,
            "max_file_bytes": max_file_bytes,
        },
        "selected_candidate_count": len(candidates),
        "included_file_count": len(records),
        "included_bytes": used_bytes,
        "skipped_binary_count": skipped_binary,
        "skipped_unreadable_count": skipped_unreadable,
        "files": records,
    }


def _leaf_component_roots(inventory: dict[str, object]) -> list[str]:
    values = inventory.get("_component_root_paths")
    if not isinstance(values, list):
        return []
    roots = sorted({str(item) for item in values if str(item).strip()})
    return [
        root
        for root in roots
        if not any(other != root and other.startswith(f"{root}/") for other in roots)
    ]


def _inventory_shard(
    inventory: dict[str, object],
    *,
    selected_paths: list[str],
    component_paths: list[str],
    index: int,
    count: int,
    label: str,
) -> dict[str, object]:
    selected = set(selected_paths)

    def selected_candidates(key: str) -> list[str]:
        values = inventory.get(key)
        if not isinstance(values, list):
            return []
        return [str(item) for item in values if str(item) in selected]

    component_values = inventory.get("component_roots")
    components = (
        [
            item
            for item in component_values
            if isinstance(item, dict) and str(item.get("path") or "") in component_paths
        ]
        if isinstance(component_values, list)
        else []
    )
    scope_values = inventory.get("scope_roots")
    scopes = (
        [
            item
            for item in scope_values
            if isinstance(item, dict)
            and any(
                _path_matches_prefix(path, str(item.get("path") or ""))
                for path in selected_paths
            )
        ]
        if isinstance(scope_values, list)
        else []
    )
    top_level_counts = Counter(
        path.split("/", 1)[0] if "/" in path else "(root)" for path in selected_paths
    )
    source_candidates = selected_candidates("source_candidates")
    sample_paths = selected_candidates("sample_paths")
    return {
        "root": inventory.get("root"),
        "branch": inventory.get("branch", ""),
        "commit": inventory.get("commit", ""),
        "source": inventory.get("source"),
        "file_count": len(selected_paths),
        "top_level_counts": dict(sorted(top_level_counts.items())),
        "documentation_candidates": selected_candidates("documentation_candidates"),
        "documentation_truncated": False,
        "manifest_candidates": selected_candidates("manifest_candidates"),
        "manifest_truncated": False,
        "source_candidates": source_candidates,
        "source_truncated": any(
            Path(path).suffix.lower() in INVENTORY_SOURCE_SUFFIXES
            and path not in source_candidates
            for path in selected_paths
        ),
        "component_roots": components,
        "scope_roots": scopes,
        "sample_paths": sample_paths,
        "sample_truncated": len(sample_paths) < len(selected_paths),
        "excluded_directory_names": inventory.get("excluded_directory_names", []),
        "complete_coverage_eligible": False,
        "complete_coverage_reason": "evidence 采用分片提取；完整性由确定性 merge 汇总",
        "shard": {
            "index": index,
            "count": count,
            "label": label,
            "scope_prefixes": component_paths,
        },
        "_all_paths": selected_paths,
        "_component_root_paths": component_paths,
        "_scope_root_paths": [
            str(item.get("path"))
            for item in scopes
            if isinstance(item, dict) and str(item.get("path") or "").strip()
        ],
    }


def build_inventory_shards(
    inventory: dict[str, object],
    *,
    components_per_shard: int = EVIDENCE_COMPONENTS_PER_SHARD,
) -> list[dict[str, object]]:
    raw_paths = inventory.get("_all_paths")
    component_roots = _leaf_component_roots(inventory)
    if (
        not isinstance(raw_paths, list)
        or not component_roots
        or components_per_shard <= 0
    ):
        return [inventory]

    all_paths = [str(item) for item in raw_paths]
    units: list[tuple[list[str], list[str], str]] = []
    for offset in range(0, len(component_roots), components_per_shard):
        roots = component_roots[offset : offset + components_per_shard]
        paths = [
            path
            for path in all_paths
            if any(_path_matches_prefix(path, root) for root in roots)
        ]
        if paths:
            units.append((paths, roots, f"components-{offset // components_per_shard + 1}"))

    component_owned = {
        path
        for paths, _, _ in units
        for path in paths
    }
    shared_paths = [path for path in all_paths if path not in component_owned]
    if shared_paths:
        units.append((shared_paths, [], "shared-root"))

    count = len(units)
    return [
        _inventory_shard(
            inventory,
            selected_paths=paths,
            component_paths=roots,
            index=index,
            count=count,
            label=label,
        )
        for index, (paths, roots, label) in enumerate(units, start=1)
    ]


def _ordered_unique_strings(values: list[object]) -> list[str]:
    return list(dict.fromkeys(str(item) for item in values if str(item).strip()))


def merge_evidence_json(
    values: list[str],
    *,
    inventory: dict[str, object] | None = None,
) -> str:
    if not values:
        raise UnderstandError("evidence merge 至少需要一个分片结果")
    payloads = [json.loads(value) for value in values]
    if len(payloads) == 1:
        return normalize_evidence_json(values[0], inventory=inventory)

    repository = dict(payloads[0]["repository"])
    repository["project_types"] = _ordered_unique_strings(
        [
            item
            for payload in payloads
            for item in payload["repository"].get("project_types", [])
        ]
    )
    repository["languages"] = _ordered_unique_strings(
        [
            item
            for payload in payloads
            for item in payload["repository"].get("languages", [])
        ]
    )

    document_sources: dict[str, dict[str, object]] = {}
    for payload in payloads:
        for source in payload["document_sources"]:
            path = str(source["path"])
            current = document_sources.setdefault(
                path,
                {
                    "path": path,
                    "purpose": str(source["purpose"]),
                    "claims_to_verify": [],
                },
            )
            current["claims_to_verify"] = _ordered_unique_strings(
                [*current["claims_to_verify"], *source["claims_to_verify"]]
            )

    coverage_rank = {"unread": 0, "partial": 1, "covered": 2}
    components: dict[str, dict[str, object]] = {}
    for payload in payloads:
        for component in payload["components"]:
            path = str(component["path"])
            current = components.setdefault(
                path,
                {
                    "name": str(component["name"]),
                    "path": path,
                    "kind": str(component["kind"]),
                    "entrypoints": [],
                    "evidence": [],
                    "coverage": "unread",
                },
            )
            current["entrypoints"] = _ordered_unique_strings(
                [*current["entrypoints"], *component["entrypoints"]]
            )
            current["evidence"] = _ordered_unique_strings(
                [*current["evidence"], *component["evidence"]]
            )
            if coverage_rank[str(component["coverage"])] > coverage_rank[str(current["coverage"])]:
                current["coverage"] = str(component["coverage"])

    capabilities: list[dict[str, object]] = []
    capability_keys: set[str] = set()
    for payload in payloads:
        for capability in payload["capabilities"]:
            key = json.dumps(
                [
                    capability.get("name"),
                    capability.get("entrypoints"),
                    capability.get("code_evidence"),
                ],
                ensure_ascii=False,
                sort_keys=True,
            )
            if key in capability_keys:
                continue
            capability_keys.add(key)
            item = dict(capability)
            item["id"] = f"CAP-{len(capabilities) + 1:03d}"
            capabilities.append(item)

    services: list[dict[str, object]] = []
    service_keys: set[tuple[str, str, str]] = set()
    for payload in payloads:
        for service in payload["services"]:
            key = (
                str(service["name"]),
                str(service["type"]),
                str(service["entrypoint"]),
            )
            if key in service_keys:
                continue
            service_keys.add(key)
            services.append(dict(service))

    usage = {
        key: _ordered_unique_strings(
            [
                item
                for payload in payloads
                for item in payload["usage"].get(key, [])
            ]
        )
        for key in sorted(USAGE_KEYS)
    }
    conflicts = _ordered_unique_strings(
        [
            item
            for payload in payloads
            for item in payload["document_code_conflicts"]
        ]
    )
    for field in ("root", "branch", "commit"):
        observed = _ordered_unique_strings(
            [payload["repository"].get(field, "") for payload in payloads]
        )
        if len(observed) > 1:
            conflicts.append(f"evidence 分片的 repository.{field} 不一致: {', '.join(observed)}")

    merged = {
        "schema_version": 1,
        "repository": repository,
        "document_sources": list(document_sources.values()),
        "components": list(components.values()),
        "capabilities": capabilities,
        "services": services,
        "usage": usage,
        "document_code_conflicts": conflicts,
        "coverage": {
            "covered_paths": _ordered_unique_strings(
                [
                    item
                    for payload in payloads
                    for item in payload["coverage"]["covered_paths"]
                ]
            ),
            "excluded_paths": _ordered_unique_strings(
                [
                    item
                    for payload in payloads
                    for item in payload["coverage"]["excluded_paths"]
                ]
            ),
            "unread_relevant_paths": _ordered_unique_strings(
                [
                    item
                    for payload in payloads
                    for item in payload["coverage"]["unread_relevant_paths"]
                ]
            ),
            "complete": False,
        },
        "open_questions": _ordered_unique_strings(
            [
                item
                for payload in payloads
                for item in payload["open_questions"]
            ]
        ),
    }
    return normalize_evidence_json(
        json.dumps(merged, ensure_ascii=False),
        inventory=inventory,
    )


def _require_keys(value: dict[str, object], keys: set[str], location: str) -> None:
    missing = sorted(keys - value.keys())
    if missing:
        raise UnderstandError(f"{location} 缺少字段: {', '.join(missing)}")


def _require_string(value: object, location: str) -> None:
    if not isinstance(value, str):
        raise UnderstandError(f"{location} 必须是 string")


def _require_string_list(value: object, location: str) -> None:
    if not isinstance(value, list):
        raise UnderstandError(f"{location} 必须是 JSON array")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise UnderstandError(f"{location}[{index}] 必须是 string")


def _clean_inventory_path(value: str, inventory: dict[str, object]) -> str:
    candidate = value.strip().split(" + ", 1)[0].strip()
    line_ref = re.fullmatch(r"(.+?):\d+(?::\d+)?(?:-\d+)?", candidate)
    if line_ref:
        candidate = line_ref.group(1).strip()
    root = Path(str(inventory.get("root") or "")).resolve()
    path = Path(candidate)
    if path.is_absolute():
        try:
            candidate = path.resolve().relative_to(root).as_posix()
        except ValueError as exc:
            raise UnderstandError(f"evidence 路径越出仓库: {value}") from exc
    normalized = Path(candidate).as_posix().removeprefix("./")
    if not normalized or normalized == ".":
        return "."
    if ".." in Path(normalized).parts:
        raise UnderstandError(f"evidence 路径包含越界片段: {value}")
    return normalized


def _inventory_has_path(
    value: str,
    inventory: dict[str, object],
    *,
    allow_prefix: bool,
) -> bool:
    raw_paths = inventory.get("_all_paths")
    if not isinstance(raw_paths, list):
        return True
    candidate = _clean_inventory_path(value, inventory)
    if candidate == ".":
        return True
    known = {str(item) for item in raw_paths}
    if candidate in known:
        return True
    if ":" in candidate:
        path_part = candidate.rsplit(":", 1)[0].strip()
        if path_part in known:
            return True
    return allow_prefix and any(path.startswith(f"{candidate}/") for path in known)


def _require_inventory_path(
    value: str,
    inventory: dict[str, object] | None,
    location: str,
    *,
    allow_prefix: bool = False,
) -> None:
    if inventory is None:
        return
    if not _inventory_has_path(value, inventory, allow_prefix=allow_prefix):
        raise UnderstandError(f"{location} 不在 deterministic inventory 中: {value}")


def _require_reference_paths(
    values: list[str],
    inventory: dict[str, object] | None,
    location: str,
) -> None:
    if inventory is None:
        return
    for index, value in enumerate(values):
        _require_inventory_path(
            value,
            inventory,
            f"{location}[{index}]",
            allow_prefix=False,
        )


def _component_root_is_represented(root: str, represented: list[str]) -> bool:
    return any(
        path == root or path.startswith(f"{root}/") or root.startswith(f"{path}/")
        for path in represented
        if path != "."
    )


def normalize_evidence_json(
    text: str,
    *,
    inventory: dict[str, object] | None = None,
) -> str:
    candidate = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", candidate, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise UnderstandError(f"evidence 输出不是合法 JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise UnderstandError("evidence 输出必须是 JSON object")
    missing = sorted(REQUIRED_EVIDENCE_KEYS - payload.keys())
    if missing:
        raise UnderstandError(f"evidence 输出缺少字段: {', '.join(missing)}")
    if payload.get("schema_version") != 1:
        raise UnderstandError("evidence 输出 schema_version 必须为 1")

    repository = payload.get("repository")
    if not isinstance(repository, dict):
        raise UnderstandError("evidence.repository 必须是 JSON object")
    _require_keys(repository, REPOSITORY_KEYS, "evidence.repository")
    for key in ("root", "branch", "commit"):
        _require_string(repository.get(key), f"evidence.repository.{key}")
    if not Path(repository["root"]).is_absolute():
        raise UnderstandError("evidence.repository.root 必须是 absolute path")
    if inventory is not None:
        expected_root = Path(str(inventory.get("root") or "")).resolve()
        if Path(repository["root"]).resolve() != expected_root:
            raise UnderstandError(
                f"evidence.repository.root 与目标仓库不一致: {repository['root']} != {expected_root}"
            )
        for field in ("branch", "commit"):
            if field in inventory and repository[field] != inventory[field]:
                raise UnderstandError(
                    f"evidence.repository.{field} 与 deterministic inventory 不一致: "
                    f"{repository[field]!r} != {inventory[field]!r}"
                )
    for key in ("project_types", "languages"):
        _require_string_list(repository.get(key), f"evidence.repository.{key}")

    for key in sorted(EVIDENCE_LIST_KEYS):
        if not isinstance(payload.get(key), list):
            raise UnderstandError(f"evidence.{key} 必须是 JSON array")

    for index, source in enumerate(payload["document_sources"]):
        location = f"evidence.document_sources[{index}]"
        if not isinstance(source, dict):
            raise UnderstandError(f"{location} 必须是 JSON object")
        _require_keys(source, DOCUMENT_SOURCE_KEYS, location)
        _require_string(source.get("path"), f"{location}.path")
        _require_inventory_path(source["path"], inventory, f"{location}.path")
        _require_string(source.get("purpose"), f"{location}.purpose")
        _require_string_list(source.get("claims_to_verify"), f"{location}.claims_to_verify")

    for index, component in enumerate(payload["components"]):
        location = f"evidence.components[{index}]"
        if not isinstance(component, dict):
            raise UnderstandError(f"{location} 必须是 JSON object")
        _require_keys(component, COMPONENT_KEYS, location)
        for key in ("name", "path", "kind"):
            _require_string(component.get(key), f"{location}.{key}")
        _require_inventory_path(
            component["path"],
            inventory,
            f"{location}.path",
            allow_prefix=True,
        )
        for key in ("entrypoints", "evidence"):
            _require_string_list(component.get(key), f"{location}.{key}")
        _require_reference_paths(component["evidence"], inventory, f"{location}.evidence")
        if component.get("coverage") not in COMPONENT_COVERAGE:
            raise UnderstandError(f"{location}.coverage 不合法")

    usage = payload.get("usage")
    if not isinstance(usage, dict):
        raise UnderstandError("evidence.usage 必须是 JSON object")
    for key in sorted(USAGE_KEYS):
        if usage.get(key) is None:
            usage[key] = []
        _require_string_list(usage.get(key), f"evidence.usage.{key}")

    coverage = payload.get("coverage")
    if not isinstance(coverage, dict):
        raise UnderstandError("evidence.coverage 必须是 JSON object")
    for key in sorted(COVERAGE_LIST_KEYS):
        _require_string_list(coverage.get(key), f"evidence.coverage.{key}")
    if inventory is not None:
        valid_unread_paths: list[str] = []
        invalid_unread_count = 0
        for value in coverage["unread_relevant_paths"]:
            try:
                path_exists = _inventory_has_path(
                    value,
                    inventory,
                    allow_prefix=True,
                )
            except UnderstandError:
                path_exists = False
            if path_exists:
                valid_unread_paths.append(value)
            else:
                invalid_unread_count += 1
        if invalid_unread_count:
            coverage["unread_relevant_paths"] = valid_unread_paths
            payload["open_questions"].append(
                f"{invalid_unread_count} 个模型建议路径不在 deterministic inventory 中，"
                "已忽略；相关声明需以当前仓库事实重新确认。"
            )
    if not isinstance(coverage.get("complete"), bool):
        raise UnderstandError("evidence.coverage.complete 必须是 boolean")
    for key in ("covered_paths", "unread_relevant_paths"):
        for index, value in enumerate(coverage[key]):
            _require_inventory_path(
                value,
                inventory,
                f"evidence.coverage.{key}[{index}]",
                allow_prefix=True,
            )
    if inventory is not None:
        for value in coverage["excluded_paths"]:
            _clean_inventory_path(value, inventory)

    invalid_usage_ref_count = 0
    for index, capability in enumerate(payload["capabilities"]):
        location = f"evidence.capabilities[{index}]"
        if not isinstance(capability, dict):
            raise UnderstandError(f"{location} 必须是 JSON object")
        _require_keys(capability, CAPABILITY_KEYS, location)
        for key in ("id", "name", "audience", "description"):
            _require_string(capability.get(key), f"{location}.{key}")
        if capability.get("status") not in CAPABILITY_STATUSES:
            raise UnderstandError(f"{location}.status 不合法")
        for key in sorted(CAPABILITY_LIST_KEYS):
            _require_string_list(capability.get(key), f"{location}.{key}")
        for key in ("document_evidence", "code_evidence", "test_evidence"):
            _require_reference_paths(capability[key], inventory, f"{location}.{key}")
        if inventory is not None:
            valid_usage_refs: list[str] = []
            for value in capability["usage_refs"]:
                try:
                    path_exists = _inventory_has_path(
                        value,
                        inventory,
                        allow_prefix=False,
                    )
                except UnderstandError:
                    path_exists = False
                if path_exists:
                    valid_usage_refs.append(value)
                else:
                    invalid_usage_ref_count += 1
            capability["usage_refs"] = valid_usage_refs
    if invalid_usage_ref_count:
        payload["open_questions"].append(
            f"{invalid_usage_ref_count} 个 usage_refs 不是 deterministic inventory 路径，"
            "已忽略；使用命令需重新关联仓库内 provenance。"
        )

    for index, service in enumerate(payload["services"]):
        location = f"evidence.services[{index}]"
        if not isinstance(service, dict):
            raise UnderstandError(f"{location} 必须是 JSON object")
        _require_keys(service, SERVICE_KEYS, location)
        for key in ("name", "entrypoint"):
            _require_string(service.get(key), f"{location}.{key}")
        if service.get("type") not in SERVICE_TYPES:
            raise UnderstandError(f"{location}.type 不合法")
        for key in ("interfaces", "evidence"):
            _require_string_list(service.get(key), f"{location}.{key}")
        _require_reference_paths(service["evidence"], inventory, f"{location}.evidence")

    for key in ("document_code_conflicts", "open_questions"):
        _require_string_list(payload.get(key), f"evidence.{key}")

    if coverage["complete"]:
        if coverage["unread_relevant_paths"]:
            raise UnderstandError("evidence.coverage.complete=true 时 unread_relevant_paths 必须为空")
        if any(component["coverage"] != "covered" for component in payload["components"]):
            raise UnderstandError("evidence.coverage.complete=true 时所有 component coverage 必须为 covered")
        if inventory is not None and inventory.get("complete_coverage_eligible") is False:
            reason = str(inventory.get("complete_coverage_reason") or "超过单次完整覆盖阈值")
            raise UnderstandError(
                "evidence.coverage.complete=true 但 deterministic inventory 不允许完整声明: "
                + reason
            )
        if inventory is not None:
            component_paths = [
                _clean_inventory_path(str(component["path"]), inventory)
                for component in payload["components"]
            ]
            represented = list(component_paths)
            represented.extend(
                _clean_inventory_path(str(source["path"]), inventory)
                for source in payload["document_sources"]
            )
            for component in payload["components"]:
                represented.extend(
                    _clean_inventory_path(value, inventory)
                    for value in component["evidence"]
                )
            for capability in payload["capabilities"]:
                for key in ("document_evidence", "code_evidence", "test_evidence", "usage_refs"):
                    represented.extend(
                        _clean_inventory_path(value, inventory)
                        for value in capability[key]
                    )
            for service in payload["services"]:
                represented.extend(
                    _clean_inventory_path(value, inventory)
                    for value in service["evidence"]
                )
            for value in coverage["covered_paths"]:
                represented.append(_clean_inventory_path(value, inventory))
            component_roots = inventory.get("_component_root_paths", [])
            missing_component_roots = [
                str(root)
                for root in component_roots
                if not _component_root_is_represented(str(root), component_paths)
            ] if isinstance(component_roots, list) else []
            if missing_component_roots:
                raise UnderstandError(
                    "evidence.coverage.complete=true 但未覆盖 component roots: "
                    + ", ".join(missing_component_roots)
                )
            scope_roots = inventory.get("_scope_root_paths", [])
            missing_scope_roots = [
                str(root)
                for root in scope_roots
                if not _component_root_is_represented(str(root), represented)
            ] if isinstance(scope_roots, list) else []
            if missing_scope_roots:
                raise UnderstandError(
                    "evidence.coverage.complete=true 但未对账 scope roots: "
                    + ", ".join(missing_scope_roots)
                )
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _report_reference_forms(reference: str, root: Path) -> set[str]:
    value = str(reference or "").strip().strip("<>")
    if not value:
        return set()
    forms = {value}
    path_part = value
    suffix = ""
    match = re.match(r"^(.*?)(:[0-9]+(?:-[0-9]+)?|:[A-Za-z_][A-Za-z0-9_.-]*)$", value)
    if match:
        path_part, suffix = match.groups()
    path = Path(path_part)
    if not path.is_absolute() and ".." not in path.parts:
        forms.add(str((root / path).resolve(strict=False)) + suffix)
    return forms


def _validate_report_evidence(candidate: str, evidence: str) -> None:
    try:
        payload = json.loads(evidence)
    except json.JSONDecodeError as exc:
        raise UnderstandError("report evidence 不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise UnderstandError("report evidence 必须是 JSON object")
    root = _report_target_root(evidence)
    allowed_forms: set[str] = set()
    capabilities = payload.get("capabilities")
    capability_rows = capabilities if isinstance(capabilities, list) else []
    for collection, fields in (
        (payload.get("components"), ("path", "entrypoints", "evidence")),
        (capability_rows, ("entrypoints", "code_evidence", "test_evidence", "usage_refs")),
        (payload.get("services"), ("entrypoint", "interfaces", "evidence")),
    ):
        if not isinstance(collection, list):
            continue
        for item in collection:
            if not isinstance(item, dict):
                continue
            for field in fields:
                raw = item.get(field)
                values = raw if isinstance(raw, list) else [raw]
                for value in values:
                    if isinstance(value, str):
                        allowed_forms.update(_report_reference_forms(value, root))

    section_matches = [
        re.search(rf"(?m)^##\s+{re.escape(title)}\s*$", candidate)
        for title in REPORT_SECTION_TITLES
    ]
    implementation_start = section_matches[1]
    implementation_end = section_matches[2]
    index_start = section_matches[8]
    assert implementation_start is not None
    assert implementation_end is not None
    assert index_start is not None
    implementation_text = candidate[implementation_start.end() : implementation_end.start()]
    index_text = candidate[index_start.end() :]
    evidence_sections = implementation_text + "\n" + index_text

    for capability in capability_rows:
        if not isinstance(capability, dict):
            continue
        code_evidence = capability.get("code_evidence")
        references = [
            value
            for value in (code_evidence if isinstance(code_evidence, list) else [])
            if isinstance(value, str) and value.strip()
        ]
        if not references:
            continue
        name = str(capability.get("name") or "").strip()
        if name and name not in implementation_text:
            raise UnderstandError(f"report 主要功能章节缺少能力: {name}")
        if not any(
            form in evidence_sections
            for reference in references
            for form in _report_reference_forms(reference, root)
        ):
            raise UnderstandError(
                f"report 缺少能力 {name or '(未命名)'} 的已校验实现文件"
            )

    for raw_target in re.findall(r"\]\(([^)]+)\)", candidate):
        target = raw_target.strip().strip("<>")
        if target.startswith(("#", "http://", "https://", "mailto:")):
            continue
        if target not in allowed_forms:
            raise UnderstandError(f"report 引用了 evidence 外路径: {target}")


def normalize_report(text: str, *, evidence: str | None = None) -> str:
    candidate = text.strip()
    if re.fullmatch(
        r"```(?:markdown|md)?\s*.*?\s*```",
        candidate,
        flags=re.DOTALL | re.IGNORECASE,
    ):
        raise UnderstandError("report 输出不能整体包在 Markdown code fence 中")

    matches: list[re.Match[str]] = []
    for title in REPORT_SECTION_TITLES:
        match = re.search(rf"(?m)^##\s+{re.escape(title)}\s*$", candidate)
        if match is None:
            raise UnderstandError(f"report 输出缺少二级标题: {title}")
        matches.append(match)
    positions = [match.start() for match in matches]
    if positions != sorted(positions):
        raise UnderstandError("report 输出章节顺序不符合契约")
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(candidate)
        if not candidate[match.end() : end].strip():
            raise UnderstandError(f"report 输出章节为空: {REPORT_SECTION_TITLES[index]}")
    if evidence is not None:
        _validate_report_evidence(candidate, evidence)
    return candidate


def emit_progress(
    run_id: str,
    stage: str,
    state: str,
    *,
    executor: str = "",
    attempt: str = "",
    detail: str = "",
) -> None:
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "stage": stage,
        "state": state,
    }
    if executor:
        payload["executor"] = executor
    if attempt:
        payload["attempt"] = attempt
    if detail:
        payload["detail"] = detail
    print(
        "WB_REPO_PROGRESS "
        + json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        file=sys.stderr,
        flush=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Extract and validate repository evidence, then synthesize a report through host continuation"
    )
    parser.add_argument("--print-prompts", action="store_true", help="print both prompts without model calls")
    parser.add_argument("--print-config", action="store_true", help="print local limits and host stages")
    parser.add_argument(
        "--run-id",
        default=os.environ.get("WB_REPO_PARENT_RUN_ID", ""),
        help="shared workflow correlation id for progress events",
    )
    parser.add_argument("--host-result-file", action="append")
    parser.add_argument("--content-digest", action="append")
    parser.add_argument("--host-stage-instance", action="append")
    parser.add_argument(
        "--host-executor",
        action="append",
        choices=("host", "subagent", "headless"),
    )
    parser.add_argument(
        "--host-fallback-reason",
        action="append",
        choices=("none", "subagent_unavailable_before_start"),
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    run_id = str(args.run_id or f"understand-{uuid.uuid4().hex[:12]}").strip()

    try:
        if not RUN_ID_RE.fullmatch(run_id):
            raise UnderstandError("run-id 只能包含字母、数字、点、下划线、冒号和连字符")
        config = load_config(DEFAULT_CONFIG)
        if args.print_config:
            payload = config.as_dict()
            payload["execution"] = {
                "evidence": {"stage": EVIDENCE_EXECUTION_STAGE, "execution_policy": "portable"},
                "report": {"stage": REPORT_EXECUTION_STAGE, "execution_policy": "portable"},
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        prompt_dir = DEFAULT_PROMPT_DIR
        user_task = sys.stdin.read().strip() or "完整理解当前项目实现的功能、服务和使用方式。"
        emit_progress(run_id, "inventory", "started")
        inventory = build_repository_inventory(
            Path.cwd(),
            complete_max_files=config.complete_max_files,
            complete_max_component_roots=config.complete_max_component_roots,
        )
        emit_progress(
            run_id,
            "inventory",
            "completed",
            detail=(
                f"files={inventory.get('file_count', 'unknown')},"
                f"component_roots={len(inventory.get('component_roots', []))},"
                f"complete_eligible={str(inventory.get('complete_coverage_eligible', 'unknown')).lower()}"
            ),
        )
        inventory_shards = build_inventory_shards(inventory)

        if args.print_prompts:
            for index, shard in enumerate(inventory_shards, start=1):
                print(f"===== EVIDENCE PROMPT {index}/{len(inventory_shards)} =====")
                print(build_evidence_prompt(prompt_dir, user_task, shard))
            print("===== REPORT PROMPT =====")
            print(
                build_report_prompt(
                    prompt_dir,
                    user_task,
                    "<EVIDENCE_PACK_JSON>",
                    target_root=str(inventory["root"]),
                )
            )
            return 0

        host_results = _host_result_map(args)
        evidence_parts = []
        for index, shard in enumerate(inventory_shards, start=1):
            evidence_prompt = build_evidence_prompt(prompt_dir, user_task, shard)
            instance_id = f"evidence-{index}-of-{len(inventory_shards)}"
            evidence_parts.append(
                normalize_evidence_json(
                    _host_stage_output(
                        stage=EVIDENCE_EXECUTION_STAGE,
                        instance_id=instance_id,
                        prompt=evidence_prompt,
                        results=host_results,
                    ),
                    inventory=inventory,
                )
            )
        emit_progress(
            run_id,
            "evidence-merge",
            "started",
            detail=f"shards={len(evidence_parts)}",
        )
        evidence = merge_evidence_json(evidence_parts, inventory=inventory)
        emit_progress(
            run_id,
            "evidence-merge",
            "completed",
            detail=f"shards={len(evidence_parts)}",
        )
        emit_progress(run_id, "report-projection", "started")
        report_evidence = project_evidence_for_report(evidence)
        emit_progress(
            run_id,
            "report-projection",
            "completed",
            detail=f"chars={len(report_evidence)}",
        )
        report_prompt = build_report_prompt(
            prompt_dir,
            user_task,
            report_evidence,
            target_root=str(inventory["root"]),
        )
        report = normalize_report(
            _host_stage_output(
                stage=REPORT_EXECUTION_STAGE,
                instance_id="report",
                prompt=report_prompt,
                results=host_results,
            ),
            evidence=report_evidence,
        )
        emit_progress(
            run_id,
            "report",
            "completed",
            executor="portable_host",
            detail="execution_policy=portable",
        )
        emit_progress(
            run_id,
            "workflow",
            "completed",
            detail=(
                f"model_stage_instances={len(evidence_parts) + 1},"
                "report_execution_policy=portable"
            ),
        )
        print(report)
        return 0
    except UnderstandSubagentStageRequired as exc:
        emit_progress(run_id, "workflow", "waiting", detail=str(exc))
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "execution_required",
                    "run_id": run_id,
                    "execution_request": exc.request,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 3
    except UnderstandError as exc:
        emit_progress(run_id, "workflow", "failed", detail=str(exc))
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
