from __future__ import annotations

import json
import unittest
from pathlib import Path

from apps.content.shared.artifact import (
    ARTIFACT_SCHEMA,
    CONTENT_KINDS,
    CONTENT_PRODUCER_SKILLS,
    CUSTOMER_VERSION_KINDS,
    KIND_STATE_CONTRACT,
    ContentArtifactError,
    artifact_payload,
    validate_artifact,
    version_matrix,
)


ROOT = Path(__file__).resolve().parents[3]


class ContentArtifactContractTest(unittest.TestCase):
    @staticmethod
    def _schema() -> dict:
        return json.loads(
            (ROOT / "apps/content/conf/content-artifact-v1.schema.json").read_text(
                encoding="utf-8"
            )
        )

    def _draft(self, **overrides):
        values = {
            "producer_skill": "content-generate",
            "kind": "content-draft",
            "data_status": "drafted",
            "review_status": "pending",
            "sources": [{"path": "fixtures/source.md"}],
            "pending_items": [],
            "versions": version_matrix(),
        }
        values.update(overrides)
        return artifact_payload(**values)

    def test_ready_draft_requires_dual_versions_by_default(self) -> None:
        payload = self._draft()
        self.assertEqual(ARTIFACT_SCHEMA, payload["artifact_schema"])
        self.assertEqual(
            {"preschool", "primary"},
            {item["segment"] for item in payload["version_matrix"]},
        )
        self.assertIs(payload, validate_artifact(payload, require_ready=True))

    def test_single_version_requires_recorded_reason(self) -> None:
        with self.assertRaisesRegex(ContentArtifactError, "默认必须同时包含"):
            self._draft(versions=version_matrix(["preschool"]))

        payload = self._draft(
            versions=version_matrix(
                ["preschool"],
                single_version_reason="本产品已核实仅适用于学前家庭",
            ),
            single_version_reason="本产品已核实仅适用于学前家庭",
        )
        validate_artifact(payload, require_ready=True)

    def test_ready_gate_rejects_blocking_pending_and_credential_url(self) -> None:
        with self.assertRaisesRegex(ContentArtifactError, "blocking pending"):
            validate_artifact(
                self._draft(
                    pending_items=[
                        {
                            "summary": "价格待确认",
                            "severity": "blocking",
                            "status": "open",
                        }
                    ]
                ),
                require_ready=True,
            )
        with self.assertRaises(ContentArtifactError) as caught:
            self._draft(sources=[{"url": "https://example.com/page?token=secret-value"}])
        self.assertIn("<redacted>", str(caught.exception))
        self.assertNotIn("secret-value", str(caught.exception))

    def test_runtime_rejects_invalid_timestamp_version_status_and_skill_state(self) -> None:
        missing_timestamp = self._draft()
        missing_timestamp.pop("created_at")
        with self.assertRaisesRegex(ContentArtifactError, "created_at"):
            validate_artifact(missing_timestamp)

        invalid_timestamp = self._draft()
        invalid_timestamp["created_at"] = "2026-08-12T20:00:00"
        with self.assertRaisesRegex(ContentArtifactError, "created_at"):
            validate_artifact(invalid_timestamp)

        invalid_version = self._draft()
        invalid_version["version_matrix"][0]["status"] = "done"
        with self.assertRaisesRegex(ContentArtifactError, "pending 或 ready"):
            validate_artifact(invalid_version)

        invalid_state = self._draft()
        invalid_state["data_status"] = "checked"
        with self.assertRaisesRegex(ContentArtifactError, "content-draft 的 data_status 必须为 drafted"):
            validate_artifact(invalid_state)

    def test_runtime_rejects_noncanonical_values_rejected_by_schema(self) -> None:
        invalid_schema_version = self._draft()
        invalid_schema_version["schema_version"] = True
        with self.assertRaisesRegex(ContentArtifactError, "schema_version"):
            validate_artifact(invalid_schema_version)

        missing_pending = self._draft()
        missing_pending.pop("pending_items")
        with self.assertRaisesRegex(ContentArtifactError, "pending_items 必须是数组"):
            validate_artifact(missing_pending)

        string_pending = self._draft()
        string_pending["pending_items"] = ["价格待确认"]
        with self.assertRaisesRegex(ContentArtifactError, r"pending_items\[1\] 必须是对象"):
            validate_artifact(string_pending, require_ready=True)

        incomplete_pending = self._draft()
        incomplete_pending["pending_items"] = [{"id": "pending-1"}]
        with self.assertRaisesRegex(ContentArtifactError, "pending_items.*summary"):
            validate_artifact(incomplete_pending, require_ready=True)

        numeric_source = self._draft()
        numeric_source["sources"] = [{"path": 123}]
        with self.assertRaisesRegex(ContentArtifactError, r"sources\[1\]"):
            validate_artifact(numeric_source)

        numeric_segment = self._draft()
        numeric_segment["version_matrix"][0]["segment"] = 123
        with self.assertRaisesRegex(ContentArtifactError, "非空字符串 segment"):
            validate_artifact(numeric_segment)

        blank_reason = self._draft()
        blank_reason["single_version_reason"] = "   "
        with self.assertRaisesRegex(ContentArtifactError, "single_version_reason"):
            validate_artifact(blank_reason)

    def test_json_schema_matches_runtime_contract_maps(self) -> None:
        schema = self._schema()
        self.assertIn(
            schema["properties"]["producer_skill"]["enum"],
            [sorted(CONTENT_PRODUCER_SKILLS)],
        )
        self.assertEqual(
            set(CONTENT_KINDS),
            set(schema["properties"]["kind"]["enum"]),
        )
        self.assertIn("created_at", schema["required"])

        schema_kind_contracts = {}
        customer_version_kinds = None
        for rule in schema["allOf"]:
            selector = rule.get("if", {}).get("properties", {})
            kind = selector.get("kind", {}).get("const")
            if kind:
                properties = rule["then"]["properties"]
                schema_kind_contracts[kind] = {
                    "data_status": set(properties["data_status"]["enum"]),
                    "review_status": set(properties["review_status"]["enum"]),
                }
                continue
            kinds = selector.get("kind", {}).get("enum")
            if kinds:
                customer_version_kinds = set(kinds)

        self.assertEqual(set(KIND_STATE_CONTRACT), set(schema_kind_contracts))
        for kind, (data_status, review_status) in KIND_STATE_CONTRACT.items():
            with self.subTest(kind=kind):
                self.assertEqual(set(data_status), schema_kind_contracts[kind]["data_status"])
                self.assertEqual(set(review_status), schema_kind_contracts[kind]["review_status"])
        self.assertEqual(set(CUSTOMER_VERSION_KINDS), customer_version_kinds)

        source_locators = {
            required
            for branch in schema["$defs"]["source"]["anyOf"]
            for required in branch["required"]
        }
        self.assertEqual({"path", "source_path", "url", "from", "file"}, source_locators)
        self.assertEqual(
            {"id", "summary", "severity", "status"},
            set(schema["$defs"]["pendingItem"]["required"]),
        )
        self.assertEqual(
            {"segment", "status"},
            set(schema["$defs"]["version"]["required"]),
        )


if __name__ == "__main__":
    unittest.main()
