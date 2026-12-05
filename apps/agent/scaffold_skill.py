#!/usr/bin/env python3
"""Scaffold a Workbench skill source asset."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from apps.agent import skill_scope
from apps.agent.skill_router import load_config as load_routing_config
from apps.agent.routing_normalization import normalize_phrase
from apps.workspace.config_layers import load_document

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "skills"
PUBLIC_DIR = ROOT / "skills" / "public"
WORKBENCH_DIR = ROOT / "skills" / "internal"
INDEX_PATH = SKILLS_DIR / "index.json"
ROUTING_CONFIG = ROOT / "apps" / "agent" / "conf" / "skill-routing.yaml"
SKILLS_CONFIG = ROOT / "configs" / "skills.yaml"
VALID_CATEGORIES = {"public", "workbench"}


def project_categories() -> set[str]:
    return {p.stem for p in (ROOT / "configs/projects").glob("*.yaml") if p.stem != "global"}
MAX_NAME_LENGTH = 64
MIN_NAME_PARTS = 2
MAX_NAME_PARTS = 3
LOW_DISTINCTIVENESS_TOKENS = {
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
def _valid_name(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise argparse.ArgumentTypeError("name must be lower-case hyphen format")
    if len(value) > MAX_NAME_LENGTH:
        raise argparse.ArgumentTypeError(f"name must be at most {MAX_NAME_LENGTH} characters")
    return value


def _name_warnings(name: str, category: str | None = None) -> list[str]:
    parts = name.split("-")
    warnings: list[str] = []
    if len(parts) < MIN_NAME_PARTS:
        warnings.append("name has fewer than 2 parts; prefer a short action-object or owner-action name")
    if len(parts) > MAX_NAME_PARTS:
        warnings.append("name has more than 3 parts; prefer a shorter routable name")
    generic = sorted(LOW_DISTINCTIVENESS_TOKENS & set(parts))
    if generic and name not in APPROVED_GENERIC_NAMES:
        warnings.append(
            "name contains low-distinctiveness token(s): "
            + ", ".join(generic)
            + "; move abstract qualifiers into description when possible"
        )
    return warnings


def _print_name_warnings(name: str, category: str | None = None) -> None:
    warnings = _name_warnings(name, category)
    if not warnings:
        return
    print(f"[warning] skill name route quality: {name}")
    for item in warnings:
        print(f"  - {item}")


def _valid_category(value: str) -> str:
    category = value.strip().lower()
    if category not in VALID_CATEGORIES | project_categories():
        allowed = ", ".join(sorted(VALID_CATEGORIES | project_categories()))
        raise argparse.ArgumentTypeError(f"category must be one of: {allowed}")
    return category


def _render(
    name: str,
    description: str,
    short_description: str,
    category: str,
    structural_scope: str,
) -> str:
    if structural_scope == "public":
        return f"""---
name: {name}
description: {json.dumps(description, ensure_ascii=False)}
metadata:
  short-description: {json.dumps(short_description, ensure_ascii=False)}
  category: {category}
---

# {name} Skill

TODO: 用一两句话说明最低可用行为，以及 Agent 应在什么请求下使用它。

## Instructions

- TODO: 写出调用后必须遵循的指令。

<!--
仅在真实 capability 需要时增加：不适用边界、输入/输出、依赖、compatibility、schema、scripts、
tests、副作用授权、恢复和 readback。不要为了模板完整创建空章节或空目录。
-->
"""
    return f"""---
name: {name}
description: {json.dumps(description, ensure_ascii=False)}
metadata:
  short-description: {json.dumps(short_description, ensure_ascii=False)}
  category: {category}
---

# {name} Skill

## 触发条件

- TODO: 写清这个 skill 应该在什么用户请求下触发。
- TODO: 写清哪些相近请求不应该触发。

## Workflow

1. `resolve`：确认目标、owner、project、输入、边界和期望结果。
2. `prepare`：读取完成任务所需的真实文件、文档、diff、日志或上下文。
3. `produce`：完成本 skill 的核心分析、设计、计划或内容生成。
4. `apply`：仅在用户已授权且任务需要副作用时执行写入；只读 skill 删除本步。
5. `review`：重要任务由独立只读模型复核目标覆盖、事实依据、产物和遗漏；简单任务可省略。
6. `result`：返回产物、实际变更、验证证据和剩余问题，实质任务按规则交给 `sn-finalize`。

按本 skill 的真实流程替换上述 TODO 语义，不创建 Workflow Manifest、Stage catalog 或专用 Runtime。只有需要独立选择模型策略的语义任务才登记 Model Stage。

## 输出契约

- 输出：
- 标准化数据写入：在本 Skill 的 `config/workbench.yaml` 声明 owner、projects 和 `data.input/process/output` 根，由 `configs/skills.yaml` 清单装配；调用 `apps.workspace.run_journal` 维护活动写入事务。
- skill run journal：`runs/<project|global>/{name}/active/<run-id>/{{meta.json,events.jsonl}}`，不得手写 skill run journal JSONL；runtime/task/API 自有事件流不替代此审计。
- 成功标准：
- 部分完成：

## 安全边界

不得写入 secret、token、cookie、private key、完整 JWT、账号密码或用户隐私。

## 验证

使用 `apps.agent.validation_selector` 对本轮 task-owned 文件运行最小必要验证。

## 完成标准

TODO
"""


def _render_openai(name: str, short_description: str) -> str:
    return (
        "interface:\n"
        f"  display_name: {json.dumps(name, ensure_ascii=False)}\n"
        f"  short_description: {json.dumps(short_description, ensure_ascii=False)}\n"
        f"  default_prompt: {json.dumps(f'Use ${name} to handle this task.', ensure_ascii=False)}\n"
    )


def _load_config(path: Path) -> dict:
    try:
        if path == SKILLS_CONFIG:
            return skill_scope.load_payload(path)
        return load_document(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"invalid config: {path.relative_to(ROOT)}: {exc}") from exc


def _control_plane_routing_bounds(lines: list[str]) -> tuple[int, int]:
    """Return the source range owned by ``control_plane.routing``."""

    try:
        control = next(
            index
            for index, line in enumerate(lines)
            if line.rstrip("\r\n") == "control_plane:"
        )
        routing = next(
            index
            for index in range(control + 1, len(lines))
            if lines[index].rstrip("\r\n") == "  routing:"
        )
    except StopIteration as exc:
        raise SystemExit(
            f"missing control_plane.routing: {SKILLS_CONFIG.relative_to(ROOT)}"
        ) from exc
    end = len(lines)
    for index in range(routing + 1, len(lines)):
        line = lines[index]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= 2:
            end = index
            break
    return routing, end


def _write_control_plane_list(path: Path, key: str, values: list[str]) -> None:
    """Update a simple list under ``control_plane.routing`` without losing comments."""

    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    routing, routing_end = _control_plane_routing_bounds(lines)
    marker = f"    {key}:"
    try:
        start = next(
            index
            for index in range(routing + 1, routing_end)
            if lines[index].rstrip("\r\n") in {marker, f"{marker} []"}
        )
    except StopIteration as exc:
        raise SystemExit(
            f"missing control_plane.routing.{key}: {path.relative_to(ROOT)}"
        ) from exc
    end = start + 1
    seen_item = False
    while end < routing_end:
        line = lines[end]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if line.startswith("    - "):
            seen_item = True
            end += 1
            continue
        if stripped.startswith("#") and seen_item:
            break
        if stripped and not stripped.startswith("#") and indent <= 4 and not line.startswith("    - "):
            break
        end += 1
    replacement = [f"{marker}\n", *(f"    - {value}\n" for value in values)]
    path.write_text("".join([*lines[:start], *replacement, *lines[end:]]), encoding="utf-8")


def _append_control_plane_route(path: Path, route: dict, *, kind: str) -> None:
    """Append one exact route and its route-kind metadata to the control plane."""

    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    routing, routing_end = _control_plane_routing_bounds(lines)
    try:
        kinds = next(
            index
            for index in range(routing + 1, routing_end)
            if lines[index].rstrip("\r\n") in {"    route_kinds:", "    route_kinds: {}"}
        )
        routes = next(
            index
            for index in range(routing + 1, routing_end)
            if lines[index].rstrip("\r\n") in {"    routes:", "    routes: []"}
        )
    except StopIteration as exc:
        raise SystemExit(
            f"missing control_plane routing registry: {path.relative_to(ROOT)}"
        ) from exc

    lines[kinds] = "    route_kinds:\n"

    kind_end = kinds + 1
    while kind_end < routing_end:
        line = lines[kind_end]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if stripped and not stripped.startswith("#") and indent <= 4:
            break
        kind_end += 1
    lines.insert(kind_end, f"      {route['id']}: {kind}\n")
    if kind_end <= routes:
        routes += 1
        routing_end += 1

    lines[routes] = "    routes:\n"
    route_end = routing_end
    for index in range(routes + 1, routing_end):
        line = lines[index]
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if stripped and not stripped.startswith("#") and indent < 4:
            route_end = index
            break
    rendered = yaml.safe_dump(
        [route],
        allow_unicode=True,
        sort_keys=False,
        width=120,
    )
    indented = "".join(f"    {line}" for line in rendered.splitlines(keepends=True))
    if route_end > 0 and not lines[route_end - 1].endswith("\n"):
        lines[route_end - 1] += "\n"
    lines.insert(route_end, indented)
    path.write_text("".join(lines), encoding="utf-8")


def _validate_routing_request(
    name: str,
    routing: str,
    exact_phrases: list[str],
    payload: dict,
) -> None:
    if routing == "exact" and not exact_phrases:
        raise SystemExit("--routing exact requires at least one --exact-phrase")
    if routing != "exact" and exact_phrases:
        raise SystemExit("--exact-phrase is only valid with --routing exact")
    route_ids = {str(route.get("id")) for route in payload.get("routes", []) if isinstance(route, dict)}
    if routing == "exact" and name in route_ids:
        raise SystemExit(f"routing id already exists: {name}")
    existing_aliases = {
        normalize_phrase(phrase): route.get("id")
        for route in payload.get("routes", [])
        if isinstance(route, dict)
        for phrase in route.get("exact_phrases", [])
        if isinstance(phrase, str)
    }
    local: set[str] = set()
    for phrase in exact_phrases:
        normalized = normalize_phrase(phrase)
        if not normalized:
            raise SystemExit("--exact-phrase cannot be empty")
        if normalized in existing_aliases:
            raise SystemExit(
                f"exact phrase conflicts with route {existing_aliases[normalized]}: {phrase}"
            )
        if normalized in local:
            raise SystemExit(f"duplicate normalized exact phrase: {phrase}")
        local.add(normalized)


def _append_skill_item(path: Path, name: str, item: dict) -> None:
    """Append one skill item without discarding human comments."""

    payload = _load_config(path)
    skills = payload.get("skills", {})
    if not isinstance(skills, dict):
        raise SystemExit(f"skills must be an object: {path.relative_to(ROOT)}")
    if name in skills:
        raise SystemExit(f"skill already configured: {name}")
    physical = load_document(path)
    if "config_sources" in physical:
        structure = item["structure"]
        source = skill_scope.source_for(name, structure["scope"], project=structure.get("project"), root=ROOT)
        fragment = source / "config" / "workbench.yaml"
        if fragment.exists():
            raise SystemExit(f"registration config already exists: {fragment}")
        fragment.parent.mkdir(parents=True, exist_ok=True)
        fragment.write_text("# 用途：本 Skill 的 Workbench 注册与数据边界；由全仓配置清单装配。\n" + yaml.safe_dump({"skills": {name: item}}, allow_unicode=True, sort_keys=False), encoding="utf-8")
        relative = fragment.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        document = yaml.compose(text, Loader=yaml.SafeLoader)
        sequence = next(value for key, value in document.value if key.value == "config_sources")
        if sequence.flow_style:
            rendered = json.dumps([*physical["config_sources"], relative])
            text = text[:sequence.start_mark.index] + rendered + text[sequence.end_mark.index:]
        else:
            lines = text.splitlines(keepends=True)
            lines.insert(sequence.start_mark.line, " " * sequence.start_mark.column + f"- {relative}\n")
            text = "".join(lines)
        path.write_text(text, encoding="utf-8")
        return
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    try:
        start = next(
            index
            for index, line in enumerate(lines)
            if line.rstrip("\r\n") == "skills:"
        )
    except StopIteration as exc:
        raise SystemExit(f"missing top-level YAML key skills: {path.relative_to(ROOT)}") from exc
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index] and not lines[index].startswith((" ", "\t", "\r", "\n", "#")):
            end = index
            break
    rendered = yaml.safe_dump(
        {name: item},
        allow_unicode=True,
        sort_keys=False,
        width=120,
    )
    indented = "".join(f"  {line}" for line in rendered.splitlines(keepends=True))
    if end > 0 and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    path.write_text(
        "".join([*lines[:end], indented, *lines[end:]]),
        encoding="utf-8",
    )


def _update_skills_config(
    name: str,
    *,
    structural_scope: str,
    project: str,
    dependencies: tuple[str, ...],
    internal: bool,
    contract_mode: str = "local",
    entry_stages: dict[str, str] | None = None,
) -> None:
    if structural_scope not in {"public", "workbench", "project"}:
        raise SystemExit(f"unknown Skill Scope: {structural_scope}")
    item: dict[str, object] = {
        "enabled": True,
        "contract_mode": contract_mode,
        "structure": {
            "scope": structural_scope,
            **({"project": project} if project else {}),
            "dependencies": list(dependencies),
        },
    }
    if entry_stages is not None:
        item["entry_stages"] = entry_stages
    if name.startswith(("wb-", "sn-")):
        item.update(
            {
                "taxonomy": {
                    "category": "internal_service" if internal else "public",
                    "role": "internal_capability" if internal else "business_owner",
                },
                "visibility": "hidden" if internal else "public",
                "routing": {"semantic": "never" if internal else "global"},
                "invocation": {"explicit_user": "deny" if internal else "allow"},
                "ownership": {"canonical": "never" if internal else "global"},
                "scope": {"kind": "internal" if internal else "global"},
                "permissions": {"operations": ["inspect"]},
            }
        )
    if project:
        item["projects"] = [project]
    _append_skill_item(SKILLS_CONFIG, name, item)


def _update_routing(name: str, routing: str, exact_phrases: list[str]) -> None:
    payload = _load_config(SKILLS_CONFIG)
    control_plane = payload.get("control_plane")
    if not isinstance(control_plane, dict) or not isinstance(control_plane.get("routing"), dict):
        raise SystemExit(f"missing control_plane.routing: {SKILLS_CONFIG.relative_to(ROOT)}")
    routing_payload = control_plane["routing"]
    if routing == "internal":
        return
    if routing == "semantic":
        values = sorted(
            {str(item) for item in routing_payload.get("semantic_only_skills", [])} | {name}
        )
        _write_control_plane_list(SKILLS_CONFIG, "semantic_only_skills", values)
    else:
        _append_control_plane_route(
            SKILLS_CONFIG,
            {
                "id": name,
                "target": {"skill": name},
                "exact_phrases": exact_phrases,
            },
            kind="business",
        )


def _refresh_skill_index() -> None:
    command = [sys.executable, "-m", "apps.agent.skill_index"]
    print("[skill] refresh:", " ".join(command))
    subprocess.run(command, cwd=ROOT, check=True)


def _refresh_generated_configs() -> None:
    command = [sys.executable, "-m", "apps.agent.skill_control_plane", "generate"]
    print("[skill] generate:", " ".join(command))
    subprocess.run(command, cwd=ROOT, check=True)


def _generated_config_paths() -> tuple[Path, ...]:
    return (ROUTING_CONFIG,)


def _refresh_projections() -> None:
    from apps.agent import skill_governance, skill_scope

    identities = skill_scope.load_identities(SKILLS_CONFIG, root=ROOT)
    result = skill_governance.sync_projections(identities, root=ROOT)
    if result.get("status") != "ready":
        raise RuntimeError(f"Skill projection sync failed: {result}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, type=_valid_name)
    parser.add_argument("--description", required=True)
    parser.add_argument("--short-description", required=True)
    parser.add_argument("--category", required=True, type=_valid_category)
    parser.add_argument(
        "--scope",
        required=True,
        choices=("public", "workbench", "project"),
        help="authoritative structural Scope; determines Source and Host Projection",
    )
    parser.add_argument(
        "--project",
        choices=sorted(project_categories()),
        help="path owner; defaults to category for non-public skills",
    )
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument(
        "--routing",
        choices=("exact", "semantic", "internal"),
        default="semantic",
        help="register exact aliases, Workbench host semantic eligibility, or an internal-only skill",
    )
    parser.add_argument(
        "--exact-phrase",
        action="append",
        default=[],
        help="globally unique full-input alias; repeatable and only valid for --routing exact",
    )
    parser.add_argument(
        "--dependency",
        action="append",
        default=[],
        type=_valid_name,
        help="declare an existing Skill dependency; repeat for multiple dependencies",
    )
    parser.add_argument("--contract-mode", choices=("basic", "stage", "local"))
    parser.add_argument("--stages-file", help="reviewed owner Stage contract required for stage mode")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import enter_cli
    enter_cli("sn-create-skill", args, operation="create")

    mode = args.contract_mode or {"public": "basic", "workbench": "stage", "project": "local"}[args.scope]
    expected = {"public": "basic", "workbench": "stage"}.get(args.scope)
    if expected and mode != expected:
        raise SystemExit(f"{args.scope} requires contract_mode={expected}")
    if (args.scope == "public" and not args.name.startswith("wb-")) or (args.scope == "workbench" and not args.name.startswith("sn-")):
        raise SystemExit("Public names require wb-*; Workbench names require sn-*")
    if args.scope == "project" and args.name.startswith(("wb-", "sn-")):
        raise SystemExit("Project names cannot use reserved wb-/sn- prefixes")
    stage_content = None
    entry_stages = None
    if mode == "stage":
        if not args.stages_file:
            raise SystemExit("stage mode requires --stages-file; do not create an empty Stage contract")
        from apps.agent import portable_stages
        document = portable_stages.load_document(Path(args.stages_file))
        if document["skill"] != args.name:
            raise SystemExit("Stage owner must match the new Skill name")
        stage_content = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
        entry_stages = {name: name for name in document["stages"]}
        entry_stages["default"] = next(iter(document["stages"]))
    elif args.stages_file:
        raise SystemExit("--stages-file requires stage mode")

    project = args.project or (
        args.category if args.scope == "project" and args.category in project_categories() else ""
    )
    if args.scope == "project" and not project:
        raise SystemExit("--scope project requires --project or a Project category")
    if args.scope != "project" and project:
        raise SystemExit("--project is only valid with --scope project")
    if args.scope == "project" and args.category != project:
        raise SystemExit("Project Skill category must match --project")
    if args.scope == "public" and args.category != "public":
        raise SystemExit("Public Skill category must be public")
    if project and args.routing == "internal":
        raise SystemExit("project-owned skills cannot use --routing internal")
    if args.routing == "internal" and args.scope != "workbench":
        raise SystemExit("--routing internal is only valid for Workbench Scope")
    dependencies = tuple(args.dependency)
    if len(set(dependencies)) != len(dependencies):
        raise SystemExit("--dependency values must not contain duplicates")
    if args.name in dependencies:
        raise SystemExit("a Skill cannot depend on itself")
    skill_dir = (
        PUBLIC_DIR / args.name
        if args.scope == "public"
        else WORKBENCH_DIR / args.name
        if args.scope == "workbench"
        else ROOT / project / "skills" / args.name
    )
    skill_file = skill_dir / "SKILL.md"
    openai_file = skill_dir / "agents" / "openai.yaml"
    content = _render(
        args.name,
        args.description,
        args.short_description,
        "workbench" if args.scope == "workbench" else args.category,
        args.scope,
    )
    openai_content = _render_openai(args.name, args.short_description)
    skills_payload = _load_config(SKILLS_CONFIG)
    existing_identities = skill_scope.identities_from_payload(
        skills_payload,
        root=ROOT,
        project_ids=set(project_categories()),
    )
    if args.name in existing_identities:
        raise SystemExit(f"skill already configured: {args.name}")
    candidate_identity = skill_scope.SkillIdentity(
        name=args.name,
        scope=args.scope,
        project=project or None,
        source=skill_dir,
        projection=skill_scope.projection_for(
            args.name,
            args.scope,
            project=project or None,
            root=ROOT,
        ),
        dependencies=dependencies,
        enabled=True,
    )
    dependency_issues = skill_scope.dependency_findings(
        {**existing_identities, args.name: candidate_identity}
    )
    if dependency_issues:
        raise SystemExit(dependency_issues[0].message)
    control_plane = skills_payload.get("control_plane")
    if not isinstance(control_plane, dict) or not isinstance(control_plane.get("routing"), dict):
        raise SystemExit(f"missing control_plane.routing: {SKILLS_CONFIG.relative_to(ROOT)}")
    routing_payload = control_plane["routing"]
    _validate_routing_request(
        args.name,
        args.routing,
        args.exact_phrase,
        routing_payload,
    )

    if skill_dir.exists():
        raise SystemExit(f"skill directory already exists: {skill_dir.relative_to(ROOT)}")

    _print_name_warnings(args.name, args.category)

    if not args.allow_write:
        print(f"[dry-run] would create: {skill_file.relative_to(ROOT)}")
        print(content)
        print(f"[dry-run] would create: {openai_file.relative_to(ROOT)}")
        print(openai_content)
        print(
            f"[dry-run] would register routing={args.routing}; "
            f"scope={args.scope}; dependencies={list(dependencies)}"
        )
        return 0

    snapshots = {
        path: path.read_bytes() if path.exists() else None
        for path in (SKILLS_CONFIG, INDEX_PATH, *_generated_config_paths())
    }
    try:
        openai_file.parent.mkdir(parents=True, exist_ok=False)
        skill_file.write_text(content, encoding="utf-8")
        if stage_content is not None:
            (skill_dir / "stages.yaml").write_text(stage_content, encoding="utf-8")
        openai_file.write_text(openai_content, encoding="utf-8")
        _update_skills_config(
            args.name,
            structural_scope=args.scope,
            project=project,
            dependencies=dependencies,
            internal=args.routing == "internal",
            contract_mode=mode,
            entry_stages=entry_stages,
        )
        _update_routing(args.name, args.routing, args.exact_phrase)
        candidate_payload = _load_config(SKILLS_CONFIG)
        identities = skill_scope.identities_from_payload(
            candidate_payload,
            root=ROOT,
            project_ids=set(project_categories()),
        )
        dependency_issues = skill_scope.dependency_findings(identities)
        if dependency_issues:
            raise SystemExit(dependency_issues[0].message)
        if args.scope == "public":
            portability_issues = skill_scope.public_portability_findings(
                identities[args.name]
            )
            if portability_issues:
                raise SystemExit(portability_issues[0].message)
        _refresh_generated_configs()
        _refresh_skill_index()
        load_routing_config(ROUTING_CONFIG, INDEX_PATH)
        _refresh_projections()
    except BaseException as exc:
        shutil.rmtree(skill_dir, ignore_errors=True)
        for path, content_snapshot in snapshots.items():
            if content_snapshot is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(content_snapshot)
        try:
            _refresh_projections()
        except Exception:
            pass
        print(
            f"[skill] rolled back: {skill_dir.relative_to(ROOT)} not created ({exc})",
            file=sys.stderr,
        )
        raise
    print(f"[skill] created: {skill_file.relative_to(ROOT)}")
    print(f"[skill] created: {openai_file.relative_to(ROOT)}")
    print(f"[skill] registered: routing={args.routing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
