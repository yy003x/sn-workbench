from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from apps.workspace.weekly_governance import (
    WeeklyGovernanceError,
    _health_request,
    _learning_phase,
    _parse_at,
    _repo_data_phase,
    _reusable_repository_health,
    _require_repo_bundle,
    cycle_for,
)


TZ = ZoneInfo("Asia/Shanghai")


class WeeklyGovernanceTest(unittest.TestCase):
    def test_health_request_covers_projects_in_one_repo_scan(self) -> None:
        command = _health_request(
            Path("report.md"),
            project_ids=["baigong", "guanlan", "shuheng"],
            prepared_at=datetime(2026, 9, 5, 2, 0, tzinfo=TZ),
        )
        repo_index = command.index("--repo") + 1
        expected = str(Path(__file__).resolve().parents[3])
        self.assertEqual(expected, command[repo_index])
        extra_index = command.index("--extra") + 1
        self.assertIn("baigong, guanlan, shuheng", command[extra_index])
        prepared_index = command.index("--prepared-at") + 1
        self.assertEqual("2026-09-05T02:00:00+08:00", command[prepared_index])

    def test_saturday_and_sunday_share_one_closed_cycle(self) -> None:
        saturday = cycle_for(datetime(2026, 9, 5, 2, 0, tzinfo=TZ))
        sunday = cycle_for(datetime(2026, 9, 6, 4, 0, tzinfo=TZ))
        self.assertEqual(saturday, sunday)
        self.assertEqual("2026-08-30--2026-09-06", saturday.cycle_id)

    def test_cycle_window_is_exactly_seven_days(self) -> None:
        cycle = cycle_for(datetime(2026, 9, 4, 18, 0, tzinfo=TZ))
        self.assertEqual(7, (cycle.end - cycle.start).days)
        self.assertEqual(0, cycle.end.hour)

    def test_schedule_time_is_used_when_at_is_not_explicit(self) -> None:
        with patch.dict(
            os.environ, {"WB_SCHEDULED_AT": "2026-09-05T02:00:00+08:00"}
        ):
            self.assertEqual(
                datetime(2026, 9, 5, 2, 0, tzinfo=TZ), _parse_at(None)
            )

    def test_learning_fails_closed_without_same_cycle_bundle(self) -> None:
        cycle = cycle_for(datetime(2026, 9, 6, 4, 0, tzinfo=TZ))
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "repo-data" / "result.json"
            with (
                patch(
                    "apps.workspace.weekly_governance._repo_data_result_path",
                    return_value=missing,
                ),
                self.assertRaisesRegex(
                    WeeklyGovernanceError, "repo-data phase is not successful"
                ),
            ):
                _require_repo_bundle(cycle)

    def test_repo_data_retry_reuses_successful_health_stage(self) -> None:
        at = datetime(2026, 9, 5, 2, 0, tzinfo=TZ)
        cycle = cycle_for(at)
        projects = ["baigong", "guanlan", "shuheng"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo-data"
            output = root / "repository-health" / "workbench.md"
            output.parent.mkdir(parents=True)
            output.write_text("# valid report\n", encoding="utf-8")
            health = [
                {
                    "project_id": "workbench",
                    "covered_projects": projects,
                    "result": {
                        "ok": True,
                        "stage": "complete",
                        "completed": {
                            "ok": True,
                            "payload": {
                                "status": "success",
                                "output": str(output),
                            },
                        },
                    },
                }
            ]
            bundle = {
                "schema_version": "WeeklyEvidenceBundle/v1",
                "cycle_id": cycle.cycle_id,
                "window": {
                    "start": cycle.start.isoformat(),
                    "end": cycle.end.isoformat(),
                },
                "generated_at": at.isoformat(),
                "repository_health": health,
                "lifecycle": {"ok": False},
                "errors": ["sn-lifecycle"],
            }
            encoded = json.dumps(
                bundle,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            bundle["bundle_digest"] = (
                "sha256:" + hashlib.sha256(encoded).hexdigest()
            )
            (root / "bundle.json").write_text(
                json.dumps(bundle, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            (root / "result.json").write_text(
                json.dumps({"status": "failed"}) + "\n",
                encoding="utf-8",
            )
            lifecycle = {
                "ok": True,
                "returncode": 0,
                "payload": {"reused": True},
            }
            with (
                patch(
                    "apps.workspace.weekly_governance._phase_root",
                    return_value=root,
                ),
                patch(
                    "apps.workspace.weekly_governance.project_scope.project_ids",
                    return_value=projects,
                ),
                patch(
                    "apps.workspace.weekly_governance._run_repo_health"
                ) as health_scan,
                patch(
                    "apps.workspace.weekly_governance._command",
                    return_value=lifecycle,
                ),
                patch(
                    "apps.workspace.weekly_governance._owner_env",
                    return_value={},
                ),
            ):
                result = _repo_data_phase(cycle, at=at, dry_run=False)

            self.assertEqual("success", result["status"])
            health_scan.assert_not_called()
            saved = json.loads(
                (root / "bundle.json").read_text(encoding="utf-8")
            )
            self.assertTrue(saved["repository_health"][0]["reused"])

    def test_repo_data_retry_reuses_current_owner_result(self) -> None:
        at = datetime(2026, 9, 5, 2, 0, tzinfo=TZ)
        cycle = cycle_for(at)
        projects = ["baigong", "guanlan", "shuheng"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "repo-data"
            output = root / "repository-health" / "workbench.md"
            output.parent.mkdir(parents=True)
            output.write_text("# validated owner report\n", encoding="utf-8")
            health = {
                "ok": True, "returncode": 0,
                "payload": {"status": "success", "output": str(output)},
            }
            with (
                patch("apps.workspace.weekly_governance._phase_root", return_value=root),
                patch("apps.workspace.weekly_governance.project_scope.project_ids", return_value=projects),
                patch("apps.workspace.weekly_governance._run_repo_health", return_value=health) as health_scan,
                patch("apps.workspace.weekly_governance._command", side_effect=[
                    {"ok": False, "returncode": 1}, {"ok": True, "returncode": 0},
                ]) as lifecycle,
                patch("apps.workspace.weekly_governance._owner_env", return_value={}),
            ):
                first = _repo_data_phase(cycle, at=at, dry_run=False)
                second = _repo_data_phase(cycle, at=at, dry_run=False)
                completed = _require_repo_bundle(cycle)
            self.assertEqual("failed", first["status"])
            self.assertEqual(["sn-lifecycle"], first["errors"])
            self.assertEqual("success", second["status"])
            health_scan.assert_called_once()
            self.assertEqual(2, lifecycle.call_count)
            self.assertTrue(completed["repository_health"][0]["reused"])
            self.assertEqual(health, completed["repository_health"][0]["result"])

    def test_health_reuse_rejects_invalid_completion_or_bundle(self) -> None:
        at = datetime(2026, 9, 5, 2, 0, tzinfo=TZ)
        cycle = cycle_for(at)
        projects = ["baigong"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "health.md"
            good = {
                "schema_version": "WeeklyEvidenceBundle/v1", "cycle_id": cycle.cycle_id,
                "window": {"start": cycle.start.isoformat(), "end": cycle.end.isoformat()},
                "generated_at": at.isoformat(),
                "repository_health": [{
                    "project_id": "workbench", "covered_projects": projects,
                    "result": {"ok": True, "returncode": 0,
                               "payload": {"status": "success", "output": str(output)}},
                }],
            }
            for case in ("valid", "command_failed", "nonzero", "execution_required", "bad_payload",
                         "wrong_output", "missing_report", "digest", "cycle", "window", "at", "projects",
                         "legacy_incomplete", "legacy_failed"):
                with self.subTest(case=case):
                    bundle = deepcopy(good)
                    entry = bundle["repository_health"][0]
                    result = entry["result"]
                    output.write_text("# report\n", encoding="utf-8")
                    if case == "command_failed":
                        result["ok"] = False
                    elif case == "nonzero":
                        result["returncode"] = 3
                    elif case == "execution_required":
                        result["payload"]["status"] = "execution_required"
                    elif case == "bad_payload":
                        result["payload"] = None
                    elif case == "wrong_output":
                        result["payload"]["output"] = str(root / "other.md")
                    elif case == "missing_report":
                        output.unlink()
                    elif case in {"cycle", "window", "at"}:
                        bundle[{"cycle": "cycle_id", "window": "window", "at": "generated_at"}[case]] = "other"
                    elif case == "projects":
                        entry["covered_projects"] = []
                    elif case.startswith("legacy_"):
                        entry["result"] = {"ok": True, "stage": "complete", "completed": result}
                        if case == "legacy_incomplete":
                            entry["result"]["stage"] = "prepare"
                        else:
                            result["ok"] = False
                    encoded = json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                    bundle["bundle_digest"] = "sha256:" + hashlib.sha256(encoded).hexdigest()
                    if case == "digest":
                        bundle["bundle_digest"] = "sha256:" + "0" * 64
                    (root / "bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
                    reused = _reusable_repository_health(cycle, root=root, output=output, project_ids=projects, at=at)
                    if case == "valid":
                        self.assertTrue(reused[0]["reused"])
                    else:
                        self.assertIsNone(reused)

    def test_learning_stops_after_session_failure(self) -> None:
        at = datetime(2026, 9, 6, 4, 0, tzinfo=TZ)
        cycle = cycle_for(at)
        calls: list[list[str]] = []

        def fake_command(argv, **_kwargs):
            calls.append(list(argv))
            if "session-digests" in argv:
                return {
                    "ok": False,
                    "returncode": 1,
                    "argv": argv,
                    "stdout": None,
                    "stderr": "session export failed",
                    "payload": {
                        "schema_version": "SessionDigestIndex/v1",
                        "cycle_id": cycle.cycle_id,
                        "window": {
                            "start": cycle.start.isoformat(),
                            "end": cycle.end.isoformat(),
                        },
                        "entries": [],
                        "archive_receipts": [],
                        "errors": ["session export failed"],
                    },
                }
            raise AssertionError(f"unexpected command: {argv}")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "learning"
            bundle = Path(temp) / "repo-data"
            bundle.mkdir(parents=True)
            (bundle / "result.json").write_text(
                json.dumps({"status": "success", "bundle_digest": "sha256:" + "a" * 64})
                + "\n",
                encoding="utf-8",
            )
            with (
                patch(
                    "apps.workspace.weekly_governance._require_repo_bundle",
                    return_value={"lifecycle": {"ok": True}},
                ),
                patch(
                    "apps.workspace.weekly_governance._phase_root",
                    return_value=root,
                ),
                patch(
                    "apps.workspace.weekly_governance._repo_data_result_path",
                    return_value=bundle / "result.json",
                ),
                patch(
                    "apps.workspace.weekly_governance._command",
                    side_effect=fake_command,
                ),
                patch(
                    "apps.workspace.weekly_governance._owner_env",
                    return_value={},
                ),
            ):
                result = _learning_phase(cycle, at=at, dry_run=False)

        self.assertEqual("failed", result["status"])
        self.assertTrue(result["memory"].get("skipped"))
        self.assertTrue(result["learning"].get("skipped"))
        self.assertEqual([], result["training"])
        self.assertEqual(1, len(calls))
        self.assertIn("session-digests", calls[0])
        self.assertEqual([
            "session export failed", "sn-finalize-session-digests", "sn-memory-index",
            "sn-learning-review", "sn-learning-candidate-list",
        ], result["errors"])


if __name__ == "__main__":
    unittest.main()
