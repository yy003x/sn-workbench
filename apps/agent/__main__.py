"""Module entrypoint for Agent control-plane tools."""
from __future__ import annotations

import sys
from collections.abc import Callable

from apps.agent import learning


def _run_module(main_func: Callable[[], int], command: str, args: list[str]) -> int:
    original_argv = sys.argv[:]
    sys.argv = [f"apps.agent {command}", *args]
    try:
        return main_func()
    finally:
        sys.argv = original_argv


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        print(
            "usage: python -m apps.agent "
            "{finalize|learning|rules|doctor|context|skills|skill-route|skill-index|skill-doctor|skill-governance|skill-routing-evaluate|tools} ..."
        )
        return 0
    command, rest = args[0], args[1:]
    if command == "finalize":
        from apps.agent import finalize

        return finalize.main(rest)
    if command == "learning":
        return learning.main(rest)
    if command == "rules":
        from apps.agent import rules_manager

        return rules_manager.main(rest)
    if command == "doctor":
        from apps.agent import doctor

        return doctor.main(rest)
    if command == "context":
        return _run_context(rest)
    if command in {"skill", "skills"}:
        return _run_skills(rest)
    if command == "skill-index":
        from apps.agent import skill_index

        return _run_module(skill_index.main, command, rest)
    if command == "skill-doctor":
        from apps.agent import skill_doctor

        return _run_module(skill_doctor.main, command, rest)
    if command == "skill-governance":
        from apps.agent import skill_governance

        return skill_governance.main(rest)
    if command in {"skill-routing-regression", "routing-regression"}:
        from apps.agent import skill_routing_regression

        return skill_routing_regression.main(rest)
    if command in {"skill-routing-evaluate", "routing-evaluate"}:
        from apps.agent import skill_routing_evaluate

        return skill_routing_evaluate.main(rest)
    if command in {"skill-route", "route-skill"}:
        from apps.agent import skill_router

        return skill_router.main(rest)
    if command in {"tool", "tools"}:
        from apps.agent import tool_registry

        return tool_registry.main(rest)
    print(f"unknown command: {command}", file=sys.stderr)
    return 2


def _run_context(args: list[str]) -> int:
    if not args or args[0] in {"-h", "--help"}:
        print("usage: python -m apps.agent context {project-summary} ...")
        return 0
    command, rest = args[0], args[1:]
    if command in {"project-summary", "summary"}:
        from apps.agent import context_project_summary

        return context_project_summary.main(rest)
    print(f"unknown context command: {command}", file=sys.stderr)
    return 2


def _run_skills(args: list[str]) -> int:
    if not args or args[0] in {"-h", "--help"}:
        print("usage: python -m apps.agent skills {index|doctor|governance|route|routing-regression|evaluate} ...")
        return 0
    command, rest = args[0], args[1:]
    if command == "index":
        from apps.agent import skill_index

        return _run_module(skill_index.main, command, rest)
    if command == "doctor":
        from apps.agent import skill_doctor

        return _run_module(skill_doctor.main, command, rest)
    if command == "governance":
        from apps.agent import skill_governance

        return skill_governance.main(rest)
    if command in {"routing-regression", "route-regression"}:
        from apps.agent import skill_routing_regression

        return skill_routing_regression.main(rest)
    if command == "route":
        from apps.agent import skill_router

        return skill_router.main(rest)
    if command in {"evaluate", "routing-evaluate"}:
        from apps.agent import skill_routing_evaluate

        return skill_routing_evaluate.main(rest)
    print(f"unknown skills command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
