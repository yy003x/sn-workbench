from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "wb_research_validate_result",
    SKILL_ROOT / "scripts" / "validate_result.py",
)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def result(depth: str = "standard") -> dict:
    return {
        "schema_version": "wb-research-result/v1",
        "status": "success",
        "research_mode": "evidence-pack",
        "depth": depth,
        "as_of": "2026-09-03",
        "sources": [
            {
                "id": "S01",
                "title": "Primary",
                "url_or_path": "https://example.test/primary",
                "source_level": "L1",
                "publisher": "Example",
                "published_at": "2026-09-01",
                "accessed_at": "2026-09-03",
            },
            {
                "id": "S02",
                "title": "Secondary",
                "url_or_path": "https://other.test/report",
                "source_level": "L2",
                "publisher": "Other",
                "published_at": "2026-08-30",
                "accessed_at": "2026-09-03",
            },
        ],
        "claims": [
            {
                "id": "C01",
                "kind": "fact",
                "statement": "Supported fact",
                "critical": True,
                "time_sensitive": True,
                "evidence_ids": ["S01"],
                "counter_evidence_ids": [],
                "confidence": "high",
            }
        ],
        "review": {
            "counter_evidence_searched": depth == "deep",
            "disagreements": [],
            "limitations": ["No material counter-evidence found in the declared scope"],
        },
        "unknowns": [],
    }


class ResearchResultContractTests(unittest.TestCase):
    def test_standard_result_passes(self) -> None:
        self.assertEqual(MODULE.validate(result())["status"], "pass")

    def test_critical_claim_requires_authoritative_evidence(self) -> None:
        payload = result()
        payload["sources"][0]["source_level"] = "L4"
        payload["claims"][0]["evidence_ids"] = ["S01"]
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("L1/L2" in item for item in checked["errors"]))

    def test_deep_requires_diversity_and_counter_evidence_search(self) -> None:
        payload = result("deep")
        payload["sources"].append(
            {
                "id": "S03",
                "title": "Third",
                "url_or_path": "https://example.test/third",
                "source_level": "L3",
                "publisher": "Example",
                "published_at": "2026-08-20",
                "accessed_at": "2026-09-03",
            }
        )
        self.assertEqual(MODULE.validate(payload)["status"], "pass")
        payload["review"]["counter_evidence_searched"] = False
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("counter evidence" in item for item in checked["errors"]))

    def test_unknown_evidence_reference_fails(self) -> None:
        payload = result()
        payload["claims"][0]["evidence_ids"] = ["S99"]
        checked = MODULE.validate(payload)
        self.assertEqual(checked["status"], "fail")
        self.assertTrue(any("unknown source" in item for item in checked["errors"]))


if __name__ == "__main__":
    unittest.main()
