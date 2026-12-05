"""Plan and complete approved learning promotions through canonical owners."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from apps.agent import skill_scope
from apps.agent.finalize import TaskHistoryStore, redact_text
from apps.agent.learning_candidates import (
    CandidateDocument,
    CandidateStore,
)
from apps.agent.learning_config import effective_config
from apps.agent.learning_evidence import (
    LearningEvidenceError,
    validate_canonical_task_evidence,
)
from apps.workspace import config_store, fact_owner, project_scope, run_journal
from apps.workspace.paths import WB_ROOT, display_path


PROJECT_TARGETS = {"memory", "insight", "knowledge"}
DIRECT_TARGETS = {"insight"}
TASK_ID_RE = re.compile(r"^task-[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
MANUAL_SIGNAL_TYPES = {"explicit_request", "stable_preference"}
RULE_SUFFIXES = {".json", ".md", ".yaml", ".yml"}
SKILL_FILE_ROOTS = {
    "assets",
    "prompts",
    "references",
    "scripts",
    "templates",
}


class PromotionError(ValueError):
    """Promotion confirmation, owner, scope, apply or readback failed."""


@dataclass(frozen=True)
class _DirectApply:
    target_ref: str
    validation_ref: str
    path: Path
    previous_content: str | None
    applied_content: str
    created_parents: tuple[Path, ...]
    changed: bool


def _topic_slug(topic_key: str) -> str:
    topic = topic_key.rsplit(":", 1)[-1].lower()
    slug = re.sub(r"[^0-9a-z\u4e00-\u9fff-]+", "-", topic).strip("-")[:80]
    digest = hashlib.sha256(topic_key.encode()).hexdigest()[:10]
    return f"{slug or 'learning'}-{digest}"


def _portable_path(value: str | Path, *, root: Path = WB_ROOT) -> Path:
    raw = Path(str(value)).expanduser()
    if raw.is_absolute() or ".." in raw.parts:
        raise PromotionError("target_ref and validation_ref must be workspace-relative")
    path = (root / raw).resolve(strict=False)
    try:
        path.relative_to(root.resolve(strict=False))
    except ValueError as exc:
        raise PromotionError("promotion ref escapes repository root") from exc
    return path


def _relative(path: Path, *, root: Path = WB_ROOT) -> str:
    try:
        return (
            path.resolve(strict=False)
            .relative_to(root.resolve(strict=False))
            .as_posix()
        )
    except ValueError:
        return display_path(path)


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


def _rebase_workspace_path(path: Path, *, root: Path) -> Path:
    try:
        relative = path.resolve(strict=False).relative_to(WB_ROOT.resolve(strict=False))
    except ValueError as exc:
        raise PromotionError(
            "configured owner root must stay inside the Workbench repository"
        ) from exc
    return (root / relative).resolve(strict=False)


def _project_code_package_roots(project_id: str, *, root: Path) -> list[Path]:
    """登记在 workspace.yaml project_code_packages 的项目代码包根，rebase 到 root。"""
    try:
        data = config_store.load_machine_config("workspace").data
    except config_store.ConfigStoreError:
        return []
    roots: list[Path] = []
    layout = data.get("layout", {})
    packages = layout.get("project_code_packages", []) if isinstance(layout, dict) else []
    for item in packages:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("path", "")).strip("/")
        if not rel or rel.split("/", 1)[0] != project_id:
            continue
        roots.append((root / rel).resolve(strict=False))
    return roots


class PromotionManager:
    def __init__(
        self,
        *,
        candidate_store: CandidateStore | None = None,
        task_store: TaskHistoryStore | None = None,
        root: Path = WB_ROOT,
        readback_runner: Callable[[dict[str, Any], str | None], None] | None = None,
        check_git_dirty: bool = True,
        use_run_journal: bool = True,
    ) -> None:
        self.candidates = candidate_store or CandidateStore()
        self.tasks = task_store or TaskHistoryStore()
        self.root = root.resolve(strict=False)
        self.readback_runner = readback_runner or self._run_owner_readback
        self.check_git_dirty = check_git_dirty
        self.use_run_journal = use_run_journal

    def _target_row(self, target_type: str) -> dict[str, Any]:
        for row in effective_config()["targets"]:
            if row["target_type"] == target_type:
                return row
        raise PromotionError(f"learning target owner is not registered: {target_type}")

    def _self_target_ref(
        self,
        document: CandidateDocument,
        *,
        project_id: str | None,
    ) -> str:
        config = effective_config()
        target_type = document.frontmatter.target.type
        scope = document.frontmatter.scope
        if target_type == "memory":
            if scope.kind == "repo":
                root = config["paths"]["repo_memory_root"]
            elif scope.kind == "project" and project_id == scope.project_ids[0]:
                root = config["paths"]["projects"][project_id]["memory_root"]
            else:
                raise PromotionError("memory promotion scope is invalid")
            return f"{root}/preferences.md"
        if target_type != "insight":
            raise PromotionError(
                f"target is not a direct sn-learning target: {target_type}"
            )
        if scope.kind == "repo":
            root = config["paths"]["repo_insight_root"]
        elif (
            scope.kind in {"project", "multi_project"}
            and project_id in scope.project_ids
        ):
            root = config["paths"]["projects"][project_id]["insight_root"]
        else:
            raise PromotionError("insight promotion scope is invalid")
        return f"{root}/{_topic_slug(document.frontmatter.topic_key)}.md"

    def _children(self, document: CandidateDocument) -> list[dict[str, Any]]:
        scope = document.frontmatter.scope
        target_type = document.frontmatter.target.type
        direct = target_type in DIRECT_TARGETS
        if scope.kind == "multi_project" and target_type in PROJECT_TARGETS:
            return [
                {
                    "project_id": project_id,
                    "status": "pending",
                    "target_ref": (
                        self._self_target_ref(document, project_id=project_id)
                        if direct
                        else None
                    ),
                    "validation_ref": None,
                }
                for project_id in scope.project_ids
            ]
        project_id = scope.project_ids[0] if scope.kind == "project" else None
        return [
            {
                "project_id": project_id,
                "status": "pending",
                "target_ref": (
                    self._self_target_ref(document, project_id=project_id)
                    if direct
                    else None
                ),
                "validation_ref": None,
            }
        ]

    def plan(self, value: str | Path) -> dict[str, Any]:
        document = self.candidates.show(value)
        target_type = document.frontmatter.target.type
        target = self._target_row(target_type)
        if document.frontmatter.scope.kind not in target["supported_scopes"]:
            raise PromotionError(
                f"target {target_type} does not support scope "
                f"{document.frontmatter.scope.kind}"
            )
        children = self._children(document)
        persisted = {
            child.project_id: child.model_dump(mode="json")
            for child in document.frontmatter.promotion.children
        }
        for child in children:
            project_id = child["project_id"]
            if project_id in persisted:
                child.update(persisted[project_id])
        approved = document.frontmatter.confirmation.status == "approved"
        return {
            "schema_version": 1,
            "status": "ready" if approved else "needs_confirmation",
            "candidate_id": document.frontmatter.candidate_id,
            "target_type": target_type,
            "owner_kind": target["owner_kind"],
            "owner_id": target["owner_id"],
            "scope": document.frontmatter.scope.model_dump(mode="json"),
            "children": children,
            "sources": [
                {"path": _relative(document.path, root=self.root)},
                {"path": "apps/agent/conf/learning-targets.json"},
                {"path": "configs/skills.yaml"},
            ],
            "errors": [],
        }

    def _git_dirty(self, path: Path) -> None:
        if not self.check_git_dirty or not path.exists():
            return
        relative = _relative(path, root=self.root)
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "--", relative],
            cwd=self.root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            raise PromotionError(
                f"unable to inspect target Git state: {proc.stderr.strip()}"
            )
        if proc.stdout.strip():
            raise PromotionError(
                f"promotion target has pre-existing uncommitted changes: {relative}"
            )

    @staticmethod
    def _candidate_block(document: CandidateDocument) -> str:
        evidence = "\n".join(
            f"- `{item.ref}` ({item.signal}, {item.quality})"
            for item in document.frontmatter.evidence
        )
        return (
            f"## {document.frontmatter.topic_key}\n\n"
            f"{document.sections['可迁移能力']}\n\n"
            f"适用边界：{document.sections['不应迁移']}\n\n"
            f"证据：\n{evidence}\n\n"
            f"验证：{document.sections['验证']}"
        )

    def _direct_content(self, document: CandidateDocument, path: Path) -> str:
        target_type = document.frontmatter.target.type
        block = self._candidate_block(document)
        if target_type == "insight":
            return (
                f"# {document.frontmatter.topic_key}\n\n"
                f"> 来源：`{document.frontmatter.candidate_id}`；"
                "已由用户确认并通过 sn-learning 晋升。\n\n"
                f"{block}\n"
            )
        if target_type != "memory":
            raise PromotionError(f"unsupported direct target: {target_type}")
        if not (
            set(document.frontmatter.signal_types)
            & {
                "stable_preference",
                "explicit_request",
                "validated_success",
                "stable_method",
            }
        ):
            raise PromotionError(
                "memory promotion requires an explicit preference/request or validated stable signal"
            )
        marker_start = f"<!-- sn-learning:{document.frontmatter.candidate_id}:start -->"
        marker_end = f"<!-- sn-learning:{document.frontmatter.candidate_id}:end -->"
        section = f"{marker_start}\n{block}\n{marker_end}"
        current = (
            path.read_text(encoding="utf-8")
            if path.is_file()
            else "# Workbench 偏好记忆\n"
        )
        pattern = re.compile(
            re.escape(marker_start) + r".*?" + re.escape(marker_end),
            re.DOTALL,
        )
        if pattern.search(current):
            return pattern.sub(section, current).rstrip() + "\n"
        return current.rstrip() + "\n\n" + section + "\n"

    def _apply_self(
        self,
        document: CandidateDocument,
        *,
        project_id: str | None,
        requested_target_ref: str | None,
    ) -> _DirectApply:
        expected_ref = self._self_target_ref(document, project_id=project_id)
        if requested_target_ref and requested_target_ref != expected_ref:
            raise PromotionError(
                f"direct target_ref conflicts with configured root: expected {expected_ref}"
            )
        path = _portable_path(expected_ref, root=self.root)
        if path.exists() and not path.is_file():
            raise PromotionError(f"direct promotion target is not a file: {expected_ref}")
        self._git_dirty(path)
        previous_content = (
            path.read_text(encoding="utf-8") if path.is_file() else None
        )
        content = self._direct_content(document, path)
        redacted, count = redact_text(content)
        if count or redacted != content:
            raise PromotionError("promotion content contains sensitive text")
        if previous_content == content:
            return _DirectApply(
                target_ref=expected_ref,
                validation_ref=expected_ref,
                path=path,
                previous_content=previous_content,
                applied_content=content,
                created_parents=(),
                changed=False,
            )
        existed = path.exists()
        created_parents: list[Path] = []
        parent = path.parent
        while parent != self.root and not parent.exists():
            created_parents.append(parent)
            parent = parent.parent
        applied = _DirectApply(
            target_ref=expected_ref,
            validation_ref=expected_ref,
            path=path,
            previous_content=previous_content,
            applied_content=content,
            created_parents=tuple(created_parents),
            changed=True,
        )
        journal = (
            run_journal.begin_configured_run(
                skill="sn-learning",
                project_id=project_id,
                trigger="promotion",
            )
            if self.use_run_journal
            else None
        )
        wrote = False
        try:
            _atomic_write(path, content)
            wrote = True
            if path.read_text(encoding="utf-8") != content:
                raise PromotionError("direct promotion readback mismatch")
            if journal is not None:
                journal.record_write(
                    path,
                    action="update" if existed else "write",
                    metadata={
                        "kind": f"learning_{document.frontmatter.target.type}",
                        "candidate_id": document.frontmatter.candidate_id,
                    },
                )
                journal.finish("success", summary="direct learning promotion")
        except Exception as exc:
            if wrote:
                self._rollback_self(applied, cause=exc)
            if journal is not None:
                journal.finish("failed", summary="direct learning promotion failed")
            raise
        return applied

    def _rollback_self(
        self,
        applied: _DirectApply,
        *,
        cause: Exception,
    ) -> None:
        if not applied.changed:
            return
        try:
            if not applied.path.is_file():
                raise PromotionError(
                    "direct promotion rollback refused because target disappeared"
                )
            current = applied.path.read_text(encoding="utf-8")
            if current != applied.applied_content:
                raise PromotionError(
                    "direct promotion rollback refused because target changed after apply"
                )
            if applied.previous_content is None:
                applied.path.unlink()
                for parent in applied.created_parents:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                if applied.path.exists():
                    raise PromotionError(
                        "direct promotion rollback failed to remove new target"
                    )
            else:
                _atomic_write(applied.path, applied.previous_content)
                if (
                    applied.path.read_text(encoding="utf-8")
                    != applied.previous_content
                ):
                    raise PromotionError(
                        "direct promotion rollback readback mismatch"
                    )
        except Exception as rollback_exc:
            raise PromotionError(
                f"promotion state update failed ({cause}); "
                f"direct target rollback failed: {rollback_exc}"
            ) from rollback_exc

    def _validate_delegated_path(
        self,
        document: CandidateDocument,
        *,
        project_id: str | None,
        target_ref: str,
    ) -> Path:
        relative = Path(str(target_ref)).expanduser()
        if relative.is_absolute() or ".." in relative.parts:
            raise PromotionError(
                "target_ref and validation_ref must be workspace-relative"
            )
        cursor = self.root
        for part in relative.parts:
            cursor /= part
            if cursor.is_symlink():
                raise PromotionError(
                    f"delegated target_ref must not traverse a symlink: {target_ref}"
                )
        path = _portable_path(target_ref, root=self.root)
        if not path.exists():
            raise PromotionError(
                f"target owner readback path does not exist: {target_ref}"
            )
        if not path.is_file():
            raise PromotionError(
                f"delegated target_ref must be a regular file: {target_ref}"
            )
        scope = document.frontmatter.scope
        selected_project_scope: project_scope.ProjectScope | None = None
        if scope.kind == "repo":
            if project_id is not None:
                raise PromotionError(
                    "repo delegated target must not include project_id"
                )
            selected_project = None
        else:
            if not project_id or project_id not in scope.project_ids:
                raise PromotionError(
                    "project delegated target requires the selected candidate project"
                )
            try:
                selected_project_scope = project_scope.get_project(project_id)
            except project_scope.ProjectScopeError as exc:
                raise PromotionError(
                    f"unknown delegated target project: {project_id}"
                ) from exc
            selected_project = project_id

        target_type = document.frontmatter.target.type
        if target_type == "memory":
            memory_root = (
                _rebase_workspace_path(
                    selected_project_scope.memory_root,
                    root=self.root,
                )
                if selected_project_scope
                else self.root / "memory"
            )
            if not _is_under(path, memory_root) or path.name != "preferences.md":
                raise PromotionError(
                    "memory target_ref must be preferences.md under the selected memory root"
                )
        elif target_type == "rule":
            rule_root = (
                _rebase_workspace_path(
                    selected_project_scope.rules_root,
                    root=self.root,
                )
                if selected_project_scope
                else self.root / "rules"
            )
            if not _is_under(path, rule_root) or path.suffix.lower() not in RULE_SUFFIXES:
                raise PromotionError(
                    "rule target_ref must be a supported rule file under the "
                    "selected rules root"
                )
        elif target_type in {"skill", "template"}:
            self._validate_skill_target(
                path,
                target_type=target_type,
                project_id=selected_project,
            )
        elif target_type == "script":
            roots = (
                [
                    package / "cmd"
                    for package in _project_code_package_roots(
                        selected_project, root=self.root
                    )
                ]
                if selected_project
                else [self.root / "scripts", self.root / ".bin"]
            )
            matched = next((root for root in roots if _is_under(path, root)), None)
            if matched is None or (
                matched.name == ".bin" and path.parent != matched.resolve(strict=False)
            ):
                raise PromotionError(
                    "script target_ref is outside the selected script owner surface"
                )
        elif target_type == "code":
            self._validate_code_target(path, project_id=selected_project)
        elif target_type == "config":
            self._validate_config_target(
                path,
                project_id=selected_project,
                project_config=(
                    _rebase_workspace_path(
                        selected_project_scope.config_path,
                        root=self.root,
                    )
                    if selected_project_scope
                    else None
                ),
            )
        elif target_type == "knowledge":
            if not selected_project_scope:
                raise PromotionError("knowledge target requires project scope")
            knowledge_root = _rebase_workspace_path(
                selected_project_scope.knowledge_root,
                root=self.root,
            )
            if not _is_under(path, knowledge_root):
                raise PromotionError(
                    "knowledge target_ref is outside the selected project knowledge root"
                )
            owner = fact_owner.resolve_owner(path, selected_project)
            matched = owner.get("matched") or {}
            if (
                not owner.get("ok")
                or matched.get("owner_id") != "knowledge"
                or matched.get("project_id") != selected_project
            ):
                raise PromotionError(
                    "knowledge target_ref is not owned by knowledge manager"
                )
        else:
            raise PromotionError(f"unsupported delegated target type: {target_type}")
        return path

    def _validate_skill_target(
        self,
        path: Path,
        *,
        target_type: str,
        project_id: str | None,
    ) -> None:
        try:
            identities = skill_scope.load_identities(
                self.root / "configs" / "skills.yaml",
                root=self.root,
                home=self.root / ".host-home",
            )
        except skill_scope.SkillScopeError as exc:
            raise PromotionError(
                f"canonical Skill control plane is invalid: {exc}"
            ) from exc
        matches = [
            identity
            for identity in identities.values()
            if identity.enabled
            and _is_under(path, identity.source.resolve(strict=False))
        ]
        if len(matches) != 1:
            raise PromotionError(
                "skill/template target_ref does not belong to one registered Skill source"
            )
        identity = matches[0]
        skill_root = identity.source.resolve(strict=False)
        if project_id:
            if identity.scope != "project" or identity.project != project_id:
                raise PromotionError(
                    "skill/template target_ref is outside the selected project skill root"
                )
        else:
            if identity.scope not in {"public", "workbench"}:
                raise PromotionError(
                    "repo skill/template target_ref must belong to a registered "
                    "Public or Workbench Skill"
                )
        asset_parts = path.relative_to(skill_root).parts
        skill_entry = skill_root / "SKILL.md"
        if (
            not skill_entry.is_file()
            or skill_entry.is_symlink()
            or not _is_under(path, skill_root)
        ):
            raise PromotionError(
                "skill/template target_ref does not belong to a canonical skill root"
            )
        if target_type == "template":
            if len(asset_parts) < 2 or asset_parts[0] != "templates":
                raise PromotionError(
                    "template target_ref must be a file under the skill templates/"
                )
            return
        first = asset_parts[0]
        if (
            (len(asset_parts) == 1 and first in {"README.md", "SKILL.md"})
            or (
                asset_parts == ("agents", "openai.yaml")
            )
            or (len(asset_parts) >= 2 and first in SKILL_FILE_ROOTS)
        ):
            return
        raise PromotionError(
            "skill target_ref is outside the canonical skill source file shape"
        )

    def _validate_code_target(
        self,
        path: Path,
        *,
        project_id: str | None,
    ) -> None:
        if project_id:
            roots = _project_code_package_roots(project_id, root=self.root)
            if not any(_is_under(path, package_root) for package_root in roots):
                raise PromotionError(
                    "code target_ref is outside the selected project code root"
                )
            return
        known_projects = set(project_scope.project_ids())
        root = (self.root / "apps").resolve(strict=False)
        try:
            relative = path.relative_to(root)
        except ValueError:
            relative = None
        if relative is not None:
            if not relative.parts or relative.parts[0] in known_projects:
                raise PromotionError(
                    "repo code target_ref must not write a project code root"
                )
            return
        raise PromotionError("code target_ref is outside apps/")

    def _validate_config_target(
        self,
        path: Path,
        *,
        project_id: str | None,
        project_config: Path | None,
    ) -> None:
        relative = path.relative_to(self.root)
        parts = relative.parts
        if project_id:
            conf_roots = [
                package / "conf"
                for package in _project_code_package_roots(
                    project_id, root=self.root
                )
            ]
            if path == project_config or any(
                _is_under(path, conf_root) for conf_root in conf_roots
            ):
                return
            raise PromotionError(
                "config target_ref is outside the selected project config root"
            )
        if (
            len(parts) >= 2
            and parts[0] == "configs"
            and parts[1] not in {"local", "projects"}
            and path.suffix.lower() in {".yaml", ".yml"}
        ):
            return
        known_projects = set(project_scope.project_ids())
        if (
            len(parts) >= 4
            and parts[0] == "apps"
            and parts[1] not in known_projects
            and parts[2] == "conf"
        ):
            return
        raise PromotionError(
            "config target_ref is outside the repo config owner surface"
        )

    def _run_owner_readback(
        self,
        target: dict[str, Any],
        project_id: str | None,
    ) -> None:
        readback = target["readback"]
        if readback["kind"] != "manager":
            return
        command = str(readback.get("command") or "")
        if "{project_id}" in command:
            if not project_id:
                raise PromotionError("target owner readback requires project_id")
            command = command.replace("{project_id}", project_id)
        proc = subprocess.run(
            shlex.split(command),
            cwd=self.root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=300,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()[:1000]
            raise PromotionError(
                f"target owner readback failed (exit={proc.returncode}): {detail}"
            )

    def _readback_delegated(
        self,
        document: CandidateDocument,
        *,
        project_id: str | None,
        target_ref: str | None,
        validation_ref: str | None,
    ) -> tuple[str, str]:
        if not target_ref or not validation_ref:
            raise PromotionError(
                "delegated promotion complete requires target_ref and validation_ref"
            )
        self._validate_delegated_path(
            document,
            project_id=project_id,
            target_ref=target_ref,
        )
        validation_path = _portable_path(validation_ref, root=self.root)
        if not validation_path.exists():
            raise PromotionError(
                f"promotion validation_ref does not exist: {validation_ref}"
            )
        target = self._target_row(document.frontmatter.target.type)
        self.readback_runner(target, project_id)
        return target_ref, validation_ref

    def _resolve_evidence(
        self,
        document: CandidateDocument,
        *,
        decision: str,
        target_ref: str | None,
        validate_canonical: bool = True,
    ) -> Any:
        task_evidence = self._validate_evidence_anchors(
            document,
            validate_canonical=validate_canonical,
        )
        return self.tasks.resolve_learning_many(
            evidence=[
                {
                    "task_id": evidence.ref,
                    "fingerprint": evidence.fingerprint,
                }
                for evidence in task_evidence
            ],
            candidate_id=document.frontmatter.candidate_id,
            status=decision,
            target_ref=target_ref,
        )

    def _validate_evidence_anchors(
        self,
        document: CandidateDocument,
        *,
        validate_canonical: bool = True,
    ) -> list[Any]:
        task_evidence = []
        for evidence in document.frontmatter.evidence:
            if TASK_ID_RE.fullmatch(evidence.ref):
                self.tasks.check_learning_writable(evidence.ref)
                task_evidence.append(evidence)
                continue
            if evidence.ref.startswith("task-"):
                raise PromotionError(
                    f"invalid canonical TaskRecord ref: {evidence.ref}"
                )
            if (
                evidence.signal not in MANUAL_SIGNAL_TYPES
                or evidence.quality != "user_confirmed"
            ):
                raise PromotionError(
                    "non-TaskRecord evidence is allowed only for explicit manual "
                    "candidate signals with quality=user_confirmed"
                )
        if not task_evidence:
            raise PromotionError(
                "candidate has no canonical TaskRecord anchor; "
                "finalize the learning task first"
            )
        if validate_canonical:
            try:
                validate_canonical_task_evidence(
                    task_evidence,
                    self.tasks.iter_tasks(days=None),
                    root=self.root,
                )
            except LearningEvidenceError as exc:
                raise PromotionError(str(exc)) from exc
        return task_evidence

    @staticmethod
    def _aggregate_target_ref(children: list[dict[str, Any]]) -> str:
        if len(children) == 1:
            return str(children[0]["target_ref"])
        refs = "|".join(
            f"{child['project_id']}={child['target_ref']}"
            for child in sorted(children, key=lambda item: str(item["project_id"]))
        )
        return f"multi_project:{refs}"

    def complete(
        self,
        value: str | Path,
        *,
        project_id: str | None = None,
        target_ref: str | None = None,
        validation_ref: str | None = None,
    ) -> dict[str, Any]:
        document = self.candidates.show(value)
        plan = self.plan(value)
        if plan["status"] != "ready":
            raise PromotionError("candidate must be approved before promotion complete")
        self._validate_evidence_anchors(document)
        scope = document.frontmatter.scope
        multi_children = scope.kind == "multi_project" and len(plan["children"]) > 1
        if multi_children:
            if not project_id or project_id not in scope.project_ids:
                raise PromotionError(
                    "multi_project promotion complete requires one candidate project_id"
                )
        elif project_id and project_id not in scope.project_ids:
            raise PromotionError("promotion project_id conflicts with candidate scope")
        selected_project = (
            project_id
            if multi_children
            else scope.project_ids[0]
            if scope.kind == "project"
            else None
        )
        selected_child = (
            next(
                (
                    child
                    for child in plan["children"]
                    if child.get("project_id") == selected_project
                ),
                None,
            )
            if multi_children
            else None
        )
        child_already_validated = bool(
            selected_child and selected_child.get("status") == "validated"
        )
        direct_apply: _DirectApply | None = None
        try:
            if child_already_validated:
                actual_target_ref = str(selected_child.get("target_ref") or "")
                actual_validation_ref = str(
                    selected_child.get("validation_ref") or ""
                )
                if not actual_target_ref or not actual_validation_ref:
                    raise PromotionError(
                        "validated promotion child is missing readback refs"
                    )
            elif document.frontmatter.target.type in DIRECT_TARGETS:
                direct_apply = self._apply_self(
                    document,
                    project_id=selected_project,
                    requested_target_ref=target_ref,
                )
                actual_target_ref = direct_apply.target_ref
                actual_validation_ref = direct_apply.validation_ref
            else:
                actual_target_ref, actual_validation_ref = self._readback_delegated(
                    document,
                    project_id=selected_project,
                    target_ref=target_ref,
                    validation_ref=validation_ref,
                )

            if multi_children:
                if child_already_validated:
                    all_validated = all(
                        child.get("status") == "validated"
                        for child in plan["children"]
                    )
                else:
                    child_result = self.candidates.mark_promotion_child(
                        value,
                        project_id=selected_project or "",
                        expected_project_ids=scope.project_ids,
                        target_ref=actual_target_ref,
                        validation_ref=actual_validation_ref,
                        trigger="promotion",
                        allow_dirty=True,
                    )
                    all_validated = bool(child_result["all_validated"])
                    # The persisted validated child is the recovery receipt. Keep a
                    # direct target in place if final resolution must be retried.
                    direct_apply = None
                if not all_validated:
                    return {
                        "schema_version": 1,
                        "status": "partial",
                        "candidate_id": document.frontmatter.candidate_id,
                        "project_id": selected_project,
                        "target_ref": actual_target_ref,
                        "validation_ref": actual_validation_ref,
                        "candidate_retained": True,
                        "errors": [],
                    }
                current = self.candidates.show(value)
                children = [
                    child.model_dump(mode="json")
                    for child in current.frontmatter.promotion.children
                ]
                final_target_ref = self._aggregate_target_ref(children)
                return self.candidates.resolve(
                    value,
                    decision="promoted",
                    allow_dirty=True,
                    trigger="promotion",
                    resolution_writer=lambda candidate, decision: self._resolve_evidence(
                        candidate,
                        decision=decision,
                        target_ref=final_target_ref,
                    ),
                )

            final_target_ref = actual_target_ref
            return self.candidates.resolve(
                value,
                decision="promoted",
                allow_dirty=True,
                trigger="promotion",
                resolution_writer=lambda candidate, decision: self._resolve_evidence(
                    candidate,
                    decision=decision,
                    target_ref=final_target_ref,
                ),
            )
        except Exception as exc:
            if direct_apply is not None:
                self._rollback_self(direct_apply, cause=exc)
            raise

    def reject(self, value: str | Path) -> dict[str, Any]:
        return self.candidates.resolve(
            value,
            decision="rejected",
            trigger="promotion",
            resolution_writer=lambda candidate, decision: self._resolve_evidence(
                candidate,
                decision=decision,
                target_ref=None,
                validate_canonical=False,
            ),
        )
