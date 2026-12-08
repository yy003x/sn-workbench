from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import runpy
from unittest.mock import patch

from apps.agent import skill_routing_evaluate
from apps.agent.skill_router import load_config
from apps.agent.tests.routing_fixtures import published_routing


class SkillRoutingEvaluateTest(unittest.TestCase):
    def test_committed_predictions_pass_through_portable_evaluator(self) -> None:
        dataset = skill_routing_evaluate.load_cases(skill_routing_evaluate.DEFAULT_CASES)
        predictions = skill_routing_evaluate.load_predictions(skill_routing_evaluate.DEFAULT_PREDICTIONS)
        result = skill_routing_evaluate.evaluate(dataset, predictions=predictions, fixture=True)
        self.assertTrue(result["passed"])
        self.assertEqual(result["accuracy"], 1.0)
        self.assertFalse(result["semantic_gate_passed"])
        self.assertEqual(result["assurance"], "scored-inputs")

    def test_central_thresholds_override_fixture_thresholds(self) -> None:
        config = copy.deepcopy(load_config())
        config["quality_gate"]["minimum_coverage"] = 0.99
        result = skill_routing_evaluate.evaluate(
            skill_routing_evaluate.load_cases(skill_routing_evaluate.DEFAULT_CASES), config,
            predictions=skill_routing_evaluate.load_predictions(skill_routing_evaluate.DEFAULT_PREDICTIONS), fixture=True,
        )
        self.assertEqual(result["thresholds"]["minimum_coverage"], 0.99)
        self.assertFalse(result["passed"])

    def test_contract_and_zero_risk_false_positive_gates(self) -> None:
        dataset = {"cases": [{"id": "one", "input": "只读分析仓库", "expected_decision": "direct",
                             "expected_skill": "wb-repo", "expected_contract": {"interaction_mode": "review-only"}}]}
        result = skill_routing_evaluate.evaluate(dataset, fixture=True, predictions={"one": {
            "decision": "direct", "primary": {"skill": "wb-repo"}, "interaction_mode": "execution",
        }})
        self.assertEqual(result["accuracy"], 1.0)
        self.assertEqual(result["route_contract_accuracy"], 0.0)
        self.assertFalse(result["passed"])
        result = skill_routing_evaluate.evaluate(dataset, fixture=True, predictions={"one": {
            "decision": "direct", "primary": {"skill": "wb-git"}, "interaction_mode": "review-only",
        }})
        self.assertEqual(result["zero_false_positive_failures"], ["one"])
        self.assertFalse(result["passed"])

    def test_cli_requires_explicit_assurance(self) -> None:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(skill_routing_evaluate.main([]), 2)
            self.assertEqual(skill_routing_evaluate.main(["--fixture", "--semantic"]), 2)
            self.assertEqual(skill_routing_evaluate.main(["--predictions", str(skill_routing_evaluate.DEFAULT_PREDICTIONS),
                                                       "--cases", str(skill_routing_evaluate.DEFAULT_CASES)]), 2)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(skill_routing_evaluate.main(["--fixture", "--json"]), 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(payload["assurance"], "fixture")
        self.assertFalse(payload["semantic_gate_passed"])

    def test_model_evidence_binds_blind_input_and_exact_prediction_bytes(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        routing, catalog = published_routing(Path(directory.name))
        config = load_config(routing, catalog_path=catalog)
        dataset = skill_routing_evaluate.load_cases(skill_routing_evaluate.HOST_CASES)
        prompt = skill_routing_evaluate.evaluation_prompt(dataset, config)
        self.assertNotIn('"expected_skill":', prompt)
        self.assertNotIn('"expected_decision":', prompt)
        blind = json.loads(prompt.split("\n", 1)[1])
        self.assertEqual([row["id"] for row in blind["cases"]], [row["id"] for row in dataset["cases"]])
        self.assertLessEqual(len(blind["catalogs"]), 4)
        self.assertTrue(all(row["catalog_ref"] in blind["catalogs"] for row in blind["cases"]))
        resolver = runpy.run_path(str(skill_routing_evaluate.WB_ROOT / "skills/internal/sn-model/scripts/resolve.py"))
        request = {
            "schema_version": "ModelExecutionRequest/v1", "source": {"skill": "sn-chat", "stage": "route"},
            "prompt": prompt, "delegation": {"role": "router"},
            "execution_hints": {"context": "fresh", "isolation": "preferred", "quality": "balanced",
                                "parallelizable": False, "durability": "ephemeral"},
            "effects": {"class": "readonly"}, "completion": {"owner_validation": "required"},
        }
        request["content_digest"] = resolver["digest"](resolver["semantic_payload"](request))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            predictions = root / "predictions.json"
            predictions.write_text('{"schema_version":1,"predictions":[]}\n', encoding="utf-8")
            req, rec = root / "request.json", root / "receipt.json"
            req.write_text(json.dumps(request), encoding="utf-8")
            receipt = {
                "schema_version": "ModelExecutionReceipt/v1", "source": request["source"],
                "executor": "headless", "runner": "sn_cli", "profile": "test-only",
                "request_digest": request["content_digest"], "attempt_id": "fixture-attempt",
                "status": "succeeded", "result_digest": "sha256:" + hashlib.sha256(predictions.read_bytes()).hexdigest(),
            }
            rec.write_text(json.dumps(receipt), encoding="utf-8")
            kwargs = dict(request_path=req, receipt_path=rec, predictions_path=predictions, dataset=dataset, config=config)
            self.assertEqual(skill_routing_evaluate.verify_model_evidence(**kwargs)["profile"], "test-only")
            stale = copy.deepcopy(config)
            stale["_semantic_routing"]["self_accept_threshold"] = 0.999
            with self.assertRaisesRegex(ValueError, "current blind"):
                skill_routing_evaluate.verify_model_evidence(**{**kwargs, "config": stale})
            predictions.write_text('{}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "prediction bytes"):
                skill_routing_evaluate.verify_model_evidence(**kwargs)

    def test_deployment_prompt_and_gate_share_only_eligible_cases(self) -> None:
        dataset = skill_routing_evaluate.load_cases(skill_routing_evaluate.HOST_CASES)
        with tempfile.TemporaryDirectory() as tmp:
            routing, catalog = published_routing(Path(tmp), {"sn-chat"})
            config = load_config(routing, catalog_path=catalog)
            prompt = skill_routing_evaluate.evaluation_prompt(dataset, config)
            blind = json.loads(prompt.split("\n", 1)[1])
            cases = [case for case in dataset["cases"] if case["expected_skill"] == "sn-chat"]
            self.assertEqual([row["id"] for row in blind["cases"]], [row["id"] for row in cases])
            predictions = {case["id"]: {"primary": {"skill": "sn-chat"}, "decision": case["expected_decision"],
                                        **case["expected_contract"]} for case in cases}
            result = skill_routing_evaluate.evaluate(dataset, config, predictions=predictions)
            self.assertTrue(result["passed"])
            self.assertFalse(result["semantic_gate_passed"])
            self.assertEqual(result["case_count"], len(cases))
            self.assertEqual(set(result["excluded_case_ids"]), {"naming", "structure-design", "convention-audit"})
        with tempfile.TemporaryDirectory() as tmp:
            routing, catalog = published_routing(Path(tmp), set())
            retired = load_config(routing, catalog_path=catalog)
            self.assertFalse(skill_routing_evaluate.evaluate(dataset, retired)["passed"])
            with self.assertRaisesRegex(ValueError, "no applicable"):
                skill_routing_evaluate.evaluation_prompt(dataset, retired)

    def test_cli_has_no_prediction_generation_or_subagent_contract(self) -> None:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as raised:
                skill_routing_evaluate.main(["--print-subagent-request"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("unrecognized arguments", stderr.getvalue())

    def test_partial_predictions_fail_complete_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "predictions.json"
            path.write_text(json.dumps({"schema_version": 1, "predictions": [{"id": "light-chat", "result": {"decision": "answer", "primary": {"skill": "sn-chat"}}}]}), encoding="utf-8")
            dataset = skill_routing_evaluate.load_cases(skill_routing_evaluate.DEFAULT_CASES)
            result = skill_routing_evaluate.evaluate(dataset, predictions=skill_routing_evaluate.load_predictions(path), fixture=True)
        self.assertFalse(result["complete"])
        self.assertFalse(result["passed"])


if __name__ == "__main__":
    unittest.main()
