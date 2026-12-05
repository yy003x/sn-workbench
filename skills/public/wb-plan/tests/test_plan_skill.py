from __future__ import annotations

import importlib.util
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest


SKILL_ROOT = Path(__file__).resolve().parents[1]
VALIDATOR_PATH = SKILL_ROOT / "scripts" / "validate_plan.py"
SPEC = importlib.util.spec_from_file_location("wb_plan_validate", VALIDATOR_PATH)
assert SPEC and SPEC.loader
plan_validate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan_validate)


def valid_plan(*, dependency: str = "none", verification: str = "- V1 (AC1): run unit tests") -> str:
    return f"""---
plan_id: cache-api
plan_state: ready
complexity: standard
review_status: pass
blocking_questions: 0
decision_complete: true
execution_ready: true
source_of_truth: true
execution_policy: continuous
updated_at: 2026-08-26
---

# Plan: Cache API

## Objective

Add cache behavior without changing the public API.

## Scope

### In Scope

- Cache reads.

### Out of Scope

- Deployment.

## Proposed Design

Use the existing repository boundary and explicit invalidation.

## Execution Plan

### T1: Add cache contract

- Objective: Define cache behavior.
- Depends on: {dependency}
- Affected components: api/cache
- Changes: Add cache lookup and invalidation contract.
- Outputs: Updated source and tests.
- Side effects: local repository files only.
- Required authorization: Modify the cache implementation and its tests in this repository.
- Authorization provenance: not-granted-by-plan
- Preconditions: Repository facts and the declared public API remain unchanged.
- Recovery/readback: Preserve unrelated changes and rerun cache tests after a focused fix.
- Completion evidence: Updated behavior plus a passing cache test receipt.
- Acceptance: AC1
- Verification: V1
- Parallelizable: no

## Dependencies

T1 has no dependency.

## Acceptance Criteria

- AC1: A cache hit returns the same public response.

## Verification Strategy

{verification}

## Handoff

- Review status: PASS
- Start with: T1
- Fixed decisions: none
- Remaining assumptions: none
- Do not redesign: Preserve the public API.
- Plan correction: Stop and return evidence to planning when repository facts conflict.
"""


class PlanArtifactValidatorTest(unittest.TestCase):
    def test_execution_ready_plan_passes(self) -> None:
        result = plan_validate.validate_text(valid_plan())
        self.assertEqual(result["status"], "pass")
        self.assertTrue(result["execution_ready"])
        self.assertEqual(result["task_count"], 1)

    def test_unknown_dependency_fails(self) -> None:
        result = plan_validate.validate_text(valid_plan(dependency="T9"))
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("unknown task" in item for item in result["errors"]))

    def test_unmapped_acceptance_fails(self) -> None:
        result = plan_validate.validate_text(valid_plan(verification="- V1 (AC2): run unit tests"))
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("without verification mapping" in item for item in result["errors"]))

    def test_task_reference_must_exist_in_acceptance_catalog(self) -> None:
        result = plan_validate.validate_text(valid_plan().replace("- Acceptance: AC1", "- Acceptance: AC9"))
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("unknown acceptance criteria" in item for item in result["errors"]))

    def test_draft_cannot_pass_ready_gate(self) -> None:
        result = plan_validate.validate_text(valid_plan().replace("plan_state: ready", "plan_state: draft"))
        self.assertEqual(result["status"], "fail")
        self.assertIn("frontmatter plan_state must be ready", result["errors"])

    def test_execution_policy_and_safety_fields_are_required(self) -> None:
        missing_policy = valid_plan().replace("execution_policy: continuous\n", "")
        result = plan_validate.validate_text(missing_policy)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("execution_policy" in item for item in result["errors"]))

        missing_boundary = valid_plan().replace(
            "- Required authorization: Modify the cache implementation and its tests in this repository.\n",
            "",
        )
        result = plan_validate.validate_text(missing_boundary)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("Required authorization" in item for item in result["errors"]))

        fabricated = valid_plan().replace(
            "- Authorization provenance: not-granted-by-plan",
            "- Authorization provenance: already covered by this plan",
        )
        result = plan_validate.validate_text(fabricated)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(any("Authorization provenance" in item for item in result["errors"]))


class PlanArtifactPathValidatorTest(unittest.TestCase):
    def _with_storage(
        self,
        *,
        scope: str,
        project_id: str = "",
        artifact_path: str = "",
    ) -> str:
        metadata = f"updated_at: 2026-08-26\nscope: {scope}"
        if project_id:
            metadata += f"\nproject_id: {project_id}"
        if artifact_path:
            metadata += f"\nartifact_path: {artifact_path}"
        return valid_plan().replace("updated_at: 2026-08-26", metadata)

    def test_project_and_global_paths_pass_with_repo_relative_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project_path = root / "plans" / "service-a" / "cache-api.md"
            global_path = root / "plans" / "architecture.md"
            project_path.parent.mkdir(parents=True)
            global_path.parent.mkdir(parents=True, exist_ok=True)
            project_path.write_text(
                self._with_storage(
                    scope="project",
                    project_id="service-a",
                    artifact_path="plans/service-a/cache-api.md",
                ),
                encoding="utf-8",
            )
            global_path.write_text(
                self._with_storage(
                    scope="global",
                    artifact_path="plans/architecture.md",
                ),
                encoding="utf-8",
            )

            project = plan_validate.validate_text(
                project_path.read_text(encoding="utf-8"),
                project_path,
                repo_root=root,
            )
            global_result = plan_validate.validate_text(
                global_path.read_text(encoding="utf-8"),
                global_path,
                repo_root=root,
            )

        self.assertEqual(project["status"], "pass")
        self.assertEqual((project["scope"], project["project_id"]), ("project", "service-a"))
        self.assertEqual(global_result["status"], "pass")
        self.assertEqual((global_result["scope"], global_result["project_id"]), ("global", None))
        self.assertRegex(str(project["content_digest"]), r"^sha256:[0-9a-f]{64}$")

    def test_outside_root_draft_and_metadata_mismatch_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            root = parent / "repo"
            root.mkdir()
            outside = parent / "outside.md"
            draft = root / "plans" / "draft.md"
            mismatch = root / "plans" / "actual.md"
            for path in (draft, mismatch):
                path.parent.mkdir(parents=True, exist_ok=True)
            outside.write_text(
                self._with_storage(
                    scope="global",
                    artifact_path="outside.md",
                ),
                encoding="utf-8",
            )
            draft.write_text(
                self._with_storage(
                    scope="project",
                    project_id="service-a",
                    artifact_path="plans/draft.md",
                ).replace("plan_state: ready", "plan_state: draft"),
                encoding="utf-8",
            )
            mismatch.write_text(
                self._with_storage(
                    scope="global",
                    artifact_path="plans/declared.md",
                ),
                encoding="utf-8",
            )

            outside_result = plan_validate.validate_text(
                outside.read_text(encoding="utf-8"),
                outside,
                repo_root=root,
            )
            draft_result = plan_validate.validate_text(
                draft.read_text(encoding="utf-8"),
                draft,
                repo_root=root,
            )
            mismatch_result = plan_validate.validate_text(
                mismatch.read_text(encoding="utf-8"),
                mismatch,
                repo_root=root,
            )

        self.assertEqual(outside_result["status"], "fail")
        self.assertTrue(any("target repository" in item for item in outside_result["errors"]))
        self.assertEqual(draft_result["status"], "fail")
        self.assertIn("frontmatter plan_state must be ready", draft_result["errors"])
        self.assertEqual(mismatch_result["status"], "fail")
        self.assertIn(
            "frontmatter artifact_path does not match the checked file",
            mismatch_result["errors"],
        )

    def test_symlinked_plan_file_fails_even_when_target_stays_in_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "plans" / "target.md"
            link = root / "plans" / "linked.md"
            target.parent.mkdir(parents=True)
            target.write_text(
                self._with_storage(
                    scope="global",
                    artifact_path="plans/linked.md",
                ),
                encoding="utf-8",
            )
            link.symlink_to(target)

            result = plan_validate.validate_text(
                link.read_text(encoding="utf-8"),
                link,
                repo_root=root,
            )

        self.assertEqual(result["status"], "fail")
        self.assertIn(
            "artifact path must not contain a symlink",
            result["errors"],
        )


class PlanBehaviorContractTest(unittest.TestCase):
    def test_readiness_rounds_and_compact_delivery_are_consistent(self) -> None:
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        workflow = (SKILL_ROOT / "references/workflow.md").read_text(encoding="utf-8")
        artifact = (SKILL_ROOT / "references/artifact-contract.md").read_text(encoding="utf-8")
        interface = (SKILL_ROOT / "agents/openai.yaml").read_text(encoding="utf-8")
        for source in (contract, workflow, interface):
            self.assertIn("每轮", source)
            self.assertIn("3 个问题", source)
            self.assertIn("不凑数", source)
        for marker in ("只回答部分问题", "保留已确认内容", "信息就绪、实施授权、环境可用性", "不要求用户再生成指令", "不强制写文件"):
            self.assertIn(marker, contract)
        self.assertIn("回读", artifact)
        self.assertIn("摘要不满足 ready Plan", artifact)
        self.assertIn("明确禁止落盘", artifact)
        self.assertNotIn("默认不落盘", artifact)
        self.assertNotIn("默认在回复中交付当前 depth 的完整结果", contract)

    def test_multi_turn_interaction_fixture_covers_readiness_and_authorization(self) -> None:
        payload = json.loads((SKILL_ROOT / "references/evaluation-cases.json").read_text(encoding="utf-8"))
        cases = {case["id"]: case for case in payload["interaction_cases"]}
        self.assertEqual(len(cases), 6)
        self.assertEqual(cases["three-then-remaining-then-ready"]["expected_question_counts"], [3, 1, 0])
        self.assertEqual(cases["partial-answer-does-not-close-round"]["expected_question_counts"], [3, 2])
        for case in cases.values():
            self.assertTrue(case["must"])
            if "turns" in case:
                self.assertEqual(len(case["turns"]), len(case["expected_question_counts"]))
                self.assertTrue(all(0 <= count <= 3 for count in case["expected_question_counts"]))

    def test_required_depth_and_handoff_cases_are_declared(self) -> None:
        payload = json.loads((SKILL_ROOT / "references" / "evaluation-cases.json").read_text(encoding="utf-8"))
        cases = payload["cases"]
        self.assertEqual(
            {case["id"] for case in cases},
            {
                "clear-small-request",
                "ambiguous-idea",
                "material-change",
                "complete-spec",
                "must-not-implement",
                "fresh-executor-handoff",
                "discuss-without-plan",
                "technical-decision",
                "design-only",
                "skill-object-handoff",
            },
        )
        self.assertTrue(all(case.get("must") for case in cases))

    def test_output_depths_do_not_all_require_an_execution_graph(self) -> None:
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for depth in ("DISCUSS", "DECIDE", "DESIGN", "PLAN"):
            self.assertIn(f"`{depth}`", contract)
        self.assertIn("先讨论、不形成计划", contract)
        self.assertIn("不得生成 Execution Graph", contract)
        self.assertIn("只有 `PLAN` depth", contract)

    def test_skill_business_object_has_one_handoff_owner(self) -> None:
        contract = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("业务对象本身是 Skill", contract)
        self.assertIn("handoff 给当前 Host 的 Skill lifecycle", contract)
        self.assertIn("ONE EXECUTION SOURCE OF TRUTH", contract)

    def test_cli_reports_machine_readable_result(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "plans" / "plan.md"
            path.parent.mkdir(parents=True)
            path.write_text(
                valid_plan().replace(
                    "updated_at: 2026-08-26",
                    "updated_at: 2026-08-26\nscope: global\nartifact_path: plans/plan.md",
                ),
                encoding="utf-8",
            )
            output = io.StringIO()
            with redirect_stdout(output):
                exit_code = plan_validate.main(
                    ["check", str(path), "--repo", str(root), "--json"]
                )
            result = json.loads(output.getvalue())
        self.assertEqual(exit_code, 0)
        self.assertEqual(result["plan_id"], "cache-api")
        self.assertEqual(result["verification_count"], 1)


if __name__ == "__main__":
    unittest.main()
