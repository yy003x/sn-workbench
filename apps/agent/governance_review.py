"""Deterministic repository, scheduler, output and learning governance review."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from apps.agent.finalize import TaskHistoryStore, redact_text
from apps.agent.terminal_receipts import collect_terminal_receipts
from apps.agent.learning_candidates import CandidateStore
from apps.agent import skill_scope
from apps.agent.learning_config import (
    LearningSourcePolicy,
    _scheduler_registry_payload,
    load_learning_policy,
)
from apps.agent.learning_promotion import DIRECT_TARGETS, PromotionManager
from apps.agent.memory_manager import apply_candidate as promote_memory_candidate
from apps.agent.training import evaluate_candidate
from apps.workspace import run_journal
from apps.workspace.config_layers import load_document
from apps.workspace.config_store import load_skill_registry
from apps.workspace.paths import WB_ROOT
from apps.workspace.skill_access import workbench_skill_view


TZ = ZoneInfo("Asia/Shanghai")
MAX_INVENTORY_FILES = 100_000
MAX_INVENTORY_ENTRIES = 250_000


def _relative(path: Path, root: Path) -> str:
    try:
        return (
            path.resolve(strict=False)
            .relative_to(root.resolve(strict=False))
            .as_posix()
        )
    except ValueError:
        return str(path)


def _digest_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def _safe_error(value: str) -> dict[str, Any]:
    redacted, count = redact_text(value[:2000])
    return {
        "present": bool(value.strip()),
        "redaction_count": count,
        "sha256": _digest_text(redacted) if redacted else None,
        "length": len(value),
    }


def command_diagnostic(
    command: list[str],
    *,
    root: Path = WB_ROOT,
    timeout: int = 600,
) -> dict[str, Any]:
    proc = subprocess.run(
        command,
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    payload: dict[str, Any] = {}
    try:
        parsed = json.loads(proc.stdout)
        if isinstance(parsed, dict):
            for key in (
                "ok",
                "status",
                "errors",
                "warnings",
                "error_count",
                "warning_count",
                "manager_count",
                "skill_count",
            ):
                if key in parsed:
                    payload[key] = parsed[key]
    except json.JSONDecodeError:
        pass
    return {
        "command": command,
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "summary": payload,
        "stderr": _safe_error(proc.stderr),
        "stdout_sha256": _digest_text(proc.stdout) if proc.stdout else None,
        "stdout_length": len(proc.stdout),
    }


def summarize_schedule_log(
    *,
    stdout_path: Path,
    stderr_path: Path,
    cutoff: datetime,
) -> dict[str, Any]:
    def stats(path: Path) -> dict[str, Any]:
        try:
            value = path.stat()
        except FileNotFoundError:
            return {
                "exists": False,
                "bytes": 0,
                "updated_at": None,
                "fresh": False,
            }
        updated = datetime.fromtimestamp(value.st_mtime, tz=TZ)
        return {
            "exists": True,
            "bytes": value.st_size,
            "updated_at": updated.isoformat(),
            "fresh": updated >= cutoff,
        }

    stdout = stats(stdout_path)
    stderr = stats(stderr_path)
    if not stdout["exists"] and not stderr["exists"]:
        status = "no_log"
    elif stderr["bytes"] and stderr["fresh"]:
        stdout_at = (
            datetime.fromisoformat(str(stdout["updated_at"]))
            if stdout["updated_at"]
            else None
        )
        stderr_at = datetime.fromisoformat(str(stderr["updated_at"]))
        status = (
            "recovered_after_stderr"
            if stdout_at is not None and stdout_at > stderr_at
            else "recent_stderr"
        )
    elif stdout["fresh"] or stderr["fresh"]:
        status = "recent"
    else:
        status = "stale"
    return {
        "status": status,
        "stdout": stdout,
        "stderr": stderr,
    }


def _inventory(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {
            "exists": False,
            "file_count": 0,
            "size_bytes": 0,
            "newest_at": None,
            "truncated": False,
        }
    file_count = 0
    size_bytes = 0
    newest = 0.0
    truncated = False
    for directory, names, files in os.walk(path, followlinks=False):
        base = Path(directory)
        names[:] = [name for name in names if not (base / name).is_symlink()]
        for name in files:
            item = base / name
            if item.is_symlink():
                continue
            try:
                stat = item.stat()
            except OSError:
                continue
            file_count += 1
            size_bytes += stat.st_size
            newest = max(newest, stat.st_mtime)
            if file_count >= MAX_INVENTORY_FILES:
                truncated = True
                break
        if truncated:
            break
    return {
        "exists": True,
        "file_count": file_count,
        "size_bytes": size_bytes,
        "newest_at": (
            datetime.fromtimestamp(newest, tz=TZ).isoformat() if newest else None
        ),
        "truncated": truncated,
    }


def output_usage_evidence(
    *,
    inventory: dict[str, Any],
    config_ref_count: int,
    task_ref_count: int,
    cutoff: datetime,
) -> dict[str, Any]:
    produced = bool(inventory.get("exists") and inventory.get("file_count"))
    consumed = bool(produced and task_ref_count)
    evidence: dict[str, Any] = {
        "configured": True,
        "consumer_configured": bool(config_ref_count),
        "produced": produced,
        "consumed": consumed,
        "config_ref_count": config_ref_count,
        "task_ref_count": task_ref_count,
    }
    if consumed:
        return {**evidence, "state": "consumed"}
    if not produced:
        return {**evidence, "state": "configured_only"}
    newest_raw = inventory.get("newest_at")
    try:
        newest = datetime.fromisoformat(str(newest_raw))
    except ValueError:
        return {**evidence, "state": "unknown"}
    return {
        **evidence,
        "state": "lifecycle_handoff" if newest < cutoff else "produced",
    }


def classify_output_usage(
    *,
    inventory: dict[str, Any],
    config_ref_count: int,
    task_ref_count: int,
    cutoff: datetime,
) -> str:
    return str(
        output_usage_evidence(
            inventory=inventory,
            config_ref_count=config_ref_count,
            task_ref_count=task_ref_count,
            cutoff=cutoff,
        )["state"]
    )


def _metadata_inventory(
    paths: list[Path],
    *,
    root: Path,
    accept: Callable[[Path, Path], bool] | None = None,
) -> dict[str, Any]:
    """Return aggregate filesystem metadata without reading file bodies."""
    repository = root.resolve(strict=False)
    file_count = 0
    size_bytes = 0
    newest = 0.0
    truncated = False
    existing_roots = 0
    unsafe_roots = 0
    visited_entries = 0
    for path in paths:
        if not path.exists():
            continue
        if path.is_symlink():
            unsafe_roots += 1
            continue
        resolved = path.resolve(strict=False)
        try:
            resolved.relative_to(repository)
        except ValueError:
            unsafe_roots += 1
            continue
        existing_roots += 1
        pending = [resolved]
        while pending and not truncated:
            directory = pending.pop()
            try:
                iterator = os.scandir(directory)
            except OSError:
                continue
            with iterator:
                for entry in iterator:
                    if visited_entries >= MAX_INVENTORY_ENTRIES:
                        truncated = True
                        break
                    visited_entries += 1
                    item = Path(entry.path)
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in {".git", ".workspace"}:
                            pending.append(item)
                        continue
                    if not entry.is_file(follow_symlinks=False) or (
                        accept is not None and not accept(item, resolved)
                    ):
                        continue
                    try:
                        stat = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    file_count += 1
                    size_bytes += stat.st_size
                    newest = max(newest, stat.st_mtime)
                    if file_count >= MAX_INVENTORY_FILES:
                        truncated = True
                        break
        if truncated:
            break
    return {
        "roots": [_relative(path, root) for path in paths],
        "existing_root_count": existing_roots,
        "unsafe_root_count": unsafe_roots,
        "visited_entry_count": visited_entries,
        "file_count": file_count,
        "size_bytes": size_bytes,
        "newest_at": (
            datetime.fromtimestamp(newest, tz=TZ).isoformat() if newest else None
        ),
        "truncated": truncated,
    }


def _metadata_inventory_state(inventory: dict[str, Any]) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    unsafe_root_count = int(inventory.get("unsafe_root_count") or 0)
    if unsafe_root_count:
        diagnostics.append(
            {
                "code": "unsafe_roots_skipped",
                "count": unsafe_root_count,
            }
        )
    if inventory.get("truncated"):
        diagnostics.append(
            {
                "code": "inventory_truncated",
                "visited_entry_count": int(inventory.get("visited_entry_count") or 0),
            }
        )
    return {
        "status": "degraded" if diagnostics else "ready",
        "diagnostics": diagnostics,
    }


def _config_metadata_file(path: Path, config_root: Path) -> bool:
    try:
        relative = path.relative_to(config_root)
    except ValueError:
        return False
    if "local" in relative.parts:
        return False
    lowered = path.name.lower()
    if any(
        marker in lowered
        for marker in ("secret", "token", "credential", "private-key", "private_key")
    ):
        return False
    return path.suffix.lower() in {".yaml", ".yml", ".json"}


def _knowledge_metadata_file(path: Path, _source_root: Path) -> bool:
    lowered = path.name.lower()
    return path.suffix.lower() in {".json", ".yaml", ".yml"} and any(
        marker in lowered
        for marker in ("index", "manifest", "metadata", "catalog", "state")
    )


def _resolution_count(task_records: list[dict[str, Any]]) -> int:
    count = 0
    for record in task_records:
        extensions = record.get("extensions")
        wb_learning = (
            extensions.get("wb_learning") if isinstance(extensions, dict) else None
        )
        resolutions = (
            wb_learning.get("resolutions") if isinstance(wb_learning, dict) else None
        )
        if isinstance(resolutions, list):
            count += len(resolutions)
    return count


def _registered_skill_roots(root: Path) -> list[Path]:
    config_path = root / "configs" / "skills.yaml"
    try:
        identities = skill_scope.load_identities(
            config_path,
            root=root,
            home=root / ".host-home",
        )
    except skill_scope.SkillScopeError as exc:
        raise ValueError(
            f"current Skill control plane is invalid: {config_path}: {exc}"
        ) from exc
    return sorted(
        identity.source
        for identity in identities.values()
        if identity.enabled
    )


def collect_repo_learning_sources(
    *,
    root: Path,
    policy: LearningSourcePolicy,
    task_records: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
    scheduler: dict[str, Any],
    diagnostics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect bounded repo facts as metadata/usage observations.

    TaskRecord evidence uses the deterministic record gate. SessionDigest is
    separately revalidated by sn-learning before candidate synthesis. Every
    other row is report-only.
    """
    project_ids = _project_ids(root)
    project_roots = [root / project_id for project_id in project_ids]
    source_roots: dict[str, list[Path]] = {
        "task_records": [root / "history" / "tasks"],
        "session_digests": [root / "outputs" / "global" / "wb-weekly-governance"],
        "repository_contracts": [root / "documents" / "designs" / "contracts"],
        "rules": [root / "rules"],
        "skills": _registered_skill_roots(root) if policy.skills else [],
        "configs": [root / "configs", *(path / "confs" for path in project_roots)],
        "lifecycle_reports": [root / "outputs" / "global" / "wb-lifecycle"],
        "insights": [
            root / "documents" / "insights",
            *(path / "documents" / "insights" for path in project_roots),
        ],
        "memory": [
            root / "memory",
            *(path / "memory" for path in project_roots),
        ],
        "knowledge_metadata": [path / "knowledge" for path in project_roots],
    }
    rows: list[dict[str, Any]] = []
    for source_id, enabled in policy.model_dump(mode="json").items():
        base: dict[str, Any] = {
            "source": source_id,
            "enabled": enabled,
            "candidate_gate": (
                "canonical_task_record"
                if source_id == "task_records"
                else "redacted_session_digest"
                if source_id == "session_digests"
                else "observation_only"
            ),
        }
        if not enabled:
            rows.append({**base, "status": "disabled"})
            continue
        if source_id == "task_records":
            inventory = _metadata_inventory(
                source_roots[source_id],
                root=root,
            )
            rows.append(
                {
                    **base,
                    **_metadata_inventory_state(inventory),
                    "observation": "semantic_evidence",
                    **inventory,
                    "record_count": len(task_records),
                    "resolution_count": _resolution_count(task_records),
                }
            )
        elif source_id == "registered_outputs":
            usage_counts: dict[str, int] = {}
            for output in outputs:
                usage = str(output.get("usage") or "usage_observation")
                usage_counts[usage] = usage_counts.get(usage, 0) + 1
            rows.append(
                {
                    **base,
                    "status": "ready",
                    "observation": "usage_observation",
                    "registered_count": len(outputs),
                    "usage_counts": usage_counts,
                }
            )
        elif source_id == "scheduler":
            rows.append(
                {
                    **base,
                    "status": "ready",
                    "observation": "status_metadata",
                    "job_count": len(scheduler.get("jobs") or []),
                    "error_count": len(scheduler.get("errors") or []),
                    "warning_count": len(scheduler.get("warnings") or []),
                }
            )
        elif source_id == "validation":
            rows.append(
                {
                    **base,
                    "status": "ready",
                    "observation": "validation_metadata",
                    "check_count": len(diagnostics),
                    "failed_count": sum(
                        not bool(item.get("result", {}).get("ok"))
                        for item in diagnostics
                    ),
                }
            )
        else:
            accept = None
            if source_id == "configs":
                accept = _config_metadata_file
            elif source_id == "knowledge_metadata":
                accept = _knowledge_metadata_file
            inventory = _metadata_inventory(
                source_roots[source_id],
                root=root,
                accept=accept,
            )
            rows.append(
                {
                    **base,
                    **_metadata_inventory_state(inventory),
                    "observation": "metadata_only",
                    **inventory,
                }
            )
    return rows


def _project_ids(root: Path) -> list[str]:
    return sorted(path.stem for path in (root / "configs" / "projects").glob("*.yaml"))


def _render_template(
    template: str,
    *,
    root: Path,
    project_id: str | None,
) -> Path | None:
    if "~" in template or "$" in template:
        return None
    rendered = template.replace("<repo>", str(root))
    if "<project>" in rendered:
        if not project_id:
            return None
        rendered = rendered.replace("<project>", project_id)
    path = Path(rendered)
    if not path.is_absolute():
        return None
    resolved = path.resolve(strict=False)
    try:
        resolved.relative_to(root.resolve(strict=False))
    except ValueError:
        return None
    return resolved


def _reference_counts(
    *,
    relative_path: str,
    template: str,
    config_texts: dict[str, str],
    task_texts: list[str],
) -> tuple[list[str], int]:
    config_refs = [
        path
        for path, text in config_texts.items()
        if relative_path in text or template in text
    ]
    task_count = sum(relative_path in text for text in task_texts)
    return sorted(config_refs), task_count


def collect_skill_outputs(
    *,
    root: Path,
    cutoff: datetime,
    task_records: list[dict[str, Any]],
    include_config_references: bool = True,
) -> list[dict[str, Any]]:
    skills = skill_scope.load_payload(root / "configs" / "skills.yaml").get("skills")
    if not isinstance(skills, dict):
        return []
    projects = _project_ids(root)
    config_root = root / "configs"
    registration_sources = set(load_skill_registry(config_root / "skills.yaml").sources)
    config_texts = (
        {
            _relative(path, root): path.read_text(encoding="utf-8", errors="replace")
            for path in sorted(config_root.rglob("*.yaml"))
            if path not in registration_sources and _config_metadata_file(path, config_root)
        }
        if include_config_references
        else {}
    )
    task_texts = [
        json.dumps(item, ensure_ascii=False, sort_keys=True) for item in task_records
    ]
    inventory_cache: dict[Path, dict[str, Any]] = {}

    def inventory(path: Path) -> dict[str, Any]:
        resolved = path.resolve(strict=False)
        cached = inventory_cache.get(resolved)
        if cached is None:
            cached = _inventory(resolved)
            inventory_cache[resolved] = cached
        return dict(cached)

    rows: list[dict[str, Any]] = []
    for skill, raw in sorted(skills.items()):
        if not isinstance(raw, dict) or not bool(raw.get("enabled")):
            continue
        raw = workbench_skill_view(raw, context=f"skills.{skill}")
        data = raw.get("data")
        output = data.get("output") if isinstance(data, dict) else None
        if not isinstance(output, dict):
            continue
        allowed_projects = raw.get("projects")
        scope_projects = (
            [str(item) for item in allowed_projects]
            if isinstance(allowed_projects, list)
            else projects
        )
        for output_key, template_raw in sorted(output.items()):
            template = str(template_raw)
            targets = scope_projects if "<project>" in template else [None]
            for project_id in targets:
                path = _render_template(
                    template,
                    root=root,
                    project_id=project_id,
                )
                if path is None:
                    continue
                relative = _relative(path, root)
                output_inventory = inventory(path)
                config_refs, task_count = _reference_counts(
                    relative_path=relative,
                    template=template,
                    config_texts=config_texts,
                    task_texts=task_texts,
                )
                rows.append(
                    {
                        "producer": skill,
                        "output_key": str(output_key),
                        "project_id": project_id,
                        "path": relative,
                        **output_inventory,
                        "config_refs": config_refs,
                        "task_ref_count": task_count,
                        "usage_evidence": output_usage_evidence(
                            inventory=output_inventory,
                            config_ref_count=len(config_refs),
                            task_ref_count=task_count,
                            cutoff=cutoff,
                        ),
                        "usage": classify_output_usage(
                            inventory=output_inventory,
                            config_ref_count=len(config_refs),
                            task_ref_count=task_count,
                            cutoff=cutoff,
                        ),
                    }
                )
    return rows


def collect_scheduler(
    *,
    cutoff: datetime,
) -> dict[str, Any]:
    registry = _scheduler_registry_payload()
    jobs = []
    for job in registry["jobs"]:
        if not isinstance(job, dict):
            continue
        jobs.append(
            {
                "id": job.get("id"),
                "project": job.get("project"),
                "enabled": job.get("enabled") is True,
                "active": job.get("active") is True,
                "frequency": job.get("frequency") or "",
                "log": summarize_schedule_log(
                    stdout_path=Path(str(job.get("stdout_path"))),
                    stderr_path=Path(str(job.get("stderr_path"))),
                    cutoff=cutoff,
                ),
            }
        )
    return {
        "ok": not registry.get("errors"),
        "active_projects": sorted(registry.get("active_projects") or []),
        "errors": list(registry.get("errors") or []),
        "warnings": list(registry.get("warnings") or []),
        "jobs": jobs,
    }


def auto_promote_confirmed_candidates() -> list[dict[str, Any]]:
    """Legacy migration-only path; scheduled governance never mutates targets here."""
    if os.environ.get("WB_LEARNING_LEGACY_MIGRATION") != "1":
        return []
    store = CandidateStore()
    manager = PromotionManager(candidate_store=store)
    results: list[dict[str, Any]] = []
    for path in store.list():
        document = store.show(path)
        confirmation = document.frontmatter.confirmation
        if confirmation.status != "approved" or not confirmation.auto_apply:
            continue
        target_type = document.frontmatter.target.type
        try:
            evaluation = evaluate_candidate(path, persist=True)
            if evaluation.get("status") != "pass":
                results.append(
                    {
                        "candidate_id": document.frontmatter.candidate_id,
                        "status": "blocked",
                        "target_type": target_type,
                        "reason": "sn-training evaluation did not pass",
                        "training_status": evaluation.get("status"),
                        "evaluation_ref": evaluation.get("evaluation_ref"),
                    }
                )
                continue
            plan = manager.plan(path)
            if target_type == "memory" and plan.get("owner_id") == "sn-memory":
                scope = document.frontmatter.scope
                project_ids = list(scope.project_ids) if scope.kind == "multi_project" else [
                    scope.project_ids[0] if scope.kind == "project" else None
                ]
                project_results: list[dict[str, Any]] = []
                for project_id in project_ids:
                    receipt = promote_memory_candidate(
                        path, project_id=project_id, allow_write=True
                    )
                    completed = manager.complete(
                        path,
                        project_id=project_id,
                        target_ref=str(receipt["target_ref"]),
                        validation_ref=str(receipt["validation_ref"]),
                    )
                    project_results.append(
                        {
                            "project_id": project_id,
                            "status": completed.get("status"),
                            "target_ref": receipt.get("target_ref"),
                        }
                    )
                results.append(
                    {
                        "candidate_id": document.frontmatter.candidate_id,
                        "status": project_results[-1]["status"],
                        "target_type": target_type,
                        "training_status": evaluation.get("status"),
                        "evaluation_ref": evaluation.get("evaluation_ref"),
                        "project_results": project_results,
                    }
                )
                continue
            if target_type not in DIRECT_TARGETS or plan.get("owner_kind") != "self":
                results.append(
                    {
                        "candidate_id": document.frontmatter.candidate_id,
                        "status": "handoff",
                        "owner_id": plan.get("owner_id"),
                        "reason": "target owner has no safe direct auto-apply path",
                        "training_status": evaluation.get("status"),
                        "evaluation_ref": evaluation.get("evaluation_ref"),
                    }
                )
                continue
            scope = document.frontmatter.scope
            if scope.kind == "multi_project":
                project_results: list[dict[str, Any]] = []
                for project_id in scope.project_ids:
                    try:
                        result = manager.complete(path, project_id=project_id)
                    except Exception as exc:
                        project_results.append(
                            {
                                "project_id": project_id,
                                "status": "failed",
                                "error": _safe_error(str(exc)),
                            }
                        )
                        results.append(
                            {
                                "candidate_id": document.frontmatter.candidate_id,
                                "status": "failed",
                                "target_type": target_type,
                                "project_results": project_results,
                            }
                        )
                        break
                    project_results.append(
                        {
                            "project_id": project_id,
                            "status": result.get("status"),
                        }
                    )
                else:
                    results.append(
                        {
                            "candidate_id": document.frontmatter.candidate_id,
                            "status": result.get("status"),
                            "target_type": target_type,
                            "project_results": project_results,
                        }
                    )
                continue
            else:
                result = manager.complete(path)
            results.append(
                {
                    "candidate_id": document.frontmatter.candidate_id,
                    "status": result.get("status"),
                    "target_type": target_type,
                    "training_status": evaluation.get("status"),
                    "evaluation_ref": evaluation.get("evaluation_ref"),
                }
            )
        except Exception as exc:  # keep candidate and report the owner failure.
            results.append(
                {
                    "candidate_id": document.frontmatter.candidate_id,
                    "status": "failed",
                    "target_type": target_type,
                    "error": _safe_error(str(exc)),
                }
            )
    return results


def _validation_diagnostics(*, root: Path) -> list[dict[str, Any]]:
    diagnostics = [
        {
            "id": "config",
            "result": command_diagnostic(
                [".bin/agent_python", "config-doctor", "--json"],
                root=root,
            ),
        },
        {
            "id": "root-layout",
            "result": command_diagnostic(
                [
                    ".bin/agent_python",
                    "-m",
                    "apps.workspace.cli.validate_root_layout",
                ],
                root=root,
            ),
        },
        {
            "id": "schedule",
            "result": command_diagnostic(
                [
                    ".bin/agent_python",
                    "-m",
                    "apps.schedule.cli",
                    "doctor",
                    "--json",
                ],
                root=root,
            ),
        },
    ]
    for project_id in _project_ids(root):
        diagnostics.append(
            {
                "id": f"repo-health:{project_id}",
                "result": command_diagnostic(
                    [
                        ".bin/agent_python",
                        "wb-repo",
                        "--project",
                        project_id,
                        "health",
                        "--dry-run",
                        "--json",
                    ],
                    root=root,
                    timeout=1200,
                ),
            }
        )
    return diagnostics


def _recommendations(payload: dict[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    closeout = payload.get("closeout_ratio") or {}
    if (
        closeout.get("status") == "ok"
        and closeout.get("ratio") is not None
        and float(closeout["ratio"]) < CLOSEOUT_RATIO_WARNING_THRESHOLD
    ):
        rows.append(
            {
                "severity": "medium",
                "category": "closeout",
                "recommendation": (
                    f"finalize 收口率 {closeout['ratio']:.0%}"
                    f"（TaskRecord {closeout['task_record_count']}"
                    f" / 提交 {closeout['commit_count']}）低于 "
                    f"{CLOSEOUT_RATIO_WARNING_THRESHOLD:.0%}；"
                    "实质任务收尾应执行 sn-finalize，否则学习与复盘闭环缺数据"
                ),
            }
        )
    scheduler = payload["scheduler"]
    for error in scheduler["errors"]:
        rows.append(
            {
                "severity": "high",
                "category": "scheduler",
                "recommendation": str(error),
            }
        )
    for job in scheduler["jobs"]:
        status = job["log"]["status"]
        if (
            job["enabled"]
            and job["active"]
            and status
            in {
                "no_log",
                "recent_stderr",
            }
        ):
            rows.append(
                {
                    "severity": "medium",
                    "category": "task_effect",
                    "recommendation": (
                        f"{job['id']} 状态为 {status}，需要结合下次执行结果"
                        "确认频率、失败原因和稳定消费者。"
                    ),
                }
            )
    for output in payload["outputs"]:
        if output["usage"] == "lifecycle_handoff":
            rows.append(
                {
                    "severity": "low",
                    "category": "output_usage",
                    "recommendation": (
                        f"{output['producer']}:{output['output_key']} 未发现强消费"
                        "证据且已超过窗口，只生成 lifecycle_handoff；"
                        "归档与清理由 sn-lifecycle 判断并执行。"
                    ),
                }
            )
    for source in payload["learning_sources"]:
        for diagnostic in source.get("diagnostics") or []:
            code = diagnostic.get("code")
            if code == "unsafe_roots_skipped":
                detail = f"{diagnostic.get('count', 0)} 个不安全根已跳过"
            elif code == "inventory_truncated":
                detail = (
                    "inventory 达到预算上限，"
                    f"仅访问 {diagnostic.get('visited_entry_count', 0)} 个条目"
                )
            else:
                detail = str(code or "unknown")
            rows.append(
                {
                    "severity": "medium",
                    "category": "learning_source",
                    "recommendation": (
                        f"{source['source']} 状态为 degraded：{detail}；"
                        "本次结果不得解释为完整 repo 观察。"
                    ),
                }
            )
    for promotion in payload["promotions"]:
        if promotion.get("status") != "failed":
            continue
        candidate_id = str(promotion.get("candidate_id") or "unknown")
        rows.append(
            {
                "severity": "high",
                "category": "learning_promotion",
                "recommendation": (
                    f"{candidate_id} 自动晋升失败；候选已保留，"
                    "需检查 owner 写入与 readback 后重试。"
                ),
            }
        )
    repeated = payload["task_review"].get("repeated_blockers") or []
    for blocker in repeated:
        rows.append(
            {
                "severity": "medium",
                "category": "learning",
                "recommendation": (
                    f"重复 blocker 出现 {blocker.get('count')} 次，进入 learning"
                    " evidence gate 复核。"
                ),
            }
        )
    evidence_coverage = payload["task_review"].get("evidence_coverage") or {}
    routing_coverage = evidence_coverage.get("routing") or {}
    unavailable_routes = int(routing_coverage.get("unavailable_task_count") or 0)
    if unavailable_routes:
        recorded = int(routing_coverage.get("recorded_task_count") or 0)
        eligible = int(routing_coverage.get("eligible_task_count") or 0)
        rows.append(
            {
                "severity": "medium",
                "category": "evidence_coverage",
                "recommendation": (
                    f"路由证据仅记录 {recorded}/{eligible} 个可路由 TaskRecord，"
                    f"其余 {unavailable_routes} 个为 unavailable；"
                    "需由 host intake 将 WORKBENCH_ROUTE_V1 原样传给 sn-finalize。"
                ),
            }
        )
    component_coverage = evidence_coverage.get("component_failures") or {}
    component_total = int(component_coverage.get("total") or 0)
    structured = int(component_coverage.get("structured") or 0)
    if component_total > structured:
        rows.append(
            {
                "severity": "low",
                "category": "evidence_coverage",
                "recommendation": (
                    f"{component_total - structured}/{component_total} 个 wb-* "
                    "failed|partial step 缺少 failure_code；后续收尾应记录稳定错误码，"
                    "需要定位到 model stage 时同时记录 stage。"
                ),
            }
        )
    finalization = evidence_coverage.get("finalization") or {}
    missing_finalization = int(finalization.get("missing_terminal_count") or 0)
    if missing_finalization:
        eligible = int(finalization.get("eligible_terminal_count") or 0)
        matched = int(finalization.get("matched_terminal_count") or 0)
        rows.append(
            {
                "severity": "medium",
                "category": "evidence_coverage",
                "recommendation": (
                    f"Workbench terminal receipt 与 TaskRecord 仅匹配 {matched}/{eligible}；"
                    f"有 {missing_finalization} 个 direct-owner 请求未自动收口。"
                ),
            }
        )
    return rows


def render_report(payload: dict[str, Any]) -> str:
    evidence_coverage = payload["task_review"].get("evidence_coverage") or {}
    routing_coverage = evidence_coverage.get("routing") or {}
    finalization_coverage = evidence_coverage.get("finalization") or {}
    routing_rate = routing_coverage.get("recorded_rate")
    routing_rate_text = "unavailable" if routing_rate is None else f"{routing_rate:.1%}"
    lines = [
        f"# Workbench 治理复盘 {payload['week_key']}",
        "",
        f"- 窗口：`{payload['window_start']}` ～ `{payload['window_end']}`",
        f"- 状态：`{payload['status']}`",
        f"- TaskRecord：`{payload['task_review'].get('task_count', 0)}`",
        (
            "- 路由证据覆盖："
            f"`{routing_coverage.get('recorded_task_count', 0)}/"
            f"{routing_coverage.get('eligible_task_count', 0)}` "
            f"(`{routing_rate_text}`，不含 not_applicable)"
        ),
        (
            "- 收尾覆盖："
            f"`{finalization_coverage.get('matched_terminal_count', 'unavailable')}/"
            f"{finalization_coverage.get('eligible_terminal_count', 'unavailable')}`；"
            f"状态 `{finalization_coverage.get('status', 'source_disabled')}`，"
            f"TaskRecord 总数 `{finalization_coverage.get('persisted_task_record_count', 0)}`"
        ),
        f"- 已登记输出：`{len(payload['outputs'])}`",
        f"- 学习源观察：`{len(payload['learning_sources'])}`",
        f"- 自动晋升处理：`{len(payload['promotions'])}`",
        "",
        "## Repo 与 Scheduler",
        "",
    ]
    for diagnostic in payload["diagnostics"]:
        lines.append(
            f"- `{diagnostic['id']}`: "
            f"`{'ok' if diagnostic['result']['ok'] else 'failed'}`"
        )
    for job in payload["scheduler"]["jobs"]:
        lines.append(
            f"- `{job['id']}`: enabled={str(job['enabled']).lower()}, "
            f"active={str(job['active']).lower()}, log=`{job['log']['status']}`"
        )
    lines.extend(["", "## Repo 学习源", ""])
    for source in payload["learning_sources"]:
        lines.append(
            f"- `{source['source']}`: enabled={str(source['enabled']).lower()}, "
            f"status=`{source['status']}`, "
            f"candidate_gate=`{source['candidate_gate']}`"
        )
    closeout = payload.get("closeout_ratio") or {}
    if closeout:
        ratio_text = (
            f"{closeout['ratio']:.0%}" if closeout.get("ratio") is not None else "n/a"
        )
        lines.extend(
            [
                "",
                "## 收口率",
                "",
                f"- TaskRecord {closeout.get('task_record_count')}"
                f" / Git 提交 {closeout.get('commit_count')}"
                f" = {ratio_text}（状态 `{closeout.get('status')}`）",
            ]
        )
    lines.extend(["", "## 产物使用判断", ""])
    for output in payload["outputs"]:
        usage = output.get("usage_evidence") or {}
        lines.append(
            f"- `{output['producer']}:{output['output_key']}` "
            f"files={output['file_count']}, size={output['size_bytes']}, "
            f"configured={str(bool(usage.get('configured'))).lower()}, "
            f"produced={str(bool(usage.get('produced'))).lower()}, "
            f"consumed={str(bool(usage.get('consumed'))).lower()}, "
            f"usage=`{output['usage']}`"
        )
    lines.extend(["", "## 建议", ""])
    if payload["recommendations"]:
        for item in payload["recommendations"]:
            lines.append(
                f"- [{item['severity']}/{item['category']}] {item['recommendation']}"
            )
    else:
        lines.append("- 本周期没有满足确定性门槛的新建议。")
    lines.extend(
        [
            "",
            "> `usage_observation` 和 `lifecycle_handoff` 都不是删除授权；"
            "非 TaskRecord 数据不能直接生成学习候选，归档或清理仍由"
            " sn-lifecycle 和确认门禁决定。",
            "",
        ]
    )
    return "\n".join(lines)


CLOSEOUT_RATIO_WARNING_THRESHOLD = 0.5


def _collect_closeout_ratio(
    *, root: Path, cutoff: datetime, task_count: int
) -> dict[str, Any]:
    """Compare window Git commits to persisted TaskRecords (finalize closeout rate)."""

    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "--since", cutoff.isoformat(), "--oneline"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {
            "status": "unavailable",
            "commit_count": None,
            "task_record_count": task_count,
            "ratio": None,
        }
    if proc.returncode != 0:
        return {
            "status": "unavailable",
            "commit_count": None,
            "task_record_count": task_count,
            "ratio": None,
        }
    commit_count = len([line for line in proc.stdout.splitlines() if line.strip()])
    if commit_count == 0:
        return {
            "status": "no_commits",
            "commit_count": 0,
            "task_record_count": task_count,
            "ratio": None,
        }
    return {
        "status": "ok",
        "commit_count": commit_count,
        "task_record_count": task_count,
        "ratio": round(task_count / commit_count, 4),
    }


def run_governance_review(
    *,
    days: int,
    learning_review: Callable[[], dict[str, object]],
    propagate_learning_exceptions: tuple[type[Exception], ...] = (),
    dry_run: bool = False,
    at: datetime | None = None,
    root: Path = WB_ROOT,
) -> dict[str, Any]:
    moment = (at or datetime.now(TZ)).astimezone(TZ)
    cutoff = moment - timedelta(days=days)
    source_policy = load_learning_policy().sources
    task_store = TaskHistoryStore()
    if source_policy.task_records:
        task_records = task_store.iter_tasks(days=days)
        terminal_receipts = collect_terminal_receipts(days=days, now=moment)
        task_review = task_store.review(
            days=days,
            terminal_receipts=terminal_receipts,
        )
    else:
        task_records = []
        task_review = {
            "task_count": 0,
            "repeated_blockers": [],
            "status": "source_disabled",
        }
    closeout_ratio = _collect_closeout_ratio(
        root=root,
        cutoff=cutoff,
        task_count=int(task_review.get("task_count") or 0),
    )
    diagnostics = _validation_diagnostics(root=root) if source_policy.validation else []
    learning_error: dict[str, Any] | None = None
    if source_policy.task_records:
        try:
            learning = learning_review()
        except propagate_learning_exceptions:
            raise
        except Exception as exc:
            learning = {"status": "error", "candidate_writes": []}
            learning_error = _safe_error(str(exc))
    else:
        learning = {
            "status": "source_disabled",
            "candidate_writes": [],
        }
    scheduler = (
        collect_scheduler(cutoff=cutoff)
        if source_policy.scheduler
        else {
            "ok": True,
            "active_projects": [],
            "errors": [],
            "warnings": [],
            "jobs": [],
            "status": "source_disabled",
        }
    )
    outputs = (
        collect_skill_outputs(
            root=root,
            cutoff=cutoff,
            task_records=task_records,
            include_config_references=source_policy.configs,
        )
        if source_policy.registered_outputs
        else []
    )
    learning_sources = collect_repo_learning_sources(
        root=root,
        policy=source_policy,
        task_records=task_records,
        outputs=outputs,
        scheduler=scheduler,
        diagnostics=diagnostics,
    )
    promotions = [] if dry_run else auto_promote_confirmed_candidates()
    hard_failures = [item["id"] for item in diagnostics if not item["result"]["ok"]]
    if not scheduler["ok"]:
        hard_failures.append("scheduler-contract")
    if learning_error:
        hard_failures.append("learning-review")
    hard_failures.extend(
        "learning-promotion:"
        + str(promotion.get("candidate_id") or f"unknown-{index}")
        for index, promotion in enumerate(promotions, start=1)
        if promotion.get("status") == "failed"
    )
    iso_year, iso_week, _ = moment.isocalendar()
    payload: dict[str, Any] = {
        "schema_version": "wb-governance-review.v1",
        "ok": not hard_failures,
        "status": "success" if not hard_failures else "partial",
        "week_key": f"{iso_year}-W{iso_week:02d}",
        "window_start": cutoff.isoformat(),
        "window_end": moment.isoformat(),
        "days": days,
        "dry_run": dry_run,
        "diagnostics": diagnostics,
        "scheduler": scheduler,
        "task_review": task_review,
        "closeout_ratio": closeout_ratio,
        "learning_review": learning,
        "learning_error": learning_error,
        "outputs": outputs,
        "learning_sources": learning_sources,
        "promotions": promotions,
        "hard_failures": hard_failures,
    }
    payload["recommendations"] = _recommendations(payload)
    if dry_run:
        return payload
    output_dir = root / "outputs" / "wb-governance-review" / payload["week_key"]
    result_path = output_dir / "result.json"
    report_path = output_dir / "report.md"
    journal = run_journal.begin_configured_run(
        skill="sn-learning",
        trigger="governance-review",
    )
    try:
        run_journal.write_json(
            journal,
            result_path,
            payload,
            metadata={"kind": "governance_result"},
        )
        run_journal.write_text(
            journal,
            report_path,
            render_report(payload),
            metadata={"kind": "governance_report"},
        )
    except BaseException:
        journal.finish("failed")
        raise
    journal.finish(payload["status"])
    payload["result_ref"] = _relative(result_path, root)
    payload["report_ref"] = _relative(report_path, root)
    return payload
