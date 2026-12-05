#!/usr/bin/env python3
"""Render the self-contained wb-git.commit prompt without changing Git state."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from pathlib import PurePosixPath
import subprocess
import sys
from typing import Sequence


SKILL_DIR = Path(__file__).resolve().parent.parent
PROMPT_PATH = SKILL_DIR / "prompts" / "commit.md"
STAGES_PATH = SKILL_DIR / "stages.yaml"
COMMIT_MESSAGE_HELPER = SKILL_DIR / "scripts" / "commit-staged-message.sh"


class RenderError(ValueError):
    pass


def git_root(candidate: Path) -> Path:
    process = subprocess.run(
        ["git", "-C", str(candidate), "rev-parse", "--show-toplevel"],
        text=True,
        capture_output=True,
        check=False,
    )
    if process.returncode != 0:
        raise RenderError("target is not inside a Git worktree")
    return Path(process.stdout.strip()).resolve()


def load_contract() -> tuple[str, dict[str, object]]:
    try:
        prompt = PROMPT_PATH.read_text(encoding="utf-8").strip()
        stages = json.loads(STAGES_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RenderError(f"unable to load skill-local commit contract: {exc}") from exc
    if stages.get("schema_version") != "portable-skill-stages/v1":
        raise RenderError("stages schema is invalid")
    commit = stages.get("stages", {}).get("commit")
    if not isinstance(commit, dict) or commit.get("effects") != {"class": "repo_write"}:
        raise RenderError("wb-git.commit stage is missing or invalid")
    if not prompt:
        raise RenderError("commit prompt is empty")
    return prompt, commit


def _authorization_ref(value: str) -> str:
    reference = value.strip()
    if not reference:
        raise RenderError("authorization_ref must be a non-empty Host-provided reference")
    if len(reference) > 1024 or any(ord(character) < 32 for character in reference):
        raise RenderError("authorization_ref must be an opaque single-line reference")
    return reference


def _literal_pathspecs(values: Sequence[str]) -> list[str]:
    normalized: list[str] = []
    for raw in values:
        value = raw.strip()
        if not value:
            raise RenderError("scoped pathspec must not be empty")
        if any(ord(character) < 32 for character in value):
            raise RenderError("scoped pathspec must not contain control characters")
        if value.startswith(":"):
            raise RenderError("scoped pathspec magic is forbidden")
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts:
            raise RenderError("scoped pathspec must stay relative to target_root")
        rendered = path.as_posix()
        if rendered in {"", "."}:
            raise RenderError("scoped pathspec must select a bounded path")
        if rendered in normalized:
            raise RenderError(f"duplicate scoped pathspec: {rendered}")
        normalized.append(rendered)
    return normalized


def _scope(
    mode: str,
    *,
    pathspecs: Sequence[str],
    staged_only: bool,
) -> dict[str, object]:
    paths = _literal_pathspecs(pathspecs)
    if mode == "whole_worktree":
        if paths or staged_only:
            raise RenderError(
                "whole_worktree scope cannot include pathspecs or staged_only"
            )
        return {"mode": "whole_worktree"}
    if mode != "scoped":
        raise RenderError(f"unsupported scope mode: {mode}")
    if bool(paths) == staged_only:
        raise RenderError(
            "scoped mode requires exactly one selector: pathspecs or staged_only"
        )
    if staged_only:
        return {"mode": "scoped", "staged_only": True}
    return {"mode": "scoped", "pathspecs": paths}


def render(
    repo: Path,
    authorization_ref: str,
    operator_instruction: str | None = None,
    *,
    scope_mode: str = "whole_worktree",
    pathspecs: Sequence[str] = (),
    staged_only: bool = False,
) -> str:
    reference = _authorization_ref(authorization_ref)
    task_scope = _scope(
        scope_mode,
        pathspecs=pathspecs,
        staged_only=staged_only,
    )
    prompt, stage = load_contract()
    root = git_root(repo.resolve())
    task: dict[str, object] = {
        "schema_version": "AGENT_TASK_V1",
        "task": "wb-git.commit",
        "input_mode": "repo_discovery",
        "target_root": str(root),
        "effects": stage["effects"],
        "authorization_ref": reference,
        "scope": task_scope,
        "commit_message_helper": str(COMMIT_MESSAGE_HELPER.resolve()),
    }
    if operator_instruction and operator_instruction.strip():
        task["operator_instruction"] = operator_instruction.strip()
    return f"{prompt}\n\n## AGENT_TASK_V1\n\n```json\n{json.dumps(task, ensure_ascii=False, indent=2)}\n```\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render a self-contained wb-git.commit task; never write Git state"
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument(
        "--authorization-ref",
        required=True,
        help="opaque reference supplied by a Host that separately validated current user intent",
    )
    parser.add_argument(
        "--scope",
        choices=("whole_worktree", "scoped"),
        default="whole_worktree",
    )
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument(
        "--path",
        action="append",
        default=[],
        dest="pathspecs",
        help="repo-relative literal pathspec; repeat for scoped mode",
    )
    selector.add_argument("--staged-only", action="store_true")
    parser.add_argument("--operator-instruction")
    args = parser.parse_args(argv)
    try:
        sys.stdout.write(
            render(
                args.repo,
                args.authorization_ref,
                args.operator_instruction,
                scope_mode=args.scope,
                pathspecs=args.pathspecs,
                staged_only=args.staged_only,
            )
        )
        return 0
    except (OSError, RenderError) as exc:
        print(f"render-commit-task: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
