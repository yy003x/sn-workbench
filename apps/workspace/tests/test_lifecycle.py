from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from apps.workspace.lifecycle import DataLifecycleError, LifecycleRuntime


TZ = ZoneInfo("Asia/Shanghai")


class DataLifecycleTest(unittest.TestCase):
    def _fixture(self, root: Path) -> tuple[Path, Path]:
        (root / "configs" / "projects").mkdir(parents=True)
        (root / "apps" / "workspace" / "conf").mkdir(parents=True)
        (root / "apps" / "workspace" / "conf" / "managers.yaml").write_text(
            "\n".join(
                [
                    "schema_version: 1",
                    "managers:",
                    "  demo:",
                    "    python_owner: apps/demo",
                    "    entrypoint: demo",
                    "    readback_command: demo status",
                    "  sn-lifecycle:",
                    "    python_owner: apps/workspace",
                    "    entrypoint: sn-lifecycle",
                    "    readback_command: sn-lifecycle status",
                    "  wb-repo:",
                    "    python_owner: apps/agent",
                    "    entrypoint: wb-repo",
                    "    readback_command: wb-repo health",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (root / "configs" / "projects" / "demo.yaml").write_text(
            "# 用途：测试项目。\ntitle: Demo\ndomain: test\n",
            encoding="utf-8",
        )
        (root / "configs" / "lifecycle.yaml").write_text(
            "\n".join(
                [
                    "# 用途：测试 lifecycle。",
                    "eligibility:",
                    "  cooldown_cycles: 1",
                    "domains:",
                    "  producer_outputs:",
                    "    enabled: true",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (root / "configs" / "skills.yaml").write_text(
            "\n".join(
                [
                    "# 用途：测试 skill data root。",
                    "skills:",
                    "  demo-producer:",
                    "    enabled: true",
                    "    projects: [demo]",
                    "    owner: demo",
                    "    data:",
                    "      output:",
                    "        outputs: <repo>/outputs/<project>/producer",
                    "  demo-consumer:",
                    "    enabled: true",
                    "    projects: [demo]",
                    "    owner: demo",
                    "    data:",
                    "      output:",
                    "        outputs: <repo>/outputs/<project>/consumer",
                    "  producer:",
                    "    enabled: true",
                    "    owner: demo",
                    "  consumer:",
                    "    enabled: true",
                    "    owner: demo",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        (root / "apps" / "workspace" / "conf" / "lifecycle.yaml").write_text(
            "\n".join(
                [
                    "schema_version: 1",
                    "scope:",
                    "  projects: registered",
                    "  source_registry: registered",
                    "archive:",
                    "  root: $WB_ROOT/archives",
                    "  format: tar.gz",
                    "  checksum: sha256",
                    "  minimum_free_space_ratio: 1.0",
                    "  quarantine_subdir: .quarantine",
                    "cleanup:",
                    "  quarantine_delete: explicit_confirmation",
                    "plans:",
                    "  scan_persistence: outputs/global/wb-lifecycle",
                    "legacy_owner_aliases:",
                    "  project-data-archive: sn-lifecycle",
                    "domains:",
                    "  producer_outputs:",
                    "    scope: project",
                    "    owner: sn-lifecycle",
                    "    action: archive",
                    "    adapters:",
                    "    - id: demo-context",
                    "      producer: demo-producer",
                    "      output_key: outputs",
                    "      relative_root: context",
                    "      partition_layout: daily",
                    "      consumer:",
                    "        producer: demo-consumer",
                    "        output_key: outputs",
                    "        required:",
                    "        - daily/{period}/day.md",
                    "        - daily/{period}/summary.md",
                    "        - daily/{period}/source-manifest.json",
                    "        manifest: daily/{period}/source-manifest.json",
                    "        manifest_source_id: daily-context",
                    "safety:",
                    "  max_inventory_entries_per_partition: 250000",
                    "  excluded_names: [active, current, pending, partial]",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        source = root / "outputs" / "demo" / "producer" / "context" / "2026-06-01"
        source.mkdir(parents=True)
        source_file = source / "context.json"
        source_file.write_text('{"ok": true}\n', encoding="utf-8")
        old_ts = datetime(2026, 6, 1, 12, tzinfo=TZ).timestamp()
        os.utime(source_file, (old_ts, old_ts))
        consumer = root / "outputs" / "demo" / "consumer" / "daily" / "2026-06-01"
        consumer.mkdir(parents=True)
        day_report = consumer / "day.md"
        day_report.write_text("# 日报\n", encoding="utf-8")
        summary = consumer / "summary.md"
        summary.write_text("# 每日工作摘要\n", encoding="utf-8")
        source_manifest = consumer / "source-manifest.json"
        source_manifest.write_text(
            json.dumps(
                {
                    "ok": True,
                    "blocking_errors": [],
                    "sources": [
                        {
                            "id": "daily-context",
                            "status": "ready",
                            "artifacts": [
                                {
                                    "path": source_file.relative_to(root).as_posix(),
                                    "sha256": sha256(
                                        source_file.read_bytes()
                                    ).hexdigest(),
                                }
                            ],
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        for path in (day_report, summary, source_manifest):
            os.utime(path, (old_ts + 1, old_ts + 1))
        return source, source_file

    def _add_daily_partition(self, root: Path, *, day: str) -> Path:
        source = root / "outputs" / "demo" / "producer" / "context" / day
        source.mkdir(parents=True)
        source_file = source / "context.json"
        source_file.write_text(f'{{"day": "{day}"}}\n', encoding="utf-8")
        consumer = root / "outputs" / "demo" / "consumer" / "daily" / day
        consumer.mkdir(parents=True)
        (consumer / "day.md").write_text(f"# {day} 日报\n", encoding="utf-8")
        (consumer / "summary.md").write_text(
            f"# {day} 每日工作摘要\n",
            encoding="utf-8",
        )
        (consumer / "source-manifest.json").write_text(
            json.dumps(
                {
                    "ok": True,
                    "blocking_errors": [],
                    "sources": [
                        {
                            "id": "daily-context",
                            "status": "ready",
                            "artifacts": [
                                {
                                    "path": source_file.relative_to(root).as_posix(),
                                    "sha256": sha256(
                                        source_file.read_bytes()
                                    ).hexdigest(),
                                }
                            ],
                        }
                    ],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        old_ts = datetime.fromisoformat(f"{day}T12:00:00").replace(
            tzinfo=TZ
        ).timestamp()
        for path in [source_file, *consumer.iterdir()]:
            os.utime(path, (old_ts, old_ts))
        return source

    def _add_domain(
        self,
        root: Path,
        *,
        domain: str,
        human: list[str],
        machine: list[str],
    ) -> None:
        policy = root / "configs" / "lifecycle.yaml"
        policy.write_text(
            policy.read_text(encoding="utf-8")
            + "\n".join([f"  {domain}:", *human, ""]),
            encoding="utf-8",
        )
        machine_path = root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
        text = machine_path.read_text(encoding="utf-8")
        machine_path.write_text(
            text.replace(
                "safety:\n",
                "\n".join([f"  {domain}:", *machine, "safety:", ""]),
            ),
            encoding="utf-8",
        )

    def test_first_run_is_baseline_and_second_run_archives_to_quarantine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            first = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            self.assertTrue(first["ok"])
            self.assertEqual(first["status"], "baseline")
            self.assertTrue(source.is_dir())
            self.assertEqual(first["archived_count"], 0)

            second = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            self.assertTrue(second["ok"])
            self.assertEqual(second["status"], "success")
            self.assertEqual(second["archived_count"], 1)
            self.assertFalse(source.exists())
            archived = second["domains"][0]["archived"][0]
            self.assertTrue((root / archived["archive"]).is_file())
            self.assertTrue((root / archived["manifest"]).is_file())
            self.assertTrue((root / archived["quarantine"]).is_dir())

    def test_owner_cleanup_action_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            machine = (
                root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            )
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "    action: archive",
                    "    action: owner_cleanup",
                    1,
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "domains.producer_outputs.action is invalid",
            ):
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )

    def test_machine_domain_owner_must_be_registered_manager(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            machine = (
                root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            )
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "    owner: sn-lifecycle",
                    "    owner: unregistered-owner",
                    1,
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "owner is not a registered manager",
            ):
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )

    def test_legacy_owner_alias_must_target_registered_manager(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            machine = (
                root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            )
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "project-data-archive: sn-lifecycle",
                    "project-data-archive: unknown-manager",
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "must target a registered manager",
            ):
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )

    def test_restore_fails_closed_then_restores_verified_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            )
            result = runtime.run(projects=["demo"], scheduled=True)
            period = result["domains"][0]["archived"][0]["period"]

            restored = runtime.restore(
                project_id="demo",
                domain="producer_outputs",
                period=period,
            )

            self.assertTrue(restored["ok"])
            self.assertEqual(
                (source / "context.json").read_text(encoding="utf-8"),
                '{"ok": true}\n',
            )
            with self.assertRaises(DataLifecycleError):
                runtime.restore(
                    project_id="demo",
                    domain="producer_outputs",
                    period=period,
                )

    def test_symlink_partition_is_reported_and_never_planned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, source_file = self._fixture(root)
            target = root / "outside"
            target.mkdir()
            source_file.unlink()
            source.rmdir()
            source.symlink_to(target, target_is_directory=True)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="test",
                window_end=runtime.at,
            )

            partition = plan["domains"][0]["partitions"][0]
            self.assertEqual(partition["classification"], "baseline")
            self.assertTrue(partition["blockers"])
            self.assertEqual(plan["manual_actions"], [])

    def test_archive_source_outside_registered_outputs_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            skills = root / "configs" / "skills.yaml"
            skills.write_text(
                skills.read_text(encoding="utf-8").replace(
                    "<repo>/outputs/<project>/producer",
                    "<repo>/documents",
                ),
                encoding="utf-8",
            )
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            with self.assertRaises(DataLifecycleError):
                runtime.scan(projects=["demo"])

    def test_configured_output_root_must_resolve_to_absolute_project_output(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            (root / "configs" / "producer.yaml").write_text(
                "output_root: outputs/demo/producer\n",
                encoding="utf-8",
            )
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "does not resolve to an absolute path",
            ):
                runtime._configured_output_root(
                    project_id="demo",
                    config={
                        "path": "configs/producer.yaml",
                        "key": "output_root",
                    },
                )

    def test_legacy_human_machine_fields_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            policy = root / "configs" / "lifecycle.yaml"
            policy.write_text(
                policy.read_text(encoding="utf-8") + "projects: registered\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "only eligibility and domains",
            ):
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )

    def test_manual_apply_and_cleanup_require_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            with self.assertRaises(DataLifecycleError):
                runtime.apply(
                    plan_path=root / "outputs" / "missing.json",
                    confirmed=False,
                )
            with self.assertRaises(DataLifecycleError):
                runtime.cleanup(
                    plan_path=root / "outputs" / "missing.json",
                    confirmed=False,
                )

    def test_status_reports_uninitialized_domains_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            status = runtime.status(projects=["demo"])

            self.assertTrue(status["ok"])
            self.assertEqual(status["domains"][0]["status"], "uninitialized")
            self.assertFalse((root / "runs").exists())

    def test_scan_persists_confirmable_plan_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            preview = runtime.scan(projects=["demo"])

            self.assertTrue(preview["persisted"])
            plan_path = root / preview["plan"]
            self.assertTrue(plan_path.is_file())
            self.assertEqual(preview["manual_action_count"], 1)
            applied = runtime.apply(plan_path=plan_path, confirmed=True)
            self.assertEqual(applied["status"], "archived")
            self.assertFalse(source.exists())

    def test_scan_can_remain_non_persistent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            preview = runtime.scan(projects=["demo"], persist=False)

            self.assertFalse(preview["persisted"])
            self.assertFalse((root / "outputs" / "wb-lifecycle").exists())

    def test_status_detects_config_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            policy = root / "configs" / "lifecycle.yaml"
            policy.write_text(
                policy.read_text(encoding="utf-8").replace(
                    "cooldown_cycles: 1", "cooldown_cycles: 2"
                ),
                encoding="utf-8",
            )

            status = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 2, 1, tzinfo=TZ),
            ).status(projects=["demo"])

            self.assertEqual(status["domains"][0]["status"], "config_drift")
            self.assertTrue(status["domains"][0]["config_drift"])

    def test_config_drift_forces_safe_rebaseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            policy = root / "configs" / "lifecycle.yaml"
            policy.write_text(
                policy.read_text(encoding="utf-8").replace(
                    "cooldown_cycles: 1", "cooldown_cycles: 2"
                ),
                encoding="utf-8",
            )

            result = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            self.assertEqual(result["status"], "baseline")
            self.assertEqual(result["archived_count"], 0)
            self.assertTrue(source.is_dir())

    def test_source_registry_change_invalidates_persisted_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            skills = root / "configs" / "skills.yaml"
            skills.write_text(
                skills.read_text(encoding="utf-8").replace(
                    "<project>/producer",
                    "<project>/replacement",
                ),
                encoding="utf-8",
            )

            changed = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 2, tzinfo=TZ),
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "config changed after planning",
            ):
                changed.apply(
                    plan_path=root / preview["plan"],
                    confirmed=True,
                )

    def test_legacy_owner_alias_change_invalidates_persisted_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            machine = (
                root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            )
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "project-data-archive: sn-lifecycle",
                    "project-data-archive: wb-repo",
                ),
                encoding="utf-8",
            )

            changed = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 2, tzinfo=TZ),
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "config changed after planning",
            ):
                changed.apply(
                    plan_path=root / preview["plan"],
                    confirmed=True,
                )

    def test_apply_rechecks_consumer_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            (
                root
                / "outputs"
                / "demo"
                / "consumer"
                / "daily"
                / "2026-06-01"
                / "source-manifest.json"
            ).unlink()

            with self.assertRaisesRegex(
                DataLifecycleError,
                "consumer evidence changed",
            ):
                runtime.apply(
                    plan_path=root / preview["plan"],
                    confirmed=True,
                )

            self.assertTrue(source.is_dir())

    def test_scheduled_window_reuses_complete_covering_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            at = datetime(2026, 7, 1, 1, tzinfo=TZ)
            first = LifecycleRuntime(root=root, at=at).run(
                projects=["demo"],
                scheduled=True,
            )

            replay = LifecycleRuntime(root=root, at=at).run(
                projects=["demo"],
                scheduled=True,
            )

            self.assertTrue(replay["ok"])
            self.assertTrue(replay["reused"])
            self.assertEqual(first["run_id"], replay["run_id"])
            self.assertEqual(first["window_end"], replay["window_end"])
            self.assertEqual(at.isoformat(), replay["requested_window_end"])

    def test_scheduled_replay_blocks_mixed_cursor_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="repo_facts",
                human=["    enabled: true"],
                machine=[
                    "    scope: repo",
                    "    owner: wb-repo",
                    "    action: inventory_only",
                    "    roots: [facts]",
                    "    layout: children",
                    "    git_tracked_only: false",
                ],
            )
            (root / "facts" / "stable").mkdir(parents=True)
            (root / "facts" / "stable" / "fact.md").write_text(
                "fact\n", encoding="utf-8"
            )
            at = datetime(2026, 7, 1, 1, tzinfo=TZ)
            runtime = LifecycleRuntime(root=root, at=at)
            runtime.run(projects=["demo"], scheduled=True)
            cursor_path = runtime._cursor_path("global", "repo_facts")
            cursor = json.loads(cursor_path.read_text(encoding="utf-8"))
            cursor["window_end"] = datetime(
                2026, 6, 30, 1, tzinfo=TZ
            ).isoformat()
            cursor_path.write_text(
                json.dumps(cursor, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "mixed lifecycle cursor windows",
            ):
                LifecycleRuntime(root=root, at=at).run(
                    projects=["demo"], scheduled=True
                )

    def test_quarantine_subdir_must_be_one_safe_segment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            machine = root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "quarantine_subdir: .quarantine",
                    "quarantine_subdir: ../escape",
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "one safe path segment",
            ):
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )

    def test_config_fingerprint_normalizes_yaml_date_scalars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            (root / "configs" / "report.yaml").write_text(
                "\n".join(
                    [
                        "output_root: <repo>/outputs/<project>/consumer",
                        "bootstrap: 2026-07-24",
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            machine = root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "      partition_layout: daily",
                    "\n".join(
                        [
                            "      partition_layout: daily",
                            "      dependency:",
                            "        path: configs/report.yaml",
                        ]
                    ),
                ),
                encoding="utf-8",
            )

            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            self.assertEqual(len(runtime.config_fingerprint), 64)

    def test_state_paths_are_permanently_excluded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            machine = root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "excluded_names: [active, current, pending, partial]",
                    "excluded_names: [active, current, pending, partial, state]",
                ),
                encoding="utf-8",
            )
            state = root / "runs" / "global" / "owner" / "state"
            state.mkdir(parents=True)
            (state / "cursor.json").write_text("{}\n", encoding="utf-8")
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            files, blockers = runtime._scan_files(state.parent)

            self.assertEqual(files, [])
            self.assertTrue(any(item.startswith("protected:") for item in blockers))

    def test_protected_descendant_blocks_parent_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, _ = self._fixture(root)
            pending = source / "pending"
            pending.mkdir()
            (pending / "live.json").write_text('{"active": true}\n', encoding="utf-8")
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="protected-descendant",
                window_end=runtime.at,
            )

            unit = plan["domains"][0]
            partition = unit["partitions"][0]
            self.assertIn("unsafe_entry", partition["reasons"])
            self.assertTrue(
                any(item.startswith("protected:") for item in partition["blockers"])
            )
            self.assertEqual(plan["scheduled_actions"], [])
            self.assertEqual(plan["manual_actions"], [])

    def test_git_tracked_producer_output_never_becomes_archive_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, source_file = self._fixture(root)
            (root / ".git").mkdir()
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            tracked = source_file.relative_to(root).as_posix()
            runtime._tracked_paths = {tracked}

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="tracked-output",
                window_end=runtime.at,
            )

            partition = plan["domains"][0]["partitions"][0]
            self.assertIn(f"git_tracked:{tracked}", partition["blockers"])
            self.assertEqual(plan["scheduled_actions"], [])
            self.assertEqual(plan["manual_actions"], [])

    def test_stale_consumer_manifest_never_allows_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, source_file = self._fixture(root)
            source_file.write_text('{"ok": true, "revision": 2}\n', encoding="utf-8")
            newer = datetime(2026, 8, 1, 0, tzinfo=TZ).timestamp()
            os.utime(source_file, (newer, newer))
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            )

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="stale-consumer",
                window_end=runtime.at,
            )

            partition = plan["domains"][0]["partitions"][0]
            self.assertEqual(partition["consumer_evidence"], [])
            self.assertIn("missing_consumer_evidence", partition["reasons"])
            self.assertEqual(plan["scheduled_actions"], [])
            self.assertEqual(plan["manual_actions"], [])
            self.assertTrue(source.is_dir())

    def test_repo_inventory_never_plans_actions_and_excludes_active_data(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="repo_facts",
                human=["    enabled: true"],
                machine=[
                    "    scope: repo",
                    "    owner: wb-repo",
                    "    action: inventory_only",
                    "    roots: [facts]",
                    "    layout: children",
                    "    git_tracked_only: true",
                ],
            )
            tracked = root / "facts" / "tracked"
            tracked.mkdir(parents=True)
            (tracked / "fact.md").write_text("fact\n", encoding="utf-8")
            untracked = root / "facts" / "untracked"
            untracked.mkdir()
            (untracked / "draft.md").write_text("draft\n", encoding="utf-8")
            active = root / "facts" / "active"
            active.mkdir()
            (active / "live.md").write_text("live\n", encoding="utf-8")
            with patch(
                "apps.workspace.lifecycle.subprocess.run",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout=b"facts/tracked/fact.md\0",
                    stderr=b"",
                ),
            ):
                runtime = LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 7, 1, 1, tzinfo=TZ),
                )
                plan, _ = runtime.build_plan(
                    projects=["demo"],
                    run_id="repo-inventory",
                    window_end=runtime.at,
                )

            unit = next(
                item for item in plan["domains"] if item["domain"] == "repo_facts"
            )
            self.assertEqual(unit["project_id"], "global")
            self.assertEqual(
                [item["period"] for item in unit["partitions"]],
                ["tracked", "untracked"],
            )
            self.assertEqual(unit["partitions"][0]["file_count"], 1)
            self.assertEqual(unit["partitions"][1]["file_count"], 0)
            self.assertEqual(plan["scheduled_actions"], [])
            self.assertEqual(plan["manual_actions"], [plan["manual_actions"][0]])
            self.assertNotIn(
                "repo_facts",
                {item["domain"] for item in plan["manual_actions"]},
            )

    def test_repo_rebuildable_is_aggregate_candidate_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="repo_rebuildable",
                human=["    enabled: true"],
                machine=[
                    "    scope: repo",
                    "    owner: sn-lifecycle",
                    "    action: candidate_only",
                    "    roots: [.cache/pycache, .venv]",
                    "    layout: self",
                ],
            )
            cache_file = root / ".cache" / "pycache" / "cache.bin"
            cache_file.parent.mkdir(parents=True)
            cache_file.write_bytes(b"cache")
            venv_file = root / ".venv" / "lib" / "dependency.py"
            venv_file.parent.mkdir(parents=True)
            venv_file.write_text("dependency = True\n", encoding="utf-8")
            old_ts = datetime(2026, 6, 1, 12, tzinfo=TZ).timestamp()
            os.utime(cache_file, (old_ts, old_ts))
            os.utime(venv_file, (old_ts, old_ts))

            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            second = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            unit = next(
                item
                for item in second["domains"]
                if item["domain"] == "repo_rebuildable"
            )
            self.assertEqual(unit["candidate_count"], 2)
            self.assertEqual(unit["scheduled_action_count"], 0)
            self.assertEqual(
                {item["owner"] for item in unit["owner_handoffs"]},
                {"sn-lifecycle"},
            )
            cursor = json.loads(
                (
                    root
                    / "runs"
                    / "global"
                    / "sn-lifecycle"
                    / "state"
                    / "repo_rebuildable"
                    / "cursor.json"
                ).read_text(encoding="utf-8")
            )
            inventory = json.loads(
                (root / cursor["inventory_ref"]).read_text(encoding="utf-8")
            )
            self.assertEqual(inventory["inventory_detail"], "aggregate")
            self.assertTrue(
                all("files" not in item for item in inventory["partitions"])
            )

    def test_registered_output_handoff_resolves_skill_to_canonical_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="registered_outputs",
                human=["    enabled: true"],
                machine=[
                    "    scope: project",
                    "    owner: wb-repo",
                    "    action: candidate_only",
                    "    project_path_key: outputs",
                    "    layout: children",
                    "    owner_from_partition: true",
                ],
            )
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            result = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(
                projects=["demo"],
                scheduled=True,
            )

            unit = next(
                item
                for item in result["domains"]
                if item["domain"] == "registered_outputs"
            )
            self.assertEqual(
                {item["source_owner"] for item in unit["owner_handoffs"]},
                {"consumer", "producer"},
            )
            self.assertEqual(
                {item["owner"] for item in unit["owner_handoffs"]},
                {"demo"},
            )
            self.assertEqual(
                {item["owner_resolution"] for item in unit["owner_handoffs"]},
                {"skill"},
            )
            self.assertEqual(unit["diagnostics"], [])

    def test_legacy_owner_alias_resolves_exactly_to_canonical_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="stale_runs",
                human=["    enabled: true"],
                machine=[
                    "    scope: project",
                    "    owner: wb-repo",
                    "    action: candidate_only",
                    "    project_path_key: runs",
                    "    exclude_segments: [active, state, current]",
                ],
            )
            legacy_run = root / "runs" / "demo" / "project-data-archive"
            legacy_run.mkdir(parents=True)
            state = legacy_run / "state.json"
            state.write_text("{}\n", encoding="utf-8")
            old_ts = datetime(2026, 6, 1, 12, tzinfo=TZ).timestamp()
            os.utime(state, (old_ts, old_ts))
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            result = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            unit = next(
                item
                for item in result["domains"]
                if item["domain"] == "stale_runs"
            )
            self.assertEqual(unit["status"], "success")
            self.assertEqual(unit["diagnostics"], [])
            self.assertEqual(
                unit["owner_handoffs"],
                [
                    {
                        "project_id": "demo",
                        "domain": "stale_runs",
                        "owner": "sn-lifecycle",
                        "source_owner": "project-data-archive",
                        "owner_resolution": "legacy_alias",
                        "path": "runs/demo/project-data-archive/state.json",
                        "reason": "candidate",
                    }
                ],
            )
            self.assertFalse(
                LifecycleRuntime(
                    root=root,
                    at=datetime(2026, 9, 1, 1, tzinfo=TZ),
                )._canonical_handoff_owner("other-legacy-owner")["ok"]
            )

    def test_unknown_partition_owner_blocks_handoff_and_cursor_advance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="registered_outputs",
                human=["    enabled: true"],
                machine=[
                    "    scope: project",
                    "    owner: wb-repo",
                    "    action: candidate_only",
                    "    project_path_key: outputs",
                    "    layout: children",
                    "    owner_from_partition: true",
                ],
            )
            unknown = root / "outputs" / "demo" / "unregistered-output"
            unknown.mkdir()
            unknown_result = unknown / "result.json"
            unknown_result.write_text("{}\n", encoding="utf-8")
            old_ts = datetime(2026, 6, 1, 12, tzinfo=TZ).timestamp()
            os.utime(unknown_result, (old_ts, old_ts))
            LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            result = LifecycleRuntime(
                root=root,
                at=datetime(2026, 8, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)

            unit = next(
                item
                for item in result["domains"]
                if item["domain"] == "registered_outputs"
            )
            self.assertEqual(result["status"], "partial")
            self.assertEqual(unit["status"], "blocked")
            self.assertNotIn(
                "unregistered-output",
                {item["source_owner"] for item in unit["owner_handoffs"]},
            )
            self.assertEqual(
                unit["diagnostics"][0]["code"],
                "unknown_owner",
            )
            self.assertEqual(
                unit["diagnostics"][0]["source_owner"],
                "unregistered-output",
            )
            plan = json.loads((root / result["plan"]).read_text(encoding="utf-8"))
            partition = next(
                item
                for domain in plan["domains"]
                if domain["domain"] == "registered_outputs"
                for item in domain["partitions"]
                if item["owner"] == "unregistered-output"
            )
            self.assertIn(
                "unknown_owner:unregistered-output",
                partition["blockers"],
            )
            cursor = json.loads(
                (
                    root
                    / "runs"
                    / "demo"
                    / "sn-lifecycle"
                    / "state"
                    / "registered_outputs"
                    / "cursor.json"
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(
                cursor["window_end"],
                datetime(2026, 7, 1, 1, tzinfo=TZ).isoformat(),
            )

    def test_repo_rebuildable_external_symlink_is_a_partition_blocker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="repo_rebuildable",
                human=["    enabled: true"],
                machine=[
                    "    scope: repo",
                    "    owner: sn-lifecycle",
                    "    action: candidate_only",
                    "    roots: [.venv]",
                    "    layout: self",
                ],
            )
            binary = root / ".venv" / "bin"
            binary.mkdir(parents=True)
            (binary / "python").symlink_to("/usr/bin/python3")
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="external-symlink",
                window_end=runtime.at,
            )

            unit = next(
                item
                for item in plan["domains"]
                if item["domain"] == "repo_rebuildable"
            )
            self.assertEqual(unit["scheduled_actions"], [])
            self.assertIn(
                "symlink:.venv/bin/python",
                unit["partitions"][0]["blockers"],
            )

    def test_repo_inventory_budget_truncates_and_blocks_partition(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_domain(
                root,
                domain="repo_rebuildable",
                human=["    enabled: true"],
                machine=[
                    "    scope: repo",
                    "    owner: sn-lifecycle",
                    "    action: candidate_only",
                    "    roots: [.cache/pycache]",
                    "    layout: self",
                ],
            )
            machine = (
                root / "apps" / "workspace" / "conf" / "lifecycle.yaml"
            )
            machine.write_text(
                machine.read_text(encoding="utf-8").replace(
                    "max_inventory_entries_per_partition: 250000",
                    "max_inventory_entries_per_partition: 2",
                ),
                encoding="utf-8",
            )
            cache = root / ".cache" / "pycache"
            cache.mkdir(parents=True)
            for index in range(3):
                (cache / f"{index}.bin").write_bytes(str(index).encode())
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )

            plan, _ = runtime.build_plan(
                projects=["demo"],
                run_id="inventory-budget",
                window_end=runtime.at,
            )

            unit = next(
                item
                for item in plan["domains"]
                if item["domain"] == "repo_rebuildable"
            )
            self.assertIn(
                "inventory_truncated:2",
                unit["partitions"][0]["blockers"],
            )
            self.assertEqual(unit["scheduled_actions"], [])

    def test_cleanup_updates_plan_with_completed_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            applied = runtime.apply(plan_path=root / preview["plan"], confirmed=True)
            cleanup_path = root / applied["cleanup_plan"]

            cleaned = runtime.cleanup(plan_path=cleanup_path, confirmed=True)
            audit = json.loads(cleanup_path.read_text(encoding="utf-8"))

            self.assertEqual(cleaned["status"], "cleaned")
            self.assertEqual(audit["status"], "completed")
            self.assertFalse(audit["confirmation_required"])
            self.assertEqual(audit["removed_count"], 1)
            self.assertEqual(audit["entries"][0]["cleanup"]["status"], "removed")

    def test_cleanup_checkpoints_partial_failure_and_resumes_two_entries(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_daily_partition(root, day="2026-06-02")
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            applied = runtime.apply(plan_path=root / preview["plan"], confirmed=True)
            cleanup_path = root / applied["cleanup_plan"]
            quarantines = [
                root / item["quarantine"] for item in applied["archived"]
            ]
            original_rmtree = shutil.rmtree

            def fail_second(path: str | Path, *args: object, **kwargs: object) -> None:
                if Path(path).resolve(strict=False) == quarantines[1].resolve(
                    strict=False
                ):
                    raise OSError("simulated second-entry failure")
                original_rmtree(path, *args, **kwargs)

            with patch(
                "apps.workspace.lifecycle.shutil.rmtree",
                side_effect=fail_second,
            ):
                with self.assertRaisesRegex(
                    OSError,
                    "simulated second-entry failure",
                ):
                    runtime.cleanup(plan_path=cleanup_path, confirmed=True)

            partial = json.loads(cleanup_path.read_text(encoding="utf-8"))
            self.assertEqual(partial["status"], "partial")
            self.assertTrue(partial["confirmation_required"])
            self.assertEqual(partial["removed_count"], 1)
            self.assertEqual(
                [item["cleanup"]["status"] for item in partial["entries"]],
                ["removed", "failed"],
            )
            self.assertFalse(quarantines[0].exists())
            self.assertTrue(quarantines[1].is_dir())

            cleaned = runtime.cleanup(plan_path=cleanup_path, confirmed=True)
            completed = json.loads(cleanup_path.read_text(encoding="utf-8"))

            self.assertEqual(cleaned["status"], "cleaned")
            self.assertEqual(cleaned["removed_count"], 2)
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(
                [item["cleanup"]["status"] for item in completed["entries"]],
                ["removed", "removed"],
            )
            self.assertFalse(any(path.exists() for path in quarantines))

    def test_cleanup_never_accepts_unknown_missing_entry_as_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            self._add_daily_partition(root, day="2026-06-02")
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            applied = runtime.apply(plan_path=root / preview["plan"], confirmed=True)
            cleanup_path = root / applied["cleanup_plan"]
            quarantines = [
                root / item["quarantine"] for item in applied["archived"]
            ]
            original_rmtree = shutil.rmtree

            def remove_then_fail(
                path: str | Path,
                *args: object,
                **kwargs: object,
            ) -> None:
                original_rmtree(path, *args, **kwargs)
                raise OSError("simulated crash before completed checkpoint")

            with patch(
                "apps.workspace.lifecycle.shutil.rmtree",
                side_effect=remove_then_fail,
            ):
                with self.assertRaisesRegex(
                    OSError,
                    "simulated crash before completed checkpoint",
                ):
                    runtime.cleanup(plan_path=cleanup_path, confirmed=True)

            partial = json.loads(cleanup_path.read_text(encoding="utf-8"))
            self.assertEqual(partial["status"], "partial")
            self.assertEqual(
                partial["entries"][0]["cleanup"]["status"],
                "unknown_missing",
            )
            self.assertFalse(quarantines[0].exists())
            self.assertTrue(quarantines[1].is_dir())

            with self.assertRaisesRegex(
                DataLifecycleError,
                "missing without a completed checkpoint",
            ):
                runtime.cleanup(plan_path=cleanup_path, confirmed=True)

            retried = json.loads(cleanup_path.read_text(encoding="utf-8"))
            self.assertEqual(retried["status"], "partial")
            self.assertEqual(retried["removed_count"], 0)
            self.assertEqual(
                retried["entries"][0]["cleanup"]["status"],
                "unknown_missing",
            )
            self.assertTrue(quarantines[1].is_dir())

    def test_cleanup_rejects_quarantine_changed_after_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            runtime = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            )
            preview = runtime.scan(projects=["demo"])
            applied = runtime.apply(plan_path=root / preview["plan"], confirmed=True)
            cleanup_path = root / applied["cleanup_plan"]
            quarantine = root / applied["archived"][0]["quarantine"]
            (quarantine / "late-result.md").write_text(
                "not archived\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(
                DataLifecycleError,
                "file set mismatch",
            ):
                runtime.cleanup(plan_path=cleanup_path, confirmed=True)

            self.assertTrue((quarantine / "late-result.md").is_file())
            audit = json.loads(cleanup_path.read_text(encoding="utf-8"))
            self.assertEqual(audit["status"], "partial")
            self.assertEqual(audit["entries"][0]["cleanup"]["status"], "failed")

    def test_cleanup_plan_digest_is_machine_readable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root)
            result = LifecycleRuntime(
                root=root,
                at=datetime(2026, 7, 1, 1, tzinfo=TZ),
            ).run(projects=["demo"], scheduled=True)
            cleanup_path = root / result["cleanup_plan"]
            cleanup = json.loads(cleanup_path.read_text(encoding="utf-8"))

            self.assertEqual(
                cleanup["schema_version"],
                "wb-lifecycle-cleanup-plan.v1",
            )
            self.assertEqual(cleanup["status"], "not_required")
            self.assertFalse(cleanup["confirmation_required"])


if __name__ == "__main__":
    unittest.main()
