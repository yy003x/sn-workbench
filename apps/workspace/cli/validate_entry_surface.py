#!/usr/bin/env python3
"""入口面与依赖方向 lint（agent_python 统一入口重构的机器门禁）。

三类检查：

1. 入口面：`scripts/agent-run python` 与 `python3? <path>.py` 直调形态。
2. 依赖方向：project 零代码（登记 project code package 除外）、skill/app/project-app
   的 import 允许清单、平台 apps 对 project 的反向依赖禁止。
3. 命令注册表：apps/workspace/conf/agent-commands.yaml 结构完整性。

过渡期（Phase 0-4）1/2 默认 warning，不阻断 validate.sh --quick；
--strict-entry/--strict-dependencies/--strict-projects 升级为 error，
Phase 5 由 validate.sh 切换为 strict。注册表完整性始终 error。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from apps.workspace.paths import WB_ROOT

ROOT = WB_ROOT
REGISTRY_PATH = ROOT / "apps" / "workspace" / "conf" / "agent-commands.yaml"
KNOWN_KINDS = frozenset(
    {"python", "python-raw", "bash", "npm", "exec-raw", "shell"}
)

IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        ".venv",
        ".cache",
        "__pycache__",
        "node_modules",
        "venv",
        "archives",
        "outputs",
        "runs",
        "history",
        # mirror 子树是外部镜像内容（knowledge manager 管理的领域资产），
        # 其中的示例命令不属本仓调用面。
        "mirror",
    }
)
# 入口扫描例外：统一入口自身、设计文档 prose、fixture。
ENTRY_SCAN_PREFIX_EXCEPTIONS = (
    ".bin/",
    "documents/",
    # Public Skill 的目录内入口属于独立发布 contract。
    "skills/public/",
)
ENTRY_SCAN_SELF_EXCEPTIONS = frozenset(
    {
        "apps/workspace/cli/validate_entry_surface.py",
        "apps/workspace/tests/test_entry_surface.py",
        # 注册表 argv 模板合法包含 python <script.py>（裸脚本常驻契约）。
        "apps/workspace/conf/agent-commands.yaml",
    }
)
TEXT_SUFFIXES = frozenset(
    {".py", ".md", ".yaml", ".yml", ".json", ".sh", ".bats", ".toml"}
)
ENTRY_FILE_NAMES = frozenset({"Makefile", "README.md", "AGENTS.md", "CLAUDE.md"})

AGENT_RUN_PY_RE = re.compile(r"\bscripts/agent-run\s+(?:python|python3)\b")
DIRECT_PY_RE = re.compile(
    r"(?<![\w./@-])(?:python3?)\s+((?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_\-]+\.py)\b"
)
IMPORT_FROM_RE = re.compile(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\b", re.MULTILINE)
IMPORT_PLAIN_RE = re.compile(r"^[ \t]*import[ \t]+([A-Za-z_][\w., \t]*)$", re.MULTILINE)
# 平台底座聚合形态：from apps.workspace import a, b —— 逐名字展开为
# apps.workspace.<name>，使清单外聚合导入（task、cli）仍可被依赖方向门禁捕获。
PLATFORM_AGGREGATE_FROM_RE = re.compile(
    r"^\s*from\s+apps\.workspace\s+import\s+([A-Za-z_][\w., \t]*)", re.MULTILINE
)


@dataclass
class Finding:
    rule: str
    path: str
    detail: str


@dataclass
class Report:
    errors: list[Finding] = field(default_factory=list)
    warnings: list[Finding] = field(default_factory=list)

    def add(self, *, strict: bool, rule: str, path: str, detail: str) -> None:
        target = self.errors if strict else self.warnings
        target.append(Finding(rule=rule, path=path, detail=detail))


def load_registry(path: Path = REGISTRY_PATH) -> tuple[dict[str, tuple[str, list[str]]], list[str]]:
    """Parse the single-line command registry; return (commands, errors)."""

    commands: dict[str, tuple[str, list[str]]] = {}
    errors: list[str] = []
    if not path.is_file():
        return commands, [f"command registry missing: {path.relative_to(ROOT)}"]
    in_commands = False
    for lineno, raw in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not in_commands:
            if stripped == "commands:":
                in_commands = True
            elif stripped.startswith("schema_version:"):
                continue
            else:
                errors.append(
                    f"registry line {lineno}: expected top-level 'commands:' section"
                )
            continue
        if not line.startswith("  "):
            errors.append(f"registry line {lineno}: expected indented command entry")
            continue
        match = re.match(r"^  ([A-Za-z0-9][A-Za-z0-9_-]*):\s*(.+?)\s*$", line)
        if match is None:
            errors.append(f"registry line {lineno}: cannot parse command entry: {stripped}")
            continue
        command_id, spec = match.groups()
        if command_id in commands:
            errors.append(f"registry line {lineno}: duplicate command id: {command_id}")
            continue
        parts = spec.split()
        kind = parts[0]
        argv = parts[1:]
        if kind not in KNOWN_KINDS:
            errors.append(
                f"registry line {lineno}: unknown kind {kind!r} for {command_id}"
            )
            continue
        commands[command_id] = (kind, argv)
    return commands, errors


# Phase 5 起禁止登记的解释器透传 id（agent-run 过渡形态已退役）。
FORBIDDEN_TRANSPARENT_IDS = frozenset({"python", "python3"})


def check_registry(
    commands: dict[str, tuple[str, list[str]]],
) -> list[str]:
    errors: list[str] = []
    for command_id, (kind, argv) in sorted(commands.items()):
        if command_id in FORBIDDEN_TRANSPARENT_IDS:
            errors.append(
                f"{command_id}: interpreter passthrough id is retired "
                "(use -m <module> or a real command id)"
            )
            continue
        if kind in {"python-raw", "exec-raw"}:
            if argv:
                errors.append(f"{command_id}: kind {kind} takes no argv, got {argv}")
            continue
        if kind == "shell":
            if len(argv) != 1 or argv[0] not in {"sh", "bash"}:
                errors.append(
                    f"{command_id}: kind shell requires exactly one of sh|bash, got {argv}"
                )
            continue
        if not argv:
            errors.append(f"{command_id}: kind {kind} requires argv")
            continue
        if kind == "python":
            target = argv[1] if argv[0] == "-m" else argv[0]
            if argv[0] == "-m":
                # module form: validated by import resolution, skip fs check
                continue
            if not (ROOT / target).is_file():
                errors.append(f"{command_id}: python target missing: {target}")
        elif kind == "bash":
            if not (ROOT / argv[0]).is_file():
                errors.append(f"{command_id}: bash script missing: {argv[0]}")
        elif kind == "npm":
            if not argv:
                errors.append(f"{command_id}: npm requires at least one allowed subcommand")
    return errors


def iter_repo_files(root: Path = ROOT) -> Iterable[Path]:
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in IGNORED_DIR_NAMES for part in rel_parts):
            continue
        rel = "/".join(rel_parts)
        if rel.startswith("ui/dist/"):
            continue
        yield path


def _entry_scan_eligible(rel: str) -> bool:
    if rel in ENTRY_SCAN_SELF_EXCEPTIONS:
        return False
    if any(rel.startswith(prefix) for prefix in ENTRY_SCAN_PREFIX_EXCEPTIONS):
        return False
    if "/fixtures/" in f"/{rel}":
        return False
    name = rel.rsplit("/", 1)[-1]
    return (
        name in ENTRY_FILE_NAMES
        or Path(rel).suffix in TEXT_SUFFIXES
        or rel.startswith("scripts/")
        or rel.startswith(".bin/")
    ) and not rel.startswith(".bin/")


def scan_entry_surface(
    files: Iterable[Path],
    root: Path = ROOT,
) -> list[tuple[str, str, int]]:
    """Return (rel_path, kind, count) hits for legacy entry forms."""

    hits: list[tuple[str, str, int]] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if not _entry_scan_eligible(rel):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        agent_run = len(AGENT_RUN_PY_RE.findall(text))
        direct = len(DIRECT_PY_RE.findall(text))
        if agent_run:
            hits.append((rel, "agent-run-python", agent_run))
        if direct:
            hits.append((rel, "direct-py", direct))
    return hits


def _project_dirs(root: Path = ROOT) -> frozenset[str]:
    project_configs = root / "configs" / "projects"
    if not project_configs.is_dir():
        return frozenset()
    return frozenset(p.stem for p in project_configs.glob("*.yaml"))


def _project_code_packages(root: Path = ROOT) -> frozenset[str]:
    """workspace.yaml 登记的 project code package 路径（布局唯一事实源）。

    与 config_store 相同的加载策略：优先完整 PyYAML，回退 yaml_lite
    （完整 workspace.yaml 含 yaml_lite 不支持的列表缩进形态）。
    """
    path = root / "apps" / "workspace" / "conf" / "workspace.yaml"
    try:
        data: Any
        try:
            import yaml  # type: ignore[import-not-found]

            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except ImportError:
            from apps.workspace.yaml_lite import load_yaml

            data = load_yaml(path) or {}
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()
    layout = data.get("layout")
    if not isinstance(layout, dict):
        return frozenset()
    raw = layout.get("project_code_packages")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(
        str(item.get("path")).strip().strip("/")
        for item in raw
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    )


def _zone(rel: str, project_dirs: frozenset[str], project_packages: frozenset[str] = frozenset()) -> str:
    parts = rel.split("/")
    if parts[0] in project_dirs:
        if len(parts) > 3 and parts[1] == "skills":
            return f"skill-project:{parts[0]}"
        # 登记的 project code package（<project>/<domain> 或 <project>/apps/<domain>）
        # → project-app zone（允许 Python，按依赖方向规则校验）。
        for pkg in project_packages:
            if rel.startswith(f"{pkg}/"):
                pkg_parts = pkg.split("/")
                domain = pkg_parts[2] if len(pkg_parts) == 3 else pkg_parts[1]
                return f"project-app:{parts[0]}:{domain}"
        return f"project:{parts[0]}"
    if parts[:2] == ["skills", "public"]:
        return "skill-public"
    if parts[:2] == ["skills", "internal"]:
        return "skill-workbench"
    if parts[0] == "skills":
        return f"skill-project:{parts[1]}" if len(parts) > 2 else "skills"
    if parts[0] == "apps":
        return f"apps:{parts[1]}" if len(parts) > 1 else "apps"
    if parts[0] == "scripts":
        return "scripts"
    return "other"


def extract_imports(text: str) -> set[str]:
    modules: set[str] = set()
    for match in IMPORT_FROM_RE.finditer(text):
        modules.add(match.group(1).split(".")[0])
        modules.add(match.group(1))
    for match in IMPORT_PLAIN_RE.finditer(text):
        for chunk in match.group(1).split(","):
            name = chunk.strip().split(" as ")[0].strip()
            if name:
                modules.add(name)
                modules.add(name.split(".")[0])
    for match in PLATFORM_AGGREGATE_FROM_RE.finditer(text):
        for chunk in match.group(1).split(","):
            name = chunk.strip().split(" as ")[0].strip()
            if name:
                modules.add(f"{PLATFORM_BASE_PACKAGE}.{name}")
    return modules


# 显式聚合豁免：apps.api 是平台 HTTP 聚合面，仅允许按模块引用下列路由入口
# （热路径纯逻辑，子进程形态不可行）。新增豁免必须同步设计契约说明理由。
ALLOWED_APP_AGGREGATIONS: dict[str, frozenset[str]] = {
    # Host diagnostics inspect Stage/profile metadata; never execute a business
    # model. Scope documented in sn-create-skill's active execution contract.
    "schedule": frozenset({
        "apps.agent.model_dispatch", "apps.agent.skill_execution", "apps.agent.portable_stages",
    }),
    "api": frozenset(
        {
            "apps.agent.skill_router",
            "apps.agent.chat_router",
            # 纯函数 prompt 组装复用（原 wb 包 re-export 的直连替代），
            # 与路由入口同性质：热路径纯逻辑，无业务授权。
            "apps.agent.context_project_summary",
        }
    ),
}

PROJECT_APP_AGGREGATIONS: dict[tuple[str, str], frozenset[str]] = {}
PROJECT_APP_LAYERING: dict[tuple[str, str], frozenset[str]] = {}

# 平台底座：apps.workspace 顶层的跨 app 底座模块（原 wb 顶级包迁入；
# atomic_fs/mirror_content 由 apps.knowledge 按契约提升——跨域共享的纯函数契约）。
# 任何 app 与 skills 可引用清单内模块（含聚合形态 from apps.workspace import X）；
# 清单外 apps.workspace.*（task/、cli/、tests）仍按跨 app 规则禁止，
# skills 禁止 apps.workspace.cli。底座扩张必须显式进清单（契约可见）；
# 底座模块自身禁止 import 一切清单外 apps.*、projects 与 skills
# （platform-base-no-upward-import）。
PLATFORM_BASE_PACKAGE = "apps.workspace"
PLATFORM_BASE_MODULES: frozenset[str] = frozenset(
    f"{PLATFORM_BASE_PACKAGE}.{name}"
    for name in (
        "paths",
        "project_scope",
        "run_journal",
        "runs_layout",
        "config_layers",
        "config_store",
        "configuration",
        "fact_owner",
        "write_policy",
        "skill_access",
        "skill_identity",
        "skill_stage_binding",
        "workspace_paths",
        "jsonio",
        "yaml_lite",
        "sn_cli",
        "route_envelope",
        "execution_grant",
        "workflow_state",
        "lifecycle",
        "atomic_fs",
        "redaction",
        "mirror_content",
    )
)


def _is_platform_base(module: str) -> bool:
    return module == PLATFORM_BASE_PACKAGE or module in PLATFORM_BASE_MODULES


def _is_allowed_app_aggregation(own_app: str, module: str) -> bool:
    return module in ALLOWED_APP_AGGREGATIONS.get(own_app, frozenset())


def scan_dependency_direction(
    files: Iterable[Path],
    root: Path = ROOT,
) -> list[tuple[str, str, str]]:
    """Return (rel_path, rule, detail) violations of the import allowlist."""

    project_dirs = _project_dirs(root)
    project_packages = _project_code_packages(root)
    violations: list[tuple[str, str, str]] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        if Path(rel).suffix != ".py":
            continue
        zone = _zone(rel, project_dirs, project_packages)
        if zone in {"scripts", "other"}:
            continue
        # 集成测试验证跨 app 契约时允许 import 对方实现；生产代码仍零交叉。
        is_test = "tests" in path.parts
        if zone.startswith("project:"):
            violations.append((rel, "project-zero-py", "project 目录不允许 .py"))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        modules = extract_imports(text)
        own_app = zone.split(":", 1)[1] if zone.startswith("apps:") else None
        # apps/workspace 顶层（无子目录）且属于底座清单的文件，按底座封闭性校验。
        rel_parts = rel.split("/")
        own_module = (
            f"{PLATFORM_BASE_PACKAGE}.{Path(rel).stem}"
            if zone == "apps:workspace" and len(rel_parts) == 3
            else None
        )
        is_base_module = own_module in PLATFORM_BASE_MODULES
        for module in sorted(modules):
            top = module.split(".")[0]
            if zone == "skill-public":
                if module.startswith("apps.") or top in {
                    "apps",
                    "workbench",
                    "skills",
                    *project_dirs,
                }:
                    violations.append(
                        (rel, "public-skill-private-scope-import", module)
                    )
            elif zone == "skill-workbench":
                skill_group = module.split(".")[1] if top == "skills" and "." in module else None
                if top in project_dirs or (skill_group is not None and skill_group not in {"public", "internal"}):
                    violations.append(
                        (rel, "workbench-skill-no-project-import", module)
                    )
            elif zone.startswith("skill-project:"):
                own_project = zone.split(":", 1)[1]
                if module.startswith("apps.workspace.cli"):
                    violations.append((rel, "skill-no-governance-cli-import", module))
                elif top in project_dirs and top != own_project:
                    violations.append(
                        (rel, "project-skill-no-cross-project-import", module)
                    )
                elif top == "skills" and module != "skills":
                    parts = module.split(".")
                    target_project = parts[1] if len(parts) > 1 else None
                    if target_project not in {own_project, "public", "internal"}:
                        violations.append(
                            (rel, "project-skill-no-cross-project-import", module)
                        )
                elif module.startswith("apps.") and not _is_platform_base(module):
                    violations.append((rel, "skill-no-apps-import", module))
            elif is_base_module:
                if (
                    top in project_dirs or top == "skills"
                ) or (module.startswith("apps.") and not _is_platform_base(module)):
                    violations.append((rel, "platform-base-no-upward-import", module))
            elif zone.startswith("project-app:"):
                _, own_project, own_domain = zone.split(":", 2)
                if top == "skills" or (top in project_dirs and module.split(".")[1:2] == ["skills"]):
                    violations.append((rel, "project-app-no-skill-import", module))
                elif top in project_dirs and top != own_project:
                    violations.append(
                        (rel, "project-app-no-cross-project-import", module)
                    )
                elif top in project_dirs:
                    # 同项目互引按分层表裁决：本包自身豁免，其它登记包只允许
                    # 向下依赖登记的下层包；集成测试验证跨层契约时允许 import
                    # 对方实现（与 apps zone 同语义，生产代码仍零反向）。
                    own_prefix = f"{own_project}.apps.{own_domain}"
                    if (
                        module == own_prefix
                        or module.startswith(own_prefix + ".")
                        or module == own_project
                        or is_test
                    ):
                        continue
                    peer = module.split(".")[2] if module.count(".") >= 2 else None
                    allowed_peers = PROJECT_APP_LAYERING.get(
                        (own_project, own_domain), None
                    )
                    if peer is None or allowed_peers is None or peer not in allowed_peers:
                        violations.append(
                            (
                                rel,
                                "project-app-layer-violation",
                                f"{module} (own: {own_project}/apps/{own_domain}, allowed peers: {sorted(allowed_peers) if allowed_peers is not None else 'unregistered'})",
                            )
                        )
                elif module.startswith("apps.") and not _is_platform_base(module):
                    allowed = PROJECT_APP_AGGREGATIONS.get(
                        (own_project, own_domain), frozenset()
                    )
                    # 集成测试验证跨域契约时允许 import 对方实现（与 apps zone 同语义）。
                    if module not in allowed and not is_test:
                        violations.append(
                            (
                                rel,
                                "project-app-no-cross-app-import",
                                f"{module} (own: {own_project}/apps/{own_domain})",
                            )
                        )
            elif zone.startswith("apps:"):
                if top in project_dirs:
                    violations.append((rel, "app-no-project-import", module))
                elif (
                    module.startswith("apps.")
                    and not _is_platform_base(module)
                    and module.split(".")[1:2] != [own_app]
                    and not is_test
                    and not _is_allowed_app_aggregation(own_app, module)
                ):
                    violations.append(
                        (rel, "app-no-cross-app-import", f"{module} (own: apps.{own_app})")
                    )
    return violations


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    report = Report()

    commands, registry_errors = load_registry()
    for error in registry_errors:
        report.errors.append(Finding(rule="registry", path=str(REGISTRY_PATH.relative_to(ROOT)), detail=error))
    for error in check_registry(commands):
        report.errors.append(Finding(rule="registry", path=str(REGISTRY_PATH.relative_to(ROOT)), detail=error))

    files = list(iter_repo_files())
    for rel, kind, count in scan_entry_surface(files):
        report.add(
            strict=args.strict_entry,
            rule="entry-surface",
            path=rel,
            detail=f"{kind} x{count}",
        )
    for rel, rule, detail in scan_dependency_direction(files):
        strict = (
            args.strict_projects
            if rule == "project-zero-py"
            else args.strict_dependencies
        )
        report.add(strict=strict, rule=rule, path=rel, detail=detail)

    if args.json:
        print(
            json.dumps(
                {
                    "errors": [f.__dict__ for f in report.errors],
                    "warnings": [f.__dict__ for f in report.warnings],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for finding in report.warnings:
            print(f"entry-surface warning: [{finding.rule}] {finding.path}: {finding.detail}", file=sys.stderr)
        for finding in report.errors:
            print(f"entry-surface error: [{finding.rule}] {finding.path}: {finding.detail}", file=sys.stderr)
    if report.errors:
        print(f"entry surface lint failed: {len(report.errors)} error(s), {len(report.warnings)} warning(s)")
        return 1
    print(f"entry surface lint ok ({len(report.warnings)} warning(s), registry {len(commands)} commands)")
    return 0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--strict-entry", action="store_true", help="旧入口形态视为 error（Phase 5 启用）")
    parser.add_argument("--strict-dependencies", action="store_true", help="依赖方向违规视为 error")
    parser.add_argument("--strict-projects", action="store_true", help="project 目录 .py 视为 error（Phase 3 启用）")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(main())
