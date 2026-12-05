#!/usr/bin/env python3
"""Render and consume the self-contained wb-repo investigation Stage."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Sequence

from runtime import (
    AgentTaskError,
    read_host_result,
    render_agent_task,
    render_subagent_request,
    validate_subagent_result_executor,
    validate_rendered_prompt,
)


SKILL_DIR = Path(__file__).resolve().parent.parent
INVESTIGATION_STAGE = "wb-repo.investigate"
INVESTIGATION_PROMPT = SKILL_DIR / "prompts" / "investigate.md"
LEGACY_STAGE_ALIASES = {
    "wb-repo.review": "review",
    "wb-repo.diagnosis": "diagnose",
}
INVESTIGATION_SPECS = {
    "review": {
        "objective": "审查当前目标、实现或 diff 的真实风险、兼容性和验证缺口。",
        "completion": "返回通过 InvestigationResult/v1 校验的 review 结果；没有明确问题时 findings 可以为空。",
    },
    "diagnose": {
        "objective": "根据错误、失败或预期偏差收敛根因候选、证据和反证路径。",
        "completion": "返回通过 InvestigationResult/v1 校验的根因、因果链、证据和下一步验证。",
    },
    "feedback": {
        "objective": "核验外部 review comment、用户 claim 或反馈是否被当前仓库事实支持。",
        "completion": "返回通过 InvestigationResult/v1 校验的接受、拒绝、部分接受或阻断结论。",
    },
}
INVESTIGATION_RESULT_KEYS = {
    "schema_version",
    "mode",
    "summary",
    "findings",
    "verdict",
    "root_cause",
    "causal_chain",
    "validation",
    "open_questions",
}
FINDING_KEYS = {
    "claim",
    "status",
    "severity",
    "evidence",
    "counter_evidence",
    "confidence",
    "recommendation",
}
FINDING_STATUSES = {"confirmed", "likely", "possible", "rejected", "blocked"}
SEVERITIES = {"critical", "high", "medium", "low", "info"}
FEEDBACK_VERDICTS = {"accepted", "rejected", "partially_accepted", "blocked"}


class RepoModelStageError(RuntimeError):
    """Raised when a wb-repo model stage cannot run within its read-only contract."""


class SubagentStageRequired(RepoModelStageError):
    def __init__(self, request: dict[str, object]) -> None:
        super().__init__(f"{request.get('stage')} requires a native subagent")
        self.request = request


def _resolve_repo(raw: str | Path) -> Path:
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise RepoModelStageError(f"repository directory not found: {path}")
    return path


def resolve_investigation(stage: str, mode: str | None) -> tuple[str, str, bool]:
    normalized_stage = str(stage or "").strip()
    normalized_mode = str(mode or "").strip()
    alias_mode = LEGACY_STAGE_ALIASES.get(normalized_stage)
    deprecated = alias_mode is not None
    if deprecated:
        if normalized_mode and normalized_mode != alias_mode:
            raise RepoModelStageError(
                f"legacy Stage {normalized_stage} 只能映射 mode={alias_mode}"
            )
        normalized_mode = str(alias_mode)
        normalized_stage = INVESTIGATION_STAGE
    if normalized_stage != INVESTIGATION_STAGE:
        raise RepoModelStageError(f"unsupported wb-repo model Stage: {stage}")
    if normalized_mode not in INVESTIGATION_SPECS:
        raise RepoModelStageError(
            "wb-repo.investigate requires --mode review|diagnose|feedback"
        )
    return normalized_stage, normalized_mode, deprecated


def build_stage_prompt(
    *,
    stage: str,
    repo: Path,
    user_input: str,
    prepared_instructions: bool,
    prepared_agent_task: bool = False,
    mode: str | None = None,
) -> str:
    canonical_stage, investigation_mode, _ = resolve_investigation(stage, mode)
    spec = INVESTIGATION_SPECS[investigation_mode]
    if prepared_agent_task:
        prompt = user_input.strip()
        if not prompt:
            raise RepoModelStageError("prepared AgentTask cannot be empty")
        validate_rendered_prompt(
            prompt,
            task=canonical_stage,
            target_root=repo,
            input_mode="repo_discovery",
            side_effects="read_only",
        )
        if f"investigation_mode: {investigation_mode}" not in prompt:
            raise RepoModelStageError(
                "prepared AgentTask does not match the requested investigation mode"
            )
        return prompt
    try:
        template = INVESTIGATION_PROMPT.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise RepoModelStageError(
            f"prompt file not found: {INVESTIGATION_PROMPT}"
        ) from exc
    label = "调用方补充规则与输入" if prepared_instructions else "用户输入"
    instructions = (
        template.replace("{{MODE}}", investigation_mode)
        + f"\n\n## {label}\n\n{user_input.strip()}"
    )
    if not instructions:
        raise RepoModelStageError("model Stage instructions cannot be empty")
    return render_agent_task(
        task=canonical_stage,
        target_root=repo,
        objective=str(spec["objective"]),
        instructions=instructions,
        input_mode="repo_discovery",
        side_effects="read_only",
        completion=str(spec["completion"]),
    )


def _string(value: object, field: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value.strip():
        raise RepoModelStageError(f"{field} 必须是非空 string")
    return value.strip()


def _string_list(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise RepoModelStageError(f"{field} 必须是 string array")
    return [item.strip() for item in value]


def _evidence_path(reference: str) -> str:
    candidate = reference.split(" + ", 1)[0].strip()
    line_match = re.fullmatch(r"(.+?):(?:[1-9][0-9]*|line [1-9][0-9]*)", candidate)
    return (line_match.group(1) if line_match else candidate).strip()


def _validate_evidence_references(
    references: list[str], *, repo: Path, field: str
) -> None:
    root = repo.resolve()
    for reference in references:
        relative = Path(_evidence_path(reference))
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise RepoModelStageError(f"{field} 必须使用 repo-relative path: {reference}")
        target = (root / relative).resolve(strict=False)
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise RepoModelStageError(f"{field} 路径越界: {reference}") from exc
        if not target.exists():
            raise RepoModelStageError(f"{field} 引用了不存在的路径: {reference}")


def normalize_investigation_result(text: str, *, mode: str, repo: Path) -> str:
    try:
        payload = json.loads(str(text or "").strip())
    except json.JSONDecodeError as exc:
        raise RepoModelStageError("investigation result 必须是合法 JSON object") from exc
    if not isinstance(payload, dict) or set(payload) != INVESTIGATION_RESULT_KEYS:
        raise RepoModelStageError(
            "InvestigationResult/v1 顶层字段必须精确为 "
            + ", ".join(sorted(INVESTIGATION_RESULT_KEYS))
        )
    if payload.get("schema_version") != 1 or payload.get("mode") != mode:
        raise RepoModelStageError(
            "InvestigationResult/v1 schema_version 或 mode 与当前任务不一致"
        )
    summary = _string(payload.get("summary"), "summary")
    findings_raw = payload.get("findings")
    if not isinstance(findings_raw, list):
        raise RepoModelStageError("findings 必须是 array")
    findings: list[dict[str, object]] = []
    for index, raw in enumerate(findings_raw):
        field = f"findings[{index}]"
        if not isinstance(raw, dict) or set(raw) != FINDING_KEYS:
            raise RepoModelStageError(f"{field} 字段不符合 InvestigationResult/v1")
        status = raw.get("status")
        if status not in FINDING_STATUSES:
            raise RepoModelStageError(f"{field}.status 不受支持")
        severity = raw.get("severity")
        if severity is not None and severity not in SEVERITIES:
            raise RepoModelStageError(f"{field}.severity 不受支持")
        if mode == "review" and severity is None:
            raise RepoModelStageError(f"{field}.severity 在 review mode 下不能为空")
        confidence = raw.get("confidence")
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not 0 <= float(confidence) <= 1
        ):
            raise RepoModelStageError(f"{field}.confidence 必须在 [0, 1] 范围内")
        evidence = _string_list(raw.get("evidence"), f"{field}.evidence")
        counter = _string_list(
            raw.get("counter_evidence"), f"{field}.counter_evidence"
        )
        if status in {"confirmed", "likely", "rejected"} and not (evidence or counter):
            raise RepoModelStageError(f"{field} 的确定性结论必须包含 evidence")
        _validate_evidence_references(evidence, repo=repo, field=f"{field}.evidence")
        _validate_evidence_references(
            counter, repo=repo, field=f"{field}.counter_evidence"
        )
        findings.append(
            {
                "claim": _string(raw.get("claim"), f"{field}.claim"),
                "status": status,
                "severity": severity,
                "evidence": evidence,
                "counter_evidence": counter,
                "confidence": float(confidence),
                "recommendation": _string(
                    raw.get("recommendation"), f"{field}.recommendation"
                ),
            }
        )
    verdict = payload.get("verdict")
    if mode == "feedback":
        if verdict not in FEEDBACK_VERDICTS:
            raise RepoModelStageError("feedback mode 必须返回合法 verdict")
    elif verdict is not None:
        raise RepoModelStageError(f"{mode} mode 的 verdict 必须为 null")
    root_cause = _string(payload.get("root_cause"), "root_cause", nullable=True)
    causal_chain = _string_list(payload.get("causal_chain"), "causal_chain")
    if mode != "diagnose" and (root_cause is not None or causal_chain):
        raise RepoModelStageError(f"{mode} mode 不得返回 root_cause 或 causal_chain")
    if mode == "diagnose":
        if root_cause is None and causal_chain:
            raise RepoModelStageError("diagnose mode 无 root_cause 时 causal_chain 必须为空")
        if root_cause is not None and not causal_chain:
            raise RepoModelStageError("diagnose mode 的 root_cause 必须包含 causal_chain")
        if root_cause is not None and not any(
            finding["status"] in {"confirmed", "likely"} and finding["evidence"]
            for finding in findings
        ):
            raise RepoModelStageError(
                "diagnose mode 的 root_cause 必须由带直接 evidence 的 confirmed/likely finding 支撑"
            )
    normalized = {
        "schema_version": 1,
        "mode": mode,
        "summary": summary,
        "findings": findings,
        "verdict": verdict,
        "root_cause": root_cause,
        "causal_chain": causal_chain,
        "validation": _string_list(payload.get("validation"), "validation"),
        "open_questions": _string_list(
            payload.get("open_questions"), "open_questions"
        ),
    }
    return json.dumps(normalized, ensure_ascii=False, indent=2) + "\n"


def invoke_stage(
    *,
    stage: str,
    repo: Path,
    prompt: str,
    host_result_file: str | Path | None = None,
    content_digest: str | None = None,
    host_executor: str | None = None,
    host_fallback_reason: str | None = None,
    instance_id: str | None = None,
    mode: str | None = None,
) -> str:
    canonical_stage, investigation_mode, _ = resolve_investigation(stage, mode)
    request = render_subagent_request(
        stage=canonical_stage,
        prompt=prompt,
        instance_id=instance_id,
    )
    if host_result_file is None:
        raise SubagentStageRequired(request)
    if content_digest != request["content_digest"]:
        raise RepoModelStageError(
            f"{canonical_stage} subagent result does not match the current closed task"
        )
    validate_subagent_result_executor(
        str(host_executor or ""),
        fallback_reason=host_fallback_reason,
    )
    return normalize_investigation_result(
        read_host_result(host_result_file), mode=investigation_mode, repo=repo
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare or continue one standalone wb-repo host stage"
    )
    parser.add_argument(
        "--stage",
        required=True,
        choices=sorted({INVESTIGATION_STAGE, *LEGACY_STAGE_ALIASES}),
    )
    parser.add_argument("--mode", choices=sorted(INVESTIGATION_SPECS))
    parser.add_argument("--repo", required=True)
    parser.add_argument(
        "--prepared-instructions",
        action="store_true",
        help="treat stdin as the complete stage instructions instead of user input",
    )
    parser.add_argument(
        "--prepared-agent-task",
        action="store_true",
        help="treat stdin as an already rendered AgentTask and validate it unchanged",
    )
    parser.add_argument("--print-prompt", action="store_true")
    parser.add_argument("--host-result-file")
    parser.add_argument("--content-digest")
    parser.add_argument("--host-executor", choices=("host", "subagent", "headless"))
    parser.add_argument(
        "--host-fallback-reason",
        choices=("subagent_unavailable_before_start",),
    )
    parser.add_argument("--stage-instance")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.prepared_instructions and args.prepared_agent_task:
            raise RepoModelStageError(
                "--prepared-instructions and --prepared-agent-task are mutually exclusive"
            )
        repo = _resolve_repo(args.repo)
        _, _, deprecated = resolve_investigation(args.stage, args.mode)
        if deprecated:
            print(
                f"DEPRECATED: {args.stage} -> {INVESTIGATION_STAGE} "
                f"--mode {LEGACY_STAGE_ALIASES[args.stage]}",
                file=sys.stderr,
            )
        user_input = sys.stdin.read().strip() or "按当前 Stage 契约分析目标仓库。"
        prompt = build_stage_prompt(
            stage=args.stage,
            repo=repo,
            user_input=user_input,
            prepared_instructions=args.prepared_instructions,
            prepared_agent_task=args.prepared_agent_task,
            mode=args.mode,
        )
        if args.print_prompt:
            print(prompt)
            return 0
        output = invoke_stage(
            stage=args.stage,
            repo=repo,
            prompt=prompt,
            host_result_file=args.host_result_file,
            content_digest=args.content_digest,
            host_executor=args.host_executor,
            host_fallback_reason=args.host_fallback_reason,
            instance_id=args.stage_instance,
            mode=args.mode,
        )
        print(output)
        return 0
    except SubagentStageRequired as exc:
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "execution_required",
                    "execution_request": exc.request,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 3
    except (
        AgentTaskError,
        OSError,
        RepoModelStageError,
    ) as exc:
        message = re.sub(r"\s+", " ", str(exc)).strip()
        print(f"ERROR: {message[:800]}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
