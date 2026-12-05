#!/usr/bin/env python3
"""Self-contained runtime helpers for wb-repo.

This module intentionally uses only the Python standard library and files
inside the wb-repo skill directory.  It provides the narrow task-envelope,
host-continuation, configuration, and atomic-write primitives needed by the
standalone scripts without importing Host-private applications or configuration.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Sequence


SUBAGENT_REQUEST_SCHEMA = "SubagentRequest/v2"
STAGES_PATH = Path(__file__).resolve().parent.parent / "stages.yaml"
INPUT_MODES = frozenset({"repo_discovery", "artifact_paths", "closed_payload", "user_turn"})
SIDE_EFFECT_MODES = frozenset({"read_only", "scoped_write", "user_authorized"})
TASK_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


class AgentTaskError(ValueError):
    """Raised when a standalone task envelope is invalid."""


class ConfigLayerError(ValueError):
    """Raised when a local JSON configuration file is invalid."""


def content_digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def canonical_digest(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def _portable_stage(stage: str) -> dict[str, object]:
    normalized = _validated_task(stage, field="stage")
    skill, separator, local = normalized.partition(".")
    if not separator or skill != "wb-repo":
        raise AgentTaskError("wb-repo portable Stage 必须使用 wb-repo.<stage>")
    try:
        document = json.loads(STAGES_PATH.read_text(encoding="utf-8"))
        contract = document["stages"][local]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise AgentTaskError(f"无法加载 wb-repo portable Stage: {normalized}: {exc}") from exc
    if (
        document.get("schema_version") != "portable-skill-stages/v1"
        or document.get("skill") != "wb-repo"
        or not isinstance(contract, dict)
    ):
        raise AgentTaskError("wb-repo stages.yaml contract 非法")
    return dict(contract)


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
    """Render a provider-neutral, self-contained task envelope."""

    normalized_task = _validated_task(task)
    root = _absolute_path(target_root, field="target_root")
    mode = _validated_mode(input_mode, field="input_mode", allowed=INPUT_MODES)
    effects = _validated_mode(side_effects, field="side_effects", allowed=SIDE_EFFECT_MODES)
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
        "repo_discovery": "自行使用宿主提供的只读文件与版本控制能力核验目标；调用端不内联源码或 diff。",
        "artifact_paths": "只把声明的绝对路径作为权威输入，自行读取并核验内容。",
        "closed_payload": "只消费本 prompt 明确给出的闭合数据，不调用工具扩展事实范围。",
        "user_turn": "把当前用户输入作为完整任务指令，结合 target_root 执行。",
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
        sections.extend(["## 输入路径", json.dumps([str(path) for path in paths], ensure_ascii=False, indent=2)])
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


def render_subagent_request(
    *,
    stage: str,
    prompt: str,
    instance_id: str | None = None,
) -> dict[str, object]:
    normalized_stage = _validated_task(stage, field="stage")
    skill, _, local_stage = normalized_stage.partition(".")
    contract = _portable_stage(normalized_stage)
    base_prompt = str(prompt or "").strip()
    if not base_prompt:
        raise AgentTaskError("subagent request prompt 不能为空")
    request: dict[str, object] = {
        "schema_version": SUBAGENT_REQUEST_SCHEMA,
        "source": {"skill": skill, "stage": local_stage},
        "prompt": base_prompt,
        "delegation": contract["delegation"],
        "execution_hints": contract["execution_hints"],
        "effects": contract["effects"],
        "completion": contract["completion"],
    }
    if "execution_requirements" in contract:
        request["execution_requirements"] = contract["execution_requirements"]
    if instance_id is not None:
        clean_instance = str(instance_id).strip()
        if not clean_instance:
            raise AgentTaskError("subagent request instance_id 不能为空")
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
    request["content_digest"] = canonical_digest(semantic)
    return request


def validate_subagent_result_executor(
    executor: str,
    *,
    fallback_reason: str | None = None,
) -> str:
    normalized_executor = str(executor or "").strip()
    if normalized_executor in {"host", "subagent", "headless"}:
        if fallback_reason is not None and (
            normalized_executor != "host"
            or fallback_reason != "subagent_unavailable_before_start"
        ):
            raise AgentTaskError("fallback reason is only valid for pre-launch subagent to host fallback")
        return normalized_executor
    raise AgentTaskError("result executor 必须是 host、subagent 或 headless")


def read_host_result(path: str | Path, *, max_bytes: int = 10_000_000) -> str:
    result_path = Path(path).expanduser().resolve()
    try:
        raw = result_path.read_bytes()
    except OSError as exc:
        raise AgentTaskError(f"host result file 不可读: {result_path}: {exc}") from exc
    if not raw or len(raw) > max_bytes:
        raise AgentTaskError(f"host result file 必须在 1..{max_bytes} bytes 范围内")
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise AgentTaskError("host result file 必须是 UTF-8") from exc
    if not text:
        raise AgentTaskError("host result file 不能只有空白字符")
    return text


def load_document(path: str | Path) -> object:
    config_path = Path(path).expanduser().resolve()
    try:
        return json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigLayerError(f"invalid local JSON config: {config_path}: {exc}") from exc


def atomic_write_text(path: str | Path, text: str) -> bool:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.read_text(encoding="utf-8") == text:
        return False
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return True
