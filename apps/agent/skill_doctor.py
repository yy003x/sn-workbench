#!/usr/bin/env python3
"""Skill Doctor:项目本地 skill 的自检与自我进化体检工具。

子命令:
  lint     检查死链、脚本依赖存在性、适用的本地结构约定、short-description 规范。
  overlap  审计各 skill description 触发词重叠,暴露路由歧义与低区分度。
  graph    输出 skill 之间引用图谱与 references 孤儿文件。
  report   聚合 lint/overlap/graph + usage 信号,产出一份 skill 健康报告。

设计:
  - lint 分 ERROR / WARN 两级。ERROR(死链、脚本缺失、写入契约错误)阻断;
    WARN(推荐段缺失、short-description 缺失、命名质量)只报告。
  - Public Skill 正文遵循 Agent Skills 自由 Markdown，不提示固定章节；Project Skill 的本地结构检查
    识别等价标题,并只在对应目录真实存在时提示引用路由或脚本依赖。
  - 解析风格对齐 apps.agent.skill_index,不引入额外依赖。
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
import json
import re
import runpy
import sys
from dataclasses import dataclass
from pathlib import Path
from apps.agent import skill_control_plane, skill_scope, skill_index
from apps.workspace import skill_access
from apps.workspace.paths import WB_ROOT
from typing import Any, Iterable

ROOT = WB_ROOT
SKILLS_DIR = ROOT / "skills"

FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.S)
SECTION_RE = re.compile(r"^##\s+(.+?)\s*$", re.M)

# 强引用:本地 references/workflows 文档,或跨 skill 文档。这些必须存在。
DOC_REF_RE = re.compile(
    r"((?:(?:public|workbench)/[\w-]+/|[\w-]+/skills/[\w-]+/|skills/[\w-]+/[\w-]+/|(?:\.\./)+[\w-]+/))?"
    r"(references|workflows)/([\w./-]+?)\.(md|json)"
)
# 跨 skill SKILL.md 引用。
SKILL_FILE_RE = re.compile(
    r"(?:(?:public|workbench)/[\w-]+|[\w-]+/skills/[\w-]+|skills/[\w-]+/[\w-]+)/SKILL\.md"
)
# 脚本引用:skill-local 或根 scripts 下的 .py/.sh。
SCRIPT_REF_RE = re.compile(
    r"((?:(?:public|workbench)/[\w-]+/scripts|[\w-]+/skills/[\w-]+/scripts|skills/[\w-]+/[\w-]+/scripts|scripts)/"
    r"[\w-]+\.(?:py|sh))"
)
# 统一入口(如 .bin/agent_python lark-runtime)。路径形态覆盖平台 app
# apps/<id>/cmd/... 与项目代码包 <project>/apps/<domain>/cmd/...。
APP_ENTRYPOINT_RE = re.compile(r"((?:[\w-]+/)?apps/[\w-]+/cmd/[\w.-]+)")
# 反引号包裹的 token,用于跨 skill 名称引用(如 转 `sn-finalize`)。
BACKTICK_RE = re.compile(r"`([^`]+)`")
# 否定语境:反引号 skill 名前出现这些词时不算引用边(如 "不要用于 `X`")。
NEGATION_RE = re.compile(r"(不要|不得|不应|不能|不用|勿|Do not|Don't|never|不)")
# 连续中文片段,用于补充中文 bigram 触发词(overlap)。
CJK_RUN_RE = re.compile(r"[一-鿿]{2,}")

# 含占位符的路径不做存在性检查。
PLACEHOLDER_RE = re.compile(r"[<>*]|\.\.\.|YYYY|MM-DD")

# Project Skill 推荐(非强制)的结构段落,缺失只 WARN。Public Skill 不使用固定章节模板。
RECOMMENDED_SECTIONS: dict[str, tuple[str, ...]] = {
    "引用路由": ("引用路由", "规则事实源", "引用", "参考资料"),
    "脚本依赖": ("脚本依赖",),
    "安全边界": ("安全边界", "边界", "Feishu 写入门禁", "Git 边界", "写入门禁"),
    "验证": ("验证",),
    "完成标准": ("完成标准", "完成信号"),
}

OVERVIEW_SECTIONS = ("概览", "用途", "触发条件", "何时使用")
VALID_CATEGORIES = {"public", "workbench"}
PROJECT_CATEGORIES = VALID_CATEGORIES - {"public", "workbench"}
NON_SKILL_DIR_PREFIXES = (".", "_")
MAX_NAME_LENGTH = 64
MIN_NAME_PARTS = 2
MAX_NAME_PARTS = 3
LOW_DISTINCTIVENESS_NAME_TOKENS = {
    "flow",
    "helper",
    "manager",
    "methodology",
    "misc",
    "processing",
    "tool",
    "utils",
    "workflow",
}
APPROVED_GENERIC_NAMES = set()
@dataclass
class SkillInfo:
    name: str
    dir: Path
    skill_file: Path
    description: str
    short_description: str | None
    category: str | None
    sections: list[str]
    body: str
    has_scripts_dir: bool
    has_reference_docs_dir: bool
    scope: str | None = None


@dataclass
class Finding:
    skill: str
    level: str  # ERROR | WARN
    code: str
    message: str


# ---------------------------------------------------------------------------
# 解析层
# ---------------------------------------------------------------------------

def _load_yaml(raw: str) -> dict[str, Any]:
    try:
        import yaml  # type: ignore

        value = yaml.safe_load(raw) or {}
        return value if isinstance(value, dict) else {}
    except Exception:
        parsed: dict[str, Any] = {}
        current_parent: str | None = None
        for line in raw.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith((" ", "\t")) and line.rstrip().endswith(":"):
                current_parent = line.strip()[:-1]
                parsed.setdefault(current_parent, {})
                continue
            stripped = line.strip()
            if ":" not in stripped:
                continue
            key, value = stripped.split(":", 1)
            cleaned = value.strip().strip('"').strip("'")
            if current_parent and line.startswith((" ", "\t")):
                parent = parsed.setdefault(current_parent, {})
                if isinstance(parent, dict):
                    parent[key.strip()] = cleaned
                    continue
            parsed[key.strip()] = cleaned
            current_parent = None
        return parsed


def _short_description(meta: dict[str, Any]) -> str | None:
    extra = meta.get("metadata")
    if isinstance(extra, dict):
        for key in ("short-description", "short_description"):
            value = extra.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def _category(meta: dict[str, Any]) -> str | None:
    extra = meta.get("metadata")
    raw = extra.get("category") if isinstance(extra, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw.strip().lower()


def load_skills(skills_dir: Path | None = None) -> list[SkillInfo]:
    skills: list[SkillInfo] = []
    scopes: dict[Path, str] = {}
    if skills_dir is None:
        try:
            identities = skill_scope.load_identities()
            source_dirs = [identity.source for identity in identities.values() if identity.source.is_dir()]
            scopes = {identity.source.resolve(): identity.scope for identity in identities.values()}
        except skill_scope.SkillScopeError:
            source_dirs = []
    else:
        if not skills_dir.exists():
            return skills
        source_dirs = _iter_skill_dirs(skills_dir)
    for skill_dir in sorted(source_dirs):
        skill_file = skill_dir / "SKILL.md"
        text = skill_file.read_text(encoding="utf-8")
        match = FRONTMATTER_RE.match(text)
        meta = _load_yaml(match.group(1)) if match else {}
        body = text[match.end():] if match else text
        category = _category(meta)
        skills.append(
            SkillInfo(
                name=str(meta.get("name") or skill_dir.name),
                dir=skill_dir,
                skill_file=skill_file,
                description=str(meta.get("description") or ""),
                short_description=_short_description(meta),
                category=category,
                sections=SECTION_RE.findall(text),
                body=body,
                has_scripts_dir=(skill_dir / "scripts").is_dir(),
                has_reference_docs_dir=any((skill_dir / name).is_dir() for name in ("references", "workflows")),
                scope=scopes.get(skill_dir.resolve(), "project" if category in PROJECT_CATEGORIES else category),
            )
        )
    return skills


def _iter_skill_dirs(skills_dir: Path) -> list[Path]:
    result: list[Path] = []
    for entry in sorted(p for p in skills_dir.iterdir() if p.is_dir() and not p.name.startswith(NON_SKILL_DIR_PREFIXES)):
        if (entry / "SKILL.md").exists():
            result.append(entry)
            continue
        if entry.name in PROJECT_CATEGORIES:
            result.extend(
                sorted(
                    p for p in entry.iterdir()
                    if p.is_dir() and not p.name.startswith(NON_SKILL_DIR_PREFIXES) and (p / "SKILL.md").exists()
                )
            )
    return result


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _expected_category(name: str) -> str | None:
    if name.startswith("sn-"):
        return "workbench"
    if name.startswith("wb-"):
        return "public"
    return None


AGGREGATE_ENTRY_MARKERS = (
    "统一入口",
    "聚合入口",
    "manager 域",
    "unified entry",
    "aggregate entry",
)


def _declares_aggregate_entry(skill: SkillInfo) -> bool:
    """单段名是否在 description 中声明为有意的聚合入口。

    name-part-count 的告警语义是"必要消歧请在 description 中说明"；
    对已经声明聚合职责的 skill，单段名视为有意收敛，不再告警。
    """

    text = f"{skill.description} {skill.short_description or ''}".lower()
    return any(marker in text for marker in AGGREGATE_ENTRY_MARKERS)


def _name_quality_findings(skill: SkillInfo) -> list[Finding]:
    findings: list[Finding] = []
    name = skill.name
    parts = name.split("-")
    if len(name) > MAX_NAME_LENGTH:
        findings.append(
            Finding(
                name,
                "WARN",
                "name-length",
                f"name 长度 {len(name)},建议不超过 {MAX_NAME_LENGTH};过长名称会降低路由召回质量",
            )
        )
    if (
        len(parts) < MIN_NAME_PARTS or len(parts) > MAX_NAME_PARTS
    ) and not (
        len(parts) == 1 and _declares_aggregate_entry(skill)
    ):
        findings.append(
            Finding(
                name,
                "WARN",
                "name-part-count",
                f"name 分段数 {len(parts)},默认建议 {MIN_NAME_PARTS}-{MAX_NAME_PARTS} 段;必要消歧请在 description 中说明",
            )
        )
    generic = sorted(LOW_DISTINCTIVENESS_NAME_TOKENS & set(parts))
    if generic and name not in APPROVED_GENERIC_NAMES:
        findings.append(
            Finding(
                name,
                "WARN",
                "name-generic-token",
                f"name 包含低区分度词: {', '.join(generic)};优先使用更短的动作对象命名",
            )
        )
    return findings


def _run_journal_findings(skill: SkillInfo) -> list[Finding]:
    try:
        policy = skill_access.policy_or_none(skill.name)
    except skill_access.SkillAccessError as exc:
        return [
            Finding(
                skill.name,
                "ERROR",
                "skill-access-invalid",
                f"configs/skills.yaml 无法读取: {exc}",
            )
        ]
    if policy is None:
        return []
    findings: list[Finding] = []
    for operation in policy.operations.values():
        if skill_access.RUN_JOURNAL_KEY not in operation.write_path:
            findings.append(
                Finding(
                    skill.name,
                    "ERROR",
                    "run-journal-target-missing",
                    f"configs/skills.yaml 中 {skill.name} "
                    "缺少 data.process.run_journal",
                )
            )
    return findings


def _structure_findings(skill: SkillInfo) -> list[Finding]:
    """Return repository-local section hints without constraining Public Skills."""

    if (skill.scope or skill.category) in {"public", "workbench"}:
        return []
    findings: list[Finding] = []
    if not any(section in skill.sections for section in OVERVIEW_SECTIONS):
        findings.append(
            Finding(
                skill.name,
                "WARN",
                "missing-overview",
                "缺少 ## 概览 / ## 用途 / ## 触发条件 段",
            )
        )
    for canonical, aliases in RECOMMENDED_SECTIONS.items():
        if canonical == "引用路由" and not skill.has_reference_docs_dir:
            continue
        if canonical == "脚本依赖" and not skill.has_scripts_dir:
            continue
        if not any(alias in skill.sections for alias in aliases):
            findings.append(
                Finding(
                    skill.name,
                    "WARN",
                    "missing-section",
                    f"建议补充结构段: {canonical}",
                )
            )
    return findings


# ---------------------------------------------------------------------------
# 引用提取
# ---------------------------------------------------------------------------

def extract_doc_refs(skill: SkillInfo) -> list[tuple[str, Path]]:
    """返回 (raw, resolved_path) 列表:本地或跨 skill 的 references/workflows 文档。"""
    refs: list[tuple[str, Path]] = []
    for m in DOC_REF_RE.finditer(skill.body):
        raw = m.group(0)
        if PLACEHOLDER_RE.search(raw):
            continue
        if raw.startswith("../"):
            resolved = (skill.dir / raw).resolve()
        elif m.group(1):  # 带 Public/Workbench/Project Source 前缀 -> 相对 ROOT
            resolved = ROOT / raw
        else:  # 本地引用 -> 相对 skill 目录
            resolved = skill.dir / raw
        refs.append((raw, resolved))
    return refs


def extract_skill_file_refs(skill: SkillInfo) -> list[tuple[str, Path]]:
    refs: list[tuple[str, Path]] = []
    for m in SKILL_FILE_RE.finditer(skill.body):
        raw = m.group(0)
        if PLACEHOLDER_RE.search(raw):
            continue
        refs.append((raw, ROOT / raw))
    return refs


def extract_script_refs(skill: SkillInfo) -> list[tuple[str, list[Path]]]:
    """返回 (raw, candidate_paths)。简写 ``scripts/x.py`` 在 SKILL.md 内可能指
    skill-local 或根 scripts,两个候选任一存在即视为有效。"""
    refs: list[tuple[str, list[Path]]] = []
    for m in SCRIPT_REF_RE.finditer(skill.body):
        raw = m.group(1)
        prefix = skill.body[max(0, m.start() - 120) : m.start()]
        if PLACEHOLDER_RE.search(raw) or re.search(r"<[^>\n]+>/\s*$", prefix):
            continue
        if not raw.startswith("scripts/"):
            refs.append((raw, [ROOT / raw]))
        else:  # 简写 scripts/x.py -> 优先 skill-local,回退根 scripts
            refs.append((raw, [skill.dir / raw, ROOT / raw]))
    for m in APP_ENTRYPOINT_RE.finditer(skill.body):
        raw = m.group(1)
        if PLACEHOLDER_RE.search(raw):
            continue
        refs.append((raw, [ROOT / raw]))
    return refs


def extract_skill_name_refs(skill: SkillInfo, known: set[str]) -> set[str]:
    """正文反引号内提到的其它 skill 名,作为路由/引用边。跳过否定语境(如
    "不要用于 `X`"),避免把排除边界误算成引用边。"""
    found: set[str] = set()
    for m in BACKTICK_RE.finditer(skill.body):
        token = m.group(1).strip()
        if token not in known or token == skill.name:
            continue
        prefix = skill.body[max(0, m.start() - 8):m.start()]
        if NEGATION_RE.search(prefix):
            continue
        found.add(token)
    return found


# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _source_validator():
    path = WB_ROOT / "skills/internal/sn-create-skill/scripts/validate_skill.py"
    return runpy.run_path(str(path))["validate"]


def source_profiles(skills: list[SkillInfo]) -> list[dict[str, Any]]:
    """Static Source assurance and applicable host checks are separate evidence."""
    from apps.agent.validation_selector import load_policy, select_files
    policy = load_policy(ROOT)
    rows: list[dict[str, Any]] = []
    for skill in skills:
        required = "portable" if (skill.scope or skill.category) == "public" else "compatible"
        row = _source_validator()(skill.dir, required_profile=required)
        row["scope"] = skill.scope or skill.category
        row["source"] = _rel(skill.dir)
        row["runtime_evidence"] = {
            "status": "not_run",
            "skill_local_tests": [_rel(path) for path in sorted((skill.dir / "tests").glob("test_*.py"))],
            "selector_checks": list(select_files([skill.skill_file], policy=policy).checks)
                if skill.skill_file.is_relative_to(ROOT) else [],
        }
        rows.append(row)
    return rows


def lint(skills: list[SkillInfo]) -> list[Finding]:
    findings: list[Finding] = []
    try:
        control_plane = skill_control_plane.load_control_plane()
        for issue in skill_control_plane.check_generated(control_plane):
            findings.append(Finding("control-plane", "ERROR", "generated-drift", issue))
        identities = skill_scope.identities_from_payload(control_plane)
        for issue in skill_scope.validate_identities(identities):
            findings.append(
                Finding(
                    issue.skill or "control-plane",
                    "ERROR",
                    issue.code,
                    issue.message,
                )
            )
    except skill_control_plane.SkillControlPlaneError as exc:
        findings.append(Finding("control-plane", "ERROR", "invalid-control-plane", str(exc)))
    except skill_scope.SkillScopeError as exc:
        findings.append(Finding("control-plane", "ERROR", "invalid-scope", str(exc)))
    for row in source_profiles(skills):
        for issue in row["findings"]:
            findings.append(Finding(row["skill"], "ERROR", issue["code"], f'{issue["path"]}: {issue["message"]}'))
        for issue in row["warnings"]:
            findings.append(Finding(row["skill"], "WARN", issue["code"], f'{issue["profile"]}: {issue["path"]}: {issue["message"]}'))
    for skill in skills:
        findings.extend(_name_quality_findings(skill))
        findings.extend(_run_journal_findings(skill))
        findings.extend(_structure_findings(skill))

        if not skill.category:
            findings.append(Finding(skill.name, "ERROR", "category-missing", "缺少 metadata.category"))
        elif skill.category not in VALID_CATEGORIES:
            findings.append(
                Finding(
                    skill.name,
                    "ERROR",
                    "category-invalid",
                    f"metadata.category 非法: {skill.category!r}",
                )
            )
        else:
            expected = _expected_category(skill.name)
            if expected and skill.category != expected:
                findings.append(
                    Finding(
                        skill.name,
                        "WARN",
                        "category-prefix-mismatch",
                        f"命名前缀建议归类为 {expected!r},当前为 {skill.category!r}",
                    )
                )

        # 死链:文档引用
        seen: set[str] = set()
        for raw, path in extract_doc_refs(skill) + extract_skill_file_refs(skill):
            if raw in seen:
                continue
            seen.add(raw)
            if not path.exists():
                findings.append(Finding(skill.name, "ERROR", "dead-doc-ref", f"引用的文档不存在: {raw} -> {_rel(path)}"))

        # 死链:脚本引用(任一候选存在即有效)
        for raw, candidates in extract_script_refs(skill):
            if raw in seen:
                continue
            seen.add(raw)
            if not any(p.exists() for p in candidates):
                findings.append(Finding(skill.name, "ERROR", "dead-script-ref", f"引用的脚本不存在: {raw}"))

        # short-description 只检查是否存在；长短和可读性由语义 review 判断，
        # 不用字符阈值驱动填充或压缩。
        sd = skill.short_description
        if not sd:
            findings.append(Finding(skill.name, "WARN", "short-desc-missing", "缺少 metadata.short-description"))
    return findings


# ---------------------------------------------------------------------------
# overlap
# ---------------------------------------------------------------------------

_STOPWORDS = {
    "the", "and", "for", "use", "when", "needs", "need", "not", "into", "with", "this",
    "that", "from", "such", "does", "codex", "skill", "tasks", "task", "local", "user",
    "asked", "ask", "are", "any", "after", "only", "其它", "其他", "进行", "用于", "处理",
    "do", "or", "to", "of", "a", "an", "is", "as", "on", "in", "by", "be", "it", "lark",
    "feishu", "workbench", "agent", "files", "file", "data", "review", "create", "run",
}

TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z-]{2,}")
# 中文结构性 bigram 停用,避免 overlap 噪音。
_CJK_STOP_BIGRAMS = {"流程", "入口", "处理", "任务", "默认", "本地", "刷新", "完整", "以及", "或者", "用于", "并刷"}


def _tokens(text: str) -> set[str]:
    toks = {t.lower() for t in TOKEN_RE.findall(text) if t.lower() not in _STOPWORDS}
    for run in CJK_RUN_RE.findall(text):
        for i in range(len(run) - 1):
            bigram = run[i:i + 2]
            if bigram not in _CJK_STOP_BIGRAMS:
                toks.add(bigram)
    return toks


def _skill_text(s: SkillInfo) -> str:
    metadata = skill_index.read_routing_metadata(s.dir)
    if metadata["positive_triggers"]:
        return " ".join(metadata["positive_triggers"])
    return f"{s.description} {s.short_description or ''}"


def overlap(skills: list[SkillInfo], threshold: int) -> list[dict[str, Any]]:
    token_map = {s.name: _tokens(_skill_text(s)) for s in skills}
    pairs: list[dict[str, Any]] = []
    names = sorted(token_map)
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            shared = token_map[a] & token_map[b]
            if len(shared) >= threshold:
                union = token_map[a] | token_map[b]
                jaccard = len(shared) / len(union) if union else 0.0
                pairs.append(
                    {
                        "a": a,
                        "b": b,
                        "shared_count": len(shared),
                        "jaccard": round(jaccard, 3),
                        "shared": sorted(shared),
                    }
                )
    pairs.sort(key=lambda p: (p["shared_count"], p["jaccard"]), reverse=True)
    return pairs


def distinctiveness(skills: list[SkillInfo]) -> list[dict[str, Any]]:
    """每个 skill 相对其它 skill 的独有 token 数,过低说明区分度差。"""
    token_map = {s.name: _tokens(_skill_text(s)) for s in skills}
    rows: list[dict[str, Any]] = []
    for name, toks in token_map.items():
        others: set[str] = set()
        for other, ot in token_map.items():
            if other != name:
                others |= ot
        unique = toks - others
        rows.append({"skill": name, "total": len(toks), "unique": len(unique), "unique_tokens": sorted(unique)})
    rows.sort(key=lambda r: r["unique"])
    return rows


# ---------------------------------------------------------------------------
# graph
# ---------------------------------------------------------------------------

def build_graph(skills: list[SkillInfo]) -> dict[str, Any]:
    known = {s.name for s in skills}
    configured = skill_access.configured_skills()
    typed_edges: list[dict[str, str]] = []
    mentions: set[tuple[str, str]] = set()
    for skill in skills:
        raw = configured.get(skill.name, {})
        for target in raw.get("structure", {}).get("dependencies", []):
            typed_edges.append({"source": skill.name, "target": target, "kind": "structural_dependency"})
        for relation in raw.get("relationships", []):
            typed_edges.append({"source": skill.name, **relation})
        mentions.update((skill.name, target) for target in extract_skill_name_refs(skill, known))
    edges = sorted({
        (item["source"], item["target"])
        for item in typed_edges
        if item["kind"] in {"structural_dependency", "handoff_to"} and item["target"] in known
    })

    # references 孤儿:磁盘存在但无任何引用。引用语料覆盖所有 skill 目录下的
    # .md 文本(SKILL.md + references 互引 + README),避免只看 SKILL.md 的误报。
    referenced: set[str] = set()
    for skill in skills:
        for _, path in extract_doc_refs(skill):
            referenced.add(str(path.resolve()))
    corpus: dict[str, str] = {}
    corpus_files: list[Path] = list(ROOT.glob("*.md"))  # 仓库顶层资产清单(README/AGENTS 等)
    for skill in skills:
        corpus_files.extend(skill.dir.rglob("*.md"))
    for md in corpus_files:
        try:
            corpus[str(md.resolve())] = md.read_text(encoding="utf-8")
        except OSError:
            continue
    orphans: list[str] = []
    for skill in skills:
        for sub in ("references", "workflows"):
            d = skill.dir / sub
            if not d.is_dir():
                continue
            for f in sorted(d.iterdir()):
                if f.suffix not in {".md", ".json"}:
                    continue
                fres = str(f.resolve())
                if fres in referenced:
                    continue
                if any(path != fres and f.name in text for path, text in corpus.items()):
                    continue
                orphans.append(_rel(f))

    indeg: dict[str, int] = {s.name: 0 for s in skills}
    outdeg: dict[str, int] = {s.name: 0 for s in skills}
    for a, b in edges:
        outdeg[a] += 1
        indeg[b] += 1
    return {"edges": edges, "typed_edges": typed_edges, "mentions": sorted(mentions), "orphans": orphans, "indegree": indeg, "outdegree": outdeg}


def render_graph_dot(graph: dict[str, Any]) -> str:
    lines = ["digraph skills {", "  rankdir=LR;", "  node [shape=box];"]
    for edge in graph["typed_edges"]:
        lines.append(f'  "{edge["source"]}" -> "{edge["target"]}" [label="{edge["kind"]}"];')
    lines.append("}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# usage
# ---------------------------------------------------------------------------

def usage_summary(days: int, *, history_root: Path | None = None) -> dict[str, Any]:
    from apps.agent.finalize import TaskHistoryStore
    from apps.workspace.skill_identity import canonical_skill_id
    if days <= 0:
        raise ValueError("usage days must be positive")
    try:
        records = TaskHistoryStore(history_root).iter_tasks(days=days)
        current = set(skill_scope.load_identities())
        statuses: Counter[str] = Counter()
        routed: Counter[str] = Counter()
        executed: Counter[str] = Counter()
        current_recorded = 0
        for record in records:
            trace = record.get("routing_trace") or {}
            statuses[str(trace.get("status") or "unavailable")] += 1
            names = {
                str((entry.get("target") or {}).get("skill") or "")
                for entry in trace.get("entries") or []
            } if trace.get("status") == "recorded" else set()
            if names & current:
                current_recorded += 1
            routed.update({canonical_skill_id(name) for name in names if name})
            executed.update({
                canonical_skill_id(str(step["skill"]))
                for step in record.get("execution_process", {}).get("steps", [])
                if step.get("skill")
            })
        return {"available": True, "summary": {
            "source": "TaskRecord/v2", "days": days, "task_count": len(records),
            "routing_status": dict(statuses),
            "current_routing_task_count": current_recorded,
            "current_routing_coverage": current_recorded / len(records) if records else 0.0,
            "routed_tasks_by_skill": dict(sorted(routed.items())),
            "executed_tasks_by_skill": dict(sorted(executed.items())),
            "historical_aliases": "normalized_on_read_only",
        }}
    except (OSError, ValueError) as exc:
        return {"available": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def cmd_profiles(args: argparse.Namespace) -> int:
    rows = source_profiles(load_skills())
    passed = all(row["status"] == "pass" for row in rows)
    if args.json:
        print(json.dumps({"status": "pass" if passed else "fail", "assurance": "static", "skills": rows}, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print(f'{row["skill"]}: required={row["required_profile"]} status={row["status"]} profiles={row["profiles"]}')
        print(f'{"PASS" if passed else "FAIL"}: {len(rows)} Skill Sources; runtime tests reported separately')
    return 0 if passed else 1


def cmd_lint(args: argparse.Namespace) -> int:
    skills = load_skills()
    findings = lint(skills)
    if args.json:
        print(json.dumps([f.__dict__ for f in findings], ensure_ascii=False, indent=2))
    else:
        errors = [f for f in findings if f.level == "ERROR"]
        warns = [f for f in findings if f.level == "WARN"]
        if not findings:
            print("OK: 所有 skill 通过 lint")
        for f in errors:
            print(f"ERROR [{f.skill}] {f.code}: {f.message}")
        if not args.quiet:
            for f in warns:
                print(f"WARN  [{f.skill}] {f.code}: {f.message}")
        print(f"\n合计: {len(errors)} error, {len(warns)} warn (共 {len({f.skill for f in findings})} 个 skill 有 findings)")
    errors_n = sum(1 for f in findings if f.level == "ERROR")
    if errors_n:
        return 1
    if args.strict and any(f.level == "WARN" for f in findings):
        return 1
    return 0


def cmd_control_plane(args: argparse.Namespace) -> int:
    try:
        payload = skill_control_plane.load_control_plane()
        issues = skill_control_plane.check_generated(payload)
        result = skill_control_plane.report(payload).as_dict()
        result["status"] = "pass" if not issues else "fail"
        result["issues"] = issues
    except skill_control_plane.SkillControlPlaneError as exc:
        result = {
            "status": "fail",
            "native_v2_count": 0,
            "legacy_compat_count": 0,
            "invalid_count": 1,
            "issues": [str(exc)],
        }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(
            f"{result['status'].upper()}: native_v2={result['native_v2_count']} "
            f"legacy_compat={result['legacy_compat_count']} invalid={result['invalid_count']}"
        )
        for issue in result["issues"]:
            print(f"ERROR: {issue}")
    return 0 if result["status"] == "pass" else 1


def cmd_overlap(args: argparse.Namespace) -> int:
    skills = load_skills()
    pairs = overlap(skills, args.threshold)
    dist = distinctiveness(skills)
    if args.json:
        print(json.dumps({"pairs": pairs, "distinctiveness": dist}, ensure_ascii=False, indent=2))
        return 0
    print(f"== 触发词重叠 (shared >= {args.threshold}) ==")
    if not pairs:
        print("  无超过阈值的重叠对")
    for p in pairs:
        print(f"  {p['a']} <-> {p['b']}: shared={p['shared_count']} jaccard={p['jaccard']}")
        print(f"      共享: {', '.join(p['shared'])}")
    print("\n== 区分度(独有触发词最少的 5 个) ==")
    for row in dist[:5]:
        print(f"  {row['skill']}: total={row['total']} unique={row['unique']}")
    return 0


def cmd_graph(args: argparse.Namespace) -> int:
    skills = load_skills()
    graph = build_graph(skills)
    if args.format == "dot":
        print(render_graph_dot(graph))
        return 0
    if args.format == "json":
        print(json.dumps(graph, ensure_ascii=False, indent=2))
        return 0
    print("== Skill 声明关系（普通 Markdown 提及单独展示） ==")
    for edge in graph["typed_edges"]:
        print(f'  {edge["source"]} -[{edge["kind"]}]-> {edge["target"]}')
    print("\n== 入度 / 出度 ==")
    for name in sorted(graph["indegree"]):
        print(f"  {name}: in={graph['indegree'][name]} out={graph['outdegree'][name]}")
    print("\n== references 孤儿(磁盘存在但无引用) ==")
    if not graph["orphans"]:
        print("  无")
    for o in graph["orphans"]:
        print(f"  {o}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    skills = load_skills()
    findings = lint(skills)
    pairs = overlap(skills, args.threshold)
    graph = build_graph(skills)
    usage = usage_summary(args.days)

    errors = [f for f in findings if f.level == "ERROR"]
    warns = [f for f in findings if f.level == "WARN"]

    lines: list[str] = []
    lines.append("# Skill 健康报告")
    lines.append("")
    lines.append(f"- skill 总数: {len(skills)}")
    lines.append(f"- lint: {len(errors)} error, {len(warns)} warn")
    lines.append(f"- 触发词重叠对(shared>={args.threshold}): {len(pairs)}")
    lines.append(f"- references 孤儿: {len(graph['orphans'])}")
    lines.append("")

    lines.append("## Lint ERROR")
    if not errors:
        lines.append("- 无")
    for f in errors:
        lines.append(f"- [{f.skill}] {f.code}: {f.message}")
    lines.append("")

    lines.append("## Lint WARN")
    if not warns:
        lines.append("- 无")
    for f in warns:
        lines.append(f"- [{f.skill}] {f.code}: {f.message}")
    lines.append("")

    lines.append("## 触发词重叠 Top")
    if not pairs:
        lines.append("- 无")
    for p in pairs[:10]:
        lines.append(f"- {p['a']} <-> {p['b']}: shared={p['shared_count']} jaccard={p['jaccard']} ({', '.join(p['shared'])})")
    lines.append("")

    lines.append("## references 孤儿")
    if not graph["orphans"]:
        lines.append("- 无")
    for o in graph["orphans"]:
        lines.append(f"- {o}")
    lines.append("")

    lines.append("## Usage 信号")
    if usage.get("available"):
        summary = usage.get("summary")
        if summary is not None:
            lines.append("```json")
            lines.append(json.dumps(summary, ensure_ascii=False, indent=2))
            lines.append("```")
        elif usage.get("raw"):
            lines.append("```")
            lines.append(str(usage["raw"]))
            lines.append("```")
    else:
        lines.append("- usage 数据不可用或为空")
    lines.append("")

    report = "\n".join(lines)
    if args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report + "\n", encoding="utf-8")
        print(_rel(out_path))
    else:
        print(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Doctor:本地 skill 自检与体检")
    sub = parser.add_subparsers(dest="command", required=True)
    profiles = sub.add_parser("profiles", help="逐 Source 静态 profile 与适用的 runtime 验证映射")
    profiles.add_argument("--json", action="store_true")
    profiles.set_defaults(func=cmd_profiles)

    p_lint = sub.add_parser("lint", help="死链/脚本/结构/short-desc 检查")
    p_lint.add_argument("--strict", action="store_true", help="WARN 也算失败")
    p_lint.add_argument("--quiet", action="store_true", help="只输出 ERROR(用于门禁)")
    p_lint.add_argument("--json", action="store_true", help="JSON 输出")
    p_lint.set_defaults(func=cmd_lint)

    p_control = sub.add_parser("control-plane", help="校验 skills.yaml v2 与 generated artifact")
    p_control.add_argument("--json", action="store_true", help="JSON 输出")
    p_control.set_defaults(func=cmd_control_plane)

    p_overlap = sub.add_parser("overlap", help="description 触发词重叠审计")
    p_overlap.add_argument("--threshold", type=int, default=4, help="判定重叠的共享 token 阈值")
    p_overlap.add_argument("--json", action="store_true", help="JSON 输出")
    p_overlap.set_defaults(func=cmd_overlap)

    p_graph = sub.add_parser("graph", help="skill 引用图谱与孤儿检测")
    p_graph.add_argument("--format", choices=["text", "dot", "json"], default="text")
    p_graph.set_defaults(func=cmd_graph)

    p_report = sub.add_parser("report", help="聚合健康报告")
    p_report.add_argument("--days", type=int, default=7, help="usage 统计天数")
    p_report.add_argument("--threshold", type=int, default=4, help="重叠阈值")
    p_report.add_argument("--out", help="写入文件路径(默认 stdout)")
    p_report.set_defaults(func=cmd_report)

    return parser


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
