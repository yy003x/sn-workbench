#!/usr/bin/env python3
"""Current learning candidate lifecycle tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from apps.agent.learning_candidates import (
    CandidateError,
    CandidateScope,
    CandidateStore,
    parse_candidate,
)


NOW = datetime(2026, 7, 27, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def evidence(ref: str, suffix: str, signal: str = "repeated_friction") -> dict[str, str]:
    return {
        "ref": ref,
        "fingerprint": f"sha256:{suffix * 64}",
        "signal": signal,
        "quality": "native_validated",
    }


class CandidateStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.candidates = root / "documents" / "learning"
        self.store = CandidateStore(
            self.candidates,
            lock_path=root / "runs" / ".learning.lock",
            repository_root=root,
            check_git_dirty=False,
            use_run_journal=False,
        )
        self.scope = CandidateScope(kind="repo", project_ids=[])

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _upsert(self, *, evidence_rows: list[dict[str, str]], target: str = "rule"):
        return self.store.upsert(
            topic="routing-confidence-gate",
            scope=self.scope,
            target_type=target,
            signal_types=["repeated_friction"],
            evidence=evidence_rows,
            problem="路由置信门重复失效。",
            transferable="以本地 confidence gate 复核模型建议。",
            non_transferable="单次会话措辞。",
            blast_radius="Workbench 路由控制面。",
            validation="路由单测与回归集通过。",
            now=NOW,
        )

    def test_exact_topic_upsert_merges_fingerprints_and_increments_revision(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])
        updated = self._upsert(
            evidence_rows=[
                evidence("task-one", "a"),
                evidence("task-two", "b"),
            ]
        )

        self.assertEqual(created["status"], "created")
        self.assertEqual(updated["status"], "updated")
        document = parse_candidate(self.store.resolve_path(updated["path"]))
        self.assertEqual(document.frontmatter.revision, 2)
        self.assertEqual(len(document.frontmatter.evidence), 2)
        self.assertEqual(len(self.store.list()), 1)

    def test_target_conflict_does_not_merge(self) -> None:
        self._upsert(evidence_rows=[evidence("task-one", "a")])

        result = self._upsert(
            evidence_rows=[evidence("task-two", "b")],
            target="insight",
        )

        self.assertEqual(result["status"], "created")
        self.assertEqual(len(self.store.list()), 2)

    def test_filename_is_deterministic_and_reverse_checked(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])
        path = self.store.resolve_path(created["path"])
        moved = path.with_name("candidate.repo.rule.wrong.md")
        path.rename(moved)

        with self.assertRaisesRegex(CandidateError, "filename does not match"):
            parse_candidate(moved)

    def test_candidate_id_resolves_to_the_canonical_path(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])

        path = self.store.resolve_path(created["candidate_id"])

        self.assertEqual(path, self.store.resolve_path(created["path"]))

    def test_project_and_knowledge_scope_are_enforced(self) -> None:
        with self.assertRaisesRegex(CandidateError, "does not support scope repo"):
            self.store.upsert(
                topic="knowledge-method",
                scope=self.scope,
                target_type="knowledge",
                signal_types=["stable_method"],
                evidence=[evidence("task-one", "a", "stable_method")],
                problem="问题",
                transferable="方法",
                non_transferable="边界",
                blast_radius="范围",
                validation="验证",
                now=NOW,
            )

    def test_approve_requires_exact_scope(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])

        with self.assertRaisesRegex(CandidateError, "exactly match"):
            self.store.approve(
                created["path"],
                approved_scope={"kind": "project", "project_ids": ["baigong"]},
                now=NOW,
            )
        result = self.store.approve(
            created["path"],
            approved_scope={"kind": "repo", "project_ids": []},
            now=NOW,
        )
        self.assertEqual(result["status"], "approved")

    def test_approve_records_explicit_auto_apply_gate(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])

        self.store.approve(
            created["path"],
            approved_scope=self.scope,
            auto_apply=True,
            now=NOW,
        )

        document = self.store.show(created["path"])
        self.assertTrue(document.frontmatter.confirmation.auto_apply)
        self.assertIn("- 自动执行：true", document.sections["晋升目标"])

    def test_promoted_resolution_requires_approval_and_calls_owner_first(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])
        calls: list[str] = []

        with self.assertRaisesRegex(CandidateError, "approved"):
            self.store.resolve(
                created["path"],
                decision="promoted",
                resolution_writer=lambda _document, decision: calls.append(decision),
            )
        self.assertEqual(calls, [])
        self.store.approve(
            created["path"],
            approved_scope=self.scope,
            now=NOW,
        )
        result = self.store.resolve(
            created["path"],
            decision="promoted",
            resolution_writer=lambda _document, decision: calls.append(decision),
        )
        self.assertEqual(calls, ["promoted"])
        self.assertEqual(result["status"], "promoted")
        self.assertFalse(self.store.resolve_path(created["path"]).exists())

    def test_resolution_writer_failure_preserves_candidate(self) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])

        def fail(_document, _decision):
            raise RuntimeError("owner failed")

        with self.assertRaisesRegex(RuntimeError, "owner failed"):
            self.store.resolve(
                created["path"],
                decision="rejected",
                resolution_writer=fail,
            )
        self.assertTrue(self.store.resolve_path(created["path"]).exists())

    def test_link_writer_failure_removes_new_candidate(self) -> None:
        def fail(_document):
            raise OSError("TaskRecord link batch failed")

        with self.assertRaisesRegex(OSError, "TaskRecord link batch failed"):
            self.store.upsert(
                topic="candidate-link-atomicity",
                scope=self.scope,
                target_type="rule",
                signal_types=["repeated_friction"],
                evidence=[evidence("task-one", "a")],
                problem="候选不能先于 TaskRecord link 单独落盘。",
                transferable="候选写入与 owner link 共同补偿。",
                non_transferable="测试注入失败。",
                blast_radius="Workbench 学习控制面。",
                validation="link 失败后候选不存在。",
                now=NOW,
                link_writer=fail,
            )

        self.assertEqual(self.store.list(), [])

    def test_candidate_delete_failure_rolls_back_resolution_transaction(
        self,
    ) -> None:
        created = self._upsert(evidence_rows=[evidence("task-one", "a")])
        transaction = mock.Mock()
        path = self.store.resolve_path(created["path"])

        with (
            mock.patch.object(
                Path,
                "unlink",
                side_effect=OSError("candidate delete failed"),
            ),
            self.assertRaisesRegex(OSError, "candidate delete failed"),
        ):
            self.store.resolve(
                created["path"],
                decision="rejected",
                resolution_writer=lambda _document, _decision: transaction,
            )

        transaction.rollback.assert_called_once_with()
        transaction.commit.assert_not_called()
        self.assertTrue(path.exists())

    def test_sensitive_candidate_is_rejected(self) -> None:
        with self.assertRaisesRegex(CandidateError, "sensitive"):
            self.store.upsert(
                topic="unsafe",
                scope=self.scope,
                target_type="rule",
                signal_types=["explicit_request"],
                evidence=[evidence("task-one", "a", "explicit_request")],
                problem="token=abcdefghijklmnopqrstuvwxyz123456",
                transferable="方法",
                non_transferable="边界",
                blast_radius="范围",
                validation="验证",
                now=NOW,
            )

    def test_legacy_candidate_requires_explicit_migration(self) -> None:
        self.candidates.mkdir(parents=True)
        path = self.candidates / "candidate.legacy.md"
        path.write_text("## 问题\n\n旧格式\n", encoding="utf-8")

        payload = self.store.check()

        self.assertFalse(payload["ok"])
        self.assertIn("explicit migrate", payload["errors"][0])

    def test_path_escape_is_rejected(self) -> None:
        outside = Path(self.temp.name).parent / "candidate.repo.rule.outside.md"
        with self.assertRaisesRegex(CandidateError, "escapes"):
            self.store.resolve_path(outside)

    def test_preexisting_git_dirty_candidate_blocks_upsert(self) -> None:
        repository = Path(self.temp.name) / "git-repository"
        subprocess.run(
            ["git", "init", "-q", repository],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        store = CandidateStore(
            repository / "documents" / "learning",
            lock_path=repository / "runs" / ".learning.lock",
            repository_root=repository,
            check_git_dirty=True,
            use_run_journal=False,
        )
        kwargs = {
            "topic": "dirty-gate",
            "scope": self.scope,
            "target_type": "rule",
            "signal_types": ["repeated_friction"],
            "evidence": [evidence("task-one", "a")],
            "problem": "问题",
            "transferable": "方法",
            "non_transferable": "边界",
            "blast_radius": "范围",
            "validation": "验证",
            "now": NOW,
        }
        created = store.upsert(**kwargs)
        subprocess.run(
            ["git", "add", created["path"]],
            cwd=repository,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Workbench Test",
                "-c",
                "user.email=workbench@example.invalid",
                "commit",
                "-qm",
                "candidate baseline",
            ],
            cwd=repository,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        candidate_path = store.resolve_path(created["path"])
        candidate_path.write_text(
            candidate_path.read_text(encoding="utf-8") + "\n",
            encoding="utf-8",
        )
        kwargs["evidence"] = [
            evidence("task-one", "a"),
            evidence("task-two", "b"),
        ]

        with self.assertRaisesRegex(CandidateError, "pre-existing uncommitted"):
            store.upsert(**kwargs)


if __name__ == "__main__":
    unittest.main()
