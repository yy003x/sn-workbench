"""Render and audit self-contained prompts for independent CLI agents."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Sequence

from apps.agent import portable_stages
from apps.workspace.paths import WB_ROOT, display_path


INPUT_MODES = frozenset({"repo_discovery", "artifact_paths", "closed_payload", "user_turn"})
SIDE_EFFECT_MODES = frozenset({"read_only", "scoped_write", "user_authorized"})
SUBAGENT_REQUEST_SCHEMA = "SubagentRequest/v2"
MODEL_EXECUTION_REQUEST_SCHEMA = "ModelExecutionRequest/v1"
TASK_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
ROLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
FORBIDDEN_PROMPT_MARKERS = (
    "sn-cli",
    "cc-glm",
    "runtime profile=",
    "fresh ephemeral session",
)


class AgentTaskError(ValueError):
    """Raised when an AgentTask prompt or derived audit is invalid."""


def render_subagent_request(
    *,
    stage: str,
    prompt: str,
    instance_id: str | None = None,
) -> dict[str, object]:
    """Render one self-contained portable native-agent request."""

    return _render_portable_execution_request(
        schema_version=SUBAGENT_REQUEST_SCHEMA,
        stage=stage,
        prompt=prompt,
        instance_id=instance_id,
    )


def render_model_execution_request(
    *,
    stage: str,
    prompt: str,
    instance_id: str | None = None,
) -> dict[str, object]:
    """Render one self-contained request for an optional headless extension."""

    return _render_portable_execution_request(
        schema_version=MODEL_EXECUTION_REQUEST_SCHEMA,
        stage=stage,
        prompt=prompt,
        instance_id=instance_id,
    )


def _request_object(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise AgentTaskError(f"{field} 必须是 JSON object")
    return dict(value)


def _request_keys(
    value: dict[str, object],
    *,
    field: str,
    allowed: set[str],
    required: set[str],
) -> None:
    unknown = sorted(set(value) - allowed)
    missing = sorted(required - set(value))
    if unknown:
        raise AgentTaskError(f"{field} 包含未知字段: {', '.join(unknown)}")
    if missing:
        raise AgentTaskError(f"{field} 缺少字段: {', '.join(missing)}")


def validate_model_execution_request(payload: object) -> dict[str, object]:
    """Validate a self-contained model request without Stage policy lookup."""

    request = _request_object(payload, "request")
    _request_keys(
        request,
        field="request",
        allowed={
            "schema_version",
            "source",
            "prompt",
            "content_digest",
            "delegation",
            "execution_hints",
            "execution_requirements",
            "effects",
            "completion",
            "instance_id",
        },
        required={
            "schema_version",
            "source",
            "prompt",
            "content_digest",
            "delegation",
            "execution_hints",
            "effects",
            "completion",
        },
    )
    if request["schema_version"] != MODEL_EXECUTION_REQUEST_SCHEMA:
        raise AgentTaskError(
            f"request.schema_version 必须是 {MODEL_EXECUTION_REQUEST_SCHEMA}"
        )
    source = _request_object(request["source"], "request.source")
    _request_keys(
        source,
        field="request.source",
        allowed={"skill", "stage"},
        required={"skill", "stage"},
    )
    source_key = f"{source.get('skill', '')}.{source.get('stage', '')}"
    _validated_task(source_key, field="request.source")
    prompt = str(request["prompt"] or "").strip()
    if not prompt:
        raise AgentTaskError("request.prompt 不能为空")
    delegation = _request_object(request["delegation"], "request.delegation")
    _request_keys(
        delegation,
        field="request.delegation",
        allowed={"role", "instructions"},
        required={"role"},
    )
    if not ROLE_RE.fullmatch(str(delegation["role"] or "")):
        raise AgentTaskError("request.delegation.role 必须是 snake_case")
    instructions = delegation.get("instructions", [])
    if not isinstance(instructions, list) or not all(
        isinstance(item, str) and item.strip() for item in instructions
    ):
        raise AgentTaskError("request.delegation.instructions 无效")
    hints = _request_object(request["execution_hints"], "request.execution_hints")
    _request_keys(
        hints,
        field="request.execution_hints",
        allowed={"context", "isolation", "quality", "parallelizable", "durability"},
        required={"context", "isolation", "quality", "parallelizable", "durability"},
    )
    enums = {
        "context": {"inherit", "fresh"},
        "isolation": {"none", "preferred"},
        "quality": {"economy", "balanced", "strong"},
        "durability": {"ephemeral", "durable"},
    }
    for key, allowed in enums.items():
        if hints[key] not in allowed:
            raise AgentTaskError(f"request.execution_hints.{key} 无效")
    if not isinstance(hints["parallelizable"], bool):
        raise AgentTaskError("request.execution_hints.parallelizable 必须是 boolean")
    if "execution_requirements" in request:
        requirements = _request_object(
            request["execution_requirements"], "request.execution_requirements"
        )
        _request_keys(
            requirements,
            field="request.execution_requirements",
            allowed={"isolation", "durability"},
            required=set(),
        )
        if requirements.get("isolation") not in {None, "required"}:
            raise AgentTaskError("execution_requirements.isolation 只能是 required")
        if requirements.get("durability") not in {None, "durable"}:
            raise AgentTaskError("execution_requirements.durability 只能是 durable")
    effects = _request_object(request["effects"], "request.effects")
    _request_keys(effects, field="request.effects", allowed={"class"}, required={"class"})
    if effects["class"] not in {
        "readonly",
        "local_write",
        "repo_write",
        "remote_write",
        "irreversible",
    }:
        raise AgentTaskError("request.effects.class 无效")
    completion = _request_object(request["completion"], "request.completion")
    _request_keys(
        completion,
        field="request.completion",
        allowed={"owner_validation"},
        required={"owner_validation"},
    )
    if completion["owner_validation"] != "required":
        raise AgentTaskError("request.completion.owner_validation 必须是 required")
    if "instance_id" in request and not str(request["instance_id"] or "").strip():
        raise AgentTaskError("request.instance_id 不能为空")
    digest = str(request["content_digest"] or "")
    if not DIGEST_RE.fullmatch(digest):
        raise AgentTaskError("request.content_digest 无效")
    semantic = {
        key: request[key]
        for key in (
            "prompt",
            "delegation",
            "execution_hints",
            "execution_requirements",
            "effects",
            "completion",
        )
        if key in request
    }
    if portable_stages.canonical_digest(semantic) != digest:
        raise AgentTaskError("request.content_digest 与语义载荷不匹配")
    return request


def _render_portable_execution_request(
    *,
    schema_version: str,
    stage: str,
    prompt: str,
    instance_id: str | None,
) -> dict[str, object]:
    normalized_stage = _validated_task(stage, field="stage")
    skill, separator, local_stage = normalized_stage.partition(".")
    if not separator:
        raise AgentTaskError("portable Stage 必须是 <skill>.<stage>")
    try:
        contract = portable_stages.resolve(normalized_stage)
    except portable_stages.PortableStageError as exc:
        raise AgentTaskError(str(exc)) from exc

    base_prompt = str(prompt or "").strip()
    if not base_prompt:
        raise AgentTaskError("portable execution request prompt 不能为空")
    request: dict[str, object] = {
        "schema_version": schema_version,
        "source": {"skill": skill, "stage": local_stage},
        "prompt": base_prompt,
        "delegation": contract["delegation"],
        "execution_hints": dict(
            contract.get("execution_hints", portable_stages.DEFAULT_EXECUTION_HINTS)
        ),
        "effects": contract["effects"],
        "completion": contract["completion"],
    }
    if "execution_requirements" in contract:
        request["execution_requirements"] = contract["execution_requirements"]
    if instance_id is not None:
        clean_instance = str(instance_id).strip()
        if not clean_instance:
            raise AgentTaskError("portable execution request instance_id 不能为空")
        request["instance_id"] = clean_instance
    semantic = {
        key: request[key]
        for key in (
            "prompt",
            "delegation",
            "execution_hints",
            "execution_requirements",
            "effects",
            "completion",
        )
        if key in request
    }
    request["content_digest"] = portable_stages.canonical_digest(semantic)
    return request


def validate_subagent_result_executor(
    executor: str,
    *,
    fallback_reason: str | None = None,
) -> str:
    """Record actual execution, independently from caller and runner identity."""

    normalized_executor = str(executor or "").strip()
    if normalized_executor in {"host", "subagent", "headless"}:
        if fallback_reason is not None and (
            normalized_executor != "host"
            or fallback_reason != "subagent_unavailable_before_start"
        ):
            raise AgentTaskError("fallback reason is only valid for pre-launch subagent to host fallback")
        return normalized_executor
    raise AgentTaskError("result executor 必须是 host、subagent 或 headless")


def read_host_result(
    path: str | Path,
    *,
    max_bytes: int = 10_000_000,
) -> str:
    result_path = Path(path).expanduser().resolve()
    try:
        raw = result_path.read_bytes()
    except OSError as exc:
        raise AgentTaskError(f"host result file 不可读: {result_path}: {exc}") from exc
    if not raw or len(raw) > max_bytes:
        raise AgentTaskError(
            f"host result file 必须在 1..{max_bytes} bytes 范围内"
        )
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise AgentTaskError("host result file 必须是 UTF-8") from exc
    if not text:
        raise AgentTaskError("host result file 不能只有空白字符")
    return text


def _validated_task(value: object, field: str = "task") -> str:
    task = str(value or "").strip()
    if not TASK_RE.fullmatch(task):
        raise AgentTaskError(f"{field} 必须是稳定的小写任务标识")
    return task


def _validated_mode(value: object, *, field: str, allowed: frozenset[str]) -> str:
    mode = str(value or "").strip()
    if mode not in allowed:
        raise AgentTaskError(f"{field} 必须是 {', '.join(sorted(allowed))} 之一")
    return mode


def _absolute_path(value: str | Path, *, field: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise AgentTaskError(f"{field} 必须是绝对路径")
    return path.resolve(strict=False)


def render_agent_task(
    *,
    task: str,
    target_root: str | Path,
    objective: str,
    instructions: str,
    input_mode: str,
    side_effects: str,
    input_paths: Sequence[str | Path] = (),
    completion: str,
) -> str:
    """Wrap owner instructions in a provider-neutral, self-contained task envelope."""

    normalized_task = _validated_task(task)
    root = _absolute_path(target_root, field="target_root")
    mode = _validated_mode(input_mode, field="input_mode", allowed=INPUT_MODES)
    effects = _validated_mode(
        side_effects,
        field="side_effects",
        allowed=SIDE_EFFECT_MODES,
    )
    clean_objective = str(objective or "").strip()
    clean_instructions = str(instructions or "").strip()
    clean_completion = str(completion or "").strip()
    if not clean_objective or not clean_instructions or not clean_completion:
        raise AgentTaskError("objective、instructions 和 completion 不能为空")

    paths = [_absolute_path(value, field="input_paths") for value in input_paths]
    if mode == "artifact_paths" and not paths:
        raise AgentTaskError("artifact_paths 任务至少需要一个输入路径")
    if mode != "artifact_paths" and paths:
        raise AgentTaskError(f"{mode} 任务不能声明 input_paths")

    boundary = {
        "read_only": (
            "只允许读取 target_root 和声明的输入路径；不得修改文件、Git 状态或远端状态，"
            "不得运行可能写入工作区的测试、构建、格式化或安装命令。"
        ),
        "scoped_write": (
            "只在当前任务和用户授权范围内修改 target_root；不得扩大到其它目录、远端写入、"
            "权限变更、批量删除或 Git 历史改写。"
        ),
        "user_authorized": (
            "以当前用户任务中的明确授权为准；遇到未授权的高风险、不可逆或远端动作必须停止。"
        ),
    }[effects]
    discovery = {
        "repo_discovery": (
            "自行使用当前可用的只读文件、Git 和 shell 能力核验目标；调用端不提供源码、diff"
            " 或路径目录正文。"
        ),
        "artifact_paths": (
            "只把下列绝对路径作为权威输入，自行读取文件；路径只用于定位，不得替代对内容的"
            "核验。"
        ),
        "closed_payload": (
            "只消费本 prompt 明确给出的闭合数据，不调用工具扩展事实范围。"
        ),
        "user_turn": (
            "把当前用户输入作为完整任务指令；结合 target_root 执行，不依赖调用器或 Provider"
            " 的隐含上下文。"
        ),
    }[mode]

    sections = [
        "# Agent 任务",
        f"task: {normalized_task}",
        "target_root: " + json.dumps(str(root), ensure_ascii=False),
        f"input_mode: {mode}",
        f"side_effects: {effects}",
        "## 执行上下文",
        (
            "开始前先进入 target_root，并确认实际工作目录与该绝对路径一致。"
            if mode != "closed_payload"
            else "target_root 只用于确定项目归属；不得据此扩展读取范围。"
        ),
        discovery,
        boundary,
    ]
    if paths:
        sections.extend(
            [
                "## 输入路径",
                json.dumps([str(path) for path in paths], ensure_ascii=False, indent=2),
            ]
        )
    sections.extend(
        [
            "## 任务目标",
            clean_objective,
            "## 完成条件",
            clean_completion,
            "## 具体规则",
            clean_instructions,
        ]
    )
    prompt = "\n\n".join(sections).strip()
    validate_rendered_prompt(
        prompt,
        task=normalized_task,
        target_root=root,
        input_mode=mode,
        side_effects=effects,
    )
    return prompt


def validate_rendered_prompt(
    prompt: str,
    *,
    task: str,
    target_root: str | Path,
    input_mode: str,
    side_effects: str,
) -> None:
    text = str(prompt or "").strip()
    root = _absolute_path(target_root, field="target_root")
    expected = (
        "# Agent 任务",
        f"task: {_validated_task(task)}",
        "target_root: " + json.dumps(str(root), ensure_ascii=False),
        f"input_mode: {_validated_mode(input_mode, field='input_mode', allowed=INPUT_MODES)}",
        f"side_effects: {_validated_mode(side_effects, field='side_effects', allowed=SIDE_EFFECT_MODES)}",
        "## 任务目标",
        "## 完成条件",
        "## 具体规则",
    )
    missing = [marker for marker in expected if marker not in text]
    if missing:
        raise AgentTaskError("AgentTask prompt 缺少字段: " + ", ".join(missing))


def audit_contracts(
    *,
    execution_config: Path | None = None,
) -> dict[str, object]:
    del execution_config
    registered = portable_stages.stage_ids()
    errors: list[str] = []
    source_files = sorted(
        {
            *WB_ROOT.joinpath("apps").rglob("*.py"),
            *WB_ROOT.joinpath("wb").rglob("*.py"),
            *WB_ROOT.joinpath("skills").rglob("*.py"),
            *WB_ROOT.glob("*/apps/**/*.py"),
            *(
                path
                for path in WB_ROOT.joinpath(".bin").iterdir()
                if path.is_file()
            ),
        }
    )
    source_text = {
        path: path.read_text(encoding="utf-8", errors="replace")
        for path in source_files
        if "tests" not in path.parts
    }
    implementations: dict[str, list[str]] = {}
    for stage in registered:
        matches = [
            display_path(path)
            for path, text in source_text.items()
            if stage in text
            and (
                "render_model_execution_request" in text
                or "render_subagent_request" in text
                or "agent-task model-request" in text
            )
        ]
        if not matches:
            # A portable Stage may be directly executed and therefore have no
            # extension callsite. This is intentional, not an audit failure.
            pass
        implementations[stage] = matches

    direct_tasks: set[str] = set()
    task_literal = re.compile(
        r"(?:task\s*=|[\"']task[\"']\s*:)\s*[\"']([a-z0-9][a-z0-9._-]*)[\"']"
    )
    modes: set[str] = set()
    for text in source_text.values():
        if "render_agent_task" not in text and '"agent_task"' not in text:
            continue
        direct_tasks.update(task_literal.findall(text))
        modes.update(re.findall(r"input_mode\s*=\s*[\"']([a-z_]+)[\"']", text))
        modes.update(
            re.findall(r"[\"']input_mode[\"']\s*:\s*[\"']([a-z_]+)[\"']", text)
        )
    direct_tasks = {task for task in direct_tasks if "." in task}
    direct_tasks.difference_update(registered)

    prompt_files = sorted(WB_ROOT.joinpath("skills").glob("**/prompts/**/*.md"))
    for path in prompt_files:
        lowered = path.read_text(encoding="utf-8", errors="replace").lower()
        markers = [marker for marker in FORBIDDEN_PROMPT_MARKERS if marker in lowered]
        if markers:
            errors.append(
                f"prompt source 暴露执行器实现: {display_path(path)}: {', '.join(markers)}"
            )
    return {
        "schema_version": 1,
        "ok": not errors,
        "source": "owner-local portable Stage contracts + self-contained request callsites",
        "stage_count": len(registered),
        "direct_task_count": len(direct_tasks),
        "input_modes": sorted(modes & INPUT_MODES),
        "errors": errors,
        "stages": [
            {"task": stage, "implementation_sources": implementations[stage]}
            for stage in registered
        ],
        "direct_tasks": sorted(direct_tasks),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit non-API CLI Agent task prompts")
    parser.add_argument("command", choices=("audit", "render", "model-request"))
    parser.add_argument("--execution-config")
    parser.add_argument("--json", action="store_true")
    render_group = parser.add_argument_group("render", "渲染自包含 Agent 任务信封（跨 app 调用面）")
    render_group.add_argument("--task")
    render_group.add_argument("--target-root")
    render_group.add_argument("--objective")
    render_group.add_argument("--instructions-file")
    render_group.add_argument("--instructions")
    render_group.add_argument("--input-mode")
    render_group.add_argument("--side-effects")
    render_group.add_argument("--completion")
    render_group.add_argument("--stage")
    render_group.add_argument("--prepend-file")
    args = parser.parse_args(argv)
    if args.command == "model-request":
        try:
            prompt_parts: list[str] = []
            if args.prepend_file:
                prompt_parts.append(
                    Path(args.prepend_file).expanduser().resolve().read_text(encoding="utf-8").strip()
                )
            prompt_parts.append(sys.stdin.read().strip())
            prompt = "\n\n".join(item for item in prompt_parts if item).strip()
            request = render_model_execution_request(
                stage=str(args.stage or ""),
                prompt=prompt,
            )
            print(json.dumps(request, ensure_ascii=False, separators=(",", ":")))
        except (AgentTaskError, OSError) as exc:
            print(f"agent-task model-request failed: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "render":
        try:
            if args.instructions_file and args.instructions:
                raise AgentTaskError(
                    "--instructions-file 与 --instructions 不能同时使用"
                )
            instructions = (
                Path(args.instructions_file).read_text(encoding="utf-8")
                if args.instructions_file
                else str(args.instructions or "")
            )
            print(
                render_agent_task(
                    task=str(args.task or ""),
                    target_root=str(args.target_root or ""),
                    objective=str(args.objective or ""),
                    instructions=instructions,
                    input_mode=str(args.input_mode or ""),
                    side_effects=str(args.side_effects or ""),
                    completion=str(args.completion or ""),
                )
            )
        except (AgentTaskError, OSError) as exc:
            print(f"agent-task render failed: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        payload = audit_contracts(
            execution_config=(
                Path(args.execution_config).expanduser().resolve()
                if args.execution_config
                else None
            ),
        )
    except AgentTaskError as exc:
        payload = {"schema_version": 1, "ok": False, "errors": [str(exc)]}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("PASS" if payload["ok"] else "FAIL")
        for error in payload.get("errors") or []:
            print(f"- {error}")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
