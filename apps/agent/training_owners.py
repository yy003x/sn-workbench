#!/usr/bin/env python3
"""Apply a frozen TargetChangePlan through the registered target owner."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from typing import Any

from apps.agent.memory_manager import _apply_request, _candidate_request
from apps.agent.rules_manager import RulesManager
from apps.workspace.execution_grant import owner_write_grant
from apps.workspace.paths import WB_ROOT, display_path


class OwnerExecutionError(ValueError):
    pass


def payload_contents(payload: dict[str, Any] | None, refs: list[str]) -> dict[str, str]:
    if not isinstance(payload, dict) or payload.get("schema_version") != "OwnerApplyPayload/v1":
        raise OwnerExecutionError("owner payload must be OwnerApplyPayload/v1")
    contents = payload.get("contents")
    if not isinstance(contents, dict) or sorted(contents) != sorted(refs):
        raise OwnerExecutionError("owner payload contents must cover plan target_refs exactly")
    result: dict[str, str] = {}
    for ref, text in contents.items():
        if not isinstance(text, str) or not text.strip():
            raise OwnerExecutionError(f"owner payload is empty: {ref}")
        result[ref] = text
    return result


def owner_contract(owner: str) -> str:
    path = WB_ROOT / "skills" / "public" / owner / "SKILL.md"
    if owner not in {"wb-work", "sn-create-skill", "sn-knowledge", "sn-rules", "sn-memory"} or not path.is_file():
        raise OwnerExecutionError("target owner contract is unavailable")
    return path.read_text(encoding="utf-8")


def knowledge_contract():
    path = WB_ROOT / "skills" / "internal" / "sn-knowledge" / "scripts" / "validate_contract.py"
    spec = importlib.util.spec_from_file_location("training_knowledge_contract", path)
    if spec is None or spec.loader is None:
        raise OwnerExecutionError("knowledge contract validator is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _receipt(
    *,
    candidate: dict[str, Any],
    plan: dict[str, Any],
    before: dict[str, str | None],
    digest,
    summary: str,
) -> dict[str, Any]:
    rows = []
    for ref in plan["target_refs"]:
        after = digest(WB_ROOT / ref)
        rows.append(
            {
                "ref": ref,
                "before_sha256": before[ref],
                "after_sha256": after,
                "changed": before[ref] != after,
                "readback": True,
            }
        )
    return {
        "schema_version": "TargetExecutionReceipt/v1",
        "candidate": {
            "candidate_id": candidate["candidate_id"],
            "revision": candidate["revision"],
            "candidate_digest": candidate["candidate_digest"],
            "target_type": candidate["target"]["type"],
            "scope": candidate["scope"],
        },
        "owner_skill": plan["owner_skill"],
        "status": "success",
        "target_results": rows,
        "summary": summary,
        "errors": [],
    }


def _apply_memory(candidate: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    project_id = None if plan["project_id"] == "global" else plan["project_id"]
    request = _candidate_request(candidate)
    preview = _apply_request(request, project_id=project_id, allow_write=False)
    if plan["target_refs"] != [preview["target_ref"]]:
        raise OwnerExecutionError("memory owner target does not match frozen plan")
    return _apply_request(
        request,
        project_id=project_id,
        allow_write=True,
        expected_preview_sha256=preview["preview_sha256"],
    )


def _apply_rules(plan: dict[str, Any], contents: dict[str, str]) -> None:
    manager = RulesManager()
    for ref, text in contents.items():
        parts = Path(ref).parts
        if parts[:1] == ("rules",):
            scope, project_id, target = "repo", None, Path(*parts[1:]).as_posix()
        else:
            scope, project_id, target = "project", parts[0], Path(*parts[2:]).as_posix()
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", suffix=Path(ref).suffix, delete=False
        ) as handle:
            handle.write(text)
            source = Path(handle.name)
        try:
            manager.apply(
                source=source,
                target=target,
                scope=scope,
                project_id=project_id,
                replace=True,
            )
        finally:
            source.unlink(missing_ok=True)


def execute_owner(
    *,
    candidate: dict[str, Any],
    plan: dict[str, Any],
    before: dict[str, str | None],
    payload: dict[str, Any] | None,
    digest,
    dispatch=None,
    request_builder=None,
    verify=None,
) -> dict[str, Any]:
    """Delegate to the actual owner; never implement another owner's writes.

    Managers use their canonical APIs. Agent Skills receive the complete frozen
    request through the Host model transport, with fallback disabled by caller.
    """
    owner = plan["owner_skill"]
    if any(digest(WB_ROOT / ref) != before[ref] for ref in plan["target_refs"]):
        raise OwnerExecutionError("owner targets changed after preview")
    if owner == "sn-memory":
        receipt = _apply_memory(candidate, plan)
        mapped = _receipt(
            candidate=candidate,
            plan=plan,
            before=before,
            digest=digest,
            summary=str(receipt.get("target_ref") or display_path(WB_ROOT / plan["target_refs"][0])),
        )
        return verify(mapped) if verify else mapped
    contents = payload_contents(payload, plan["target_refs"])
    if owner not in {"sn-rules", "wb-work", "sn-create-skill", "sn-knowledge"}:
        raise OwnerExecutionError(f"unsupported training owner: {owner}")
    if owner != "sn-rules" and (dispatch is None or request_builder is None):
        raise OwnerExecutionError("target owner execution transport is unavailable")
    if owner == "sn-knowledge":
        native = payload.get("owner_plan")
        check = knowledge_contract().validate_knowledge_plan(native)
        if check["status"] != "pass" or native["target_refs"] != plan["target_refs"] or native["project_id"] != plan["project_id"]:
            raise OwnerExecutionError("knowledge owner plan is invalid or has different targets")
        binding = {key: candidate[key] for key in ("candidate_id", "revision", "candidate_digest")}
        if native["candidate"] != binding:
            raise OwnerExecutionError("knowledge owner candidate binding differs")
    contract = owner_contract(owner)
    preview = {"candidate": candidate, "plan": plan, "before": before, "payload": payload,
               "owner_contract_sha256": hashlib.sha256(contract.encode()).hexdigest()}
    auxiliary_targets: list[str] = []
    if owner == "sn-create-skill":
        from apps.agent.skill_governance import training_projection_preview
        projection = training_projection_preview(contents, root=WB_ROOT)
        preview["projections"] = projection
        auxiliary_targets = projection["targets"]
    with owner_write_grant(
        owner_skill=owner, project_id=plan["project_id"], workflow="sn-training",
        actions=["owner.apply"], targets=[*plan["target_refs"], *auxiliary_targets], preview=preview,
        side_effects=["local_write", "skill_projection_sync"] if auxiliary_targets else ["local_write"],
    ) as grant_receipt:
        if any(digest(WB_ROOT / ref) != before[ref] for ref in plan["target_refs"]):
            raise OwnerExecutionError("owner targets changed before write")
        if owner == "sn-rules":
            _apply_rules(plan, contents)
            result = _receipt(candidate=candidate, plan=plan, before=before, digest=digest, summary="sn-rules apply")
        else:
            prompt = (
                f"你正在执行唯一目标 owner {owner} 的已授权 training handoff。先完整阅读下面的 Skill contract"
                "以及它为当前任务要求的 references。遵循实际 owner API、验证、恢复和 readback；"
                "不能使用通用文件写入代替 knowledge manager 或 Skill lifecycle。"
                "Host 已为这个完整 preview claim 一次性授权；不得再签发授权。"
                "只能修改 target_refs 中的文件，正文必须与 payload.contents 一致；其它现有脏改必须保留。"
                "preview.projections.targets 列出的 owned 投影和 ownership manifest 允许通过 canonical adapter 同步。"
                "若 owner 必需的 generated/index/projection 副作用未被这个 preview 覆盖，在写入前返回 blocked，"
                "由下一次 owner planning 扩充精确目标，不得静默扩大。不得 Git 暂存/提交、网络发布或通知。"
                "执行后回读 SHA-256；失败时先由 owner 按其恢复协议回读，不得盲目重试。"
                "只返回 TargetExecutionReceipt/v1 JSON。knowledge 必须附加 native_receipt:KnowledgeChangeReceipt/v1，"
                "其 knowledge_result_ref 必须指向实际生成并验证的结果。\n"
                f"OWNER CONTRACT:\n{contract}\nFROZEN PREVIEW:\n"
                + json.dumps(preview, ensure_ascii=False, sort_keys=True)
                + "\nBOUND CLAIM:\n" + json.dumps(grant_receipt)
            )
            result = dispatch(request_builder(stage="training_apply", prompt=prompt, effect="repo_write", owner_skill=owner))
        expected = {ref: "sha256:" + hashlib.sha256(text.encode()).hexdigest() for ref, text in contents.items()}
        if any(digest(WB_ROOT / ref) != expected[ref] for ref in contents):
            raise OwnerExecutionError("owner output does not match frozen payload")
        if owner == "sn-create-skill":
            from apps.agent import skill_governance, skill_scope
            check = skill_governance.doctor_workspace(skill_scope.load_identities(), root=WB_ROOT)
            if check["status"] != "pass":
                raise OwnerExecutionError("Skill owner projection readback failed")
            grant_receipt["projection_receipt"] = check["receipt"]
        result = verify(result) if verify else result
        grant_receipt.update({"status": "success", "owner_receipt": result})
        return result
