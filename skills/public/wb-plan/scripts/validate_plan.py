#!/usr/bin/env python3
"""Deterministically validate a ready Markdown planning artifact produced by wb-plan."""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Iterable


FRONTMATTER_RE = re.compile(r"\A---\n(?P<body>.*?)\n---(?:\n|\Z)", re.DOTALL)
HEADING_RE = re.compile(r"^## (?P<name>[^#].*?)\s*$", re.MULTILINE)
TASK_RE = re.compile(r"^### (?P<id>T[1-9]\d*):\s+(?P<name>.+?)\s*$", re.MULTILINE)
AC_RE = re.compile(r"^-\s+(AC[1-9]\d*):\s+\S", re.MULTILINE)
VERIFICATION_RE = re.compile(r"^-\s+(V[1-9]\d*)\s*\(([^)]*)\):\s+\S", re.MULTILINE)
REQUIRED_METADATA = {
    "plan_state": "ready",
    "review_status": "pass",
    "blocking_questions": "0",
    "decision_complete": "true",
    "execution_ready": "true",
    "source_of_truth": "true",
}
REQUIRED_SECTIONS = (
    "Objective",
    "Scope",
    "Proposed Design",
    "Execution Plan",
    "Dependencies",
    "Acceptance Criteria",
    "Verification Strategy",
    "Handoff",
)
REQUIRED_TASK_FIELDS = (
    "Objective",
    "Depends on",
    "Affected components",
    "Changes",
    "Outputs",
    "Side effects",
    "Required authorization",
    "Authorization provenance",
    "Preconditions",
    "Recovery/readback",
    "Completion evidence",
    "Acceptance",
    "Verification",
    "Parallelizable",
)
REQUIRED_HANDOFF_FIELDS = (
    "Review status",
    "Start with",
    "Fixed decisions",
    "Remaining assumptions",
    "Do not redesign",
    "Plan correction",
)
PLACEHOLDER_RE = re.compile(
    r"<(?:stable-kebab-id|light\|standard\|deep|YYYY-MM-DD|title|What outcome|Only context|"
    r"Required observable|Included capability|Explicit non-goal|Relevant compatibility|Observed fact|"
    r"Topic|Selected direction|Why\.|Material alternatives|Trade-offs|User decision|Describe only|"
    r"Outcome-oriented|Independently understandable|Facts needed|Paths, modules|Required behavior|"
    r"Required artifacts|Concrete artifacts|Task-specific risk|Observable success|Strongest practical|"
    r"Material risk|Non-blocking assumption|Only non-blocking|Decisions the execute|"
    r"Exact objective, targets|opaque-ref|authorization-ref).*?>",
    re.DOTALL,
)


def _metadata(raw: str) -> tuple[dict[str, str], str, list[str]]:
    match = FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw, ["missing YAML frontmatter"]
    values: dict[str, str] = {}
    errors: list[str] = []
    for line in match.group("body").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition(":")
        if not separator or not key.strip() or not value.strip():
            errors.append(f"invalid frontmatter line: {line}")
            continue
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values, raw[match.end() :], errors


def _section(body: str, name: str) -> str:
    start_match = re.search(rf"^## {re.escape(name)}\s*$", body, re.MULTILINE)
    if not start_match:
        return ""
    start = start_match.end()
    next_match = re.search(r"^## [^#].*?$", body[start:], re.MULTILINE)
    return body[start : start + next_match.start()] if next_match else body[start:]


def _field(block: str, name: str) -> str | None:
    match = re.search(
        rf"^-\s+(?:\*\*)?{re.escape(name)}(?:\*\*)?:\s*(.*?)\s*$",
        block,
        re.MULTILINE | re.IGNORECASE,
    )
    return match.group(1).strip() if match else None


def _task_blocks(body: str) -> list[tuple[str, str, str]]:
    section = _section(body, "Execution Plan")
    matches = list(TASK_RE.finditer(section))
    blocks: list[tuple[str, str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(section)
        blocks.append((match.group("id"), match.group("name").strip(), section[match.end() : end]))
    return blocks


def _dependencies(value: str) -> list[str]:
    if value.strip().lower() in {"none", "无", "n/a"}:
        return []
    return re.findall(r"\bT[1-9]\d*\b", value)


def _has_symlink_component(path: Path) -> bool:
    return path.is_symlink() or any(parent.is_symlink() for parent in path.parents)


def _validate_artifact_path(
    metadata: dict[str, str],
    raw_path: str | Path | None,
    errors: list[str],
    *,
    repo_root: str | Path | None = None,
) -> dict[str, str | None]:
    empty = {"scope": None, "project_id": None, "artifact_path": None}
    if raw_path is None or str(raw_path) == "-":
        return dict(empty)

    try:
        root = Path(repo_root or Path.cwd()).expanduser().resolve(strict=True)
        supplied = Path(raw_path).expanduser()
        unresolved = supplied if supplied.is_absolute() else root / supplied
        resolved = unresolved.resolve(strict=True)
        relative = resolved.relative_to(root)
    except (OSError, ValueError) as exc:
        errors.append(f"artifact path must stay inside the target repository: {exc}")
        return dict(empty)

    result: dict[str, str | None] = {"artifact_path": str(relative)}
    if _has_symlink_component(unresolved):
        errors.append("artifact path must not contain a symlink")

    artifact_path = metadata.get("artifact_path", "").strip()
    if not artifact_path:
        errors.append("frontmatter artifact_path is required for persisted plans")
    else:
        declared = Path(artifact_path)
        if declared.is_absolute() or ".." in declared.parts:
            errors.append("frontmatter artifact_path must be repo-relative and escape-free")
        elif (root / declared).resolve(strict=False) != resolved:
            errors.append("frontmatter artifact_path does not match the checked file")

    scope = metadata.get("scope", "").strip().lower()
    project_id = metadata.get("project_id", "").strip()
    result["scope"] = scope or None
    result["project_id"] = project_id or None
    if scope not in {"project", "global"}:
        errors.append("frontmatter scope must be project or global")
        return result

    if scope == "project":
        if not project_id:
            errors.append("frontmatter project_id is required when scope is project")
        elif not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", project_id):
            errors.append("frontmatter project_id must use lower-case kebab format")
    else:
        if project_id:
            errors.append("frontmatter project_id must be absent when scope is global")
    return result


def _cycle(nodes: set[str], edges: dict[str, list[str]]) -> bool:
    outgoing: dict[str, list[str]] = defaultdict(list)
    indegree = {node: 0 for node in nodes}
    for node, dependencies in edges.items():
        for dependency in dependencies:
            outgoing[dependency].append(node)
            indegree[node] += 1
    queue = deque(node for node, degree in indegree.items() if degree == 0)
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for target in outgoing[node]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    return visited != len(nodes)


def validate_text(
    raw: str,
    path: str | Path | None = None,
    *,
    repo_root: str | Path | None = None,
) -> dict[str, object]:
    metadata, body, errors = _metadata(raw)
    warnings: list[str] = []

    plan_id = metadata.get("plan_id", "")
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", plan_id):
        errors.append("frontmatter plan_id must be stable lower-case kebab format")
    if metadata.get("complexity") not in {"light", "standard", "deep"}:
        errors.append("frontmatter complexity must be light, standard, or deep")
    if metadata.get("execution_policy") not in {"continuous", "checkpoint", "manual"}:
        errors.append(
            "frontmatter execution_policy must be continuous, checkpoint, or manual"
        )
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", metadata.get("updated_at", "")):
        errors.append("frontmatter updated_at must use YYYY-MM-DD")
    for key, expected in REQUIRED_METADATA.items():
        if metadata.get(key, "").lower() != expected:
            errors.append(f"frontmatter {key} must be {expected}")

    title = re.search(r"^# Plan:\s+\S.*$", body, re.MULTILINE)
    if not title:
        errors.append("missing '# Plan: <title>' heading")
    headings = set(HEADING_RE.findall(body))
    for section_name in REQUIRED_SECTIONS:
        if section_name not in headings:
            errors.append(f"missing required section: {section_name}")
    scope = _section(body, "Scope")
    for subsection in ("In Scope", "Out of Scope"):
        if not re.search(rf"^### {re.escape(subsection)}\s*$", scope, re.MULTILINE):
            errors.append(f"Scope is missing subsection: {subsection}")

    task_blocks = _task_blocks(body)
    task_ids = [task_id for task_id, _, _ in task_blocks]
    if not task_blocks:
        errors.append("Execution Plan must contain at least one T<n> task")
    if len(task_ids) != len(set(task_ids)):
        errors.append("task ids must be unique")
    known_tasks = set(task_ids)
    task_edges: dict[str, list[str]] = {}
    task_acceptance_refs: dict[str, set[str]] = {}
    task_verification_refs: dict[str, set[str]] = {}
    for task_id, task_name, block in task_blocks:
        if not task_name:
            errors.append(f"{task_id} must have a name")
        for field in REQUIRED_TASK_FIELDS:
            value = _field(block, field)
            if value is None or not value:
                errors.append(f"{task_id} is missing field: {field}")
        provenance = _field(block, "Authorization provenance") or ""
        if provenance and not (
            provenance == "not-granted-by-plan"
            or re.fullmatch(r"(?:current-user-intent|upstream-handoff):[^\s:][^\s]*", provenance)
        ):
            errors.append(
                f"{task_id} Authorization provenance must be not-granted-by-plan or a host reference"
            )
        depends_on = _field(block, "Depends on") or ""
        dependencies = _dependencies(depends_on)
        unknown = sorted(set(dependencies) - known_tasks)
        if unknown:
            errors.append(f"{task_id} depends on unknown task(s): {', '.join(unknown)}")
        if task_id in dependencies:
            errors.append(f"{task_id} must not depend on itself")
        task_edges[task_id] = dependencies
        task_acceptance_refs[task_id] = set(
            re.findall(r"\bAC[1-9]\d*\b", _field(block, "Acceptance") or "")
        )
        task_verification_refs[task_id] = set(
            re.findall(r"\bV[1-9]\d*\b", _field(block, "Verification") or "")
        )
    if known_tasks and not any("unknown task" in item for item in errors) and _cycle(known_tasks, task_edges):
        errors.append("task dependency graph contains a cycle")

    acceptance_section = _section(body, "Acceptance Criteria")
    acceptance_ids = AC_RE.findall(acceptance_section)
    if not acceptance_ids:
        errors.append("Acceptance Criteria must contain at least one AC<n>")
    if len(acceptance_ids) != len(set(acceptance_ids)):
        errors.append("acceptance ids must be unique")
    verification_section = _section(body, "Verification Strategy")
    verification_matches = VERIFICATION_RE.findall(verification_section)
    if not verification_matches:
        errors.append("Verification Strategy must contain at least one V<n> (AC<n>) mapping")
    covered_acceptance = {
        acceptance_id
        for _, references in verification_matches
        for acceptance_id in re.findall(r"\bAC[1-9]\d*\b", references)
    }
    uncovered = sorted(set(acceptance_ids) - covered_acceptance)
    if uncovered:
        errors.append("acceptance criteria without verification mapping: " + ", ".join(uncovered))
    known_acceptance = set(acceptance_ids)
    known_verifications = {verification_id for verification_id, _ in verification_matches}
    for task_id in task_ids:
        unknown_acceptance = sorted(task_acceptance_refs[task_id] - known_acceptance)
        if unknown_acceptance:
            errors.append(
                f"{task_id} references unknown acceptance criteria: {', '.join(unknown_acceptance)}"
            )
        unknown_verifications = sorted(task_verification_refs[task_id] - known_verifications)
        if unknown_verifications:
            errors.append(
                f"{task_id} references unknown verification methods: {', '.join(unknown_verifications)}"
            )

    handoff = _section(body, "Handoff")
    for field in REQUIRED_HANDOFF_FIELDS:
        value = _field(handoff, field)
        if value is None or not value:
            errors.append(f"Handoff is missing field: {field}")
    review_status = _field(handoff, "Review status")
    if review_status and review_status.upper() != "PASS":
        errors.append("Handoff Review status must be PASS")
    start_with = _field(handoff, "Start with")
    if start_with:
        starts = re.findall(r"\bT[1-9]\d*\b", start_with)
        if not starts or any(item not in known_tasks for item in starts):
            errors.append("Handoff Start with must reference a known task")

    if PLACEHOLDER_RE.search(body) or "TODO" in body:
        errors.append("artifact contains unresolved template placeholder")
    if "Open Questions" in headings:
        warnings.append("Open Questions section exists; confirm every item is non-blocking")

    storage = _validate_artifact_path(
        metadata,
        path,
        errors,
        repo_root=repo_root,
    )

    return {
        "status": "pass" if not errors else "fail",
        "execution_ready": not errors,
        "plan_id": plan_id or None,
        "task_count": len(task_blocks),
        "acceptance_count": len(acceptance_ids),
        "verification_count": len(verification_matches),
        "errors": errors,
        "warnings": warnings,
        "artifact_path": storage["artifact_path"],
        "scope": storage["scope"],
        "project_id": storage["project_id"],
        "content_digest": "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    }


def _read(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="Validate one ready Markdown Plan")
    check.add_argument("path", help="Plan path, or '-' for stdin")
    check.add_argument(
        "--repo",
        default=".",
        help="Target repository root used to validate a persisted artifact path",
    )
    check.add_argument("--json", action="store_true", help="Emit JSON result")
    return parser


def main(argv: Iterable[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        result = validate_text(
            _read(args.path),
            None if args.path == "-" else args.path,
            repo_root=args.repo,
        )
    except (OSError, UnicodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{str(result['status']).upper()}: {result.get('plan_id') or '<unknown>'}")
        for error in result["errors"]:
            print(f"  - {error}")
        for warning in result["warnings"]:
            print(f"  - warning: {warning}")
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
