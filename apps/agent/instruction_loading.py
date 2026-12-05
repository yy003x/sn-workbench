"""Validate the repository's Codex/Claude instruction projections."""

from __future__ import annotations

import argparse
from pathlib import Path

from apps.workspace.paths import WB_ROOT


PROJECTS: tuple[str, ...] = ()


def validation_errors(root: Path = WB_ROOT) -> list[str]:
    errors: list[str] = []
    root_agents = root / "AGENTS.md"
    root_claude = root / "CLAUDE.md"
    if not root_agents.is_file():
        errors.append("missing root AGENTS.md")
    if not root_claude.is_symlink() or root_claude.readlink() != Path("AGENTS.md"):
        errors.append("root CLAUDE.md must be a relative symlink to AGENTS.md")
    for project in PROJECTS:
        project_root = root / project
        if not (project_root / "AGENTS.md").is_file():
            errors.append(f"missing {project}/AGENTS.md")
        claude = project_root / "CLAUDE.md"
        try:
            content = claude.read_text(encoding="utf-8")
        except OSError:
            errors.append(f"missing {project}/CLAUDE.md")
            continue
        if content != "@AGENTS.md\n":
            errors.append(f"{project}/CLAUDE.md must contain exactly @AGENTS.md")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="validate Agent instruction loading")
    parser.add_argument("--check", action="store_true")
    parser.parse_args(argv)
    errors = validation_errors()
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    print(f"PASS: root symlink and {len(PROJECTS)} project Claude imports")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
