#!/usr/bin/env python3
"""Standalone wb-repo command dispatcher."""

from __future__ import annotations

import sys

import health


def _usage() -> str:
    return "\n".join(
        (
            "usage: python3 scripts/repo.py [--project <project>] health ...",
            "",
            "Commands:",
            "  health  Run or preview the repository health workflow.",
            "",
            "Examples:",
            "  python3 scripts/repo.py health --repo . --dry-run --json",
            "  python3 scripts/repo.py --project demo health --repo .",
        )
    )


def _extract_project(args: list[str]) -> tuple[str | None, list[str]]:
    project: str | None = None
    rest: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--project":
            if index + 1 >= len(args):
                raise ValueError("--project requires a value")
            project = args[index + 1]
            index += 2
        elif item.startswith("--project="):
            project = item.split("=", 1)[1]
            index += 1
        else:
            rest.append(item)
            index += 1
    return project, rest


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args or raw_args[0] in {"-h", "--help"}:
        print(_usage())
        return 0
    try:
        project, args = _extract_project(raw_args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if not args or args[0] in {"-h", "--help"}:
        print(_usage())
        return 0
    command, rest = args[0], args[1:]
    if command == "health":
        health_args = (["--project", project] if project else []) + ["run", *rest]
        return health.main(health_args)
    print(f"unknown wb-repo command: {command}", file=sys.stderr)
    print(_usage(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
