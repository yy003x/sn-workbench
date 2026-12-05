#!/usr/bin/env python3
"""sn-learning promotion orchestration and resolution tests."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from apps.agent import learning_promotion
from apps.agent.finalize import TaskHistoryStore
from apps.agent.learning_candidates import CandidateScope, CandidateStore
from apps.agent.learning_evidence import canonical_task_evidence_index
from apps.agent.learning_promotion import PromotionError, PromotionManager
from apps.workspace import config_store, project_scope


STEP = {
    "skill": "sn-learning",
    "why": "复盘已确认学习证据",
    "what": "生成学习候选",
    "how": "执行本地 gate 并回读结果",
    "status": "completed",
    "result": "候选可进入确认流程",
}


class LearningPromotionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        for project_id in ("baigong", "analysis", "books"):
            self._write_target(f"configs/projects/{project_id}.yaml", f"title: {project_id}\ndomain: test\n")
        self._write_target(
            "configs/skills.yaml",
            """schema_version: 4
skills:
  wb-test-public:
    enabled: true
    structure: {scope: public, dependencies: []}
  sn-test-workbench:
    enabled: true
    structure: {scope: workbench, dependencies: []}
  lark-test:
    enabled: true
    structure: {scope: project, project: baigong, dependencies: []}
    projects: [baigong]
  book-test:
    enabled: true
    structure: {scope: project, project: books, dependencies: []}
    projects: [books]
""",
        )
        self.tasks = TaskHistoryStore(self.root / "history" / "tasks")
        self.candidates = CandidateStore(
            self.root / "documents" / "learning",
            lock_path=self.root / "runs" / ".learning.lock",
            repository_root=self.root,
            check_git_dirty=False,
            use_run_journal=False,
        )
        self.task_id = self._record_task()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _record_task(self) -> str:
        write = self.tasks.record(
            project_id="global",
            title="复盘 Workbench 学习闭环",
            goal="验证候选晋升和 resolution 写回",
            original_inputs=["按已确认的学习候选执行晋升"],
            steps=[STEP],
            assessment="partial",
            assessment_summary="候选仍需完成晋升闭环",
            result_summary="产生待晋升的学习候选",
            validations=["candidate structure: passed"],
            feedback_mode="request",
            feedback_reason="晋升完成前仍需用户确认",
        )
        return write.payload["task_id"]

    def _task_evidence(
        self,
        signal: str,
        *,
        task_id: str | None = None,
    ) -> dict[str, str]:
        actual_task_id = task_id or self.task_id
        index = canonical_task_evidence_index(
            self.tasks.iter_tasks(days=None),
            root=self.root,
        )
        matches = sorted(
            (
                row
                for row in index.values()
                if row["ref"] == actual_task_id and row["signal"] == signal
            ),
            key=lambda row: str(row["canonical_ref"]),
        )
        self.assertTrue(
            matches,
            f"missing canonical {signal} evidence for {actual_task_id}",
        )
        return {
            "ref": str(matches[0]["ref"]),
            "fingerprint": str(matches[0]["fingerprint"]),
            "signal": str(matches[0]["signal"]),
            "quality": str(matches[0]["quality"]),
        }

    def _config(self) -> dict[str, object]:
        return {
            "paths": {
                "repo_memory_root": "memory",
                "repo_insight_root": "documents/insights",
                "projects": {
                    "baigong": {
                        "memory_root": "baigong/memory",
                        "insight_root": "baigong/documents/insights",
                    },
                    "books": {
                        "memory_root": "books/memory",
                        "insight_root": "books/documents/insights",
                    },
                },
            },
            "targets": [
                {
                    "target_type": "memory",
                    "owner_kind": "manager",
                    "owner_id": "sn-memory",
                    "supported_scopes": ["repo", "project"],
                    "readback": {"kind": "manager", "command": "unused"},
                },
                {
                    "target_type": "insight",
                    "owner_kind": "self",
                    "owner_id": "sn-learning",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "manager"},
                },
                {
                    "target_type": "rule",
                    "owner_kind": "manager",
                    "owner_id": "sn-rules",
                    "supported_scopes": ["repo", "project"],
                    "readback": {"kind": "manager", "command": "unused"},
                },
                {
                    "target_type": "skill",
                    "owner_kind": "skill",
                    "owner_id": "sn-create-skill",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "skill_validation"},
                },
                {
                    "target_type": "template",
                    "owner_kind": "skill",
                    "owner_id": "sn-create-skill",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "skill_validation"},
                },
                {
                    "target_type": "script",
                    "owner_kind": "skill",
                    "owner_id": "wb-work",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "skill_validation"},
                },
                {
                    "target_type": "code",
                    "owner_kind": "skill",
                    "owner_id": "wb-work",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "skill_validation"},
                },
                {
                    "target_type": "config",
                    "owner_kind": "skill",
                    "owner_id": "wb-work",
                    "supported_scopes": ["repo", "project", "multi_project"],
                    "readback": {"kind": "skill_validation"},
                },
                {
                    "target_type": "knowledge",
                    "owner_kind": "manager",
                    "owner_id": "knowledge",
                    "supported_scopes": ["project"],
                    "readback": {"kind": "manager", "command": "unused"},
                },
            ],
        }

    def _candidate(
        self,
        *,
        target: str = "insight",
        scope: CandidateScope | None = None,
        evidence_ref: str | None = None,
        signal: str = "repeated_friction",
    ) -> dict[str, object]:
        actual_scope = scope or CandidateScope(kind="repo", project_ids=[])
        actual_ref = evidence_ref or self.task_id
        if actual_ref.startswith("task-") and signal == "stable_preference":
            evidence_rows = [
                {
                    "ref": "current_request",
                    "fingerprint": "sha256:" + "a" * 64,
                    "signal": "stable_preference",
                    "quality": "user_confirmed",
                },
                self._task_evidence("explicit_request", task_id=actual_ref),
            ]
        else:
            evidence_rows = [
                self._task_evidence(signal, task_id=actual_ref)
                if actual_ref.startswith("task-")
                else {
                    "ref": actual_ref,
                    "fingerprint": "sha256:" + "a" * 64,
                    "signal": signal,
                    "quality": "user_confirmed",
                }
            ]
        result = self.candidates.upsert(
            topic="promotion-control-plane",
            scope=actual_scope,
            target_type=target,
            signal_types=[signal],
            evidence=evidence_rows,
            problem="同类证据缺少可恢复的晋升闭环。",
            transferable="用 owner apply、readback 和 resolution 完成闭环。",
            non_transferable="单次模型措辞与原始会话。",
            blast_radius="Workbench 学习控制面。",
            validation="目标资产存在且 TaskRecord resolution 可回读。",
        )
        if actual_ref.startswith("task-"):
            self.tasks.link_learning(
                task_id=actual_ref,
                candidate_id=str(result["candidate_id"]),
            )
        return result

    def _manager(self, *, readback_runner=None) -> PromotionManager:
        return PromotionManager(
            candidate_store=self.candidates,
            task_store=self.tasks,
            root=self.root,
            readback_runner=readback_runner,
            check_git_dirty=False,
            use_run_journal=False,
        )

    def _approve(
        self,
        candidate: dict[str, object],
        scope: CandidateScope,
    ) -> None:
        self.candidates.approve(
            str(candidate["candidate_id"]),
            approved_scope=scope,
        )

    def _write_target(self, relative: str, text: str = "current\n") -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _use_project_registry(self) -> None:
        config = self._write_target(
            "apps/workspace/conf/workspace.yaml",
            "layout:\n  project_code_packages:\n    - path: baigong/apps/lark_runtime\n",
        )
        self.enterContext(mock.patch.object(project_scope, "ROOT", self.root))
        self.enterContext(mock.patch.object(project_scope, "PROJECTS_CONFIG", self.root / "configs/projects"))
        self.enterContext(mock.patch.object(learning_promotion, "WB_ROOT", self.root))
        self.enterContext(mock.patch.dict(config_store.MACHINE_CONFIG_ROOTS, {"workspace": config}))

    def _delegated_document(
        self,
        *,
        target: str,
        scope: CandidateScope,
    ):
        candidate = self._candidate(target=target, scope=scope)
        return self.candidates.show(str(candidate["candidate_id"]))

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_direct_insight_requires_approval_then_resolves_task(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(scope=scope)
        manager = self._manager()

        with self.assertRaisesRegex(PromotionError, "approved"):
            manager.complete(str(candidate["candidate_id"]))
        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )

        self._approve(candidate, scope)
        result = manager.complete(str(candidate["candidate_id"]))

        self.assertEqual(result["status"], "promoted")
        self.assertEqual(self.candidates.list(), [])
        insights = list((self.root / "documents" / "insights").glob("*.md"))
        self.assertEqual(len(insights), 1)
        resolution = self.tasks.list_learning_resolutions()["resolutions"][0]
        self.assertEqual(resolution["status"], "promoted")
        self.assertEqual(
            resolution["target_ref"], insights[0].relative_to(self.root).as_posix()
        )
        self.assertEqual(
            self.tasks.show(self.task_id)["learning_signal"]["candidate_refs"],
            [],
        )

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_direct_insight_rolls_back_new_target_when_resolution_fails(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(scope=scope)
        self._approve(candidate, scope)
        manager = self._manager()

        with (
            mock.patch.object(
                self.tasks,
                "resolve_learning_many",
                side_effect=OSError("resolution failed"),
            ),
            self.assertRaisesRegex(OSError, "resolution failed"),
        ):
            manager.complete(str(candidate["candidate_id"]))

        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertEqual(
            list((self.root / "documents" / "insights").glob("*.md")),
            [],
        )
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_memory_requires_delegated_owner_receipt_without_touching_target(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(
            target="memory",
            scope=scope,
            signal="stable_preference",
        )
        self._approve(candidate, scope)
        target = self.root / "memory" / "preferences.md"
        target.parent.mkdir(parents=True)
        original = "# Existing preferences\n\n- keep this\n"
        target.write_text(original, encoding="utf-8")
        manager = self._manager()

        with self.assertRaisesRegex(
            PromotionError, "delegated promotion complete requires"
        ):
            manager.complete(str(candidate["candidate_id"]))

        self.assertEqual(target.read_text(encoding="utf-8"), original)
        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_delegated_rule_requires_target_validation_and_owner_readback(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(target="rule", scope=scope)
        self._approve(candidate, scope)
        target = self.root / "rules" / "learning.md"
        target.parent.mkdir(parents=True)
        target.write_text("# learning\n", encoding="utf-8")
        validation = self.root / "validation" / "rules.txt"
        validation.parent.mkdir(parents=True)
        validation.write_text("passed\n", encoding="utf-8")
        readbacks: list[tuple[str, str | None]] = []
        manager = self._manager(
            readback_runner=lambda row, project: readbacks.append(
                (row["owner_id"], project)
            )
        )

        result = manager.complete(
            str(candidate["candidate_id"]),
            target_ref="rules/learning.md",
            validation_ref="validation/rules.txt",
        )

        self.assertEqual(result["status"], "promoted")
        self.assertEqual(readbacks, [("sn-rules", None)])
        self.assertEqual(
            self.tasks.list_learning_resolutions()["resolutions"][0]["target_ref"],
            "rules/learning.md",
        )

    def test_delegated_paths_accept_only_the_selected_owner_surfaces(self) -> None:
        self._use_project_registry()
        repo_scope = CandidateScope(kind="repo", project_ids=[])
        baigong_scope = CandidateScope(
            kind="project",
            project_ids=["baigong"],
        )
        self._write_target("skills/public/wb-test-public/SKILL.md", "# wb-test-public\n")
        self._write_target(
            "skills/public/wb-test-public/references/contract.md",
            "# contract\n",
        )
        self._write_target(
            "skills/internal/sn-test-workbench/SKILL.md",
            "# sn-test-workbench\n",
        )
        self._write_target(
            "skills/internal/sn-test-workbench/references/contract.md",
            "# contract\n",
        )
        self._write_target(
            "baigong/skills/lark-test/SKILL.md",
            "# lark-test\n",
        )
        self._write_target(
            "baigong/skills/lark-test/templates/report.md",
            "# report\n",
        )
        cases = [
            ("rule", baigong_scope, "baigong", "baigong/rules/learning.md"),
            (
                "skill",
                repo_scope,
                None,
                "skills/public/wb-test-public/references/contract.md",
            ),
            (
                "skill",
                repo_scope,
                None,
                "skills/internal/sn-test-workbench/references/contract.md",
            ),
            (
                "template",
                baigong_scope,
                "baigong",
                "baigong/skills/lark-test/templates/report.md",
            ),
            ("script", repo_scope, None, "scripts/learning-tool"),
            (
                "code",
                baigong_scope,
                "baigong",
                "baigong/apps/lark_runtime/learning.py",
            ),
            (
                "config",
                baigong_scope,
                "baigong",
                "configs/projects/baigong.yaml",
            ),
        ]
        for _target, _scope, _project, target_ref in cases:
            if not (self.root / target_ref).exists():
                self._write_target(target_ref)

        manager = self._manager()
        for target, scope, project_id, target_ref in cases:
            with self.subTest(target=target, target_ref=target_ref):
                document = self._delegated_document(
                    target=target,
                    scope=scope,
                )
                resolved = manager._validate_delegated_path(
                    document,
                    project_id=project_id,
                    target_ref=target_ref,
                )
                self.assertEqual(resolved, (self.root / target_ref).resolve())

    def test_project_delegated_target_cannot_borrow_another_project(self) -> None:
        self._use_project_registry()
        scope = CandidateScope(kind="project", project_ids=["baigong"])
        self._write_target("skills/public/wb-test-public/SKILL.md", "# wb-test-public\n")
        self._write_target("books/skills/book-test/SKILL.md", "# book-test\n")
        self._write_target(
            "books/skills/book-test/templates/report.md",
            "# report\n",
        )
        cases = [
            ("rule", "books/AGENTS.md"),
            ("skill", "skills/public/wb-test-public/SKILL.md"),
            ("skill", "books/skills/book-test/SKILL.md"),
            (
                "template",
                "books/skills/book-test/templates/report.md",
            ),
            ("script", "analysis/apps/stock/cmd/learning-tool"),
            ("code", "analysis/apps/stock/internal/learning.go"),
            ("config", "configs/projects/books.yaml"),
            ("knowledge", "books/knowledge/foreign.md"),
        ]
        for _target, target_ref in cases:
            if not (self.root / target_ref).exists():
                self._write_target(target_ref)

        manager = self._manager()
        for target, target_ref in cases:
            with self.subTest(target=target, target_ref=target_ref):
                document = self._delegated_document(
                    target=target,
                    scope=scope,
                )
                with self.assertRaisesRegex(PromotionError, "selected"):
                    manager._validate_delegated_path(
                        document,
                        project_id="baigong",
                        target_ref=target_ref,
                    )

    def test_repo_skill_target_cannot_borrow_project_source(self) -> None:
        scope = CandidateScope(kind="repo", project_ids=[])
        self._write_target("baigong/skills/lark-test/SKILL.md", "# lark-test\n")
        document = self._delegated_document(target="skill", scope=scope)

        with self.assertRaisesRegex(PromotionError, "Public or Workbench"):
            self._manager()._validate_delegated_path(
                document,
                project_id=None,
                target_ref="baigong/skills/lark-test/SKILL.md",
            )

    def test_delegated_target_rejects_symlink_escape_and_directory(self) -> None:
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(target="rule", scope=scope)
        self._approve(candidate, scope)
        document = self.candidates.show(str(candidate["candidate_id"]))
        link = self.root / "rules" / "linked.md"
        link.parent.mkdir(parents=True, exist_ok=True)
        self._write_target("validation/rules.txt", "passed\n")
        readback = mock.Mock()
        manager = self._manager(readback_runner=readback)

        with tempfile.TemporaryDirectory() as outside_dir:
            outside = Path(outside_dir) / "outside.md"
            outside.write_text("outside\n", encoding="utf-8")
            link.symlink_to(outside)
            with self.assertRaisesRegex(PromotionError, "symlink"):
                manager.complete(
                    str(candidate["candidate_id"]),
                    target_ref="rules/linked.md",
                    validation_ref="validation/rules.txt",
                )
        readback.assert_not_called()
        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)
        with self.assertRaisesRegex(PromotionError, "regular file"):
            manager._validate_delegated_path(
                document,
                project_id=None,
                target_ref="rules",
            )

    def test_delegated_target_rejects_wrong_owner_file_shape(self) -> None:
        scope = CandidateScope(kind="repo", project_ids=[])
        self._write_target("skills/index.json", "{}\n")
        self._write_target("skills/internal/wb-template/SKILL.md", "# wb-template\n")
        cases = [
            ("rule", "rules/not-a-rule.txt"),
            ("skill", "skills/index.json"),
            ("template", "skills/internal/wb-template/SKILL.md"),
            ("config", "configs/local/learning.yaml"),
        ]
        for _target, target_ref in cases:
            if not (self.root / target_ref).exists():
                self._write_target(target_ref)

        manager = self._manager()
        for target, target_ref in cases:
            with self.subTest(target=target, target_ref=target_ref):
                document = self._delegated_document(
                    target=target,
                    scope=scope,
                )
                with self.assertRaises(PromotionError):
                    manager._validate_delegated_path(
                        document,
                        project_id=None,
                        target_ref=target_ref,
                    )

    def test_project_knowledge_target_requires_matching_fact_owner(self) -> None:
        self._use_project_registry()
        scope = CandidateScope(kind="project", project_ids=["baigong"])
        document = self._delegated_document(target="knowledge", scope=scope)
        target_ref = "baigong/knowledge/learning.md"
        self._write_target(target_ref)
        manager = self._manager()
        owner = {
            "ok": True,
            "matched": {
                "owner_id": "knowledge",
                "project_id": "baigong",
            },
        }

        with mock.patch(
            "apps.agent.learning_promotion.fact_owner.resolve_owner",
            return_value=owner,
        ):
            resolved = manager._validate_delegated_path(
                document,
                project_id="baigong",
                target_ref=target_ref,
            )

        self.assertEqual(resolved, (self.root / target_ref).resolve())

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_owner_readback_failure_preserves_candidate(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(target="rule", scope=scope)
        self._approve(candidate, scope)
        for relative in ("rules/learning.md", "validation/rules.txt"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("current\n", encoding="utf-8")
        manager = self._manager(
            readback_runner=lambda _row, _project: (_ for _ in ()).throw(
                PromotionError("readback failed")
            )
        )

        with self.assertRaisesRegex(PromotionError, "readback failed"):
            manager.complete(
                str(candidate["candidate_id"]),
                target_ref="rules/learning.md",
                validation_ref="validation/rules.txt",
            )

        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_multi_project_children_resume_until_all_are_validated(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(
            kind="multi_project",
            project_ids=["baigong", "books"],
        )
        candidate = self._candidate(scope=scope)
        self._approve(candidate, scope)
        manager = self._manager()

        partial = manager.complete(
            str(candidate["candidate_id"]),
            project_id="baigong",
        )

        self.assertEqual(partial["status"], "partial")
        current = self.candidates.show(str(candidate["candidate_id"]))
        statuses = {
            child.project_id: child.status
            for child in current.frontmatter.promotion.children
        }
        self.assertEqual(statuses, {"baigong": "validated", "books": "pending"})

        complete = manager.complete(
            str(candidate["candidate_id"]),
            project_id="books",
        )

        self.assertEqual(complete["status"], "promoted")
        self.assertEqual(self.candidates.list(), [])
        self.assertEqual(
            len(list(self.root.glob("*/documents/insights/*.md"))),
            2,
        )
        target_ref = self.tasks.list_learning_resolutions()["resolutions"][0][
            "target_ref"
        ]
        self.assertTrue(target_ref.startswith("multi_project:"))
        self.assertIn("baigong=", target_ref)
        self.assertIn("books=", target_ref)

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_validated_multi_project_child_retry_skips_direct_apply(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(
            kind="multi_project",
            project_ids=["baigong", "books"],
        )
        candidate = self._candidate(scope=scope)
        self._approve(candidate, scope)
        manager = self._manager()

        first = manager.complete(
            str(candidate["candidate_id"]),
            project_id="baigong",
        )
        with mock.patch.object(
            manager,
            "_apply_self",
            side_effect=AssertionError("validated child must not be applied again"),
        ) as apply_self:
            retried = manager.complete(
                str(candidate["candidate_id"]),
                project_id="baigong",
            )

        self.assertEqual(first["status"], "partial")
        self.assertEqual(retried["status"], "partial")
        apply_self.assert_not_called()

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_multi_project_resolution_failure_keeps_target_for_resume(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(
            kind="multi_project",
            project_ids=["baigong", "books"],
        )
        candidate = self._candidate(scope=scope)
        self._approve(candidate, scope)
        manager = self._manager()
        manager.complete(str(candidate["candidate_id"]), project_id="baigong")

        with (
            mock.patch.object(
                self.tasks,
                "resolve_learning_many",
                side_effect=OSError("resolution failed"),
            ),
            self.assertRaisesRegex(OSError, "resolution failed"),
        ):
            manager.complete(
                str(candidate["candidate_id"]),
                project_id="books",
            )

        current = self.candidates.show(str(candidate["candidate_id"]))
        self.assertTrue(
            all(child.status == "validated" for child in current.frontmatter.promotion.children)
        )
        self.assertEqual(
            len(list(self.root.glob("*/documents/insights/*.md"))),
            2,
        )
        with mock.patch.object(
            manager,
            "_apply_self",
            side_effect=AssertionError("validated child must not be applied again"),
        ) as apply_self:
            resumed = manager.complete(
                str(candidate["candidate_id"]),
                project_id="books",
            )

        self.assertEqual(resumed["status"], "promoted")
        apply_self.assert_not_called()

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_reject_cleans_candidate_when_canonical_evidence_is_stale(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        evidence = self._task_evidence("repeated_friction")
        evidence["fingerprint"] = "sha256:" + "f" * 64
        candidate = self.candidates.upsert(
            topic="stale-rejection-anchor",
            scope=scope,
            target_type="insight",
            signal_types=["repeated_friction"],
            evidence=[evidence],
            problem="候选证据已不再匹配当前派生。",
            transferable="拒绝仍应清理候选并写回 resolution。",
            non_transferable="失效证据不能用于晋升。",
            blast_radius="Workbench 学习控制面。",
            validation="候选删除且 TaskRecord 可回读 rejected resolution。",
        )
        self.tasks.link_learning(
            task_id=self.task_id,
            candidate_id=str(candidate["candidate_id"]),
        )

        result = self._manager().reject(str(candidate["candidate_id"]))

        self.assertEqual(result["status"], "rejected")
        self.assertEqual(self.candidates.list(), [])
        resolution = self.tasks.list_learning_resolutions()["resolutions"][0]
        self.assertEqual(resolution["status"], "rejected")
        self.assertEqual(resolution["fingerprint"], evidence["fingerprint"])

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_missing_task_anchor_blocks_before_target_write(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(
            scope=scope,
            evidence_ref="current_request",
            signal="explicit_request",
        )
        self._approve(candidate, scope)
        manager = self._manager()

        with self.assertRaisesRegex(PromotionError, "TaskRecord anchor"):
            manager.complete(str(candidate["candidate_id"]))

        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertFalse((self.root / "documents" / "insights").exists())

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_manual_evidence_can_promote_after_task_anchor_is_added(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self.candidates.upsert(
            topic="manual-anchor",
            scope=scope,
            target_type="insight",
            signal_types=["explicit_request"],
            evidence=[
                {
                    "ref": "current_request",
                    "fingerprint": "sha256:" + "b" * 64,
                    "signal": "explicit_request",
                    "quality": "user_confirmed",
                },
                self._task_evidence("explicit_request"),
            ],
            problem="人工候选需要补齐 TaskRecord anchor。",
            transferable="保留人工请求并以 TaskRecord 完成 resolution。",
            non_transferable="单次措辞。",
            blast_radius="Workbench 学习控制面。",
            validation="只向 canonical TaskRecord 写 resolution。",
        )
        self.tasks.link_learning(
            task_id=self.task_id,
            candidate_id=str(candidate["candidate_id"]),
        )
        self._approve(candidate, scope)

        result = self._manager().complete(str(candidate["candidate_id"]))

        self.assertEqual(result["status"], "promoted")
        resolutions = self.tasks.list_learning_resolutions()["resolutions"]
        self.assertEqual(len(resolutions), 1)
        self.assertEqual(resolutions[0]["task_id"], self.task_id)
        self.assertEqual(
            resolutions[0]["fingerprint"],
            self._task_evidence("explicit_request")["fingerprint"],
        )

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_unrelated_task_fingerprint_is_rejected_before_target_write(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        other_task_id = self._record_task()
        unrelated = self._task_evidence(
            "explicit_request",
            task_id=other_task_id,
        )
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self.candidates.upsert(
            topic="unrelated-task-fingerprint",
            scope=scope,
            target_type="insight",
            signal_types=["explicit_request"],
            evidence=[
                {
                    **unrelated,
                    "ref": self.task_id,
                }
            ],
            problem="合法 fingerprint 被错误挂到另一个 TaskRecord。",
            transferable="晋升前重算并核对完整 evidence tuple。",
            non_transferable="测试中的 TaskRecord id。",
            blast_radius="Workbench 学习控制面。",
            validation="错误关联必须在目标写入前被拒绝。",
        )
        self.tasks.link_learning(
            task_id=self.task_id,
            candidate_id=str(candidate["candidate_id"]),
        )
        self._approve(candidate, scope)

        with self.assertRaisesRegex(PromotionError, "canonical derivation"):
            self._manager().complete(str(candidate["candidate_id"]))

        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertFalse((self.root / "documents" / "insights").exists())
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_second_task_resolution_failure_rolls_back_target_and_task_records(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        second_task_id = self._record_task()
        task_ids = sorted([self.task_id, second_task_id])
        evidence_rows = [
            self._task_evidence("repeated_friction", task_id=task_id)
            for task_id in task_ids
        ]
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self.candidates.upsert(
            topic="multi-task-resolution-atomicity",
            scope=scope,
            target_type="insight",
            signal_types=["repeated_friction"],
            evidence=evidence_rows,
            problem="多 TaskRecord resolution 不能留下半写状态。",
            transferable="批量预校验、快照和失败补偿。",
            non_transferable="测试注入的第二次写失败。",
            blast_radius="Workbench 学习控制面。",
            validation="两个 TaskRecord 和目标资产必须一起回滚。",
        )
        linked = self.tasks.link_learning_many(
            task_ids=task_ids,
            candidate_id=str(candidate["candidate_id"]),
        )
        linked.commit()
        self._approve(candidate, scope)
        before = {
            task_id: self.tasks.show(task_id)
            for task_id in task_ids
        }
        real_atomic_write = self.tasks._atomic_write
        calls = 0

        def fail_second_write(path: Path, payload: dict[str, object]) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("second TaskRecord write failed")
            real_atomic_write(path, payload)

        with (
            mock.patch.object(
                self.tasks,
                "_atomic_write",
                side_effect=fail_second_write,
            ),
            self.assertRaisesRegex(OSError, "second TaskRecord write failed"),
        ):
            self._manager().complete(str(candidate["candidate_id"]))

        self.assertTrue(
            self.candidates.resolve_path(str(candidate["candidate_id"])).exists()
        )
        self.assertFalse((self.root / "documents" / "insights").exists())
        self.assertEqual(self.tasks.list_learning_resolutions()["resolution_count"], 0)
        for task_id in task_ids:
            self.assertEqual(self.tasks.show(task_id), before[task_id])

    @mock.patch("apps.agent.learning_promotion.effective_config")
    def test_memory_owner_receipt_resolves_candidate(
        self,
        effective: mock.Mock,
    ) -> None:
        effective.return_value = self._config()
        scope = CandidateScope(kind="repo", project_ids=[])
        candidate = self._candidate(
            target="memory",
            scope=scope,
            signal="stable_preference",
        )
        self._approve(candidate, scope)

        target = self._write_target(
            "memory/preferences.md",
            "# Preferences\n\n<!-- sn-memory:test:start -->\ncurrent\n<!-- sn-memory:test:end -->\n",
        )
        result = self._manager(readback_runner=lambda *_: None).complete(
            str(candidate["candidate_id"]),
            target_ref=target.relative_to(self.root).as_posix(),
            validation_ref=target.relative_to(self.root).as_posix(),
        )

        self.assertEqual(result["status"], "promoted")
        memory = (self.root / "memory" / "preferences.md").read_text(encoding="utf-8")
        self.assertIn("sn-memory:test:start", memory)


if __name__ == "__main__":
    unittest.main()
