"""kb-runtime 命令入口：项目参数解析、model profile 注入与 CLI 直达。

以 `.bin/agent_python kb-runtime ...`（注册表 argv `-m apps.knowledge`）启动；
解释器、PYTHONPATH 与依赖门禁由统一执行入口保证。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

from apps.workspace import project_scope
from apps.workspace.paths import WB_ROOT


READ_ONLY_ALL_COMMANDS = {"status", "doctor", "search", "read", "related"}
# 不依赖 --project 的全局只读命令（继承当前 WB_PROJECT 环境语义）。
PROJECTLESS_COMMANDS = READ_ONLY_ALL_COMMANDS | {"validate-config"}
MODEL_PROFILE_ENV = "WB_KNOWLEDGE_MODEL_PROFILE"
MODEL_PROFILES = {"medium", "high"}


def _extract_project_arg(argv: list[str]) -> tuple[str | None, list[str]]:
    out: list[str] = []
    project: str | None = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--project":
            if index + 1 >= len(argv):
                raise SystemExit("--project requires a value")
            project = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--project="):
            project = arg.split("=", 1)[1]
            index += 1
            continue
        out.append(arg)
        index += 1
    return project, out


def _extract_model_profile_arg(argv: list[str]) -> tuple[str | None, list[str]]:
    out: list[str] = []
    profile: str | None = None
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--model-profile":
            if index + 1 >= len(argv):
                raise SystemExit("--model-profile requires a value")
            profile = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--model-profile="):
            profile = arg.split("=", 1)[1]
            index += 1
            continue
        out.append(arg)
        index += 1
    return profile, out


def _first_command(argv: list[str]) -> str:
    for arg in argv:
        if not arg.startswith("-"):
            return arg
    return ""


def _has_help(argv: list[str]) -> bool:
    return any(arg in {"-h", "--help"} for arg in argv)


def _run_all_projects(argv: list[str]) -> int:
    command = _first_command(argv)
    if command not in READ_ONLY_ALL_COMMANDS:
        print("--project all only supports read-only commands: status, doctor, search, read, related", file=sys.stderr)
        return 2
    wants_json = "--json" in argv
    results: dict[str, object] = {}
    exit_code = 0
    for project_id in project_scope.project_ids():
        proc = subprocess.run(
            [sys.executable, "-m", "apps.knowledge", "--project", project_id, *argv],
            cwd=str(WB_ROOT),
            text=True,
            capture_output=True,
            check=False,
        )
        exit_code = max(exit_code, proc.returncode)
        if wants_json:
            try:
                results[project_id] = json.loads(proc.stdout)
            except Exception:
                results[project_id] = {
                    "ok": proc.returncode == 0,
                    "stdout": proc.stdout,
                    "stderr": proc.stderr,
                }
        else:
            print(f"== {project_id} ==")
            print(proc.stdout, end="")
            if proc.stderr:
                print(proc.stderr, end="", file=sys.stderr)
    if wants_json:
        print(json.dumps({"ok": exit_code == 0, "projects": results}, ensure_ascii=False, indent=2))
    return exit_code


def main(argv: list[str] | None = None) -> int:
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    project, remaining_argv = _extract_project_arg(effective_argv)
    model_profile, remaining_argv = _extract_model_profile_arg(remaining_argv)
    if model_profile is not None:
        if model_profile not in MODEL_PROFILES:
            allowed = ", ".join(sorted(MODEL_PROFILES))
            print(f"invalid --model-profile: {model_profile}; expected one of: {allowed}", file=sys.stderr)
            return 2
        os.environ[MODEL_PROFILE_ENV] = model_profile
    try:
        resolution = project_scope.resolve_project_detail(project, allow_all=True)
        resolved = resolution.project_id
    except project_scope.ProjectScopeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2

    if resolved == "all":
        return _run_all_projects(remaining_argv)
    if resolved:
        project_scope.apply_knowledge_env(resolved, source=resolution.source or "active")
    elif (
        _first_command(remaining_argv) not in PROJECTLESS_COMMANDS
        and _first_command(remaining_argv)
        and not _has_help(remaining_argv)
    ):
        allowed = ", ".join(project_scope.project_ids())
        print(
            "project is required for kb-runtime; "
            f"use --project one of: {allowed}, or --project all for read-only aggregate commands",
            file=sys.stderr,
        )
        return 2

    from apps.knowledge.cli import main as cli_main

    if argv is None:
        sys.argv = [sys.argv[0], *remaining_argv]
        return int(cli_main())
    return int(cli_main(remaining_argv))


if __name__ == "__main__":
    raise SystemExit(main())
