from __future__ import annotations

from datetime import datetime
from pathlib import Path
import json
import tempfile
import unittest
from zoneinfo import ZoneInfo

from apps.agent.learning_store import LearningCandidateStore, LearningStoreError


NOW = datetime(2026, 9, 5, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def evidence(suffix: str, independence: str) -> dict:
    return {
        "ref": f"history/tasks/{independence}.json",
        "fingerprint": "sha256:" + suffix * 64,
        "independence_key": independence,
        "signal": "repeated_friction",
        "source": "task_record",
        "maturity": "corroborated",
        "current": True,
        "claim": "same failure recurred",
    }


def proposal() -> dict:
    return {
        "problem": "owner readback is missing",
        "desired_behavior": "owner receipt and readback always match",
        "change_outline": ["Bind preview before apply."],
        "constraints": ["Keep scope exact."],
        "exclusions": ["Do not retain transcripts."],
        "acceptance_cases": [
            {"case_id": "positive", "kind": "positive", "objective": "valid request", "oracle": "applied and read back"},
            {"case_id": "boundary", "kind": "boundary", "objective": "wrong scope", "oracle": "rejected before write"},
            {"case_id": "regression", "kind": "regression", "objective": "existing behavior", "oracle": "still passes"},
        ],
        "recovery_expectations": ["Unknown writes require readback before retry."],
    }


class LearningCandidateStoreTest(unittest.TestCase):
    def test_historical_owner_is_interpreted_only_after_original_digest_validation(self) -> None:
        from apps.workspace.skill_identity import canonical_skill_id
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])
        candidate = created["candidate"]
        candidate["safety"]["required_owner"] = "wb-rules"
        candidate["candidate_digest"] = self.store._contract.candidate_digest(candidate)
        path = self.store.resolve_path(candidate["candidate_id"])
        path.write_text(json.dumps(candidate))
        original = path.read_bytes()
        readback = self.store.show(candidate["candidate_id"])
        self.assertEqual("wb-rules", readback["safety"]["required_owner"])
        self.assertEqual("sn-rules", canonical_skill_id(readback["safety"]["required_owner"]))
        self.assertEqual(original, path.read_bytes())
        candidate["safety"]["required_owner"] = "sn-rules"  # Cannot rewrite evidence behind a frozen digest.
        path.write_text(json.dumps(candidate))
        with self.assertRaisesRegex(ValueError, "digest"):
            self.store.show(candidate["candidate_id"])

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.store = LearningCandidateStore(
            root / "runs" / "global" / "wb-learning" / "candidates",
            lock_path=root / "runs" / "global" / "wb-learning" / "state" / "current" / "candidate.lock",
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def upsert(self, rows: list[dict]) -> dict:
        return self.store.upsert(
            topic_key="owner-readback",
            semantic_class="failure_prevention",
            scope={"kind": "repo", "project_ids": []},
            target_type="rule",
            signals=["repeated_friction"],
            evidence=rows,
            proposal=proposal(),
            cycle_id="2026-08-29--2026-09-05",
            risk_class="medium",
            required_owner="sn-rules",
            now=NOW,
        )

    def test_upsert_is_json_and_merges_by_semantic_key(self) -> None:
        first = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])
        second = self.upsert(
            [evidence("a", "task-a"), evidence("b", "task-b"), evidence("c", "task-c")]
        )
        self.assertEqual("created", first["status"])
        self.assertEqual("updated", second["status"])
        self.assertEqual(2, second["candidate"]["revision"])
        self.assertEqual(3, len(second["candidate"]["evidence"]))
        self.assertTrue(Path(self.temp.name, second["path"]).is_file())

    def test_same_candidate_is_unchanged(self) -> None:
        rows = [evidence("a", "task-a"), evidence("b", "task-b")]
        self.upsert(rows)
        result = self.upsert(rows)
        self.assertEqual("unchanged", result["status"])
        self.assertEqual(1, result["candidate"]["revision"])

    def test_semantic_merge_retains_signals_and_revalidates_all_gates(self) -> None:
        first = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])
        rows = [dict(evidence(suffix, "task-" + suffix), signal="stable_method") for suffix in ("c", "d")]
        second = self.store.upsert(
            topic_key="owner-readback", semantic_class="failure_prevention",
            scope={"kind": "repo", "project_ids": []}, target_type="rule",
            signals=["stable_method"], evidence=rows, proposal=proposal(),
            cycle_id="2026-08-29--2026-09-05", risk_class="medium",
            required_owner="sn-rules", now=NOW,
        )["candidate"]
        self.assertEqual(first["candidate"]["candidate_id"], second["candidate_id"])
        self.assertEqual(["repeated_friction", "stable_method"], second["signals"])
        self.assertEqual(4, len(second["evidence"]))
        self.assertEqual(2, len(second["gate"]["checks"]))
        self.store._contract.validate(second)

    def test_stale_revision_blocks_training_binding(self) -> None:
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])["candidate"]
        with self.assertRaisesRegex(LearningStoreError, "stale"):
            self.store.bind_training(
                created["candidate_id"],
                revision=2,
                candidate_digest=created["candidate_digest"],
                training_run_ref="runs/global/wb-training/run-a/run.json",
            )

    def test_resolution_preserves_semantic_digest(self) -> None:
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])["candidate"]
        bound = self.store.bind_training(
            created["candidate_id"],
            revision=created["revision"],
            candidate_digest=created["candidate_digest"],
            training_run_ref="runs/global/wb-training/run-a/run.json",
        )
        resolved = self.store.resolve(
            created["candidate_id"],
            revision=created["revision"],
            candidate_digest=created["candidate_digest"],
            resolution_ref="runs/global/wb-training/run-a/resolution.json",
        )
        self.assertEqual(created["candidate_digest"], bound["candidate_digest"])
        self.assertEqual("resolved", resolved["lifecycle"]["status"])

    def test_failed_training_can_block_and_retry(self) -> None:
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])["candidate"]
        bound = self.store.bind_training(
            created["candidate_id"],
            revision=created["revision"],
            candidate_digest=created["candidate_digest"],
            training_run_ref="runs/global/wb-training/run-a/run.json",
        )
        blocked = self.store.block(
            created["candidate_id"],
            revision=created["revision"],
            candidate_digest=created["candidate_digest"],
            reason="owner refused",
        )
        retried = self.store.bind_training(
            created["candidate_id"],
            revision=created["revision"],
            candidate_digest=created["candidate_digest"],
            training_run_ref="runs/global/wb-training/run-b/run.json",
        )
        self.assertEqual(created["candidate_digest"], bound["candidate_digest"])
        self.assertEqual("blocked", blocked["lifecycle"]["status"])
        self.assertEqual("owner refused", blocked["lifecycle"]["blocked_reason"])
        self.assertEqual("in_training", retried["lifecycle"]["status"])

    def test_upsert_does_not_overwrite_frozen_candidate(self) -> None:
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])["candidate"]
        self.store.bind_training(created["candidate_id"], revision=created["revision"],
                                 candidate_digest=created["candidate_digest"], training_run_ref="runs/global/wb-training/test/run.json")
        with self.assertRaisesRegex(LearningStoreError, "frozen"):
            self.upsert([evidence("c", "task-c"), evidence("d", "task-d")])
        self.assertEqual("in_training", self.store.show(created["candidate_id"])["lifecycle"]["status"])

    def test_same_day_new_candidate_preserves_resolved_record(self) -> None:
        created = self.upsert([evidence("a", "task-a"), evidence("b", "task-b")])["candidate"]
        self.store.bind_training(created["candidate_id"], revision=created["revision"],
                                 candidate_digest=created["candidate_digest"], training_run_ref="runs/global/wb-training/test/run.json")
        resolved = self.store.resolve(created["candidate_id"], revision=created["revision"],
                                      candidate_digest=created["candidate_digest"], resolution_ref="outputs/global/wb-training/test/resolution.json")
        new = self.upsert([evidence("c", "task-c"), evidence("d", "task-d")])["candidate"]
        self.assertNotEqual(created["candidate_id"], new["candidate_id"])
        self.assertEqual(resolved, self.store.show(created["candidate_id"]))


if __name__ == "__main__":
    unittest.main()
