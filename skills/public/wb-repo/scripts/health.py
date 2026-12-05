#!/usr/bin/env python3
"""Prepare, validate, and persist a standalone repository health report."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from typing import Any

from runtime import (
    AgentTaskError,
    atomic_write_text,
    render_agent_task,
    render_subagent_request,
    read_host_result,
    validate_subagent_result_executor,
)


SKILL_DIR = Path(__file__).resolve().parent.parent
PROMPT_FILE = SKILL_DIR / "references" / "health-prompt.md"
EXECUTION_STAGE = "wb-repo.health_scan"
GENERATED_BY = "wb-repo/health"
HEALTH_SECTION_TITLES = (
    "当前状态",
    "最近变化",
    "未提交改动理解",
    "待完善项",
    "风险和不一致",
    "今日建议",
    "仍需人工判断",
)


@dataclass(frozen=True)
class HealthPlan:
    project_id: str
    project_source: str
    repo: Path
    output_path: Path
    prompt: str
    prepared_at: datetime


def _now() -> datetime:
    return datetime.now().astimezone()


def _display_path(path: Path) -> str:
    return str(path.resolve(strict=False))


def _resolve_repo(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    path = (Path.cwd() / path).resolve() if not path.is_absolute() else path.resolve()
    if not path.is_dir():
        raise ValueError(f"repo path is not a directory: {path}")
    return path


def _project_id(raw: str | None, repo: Path) -> tuple[str, str]:
    value = str(raw or "").strip()
    if value:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value):
            raise ValueError("project id 只能包含字母、数字、点、下划线和连字符")
        return value, "explicit"
    inferred = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.name).strip("-._")
    return (inferred or "repository"), "repo-name"


def _resolve_output_path(repo: Path, raw: str | None, *, now: datetime) -> Path:
    output_root = (repo / "outputs" / "wb-repo" / "health").resolve()
    if raw:
        candidate = Path(raw).expanduser()
        candidate = (repo / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        if candidate != repo and repo not in candidate.parents:
            raise ValueError(f"output path must be under repository: {candidate}")
        return candidate
    return output_root / f"{now.strftime('%Y-%m-%d-%H%M%S')}-health.md"


def _build_prompt(*, project_id: str, repo: Path, now: datetime, extra: str = "") -> str:
    template = PROMPT_FILE.read_text(encoding="utf-8")
    prompt = (
        template.replace("{{SCAN_DATE}}", now.isoformat(timespec="seconds"))
        .replace("{{PROJECT_ID}}", project_id)
        .replace("{{REPO_PATH}}", _display_path(repo))
    )
    if extra.strip():
        prompt += f"\n\n## 用户补充要求\n\n{extra.strip()}\n"
    return prompt


def build_plan(args: argparse.Namespace) -> HealthPlan:
    repo = _resolve_repo(args.repo)
    prepared_at = (
        datetime.fromisoformat(args.prepared_at).astimezone()
        if getattr(args, "prepared_at", None)
        else _now()
    )
    project_id, project_source = _project_id(args.project, repo)
    return HealthPlan(
        project_id=project_id,
        project_source=project_source,
        repo=repo,
        output_path=_resolve_output_path(repo, args.output, now=prepared_at),
        prompt=_build_prompt(
            project_id=project_id,
            repo=repo,
            now=prepared_at,
            extra=args.extra or "",
        ),
        prepared_at=prepared_at,
    )


def normalize_health_report(text: str) -> str:
    candidate = str(text or "").strip()
    if not re.search(r"(?m)^#\s+每日扫描\s+-\s+\S+\s*$", candidate):
        raise ValueError("health report 缺少 '# 每日扫描 - <date>' 标题")
    matches: list[re.Match[str]] = []
    for title in HEALTH_SECTION_TITLES:
        match = re.search(rf"(?m)^##\s+{re.escape(title)}\s*$", candidate)
        if match is None:
            raise ValueError(f"health report 缺少二级标题: {title}")
        matches.append(match)
    if [match.start() for match in matches] != sorted(match.start() for match in matches):
        raise ValueError("health report 章节顺序不符合契约")
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(candidate)
        if not candidate[match.end() : end].strip():
            raise ValueError(f"health report 章节为空: {HEALTH_SECTION_TITLES[index]}")
    return candidate


def _subagent_request(plan: HealthPlan) -> dict[str, object]:
    stage_prompt = render_agent_task(
        task=EXECUTION_STAGE,
        target_root=plan.repo,
        objective="对当前整个仓库执行 proactive、repo-wide 健康与风险扫描。",
        instructions=plan.prompt,
        input_mode="repo_discovery",
        side_effects="read_only",
        completion="返回符合固定章节契约的中文仓库健康报告。",
    )
    return render_subagent_request(
        stage=EXECUTION_STAGE,
        prompt=stage_prompt,
    )


def _report_text(plan: HealthPlan, body: str, *, executor: str, receipt: dict | None = None) -> str:
    header = "\n".join(
        (
            "---",
            'title: "仓库健康扫描"',
            f'generated_at: "{plan.prepared_at.isoformat(timespec="seconds")}"',
            f'project: "{plan.project_id}"',
            f'repo: "{_display_path(plan.repo)}"',
            f'execution_stage: "{EXECUTION_STAGE}"',
            f'executor: "{executor}"',
            *(
                f"{key}: {json.dumps(receipt[key], ensure_ascii=False)}"
                for key in ("runner", "profile", "request_digest", "result_digest", "attempt_id")
                if receipt is not None and key in receipt
            ),
            'status: "success"',
            f'generated_by: "{GENERATED_BY}"',
            "---",
            "",
        )
    )
    return header + body.strip() + "\n"


def run_health(
    plan: HealthPlan,
    *,
    host_result_file: str | None = None,
    content_digest: str | None = None,
    host_executor: str | None = None,
    host_fallback_reason: str | None = None,
    host_receipt_file: str | None = None,
) -> dict[str, Any]:
    request = _subagent_request(plan)
    common = {
        "project_id": plan.project_id,
        "project_source": plan.project_source,
        "repo": _display_path(plan.repo),
        "output": _display_path(plan.output_path),
        "execution_stage": EXECUTION_STAGE,
        "execution_policy": "portable",
        "prepared_at": plan.prepared_at.isoformat(timespec="seconds"),
    }
    if host_result_file is None:
        return {
            "status": "execution_required",
            **common,
            "execution_request": request,
        }
    if content_digest != request["content_digest"]:
        raise RuntimeError("wb-repo.health_scan subagent result does not match the current task")
    executor = validate_subagent_result_executor(
        str(host_executor or ""),
        fallback_reason=host_fallback_reason,
    )
    body = normalize_health_report(read_host_result(host_result_file))
    receipt = None
    if host_receipt_file:
        import hashlib
        receipt = json.loads(Path(host_receipt_file).read_text(encoding="utf-8"))
        result_digest = "sha256:" + hashlib.sha256(Path(host_result_file).read_bytes()).hexdigest()
        if not isinstance(receipt, dict) or any((
            receipt.get("schema_version") != "ModelExecutionReceipt/v1",
            receipt.get("executor") != executor,
            receipt.get("status") != "succeeded",
            receipt.get("request_digest") != content_digest,
            receipt.get("result_digest") != result_digest,
            receipt.get("source") != request["source"],
        )):
            raise ValueError("execution receipt does not match the current health result")
        if any(not isinstance(receipt.get(key), str) or not receipt[key].strip()
               for key in ("runner", "profile", "attempt_id")):
            raise ValueError("headless execution receipt requires runner, profile and attempt_id")
    if executor == "headless" and receipt is None:
        raise ValueError("headless result requires an execution receipt")
    wrote = atomic_write_text(
        plan.output_path,
        _report_text(plan, body, executor=executor, receipt=receipt),
    )
    return {"status": "success", **common, "executor": executor, "execution_receipt": receipt, "wrote": wrote}


def _dry_run_payload(plan: HealthPlan, *, include_prompt: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": "dry-run",
        "project_id": plan.project_id,
        "project_source": plan.project_source,
        "repo": _display_path(plan.repo),
        "output": _display_path(plan.output_path),
        "execution_stage": EXECUTION_STAGE,
        "execution_policy": "portable",
        "prompt_file": _display_path(PROMPT_FILE),
    }
    if include_prompt:
        payload["prompt"] = plan.prompt
    return payload


def _print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_run(args: argparse.Namespace) -> int:
    try:
        plan = build_plan(args)
        if args.dry_run or args.print_prompt:
            payload = _dry_run_payload(plan, include_prompt=args.print_prompt)
            if args.json:
                _print_json(payload)
            elif args.print_prompt:
                print(plan.prompt)
            else:
                print(f"dry-run project={plan.project_id} repo={_display_path(plan.repo)}")
                print(f"output={_display_path(plan.output_path)}")
            return 0
        result = run_health(
            plan,
            host_result_file=args.host_result_file,
            content_digest=args.content_digest,
            host_executor=args.host_executor,
            host_fallback_reason=args.host_fallback_reason,
            host_receipt_file=args.host_receipt_file,
        )
        if args.json or result["status"] == "execution_required":
            _print_json(result)
        else:
            print(f"{result['status']} {result['output']}")
        return 3 if result["status"] == "execution_required" else 0
    except (AgentTaskError, OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the standalone wb-repo health workflow.")
    parser.add_argument("--project", help="optional stable project id; defaults to repository name")
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run", help="run or preview a repository health scan")
    run_cmd.add_argument("--repo", default=".", help="repository path to scan")
    run_cmd.add_argument("--output", help="report path under the target repository")
    run_cmd.add_argument("--extra", default="", help="extra scan instructions")
    run_cmd.add_argument("--dry-run", action="store_true")
    run_cmd.add_argument("--print-prompt", action="store_true")
    run_cmd.add_argument("--json", action="store_true")
    run_cmd.add_argument("--host-result-file")
    run_cmd.add_argument("--content-digest")
    run_cmd.add_argument("--host-executor", choices=("host", "subagent", "headless"))
    run_cmd.add_argument("--host-receipt-file")
    run_cmd.add_argument(
        "--host-fallback-reason",
        choices=("subagent_unavailable_before_start",),
    )
    run_cmd.add_argument("--prepared-at", help=argparse.SUPPRESS)
    run_cmd.set_defaults(func=cmd_run)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
