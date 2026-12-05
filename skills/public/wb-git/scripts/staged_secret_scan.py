#!/usr/bin/env python3
"""扫描 staged 或 whole-worktree 新增内容中的疑似真实凭证，不输出原始命中值。"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


HIGH_CONFIDENCE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private-key",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("api-secret", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    (
        "jwt",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}\b"
        ),
    ),
    (
        "bearer-token",
        re.compile(r"\bbearer[ \t]+[A-Za-z0-9._~+/=-]{20,}\b", re.IGNORECASE),
    ),
)

ASSIGNMENT_PATTERN = re.compile(
    r"""
    \b(?P<key>
        token|secret|api[ _-]?key|password|passwd|pwd|cookie|authorization|
        bearer|private[ _-]?key|webhook|jwt
    )\b
    ["']?[ \t]*[:=][ \t]*["']?
    (?P<value>[^\s"'`,;#]{8,})
    """,
    re.IGNORECASE | re.VERBOSE,
)

SAFE_VALUE_MARKERS = (
    "example",
    "sample",
    "placeholder",
    "redacted",
    "changeme",
    "change-me",
    "replace_me",
    "replace-me",
    "your_",
    "your-",
    "dummy",
    "fixture",
    "test-only",
    "getenv",
    "os.environ",
    "process.env",
    "secret_env",
)

SENSITIVE_FILE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dotenv-file", re.compile(r"(^|/)\.env(?:\..+)?$", re.IGNORECASE)),
    ("private-key-file", re.compile(r"(^|/)(?:id_rsa|id_ed25519)$", re.IGNORECASE)),
    ("private-key-file", re.compile(r"\.(?:pem|p12|pfx|key)$", re.IGNORECASE)),
    ("credential-file", re.compile(r"(^|/)credentials\.json$", re.IGNORECASE)),
    (
        "credential-file",
        re.compile(r"(^|/)service[-_]?account(?:[-_].*)?\.json$", re.IGNORECASE),
    ),
)

SAFE_DOTENV_SUFFIXES = (".example", ".sample", ".template")
HUNK_PATTERN = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class Finding:
    category: str
    path: str
    line: int | None = None


class ScanError(RuntimeError):
    pass


def _run_git(
    repo: Path,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    process = subprocess.run(
        ["git", "-C", os.fspath(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and process.returncode != 0:
        command = "git " + " ".join(args[:3])
        raise ScanError(f"{command} failed with exit code {process.returncode}")
    return process


def _staged_paths(repo: Path) -> list[str]:
    output = _run_git(
        repo,
        "diff",
        "--cached",
        "--name-only",
        "--diff-filter=ACMR",
        "-z",
        "--",
    ).stdout
    return [os.fsdecode(item) for item in output.split(b"\0") if item]


def _parse_added_lines(output: bytes) -> list[tuple[int, str]]:
    added: list[tuple[int, str]] = []
    new_line: int | None = None
    for raw_line in output.decode("utf-8", errors="replace").splitlines():
        hunk = HUNK_PATTERN.match(raw_line)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if new_line is None:
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            added.append((new_line, raw_line[1:]))
            new_line += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            continue
        elif raw_line.startswith(" "):
            new_line += 1
    return added


def _added_lines(repo: Path, path: str) -> list[tuple[int, str]]:
    output = _run_git(
        repo,
        "diff",
        "--cached",
        "--no-ext-diff",
        "--unified=0",
        "--no-color",
        "--diff-filter=ACMR",
        "--",
        path,
    ).stdout
    return _parse_added_lines(output)


def _worktree_paths(repo: Path) -> list[tuple[str, bool]]:
    output = _run_git(
        repo,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
    ).stdout
    fields = output.split(b"\0")
    entries: dict[str, bool] = {}
    index = 0
    while index < len(fields):
        field = fields[index]
        index += 1
        if not field:
            continue
        if len(field) < 4 or field[2:3] != b" ":
            raise ScanError("unable to parse git status --porcelain=v1 -z")
        status = field[:2].decode("ascii", errors="strict")
        path = os.fsdecode(field[3:])
        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            if index >= len(fields) or not fields[index]:
                raise ScanError("rename/copy status is missing its source path")
            index += 1
        entries[path] = status == "??"
    return sorted(entries.items())


def _worktree_added_lines(repo: Path, path: str) -> list[tuple[int, str]]:
    has_head = (
        _run_git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode == 0
    )
    common = (
        "--no-ext-diff",
        "--unified=0",
        "--no-color",
        "--diff-filter=ACMR",
    )
    if has_head:
        output = _run_git(repo, "diff", "HEAD", *common, "--", path).stdout
        return _parse_added_lines(output)

    cached = _run_git(repo, "diff", "--cached", *common, "--", path).stdout
    unstaged = _run_git(repo, "diff", *common, "--", path).stdout
    return _parse_added_lines(cached) + _parse_added_lines(unstaged)


def _untracked_lines(repo: Path, path: str) -> list[tuple[int, str]]:
    target = repo / path
    if target.is_symlink() or not target.is_file():
        return []
    try:
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            return [(line_number, line.rstrip("\r\n")) for line_number, line in enumerate(handle, 1)]
    except OSError as exc:
        raise ScanError(f"unable to read untracked file: {json.dumps(path)}") from exc


def _is_safe_assignment_value(value: str) -> bool:
    lowered = value.casefold()
    if any(marker in lowered for marker in SAFE_VALUE_MARKERS):
        return True
    if value.startswith(("${", "$", "<", "{{")):
        return True
    if any(character in value for character in "(){}[]"):
        return True
    return False


def _filename_findings(path: str) -> list[Finding]:
    lowered = path.casefold()
    findings: list[Finding] = []
    for category, pattern in SENSITIVE_FILE_PATTERNS:
        if not pattern.search(path):
            continue
        if category == "dotenv-file" and lowered.endswith(SAFE_DOTENV_SUFFIXES):
            continue
        findings.append(Finding(category=category, path=path))
    return findings


def _content_findings(path: str, line_number: int, line: str) -> list[Finding]:
    findings: list[Finding] = []
    for category, pattern in HIGH_CONFIDENCE_PATTERNS:
        if pattern.search(line):
            findings.append(Finding(category=category, path=path, line=line_number))

    for assignment in ASSIGNMENT_PATTERN.finditer(line):
        if _is_safe_assignment_value(assignment.group("value")):
            continue
        key = assignment.group("key").casefold().replace(" ", "-").replace("_", "-")
        findings.append(Finding(category=f"{key}-assignment", path=path, line=line_number))
    return findings


def scan(repo: Path, *, worktree: bool = False) -> tuple[list[str], list[Finding]]:
    root = Path(
        _run_git(repo, "rev-parse", "--show-toplevel").stdout.decode().strip()
    ).resolve()
    if worktree:
        entries = _worktree_paths(root)
    else:
        entries = [(path, False) for path in _staged_paths(root)]
    findings: set[Finding] = set()
    scanned_paths: list[str] = []
    for path, untracked in entries:
        target = root / path
        if worktree and not target.exists() and not target.is_symlink():
            continue
        scanned_paths.append(path)
        findings.update(_filename_findings(path))
        if worktree and untracked:
            added_lines = _untracked_lines(root, path)
        elif worktree:
            added_lines = _worktree_added_lines(root, path)
        else:
            added_lines = _added_lines(root, path)
        for line_number, line in added_lines:
            findings.update(_content_findings(path, line_number, line))
    return scanned_paths, sorted(
        findings,
        key=lambda item: (item.path, item.line or 0, item.category),
    )


def _display_path(path: str) -> str:
    return json.dumps(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Scan staged or whole-worktree added lines for likely real credentials "
            "without printing values."
        )
    )
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument(
        "--worktree",
        action="store_true",
        help="scan all tracked and non-ignored worktree changes before model planning",
    )
    args = parser.parse_args(argv)
    scope = "worktree" if args.worktree else "staged"

    try:
        paths, findings = scan(args.repo, worktree=args.worktree)
    except (OSError, ScanError) as exc:
        print(f"{scope} secret scan: error: {exc}", file=sys.stderr)
        return 2

    if findings:
        print(
            f"{scope} secret scan: blocked ({len(findings)} candidate(s))",
            file=sys.stderr,
        )
        for finding in findings:
            location = _display_path(finding.path)
            if finding.line is not None:
                location = f"{location}:{finding.line}"
            print(f"- {finding.category}: {location}", file=sys.stderr)
        return 1

    print(f"{scope} secret scan: clean ({len(paths)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
