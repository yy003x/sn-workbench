from __future__ import annotations

from argparse import Namespace
from contextlib import redirect_stdout
from datetime import datetime
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch

from apps.api.workbench import workbench_tasks_payload
from apps.schedule.cli import cmd_doctor, cmd_enable, cmd_reconcile, cmd_run
from apps.schedule.config import SchedulerConfig
from apps.schedule.doctor import run_doctor
from apps.schedule.launchd import (
    enable_job,
    reconcile_orphaned_jobs,
    run_job_once,
)
from apps.schedule.registry import (
    Job,
    active_project_ids,
    apscheduler_weekday,
    get_job,
    job_is_active,
    job_is_runnable,
    launchd_weekday,
    load_jobs,
    validate_jobs,
)
from apps.schedule.renderer import build_plist, render_plist
from apps.schedule.runner import run_job, task_spec_for_job, trigger_for_job
from apps.workspace.task.service import ROOT, _command_env
from apps.workspace.config_layers import load_document
from apps.workspace.paths import wb_venv_bin


EXPECTED_TASKS = {'weekly-governance-job': {'project': 'workbench',
                           'owner_project': '',
                           'command': ['.bin/agent_python',
                                       'wb-weekly-governance',
                                       'run',
                                       '--phase',
                                       'repo-data',
                                       '--json'],
                           'timeout': 7200,
                           'required_executables': ['codex'],
                           'frequency': '0 2 * * 6',
                           'trigger': {'type': 'calendar',
                                       'entries': [{'weekday': 'sat',
                                                    'hour': 2,
                                                    'minute': 0}]}},
 'weekly-learning-job': {'project': 'workbench',
                         'owner_project': '',
                         'command': ['.bin/agent_python',
                                     'wb-weekly-governance',
                                     'run',
                                     '--phase',
                                     'learning',
                                     '--json'],
                         'timeout': 7200,
                         'required_executables': [],
                         'frequency': '0 4 * * 0',
                         'trigger': {'type': 'calendar',
                                     'entries': [{'weekday': 'sun', 'hour': 4, 'minute': 0}]}}}


def config_with_disabled(job_id: str) -> SchedulerConfig:
    config = SchedulerConfig.load()
    jobs = []
    for item in config.jobs:
        raw = dict(item)
        if raw.get("id") == job_id:
            raw["enabled"] = False
        jobs.append(raw)
    return replace(config, jobs=jobs)


def config_with_enabled(job_id: str) -> SchedulerConfig:
    config = SchedulerConfig.load()
    jobs = []
    for item in config.jobs:
        raw = dict(item)
        if raw.get("id") == job_id:
            raw["enabled"] = True
        jobs.append(raw)
    return replace(config, jobs=jobs)


class SchedulerTaskIntegrationTest(unittest.TestCase):
    def test_config_uses_single_human_source_and_machine_bindings(self) -> None:
        config = SchedulerConfig.load()

        self.assertTrue(config.enabled)
        self.assertEqual((), config.active_projects)
        self.assertEqual(
            "configs/schedule.yaml.enabled_projects",
            config.active_projects_source,
        )
        self.assertEqual(2, len(config.jobs))
        self.assertTrue(
            all(str(item.get("id", "")).endswith("-job") for item in config.jobs)
        )
        self.assertEqual(
            set(),
            {
                str(item.get("id"))
                for item in config.jobs
                if item.get("enabled") is False
            },
        )
        self.assertEqual(
            {"configs/schedule.yaml"},
            {source.path for source in config.job_sources},
        )
        self.assertEqual(
            {"workbench"},
            {str(item.get("project")) for item in config.jobs},
        )
        self.assertTrue(
            all(
                "schedule" not in item
                and "action" not in item
                and "sources" not in item
                and "frequency" not in item
                and "trigger" not in item
                for item in config.jobs
            )
        )
        self.assertTrue(
            all(
                isinstance(binding.get("cron"), (str, list))
                and isinstance(binding.get("action"), dict)
                and isinstance(binding.get("sources"), list)
                for binding in config.bindings.values()
            )
        )
        self.assertEqual(
            "apps/schedule/conf/task-bindings.json",
            config.binding_source.path,
        )

    def test_project_configs_do_not_duplicate_scheduler_jobs(self) -> None:
        for project_id in ("global",):
            with self.subTest(project_id=project_id):
                payload = load_document(
                    ROOT / "configs" / "projects" / f"{project_id}.yaml"
                )
                self.assertNotIn("schedule", payload)

    def test_api_reads_project_scoped_jobs(self) -> None:
        with patch("apps.api.workbench.list_runtime_runs", return_value=[]):
            payload = workbench_tasks_payload("global")

        self.assertEqual(payload["source"], "configs/schedule.yaml")
        self.assertEqual(payload["summary"]["total"], 2)
        self.assertEqual(payload["summary"]["enabled"], 2)
        self.assertEqual(payload["summary"]["all_projects_total"], 2)
        self.assertEqual({task["project"] for task in payload["tasks"]}, {"workbench"})
        self.assertEqual({task["owner"] for task in payload["tasks"]}, {"workbench"})
        for task in payload["tasks"]:
            self.assertTrue(task["enabled"])
            self.assertTrue(task["frequency"])
            self.assertEqual(task["trigger"], EXPECTED_TASKS[task["id"]]["trigger"])

    def test_all_migrated_tasks_preserve_execution_contract(self) -> None:
        errors, _ = validate_jobs()
        self.assertEqual([], errors)
        self.assertEqual(set(EXPECTED_TASKS), {job.id for job in load_jobs()})

        for job_id, expected in EXPECTED_TASKS.items():
            with self.subTest(job_id=job_id):
                job = get_job(job_id)
                self.assertEqual(expected["project"], job.project)
                self.assertEqual(
                    expected.get("owner_project", expected["project"]),
                    job.owner_project,
                )
                self.assertEqual(expected["command"], job.command)
                self.assertEqual(expected["timeout"], job.task["timeout_seconds"])
                self.assertEqual(
                    tuple(expected.get("required_executables", [])),
                    job.required_executables,
                )
                self.assertEqual(
                    expected.get("scheduled_date_arg", ""),
                    job.scheduled_date_arg,
                )
                self.assertEqual(
                    expected.get("scheduled_date_offset_days", 0),
                    job.scheduled_date_offset_days,
                )
                self.assertEqual(expected["frequency"], job.frequency)
                self.assertEqual(expected["trigger"], job.trigger)
                self.assertEqual(expected.get("run_at_load", False), job.run_at_load)
                self.assertFalse(job.keep_alive)
                self.assertEqual(ROOT, job.workdir)

    def test_governance_review_is_a_global_owner_correct_task(self) -> None:
        config = replace(SchedulerConfig.load(), active_projects=())
        job = get_job("weekly-learning-job", config)
        spec = task_spec_for_job(job)

        self.assertEqual("workbench", job.project)
        self.assertEqual("", job.owner_project)
        self.assertEqual("workspace", job.owner_app)
        self.assertEqual("wb-weekly-governance", job.workflow_id)
        self.assertEqual("wb-weekly-governance", job.execution_owner)
        self.assertTrue(job_is_active(job, config))
        self.assertTrue(job_is_runnable(job, config))
        self.assertNotIn("project_id", spec)
        self.assertNotIn("WB_PROJECT", spec["env"])

    def test_schedule_config_rejects_unknown_and_duplicate_projects(self) -> None:
        config = SchedulerConfig.load()

        with self.assertRaisesRegex(
            ValueError,
            "enabled_projects contains unknown project",
        ):
            active_project_ids(
                replace(config, active_projects=("unknown-project",))
            )
        with self.assertRaisesRegex(
            ValueError,
            "enabled_projects contains duplicate project ids",
        ):
            active_project_ids(
                replace(config, active_projects=("global", "global"))
            )

    def test_workbench_job_is_independent_from_active_projects(self) -> None:
        config = replace(SchedulerConfig.load(), active_projects=())
        job = Job(
            {
                "id": "global-smoke",
                "project": "workbench",
                "name": "全局 smoke",
                "description": "验证全局任务作用域。",
                "enabled": True,
                "_source": "configs/schedule.yaml",
            },
            {
                "owner_app": "workspace",
                "cron": "0 * * * *",
                "action": {"target": "workspace", "operation": "smoke"},
                "sources": [],
                "task": {
                    "type": "command",
                    "command": [".bin/agent_python", "--help"],
                    "timeout_seconds": 30,
                },
            },
        )

        self.assertEqual("workbench", job.owner)
        self.assertTrue(job_is_active(job, config))
        self.assertTrue(job_is_runnable(job, config))

    def test_job_project_must_be_registered_or_workbench(self) -> None:
        config = SchedulerConfig.load()
        jobs = []
        for item in config.jobs:
            raw = dict(item)
            if raw.get("id") == "weekly-learning-job":
                raw["project"] = "unknown-project"
            jobs.append(raw)

        errors, _ = validate_jobs(replace(config, jobs=jobs))

        self.assertIn(
            "weekly-learning-job: project must be workbench or a registered project id",
            errors,
        )

    def test_job_id_requires_job_suffix(self) -> None:
        config = SchedulerConfig.load()
        jobs = [dict(item) for item in config.jobs]
        jobs[0]["id"] = "weekly-governance"

        errors, _ = validate_jobs(replace(config, jobs=jobs))

        self.assertIn(
            "weekly-governance: job id must end with -job",
            errors,
        )

    def test_human_time_config_is_rejected_and_machine_cron_is_required(self) -> None:
        config = SchedulerConfig.load()
        jobs = [dict(item) for item in config.jobs]
        jobs[0]["schedule"] = "每年两次"

        human_errors, _ = validate_jobs(replace(config, jobs=jobs))

        self.assertIn(
            "weekly-governance-job: unsupported human config field(s): schedule",
            human_errors,
        )

        bindings = {
            binding_id: dict(binding)
            for binding_id, binding in config.bindings.items()
        }
        bindings["weekly-governance-job"].pop("cron")

        binding_errors, _ = validate_jobs(
            replace(config, bindings=bindings)
        )

        self.assertIn(
            "weekly-governance-job: task binding cron must be a non-empty crontab string or string list",
            binding_errors,
        )

    def test_disabled_job_is_blocked_by_runner_launchd_and_cli(self) -> None:
        config = config_with_disabled("weekly-learning-job")
        job = get_job("weekly-learning-job", config)

        self.assertFalse(job.enabled)
        self.assertFalse(job_is_runnable(job, config))
        self.assertEqual("disabled", run_job(job)["reason"])
        with patch("apps.schedule.launchd.launchd_loaded") as loaded:
            self.assertEqual("skip", enable_job(job, config=config, dry_run=True)["action"])
            self.assertEqual("skip", run_job_once(job, config=config, dry_run=True)["action"])
            loaded.assert_not_called()

        output = StringIO()
        with (
            patch("apps.schedule.cli.SchedulerConfig.load", return_value=config),
            redirect_stdout(output),
        ):
            enable_status = cmd_enable(
                Namespace(
                    id="weekly-learning-job",
                    dry_run=True,
                    dest_dir=None,
                    json=True,
                    all_projects=False,
                )
            )
            run_status = cmd_run(
                Namespace(
                    id="weekly-learning-job",
                    dry_run=True,
                    dest_dir=None,
                    json=True,
                )
            )
        self.assertEqual(1, enable_status)
        self.assertEqual(0, run_status)
        self.assertIn('"reason": "disabled"', output.getvalue())

    def test_reconcile_disables_non_runnable_jobs(self) -> None:
        config = replace(
            config_with_disabled("weekly-learning-job"),
            active_projects=("global",),
        )
        enabled_ids: list[str] = []
        disabled_ids: list[str] = []

        def fake_enable(job, **_kwargs):
            enabled_ids.append(job.id)
            return {"job": job.id, "path": "/tmp/job", "action": "noop"}

        def fake_disable(job, **_kwargs):
            disabled_ids.append(job.id)
            return {"job": job.id, "path": "/tmp/job", "action": "noop"}

        with (
            patch("apps.schedule.cli.SchedulerConfig.load", return_value=config),
            patch("apps.schedule.cli.enable_job", side_effect=fake_enable),
            patch("apps.schedule.cli.disable_job", side_effect=fake_disable),
            patch("apps.schedule.cli.reconcile_orphaned_jobs", return_value=[]),
            redirect_stdout(StringIO()),
        ):
            status = cmd_reconcile(
                Namespace(apply=False, dest_dir=None, json=True)
            )

        self.assertEqual(0, status)
        self.assertIn("weekly-learning-job", disabled_ids)
        self.assertNotIn("shuheng-media-ingest-job", disabled_ids)
        self.assertNotIn("weekly-learning-job", enabled_ids)
        self.assertIn("weekly-governance-job", enabled_ids)

    def test_scheduler_disabled_blocks_global_and_project_jobs(self) -> None:
        config = replace(SchedulerConfig.load(), enabled=False)
        global_job = get_job("weekly-governance-job", config)
        project_job = get_job("weekly-learning-job", config)

        self.assertFalse(job_is_active(global_job, config))
        self.assertFalse(job_is_active(project_job, config))
        self.assertFalse(job_is_runnable(global_job, config))
        self.assertFalse(job_is_runnable(project_job, config))
        with patch("apps.schedule.runner.SchedulerConfig.load", return_value=config):
            self.assertEqual("scheduler disabled", run_job(global_job)["reason"])
            self.assertEqual("scheduler disabled", run_job(project_job)["reason"])
            self.assertIsNone(
                task_spec_for_job(
                    project_job,
                    issue_execution_grant=True,
                )["env"].get("WB_EXECUTION_INTENT_REF")
            )

    def test_reconcile_detects_clean_cut_orphaned_launchd_label(self) -> None:
        config = SchedulerConfig.load()
        old_label = f"{config.label_prefix}daily-report"
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            plist = dest / f"{old_label}.plist"
            with plist.open("wb") as handle:
                plistlib.dump({"Label": old_label}, handle)
            with patch(
                "apps.schedule.launchd.launchctl_list",
                return_value={old_label: {"label": old_label}},
            ):
                results = reconcile_orphaned_jobs(
                    config=config,
                    current_labels={job.label for job in load_jobs(config)},
                    dest_dir=dest,
                    dry_run=True,
                )

        self.assertEqual(1, len(results))
        self.assertEqual("daily-report", results[0]["job"])
        self.assertEqual("would_bootout_and_remove", results[0]["action"])
        self.assertTrue(results[0]["orphaned"])

    def test_command_task_env_uses_repo_python(self) -> None:
        with (
            patch.dict("os.environ", {"PATH": "/usr/bin"}, clear=True),
            patch(
                "apps.workspace.task.service.resolve_sn_cli_binary",
                return_value="/opt/sn-cli",
            ),
        ):
            env = _command_env({"WB_PROJECT": "global"})

        self.assertEqual(str(ROOT), env["WB_ROOT"])
        self.assertEqual("global", env["WB_PROJECT"])
        self.assertEqual("/opt/sn-cli", env["SN_CLI_BIN"])
        self.assertTrue(env["PATH"].startswith(f"{wb_venv_bin()}:"))
        self.assertIn(str(Path.home() / ".local" / "bin"), env["PATH"])
        self.assertIn("/opt/homebrew/bin", env["PATH"])

    def test_sn_cli_dependency_is_projected_and_doctor_blocks_missing_binary(self) -> None:
        with patch(
            "apps.schedule.registry.resolve_sn_cli_binary",
            return_value="/opt/sn-cli",
        ):
            job = get_job("weekly-learning-job")
            plist = build_plist(job)

        self.assertNotIn("SN_CLI_BIN", plist["EnvironmentVariables"])
        self.assertNotIn("SN_CLI_BIN", plist["ProgramArguments"][2])
        self.assertEqual(
            "headless",
            plist["EnvironmentVariables"]["WB_MODEL_CALLER"],
        )

        loaded = {
            job.label: {
                "pid": None,
                "last_status": 0,
                "label": job.label,
            }
        }
        with (
            patch(
                "apps.schedule.doctor.launchctl_list",
                return_value=loaded,
            ),
            patch(
                "apps.schedule.doctor.resolve_sn_cli_binary",
                return_value="/missing/sn-cli",
            ),
        ):
            payload = run_doctor()

        self.assertFalse(payload["ok"])
        self.assertTrue(
            any(
                "weekly-learning-job: required executable not found: sn-cli"
                in error
                for error in payload["errors"]
            )
        )

    def test_doctor_fails_when_enabled_job_is_not_loaded(self) -> None:
        config = SchedulerConfig.load()
        active_projects = active_project_ids(config)
        active_jobs = [
            job
            for job in load_jobs(config)
            if job.enabled
            and (not job.owner_project or job.owner_project in active_projects)
        ]
        launchd_state = {
            job.label: {
                "pid": None,
                "last_status": 0,
                "label": job.label,
            }
            for job in active_jobs
            if job.id != "weekly-learning-job"
        }

        with patch(
            "apps.schedule.doctor.launchctl_list",
            return_value=launchd_state,
        ):
            payload = run_doctor()

        self.assertFalse(payload["ok"])
        self.assertIn(
            "weekly-learning-job: enabled job is not loaded in launchd",
            payload["errors"],
        )

    def test_doctor_cli_warns_but_passes_when_last_launchd_status_is_nonzero(self) -> None:
        config = SchedulerConfig.load()
        active_projects = active_project_ids(config)
        active_jobs = [
            job
            for job in load_jobs(config)
            if job.enabled
            and (not job.owner_project or job.owner_project in active_projects)
        ]
        launchd_state = {
            job.label: {
                "pid": None,
                "last_status": 7 if job.id == "weekly-learning-job" else 0,
                "label": job.label,
            }
            for job in active_jobs
        }

        output = StringIO()
        with (
            patch(
                "apps.schedule.doctor.launchctl_list",
                return_value=launchd_state,
            ),
            redirect_stdout(output),
        ):
            returncode = cmd_doctor(Namespace(json=True))
        payload = json.loads(output.getvalue())

        self.assertEqual(0, returncode)
        self.assertTrue(payload["ok"])
        self.assertIn(
            "weekly-learning-job: last launchd status is 7",
            payload["warnings"],
        )

    def test_scheduler_plists_do_not_project_process_secrets(self) -> None:
        secret_names = {
            "ALIYUN_API_KEY",
            "BAILIAN_API_KEY",
            "KMM_API_KEY",
            "OPENROUTER_API_KEY",
        }
        with (
            patch.dict(
                "os.environ",
                {name: "test-only-secret" for name in secret_names},
                clear=False,
            ),
            patch(
                "apps.schedule.registry.resolve_sn_cli_binary",
                return_value="/opt/sn-cli",
            ),
        ):
            environments = [
                build_plist(get_job(job_id))["EnvironmentVariables"]
                for job_id in (
                    "weekly-governance-job",
                    "weekly-learning-job",
                )
            ]

        for environment in environments:
            self.assertTrue(secret_names.isdisjoint(environment))

    def test_config_paths_exist(self) -> None:
        config = SchedulerConfig.load()
        self.assertTrue(config.schema_path.is_file())
        self.assertTrue(config.bindings_path.is_file())
        self.assertTrue(config.template_path.is_file())
        self.assertEqual(Path("configs/schedule.yaml"), Path(config.job_sources[0].path))


if __name__ == "__main__":
    unittest.main()
