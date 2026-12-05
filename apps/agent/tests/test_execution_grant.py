from __future__ import annotations

import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from apps.workspace.execution_grant import (
    ExecutionGrantError,
    authorize_execution_intent_owner,
    authorize_execution_intent_owner_from_ref,
    claim_bound_execution_grant,
    execution_scope_payload,
    issue_bound_execution_grant,
    issue_bound_execution_grant_from_ref,
    load_bound_execution_grant,
    load_execution_intent,
    record_execution_receipt,
    register_execution_intent,
    owner_write_grant,
)
from apps.workspace.route_envelope import execution_grant_ref


class ExecutionGrantTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = mock.patch.dict(
            "os.environ",
            {"WB_EXECUTION_GRANT_SIGNING_KEY": "12" * 32},
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.registry = Path(self.temporary.name)
        self.parent = {
            "schema_version": 1,
            "authorization_ref": execution_grant_ref(
                project_id="baigong",
                objective="发布本周周报",
                risk_skills=[],
            ),
            "source": "explicit-user-input",
            "project_id": "baigong",
            "objective": "发布本周周报",
            "scope_binding": "exact-user-input-and-canonical-contract",
            "risk_skills": [],
            "delegable": True,
        }
        self.scope = execution_scope_payload(
            project_id="baigong",
            workflow="weekly-report",
            actions=["docs.create"],
            targets=["wiki-parent:node-1"],
            data_boundaries=["content-sha256:" + "a" * 64],
            audiences=[],
            actors=["as:user", "profile:private"],
            side_effects=["remote_write"],
            content_type="weekly-report-markdown",
        )

    def issue(self, *, now: datetime | None = None) -> dict:
        return issue_bound_execution_grant(
            self.parent,
            self.scope,
            owner_skill="lark",
            registry_root=self.registry,
            now=now,
        )

    def test_owner_write_context_claims_once_and_records_failure_without_raw_error(self) -> None:
        register_execution_intent(self.parent, registry_root=self.registry)
        authorize_execution_intent_owner(self.parent, "sn-memory", registry_root=self.registry)
        with mock.patch.dict("os.environ", {"WB_EXECUTION_INTENT_REF": self.parent["authorization_ref"],
                                           "WB_EXECUTION_OWNER_SKILL": "sn-memory", "WB_EXECUTION_PROJECT": "baigong"}):
            with self.assertRaisesRegex(RuntimeError, "secret-value"):
                with owner_write_grant(owner_skill="sn-memory", project_id="baigong", workflow="test",
                                       actions=["upsert_memory"], targets=["baigong/memory/preferences.md"],
                                       preview={"content_digest": "a" * 64}, registry_root=self.registry) as receipt:
                    reference = receipt["authorization_ref"]
                    raise RuntimeError("secret-value")
        stored = load_bound_execution_grant(reference, project_id="baigong", registry_root=self.registry)
        self.assertEqual("consumed", stored["status"])
        self.assertFalse(stored["receipt"]["items"][0]["ok"])
        self.assertNotIn("secret-value", json.dumps(stored))

    def test_owner_write_context_rejects_missing_or_wrong_owner_before_claim(self) -> None:
        for owner in ("", "wb-work"):
            with mock.patch.dict("os.environ", {"WB_EXECUTION_INTENT_REF": "", "WB_EXECUTION_OWNER_SKILL": owner}):
                with self.assertRaises(ExecutionGrantError):
                    with owner_write_grant(owner_skill="sn-memory", project_id="baigong", workflow="test",
                                           actions=["apply"], targets=["memory/preferences.md"], preview={}, registry_root=self.registry):
                        self.fail("mutation was admitted")
        self.assertEqual([], list(self.registry.glob("*.json")))

    def test_exact_scope_can_be_claimed_once_and_receipted(self) -> None:
        grant = self.issue()
        claim = claim_bound_execution_grant(
            grant["authorization_ref"],
            self.scope,
            owner_skill="lark",
            registry_root=self.registry,
        )
        record = record_execution_receipt(
            grant["authorization_ref"],
            project_id="baigong",
            claim_id=claim["claim_id"],
            returncode=0,
            receipt={"remote_receipt": "message-1"},
            registry_root=self.registry,
        )

        self.assertEqual(record["status"], "consumed")
        self.assertTrue(record["receipt"]["items"][0]["ok"])
        with self.assertRaisesRegex(ExecutionGrantError, "already claimed or consumed"):
            claim_bound_execution_grant(
                grant["authorization_ref"],
                self.scope,
                owner_skill="lark",
                registry_root=self.registry,
            )

    def test_expiry_blocks_new_claims_but_not_existing_claim_settlement(self) -> None:
        started = datetime.now(timezone.utc)
        expired = started + timedelta(hours=2)
        grant = self.issue(now=started)
        claim = claim_bound_execution_grant(
            grant["authorization_ref"], self.scope, owner_skill="lark",
            registry_root=self.registry, now=started,
        )
        with self.assertRaisesRegex(ExecutionGrantError, "expired"):
            claim_bound_execution_grant(
                grant["authorization_ref"], self.scope, owner_skill="lark",
                registry_root=self.registry, now=expired,
            )
        with self.assertRaisesRegex(ExecutionGrantError, "claim does not match"):
            record_execution_receipt(
                grant["authorization_ref"], project_id="baigong", claim_id="wrong",
                returncode=0, registry_root=self.registry, now=expired,
            )
        settled = record_execution_receipt(
            grant["authorization_ref"], project_id="baigong", claim_id=claim["claim_id"],
            returncode=0, registry_root=self.registry, now=expired,
        )
        self.assertEqual("consumed", settled["status"])
        self.assertTrue(settled["receipt"]["items"][0]["ok"])
        with self.assertRaisesRegex(ExecutionGrantError, "claim does not match"):
            record_execution_receipt(
                grant["authorization_ref"], project_id="baigong", claim_id=claim["claim_id"],
                returncode=0, registry_root=self.registry, now=expired,
            )

    def test_multi_step_claim_can_record_receipts_without_replay(self) -> None:
        grant = self.issue()
        claim = claim_bound_execution_grant(
            grant["authorization_ref"],
            self.scope,
            owner_skill="lark",
            registry_root=self.registry,
        )
        record_execution_receipt(
            grant["authorization_ref"],
            project_id="baigong",
            claim_id=claim["claim_id"],
            returncode=0,
            receipt={"step": "create"},
            registry_root=self.registry,
        )
        with self.assertRaisesRegex(ExecutionGrantError, "already claimed or consumed"):
            claim_bound_execution_grant(
                grant["authorization_ref"],
                self.scope,
                owner_skill="lark",
                registry_root=self.registry,
            )

    def test_registered_intent_can_bind_by_opaque_reference(self) -> None:
        register_execution_intent(self.parent, registry_root=self.registry)
        authorize_execution_intent_owner(
            self.parent,
            "lark",
            registry_root=self.registry,
        )
        stored = load_execution_intent(
            self.parent["authorization_ref"],
            project_id="baigong",
            registry_root=self.registry,
        )
        grant = issue_bound_execution_grant_from_ref(
            self.parent["authorization_ref"],
            self.scope,
            owner_skill="lark",
            registry_root=self.registry,
        )

        self.assertEqual(stored, self.parent)
        self.assertEqual(
            grant["parent_authorization_ref"], self.parent["authorization_ref"]
        )

    def test_authorized_workflow_can_delegate_same_intent_to_child_owner(self) -> None:
        register_execution_intent(self.parent, registry_root=self.registry)
        authorize_execution_intent_owner(
            self.parent,
            "wb-weekly-governance",
            registry_root=self.registry,
        )

        record = authorize_execution_intent_owner_from_ref(
            self.parent["authorization_ref"],
            project_id="baigong",
            delegating_owner="wb-weekly-governance",
            owner_skill="sn-learning",
            registry_root=self.registry,
        )

        self.assertEqual(
            ["sn-learning", "wb-weekly-governance"],
            record["authorized_owners"],
        )

    def test_unauthorized_workflow_cannot_delegate_intent(self) -> None:
        register_execution_intent(self.parent, registry_root=self.registry)
        authorize_execution_intent_owner(
            self.parent,
            "wb-weekly-governance",
            registry_root=self.registry,
        )

        with self.assertRaisesRegex(ExecutionGrantError, "delegating owner"):
            authorize_execution_intent_owner_from_ref(
                self.parent["authorization_ref"],
                project_id="baigong",
                delegating_owner="sn-training",
                owner_skill="wb-work",
                registry_root=self.registry,
            )

    def test_identical_objectives_get_distinct_intent_references(self) -> None:
        first = execution_grant_ref(
            project_id="baigong", objective="发布本周周报", risk_skills=[]
        )
        second = execution_grant_ref(
            project_id="baigong", objective="发布本周周报", risk_skills=[]
        )
        self.assertNotEqual(first, second)

    def test_bound_grant_rejects_a_different_owner(self) -> None:
        grant = self.issue()
        with self.assertRaisesRegex(ExecutionGrantError, "owner"):
            claim_bound_execution_grant(
                grant["authorization_ref"],
                self.scope,
                owner_skill="lark-knowledge",
                registry_root=self.registry,
            )

    def test_concurrent_claim_has_exactly_one_winner(self) -> None:
        grant = self.issue()
        barrier = threading.Barrier(2)

        def claim() -> str:
            barrier.wait(timeout=2)
            try:
                value = claim_bound_execution_grant(
                    grant["authorization_ref"],
                    self.scope,
                    owner_skill="lark",
                    registry_root=self.registry,
                )
            except ExecutionGrantError:
                return "blocked"
            return str(value["claim_id"])

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _value: claim(), range(2)))
        winners = [value for value in outcomes if value != "blocked"]
        self.assertEqual(len(winners), 1)

    def test_every_scope_dimension_is_bound(self) -> None:
        changes = {
            "project_id": "shuheng",
            "workflow": "doc-publish",
            "actions": ["docs.update"],
            "targets": ["wiki-parent:node-2"],
            "data_boundaries": ["content-sha256:" + "b" * 64],
            "audiences": ["open-id:user-1"],
            "actors": ["as:bot", "profile:private"],
            "side_effects": ["remote_write", "remote_notify"],
            "content_type": "generic-markdown",
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                grant = self.issue()
                base = {key: item for key, item in self.scope.items() if key != "preview_sha256"}
                base[field] = value
                changed = execution_scope_payload(**base)
                with self.assertRaises(ExecutionGrantError):
                    claim_bound_execution_grant(
                        grant["authorization_ref"],
                        changed,
                        owner_skill="lark",
                        registry_root=self.registry,
                    )

    def test_legacy_or_forged_parent_cannot_bind_remote_scope(self) -> None:
        forged = dict(self.parent)
        forged["authorization_ref"] = "eg_" + "0" * 24
        with self.assertRaisesRegex(ExecutionGrantError, "parent execution grant"):
            issue_bound_execution_grant(
                forged,
                self.scope,
                owner_skill="lark",
                registry_root=self.registry,
            )

    def test_expired_and_tampered_records_fail_closed(self) -> None:
        moment = datetime(2026, 8, 12, tzinfo=timezone.utc)
        grant = self.issue(now=moment)
        with self.assertRaisesRegex(ExecutionGrantError, "expired"):
            load_bound_execution_grant(
                grant["authorization_ref"],
                project_id="baigong",
                registry_root=self.registry,
                now=moment + timedelta(hours=1),
            )

        path = self.registry / f"{grant['authorization_ref']}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["scope"]["targets"] = ["wiki-parent:attacker"]
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(ExecutionGrantError):
            load_bound_execution_grant(
                grant["authorization_ref"],
                project_id="baigong",
                registry_root=self.registry,
                now=moment + timedelta(minutes=1),
            )


if __name__ == "__main__":
    unittest.main()
