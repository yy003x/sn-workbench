#!/usr/bin/env python3
"""wb-repo understand workflow contract tests."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import sys
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


SKILL_DIR = Path(__file__).resolve().parents[1]
ROOT = SKILL_DIR.parents[2]
sys.path.insert(0, str(SKILL_DIR / "scripts"))
import understand  # noqa: E402


def valid_evidence() -> dict[str, object]:
    return {
        "schema_version": 1,
        "repository": {
            "root": str(ROOT),
            "branch": "main",
            "commit": "abc123",
            "project_types": ["Python CLI"],
            "languages": ["Python"],
        },
        "document_sources": [
            {
                "path": "README.md",
                "purpose": "用户入口",
                "claims_to_verify": ["提供 CLI"],
            }
        ],
        "components": [
            {
                "name": "cli",
                "path": "src/cli.py",
                "kind": "CLI",
                "entrypoints": ["main"],
                "evidence": ["src/cli.py:10"],
                "coverage": "covered",
            }
        ],
        "capabilities": [
            {
                "id": "CAP-001",
                "name": "执行命令",
                "audience": "developer",
                "status": "implemented",
                "description": "执行一个本地命令",
                "entrypoints": ["src/cli.py:main"],
                "call_flow": ["main -> run"],
                "document_evidence": ["README.md:10"],
                "code_evidence": ["src/cli.py:10"],
                "test_evidence": ["tests/test_cli.py:8"],
                "usage_refs": ["README.md:20"],
                "uncertainties": [],
            }
        ],
        "services": [],
        "usage": {
            "install": ["python -m pip install -e ."],
            "configure": [],
            "build": [],
            "run": ["python -m example"],
            "call": [],
            "test": ["python -m unittest"],
        },
        "document_code_conflicts": [],
        "coverage": {
            "covered_paths": ["README.md", "src/cli.py"],
            "excluded_paths": [],
            "unread_relevant_paths": [],
            "complete": True,
        },
        "open_questions": [],
    }


def valid_report() -> str:
    bodies = {
        "主要功能与实现文件": (
            "| 能力 | 状态 | 入口 | 主要实现文件 | 关键调用链 | 测试证据 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| 执行命令 | implemented | `src/cli.py:main` | `src/cli.py:10` | main -> run | `tests/test_cli.py:8` |"
        ),
        "关键文件索引": f"- [src/cli.py]({ROOT}/src/cli.py:10)：CLI 实现",
    }
    return "\n\n".join(
        f"## {title}\n\n{bodies.get(title, f'{index}. 已核对的章节内容。')}"
        for index, title in enumerate(understand.REPORT_SECTION_TITLES, start=1)
    )


class UnderstandWorkflowTest(unittest.TestCase):
    def test_nested_evidence_entries_are_fully_validated(self) -> None:
        mutations = (
            ("document_sources", ["README.md"]),
            ("components", ["src"]),
            ("services", ["api"]),
        )
        for key, value in mutations:
            with self.subTest(key=key):
                payload = valid_evidence()
                payload[key] = value
                with self.assertRaisesRegex(understand.UnderstandError, "必须是 JSON object"):
                    understand.normalize_evidence_json(json.dumps(payload, ensure_ascii=False))

    def test_evidence_complete_requires_all_components_covered(self) -> None:
        payload = valid_evidence()
        payload["components"][0]["coverage"] = "partial"
        with self.assertRaisesRegex(understand.UnderstandError, "所有 component coverage"):
            understand.normalize_evidence_json(json.dumps(payload, ensure_ascii=False))

    def test_evidence_normalizes_missing_usage_lists_to_empty_arrays(self) -> None:
        payload = valid_evidence()
        del payload["usage"]["call"]
        payload["usage"]["build"] = None

        normalized = json.loads(
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False)
            )
        )

        self.assertEqual(normalized["usage"]["call"], [])
        self.assertEqual(normalized["usage"]["build"], [])

    def test_report_requires_all_ordered_nonempty_sections(self) -> None:
        with self.assertRaisesRegex(understand.UnderstandError, "缺少二级标题"):
            understand.normalize_report("## 项目定位\n\n只有一个章节")
        reversed_report = "\n\n".join(
            f"## {title}\n\n内容" for title in reversed(understand.REPORT_SECTION_TITLES)
        )
        with self.assertRaisesRegex(understand.UnderstandError, "章节顺序"):
            understand.normalize_report(reversed_report)

    def test_report_requires_verified_implementation_files_and_rejects_unknown_links(self) -> None:
        evidence = json.dumps(valid_evidence(), ensure_ascii=False)
        self.assertEqual(
            understand.normalize_report(valid_report(), evidence=evidence),
            valid_report(),
        )
        missing = (
            valid_report()
            .replace("`src/cli.py:10`", "无")
            .replace(
                f"- [src/cli.py]({ROOT}/src/cli.py:10)：CLI 实现",
                "- 无实现文件",
            )
        )
        with self.assertRaisesRegex(understand.UnderstandError, "已校验实现文件"):
            understand.normalize_report(missing, evidence=evidence)
        fabricated = valid_report().replace(
            f"{ROOT}/src/cli.py:10",
            f"{ROOT}/src/fabricated.py:99",
        )
        with self.assertRaisesRegex(understand.UnderstandError, "evidence 外路径"):
            understand.normalize_report(fabricated, evidence=evidence)

    def test_report_prompt_is_closed_payload_and_requires_implementation_files(self) -> None:
        prompt = understand.build_report_prompt(
            understand.DEFAULT_PROMPT_DIR,
            "完整理解项目",
            json.dumps(valid_evidence(), ensure_ascii=False),
        )

        self.assertIn("task: wb-repo.understand_report", prompt)
        self.assertIn("input_mode: closed_payload", prompt)
        self.assertIn("主要功能与实现文件", prompt)
        self.assertIn("src/cli.py:10", prompt)
        self.assertIn("不得调用任何工具、命令或自行读取文件", prompt)
        self.assertIn("不得 fallback 到重新搜索 repository", prompt)
        self.assertIn("unknown/evidence gap", prompt)

    def test_report_prompt_uses_analyzed_repository_root(self) -> None:
        payload = valid_evidence()
        payload["repository"]["root"] = "/tmp/external-repository"
        prompt = understand.build_report_prompt(
            understand.DEFAULT_PROMPT_DIR,
            "完整理解项目",
            json.dumps(payload, ensure_ascii=False),
        )

        self.assertIn(
            f'target_root: "{Path("/tmp/external-repository").resolve()}"',
            prompt,
        )

    def test_workflow_config_rejects_non_object_and_contains_no_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "understand.json"
            path.write_text("[]\n", encoding="utf-8")
            with self.assertRaisesRegex(understand.UnderstandError, "根节点"):
                understand.load_config(path)

            path.write_text(
                '{"schema_version":1,"complete_coverage":{"max_files":99,"max_component_roots":7}}\n',
                encoding="utf-8",
            )
            config = understand.load_config(path)
        self.assertEqual(config.complete_max_files, 99)
        self.assertEqual(config.complete_max_component_roots, 7)
        self.assertNotIn("profiles", config.as_dict())

    def test_inventory_is_path_only_and_filters_generated_or_secret_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "src").mkdir()
            (root / "node_modules").mkdir()
            (root / "README.md").write_text("docs", encoding="utf-8")
            (root / "src" / "main.py").write_text("print('ok')", encoding="utf-8")
            (root / ".env").write_text("private runtime value", encoding="utf-8")
            (root / ".env.example").write_text("CONFIG_NAME=", encoding="utf-8")
            (root / "node_modules" / "dep.js").write_text("dependency", encoding="utf-8")
            failed_git = subprocess.CompletedProcess(args=["git"], returncode=1, stdout="", stderr="not git")
            with mock.patch.object(understand.subprocess, "run", return_value=failed_git):
                inventory = understand.build_repository_inventory(root)

        self.assertEqual(inventory["source"], "filesystem-walk")
        self.assertEqual(inventory["file_count"], 3)
        self.assertIn("README.md", inventory["sample_paths"])
        self.assertIn(".env.example", inventory["sample_paths"])
        self.assertIn("src/main.py", inventory["sample_paths"])
        self.assertIn("src/main.py", inventory["source_candidates"])
        self.assertEqual(inventory["component_roots"][0]["path"], "src")
        self.assertNotIn(".env", inventory["sample_paths"])
        self.assertNotIn("node_modules/dep.js", inventory["sample_paths"])

    def test_inventory_stratifies_source_paths_across_top_level_components(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for component in ("components/a", "services/b"):
                (root / component).mkdir(parents=True)
            for index in range(250):
                (root / "components" / "a" / f"file_{index:03}.py").write_text("", encoding="utf-8")
            (root / "services" / "b" / "main.go").write_text("package main\n", encoding="utf-8")
            failed_git = subprocess.CompletedProcess(args=["git"], returncode=1, stdout="", stderr="not git")
            with mock.patch.object(understand.subprocess, "run", return_value=failed_git):
                inventory = understand.build_repository_inventory(root)

        self.assertIn("services/b/main.go", inventory["source_candidates"])
        roots = {item["path"] for item in inventory["component_roots"]}
        self.assertIn("components/a", roots)
        self.assertIn("services/b", roots)

    def test_git_identity_is_collected_deterministically(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["git"],
            returncode=0,
            stdout=(
                "# branch.oid abcdef1234567890\n"
                "# branch.head feature/workflow\n"
                "1 .M N... 100644 100644 100644 abc abc README.md\n"
            ),
            stderr="",
        )
        with mock.patch.object(understand.subprocess, "run", return_value=completed):
            branch, commit = understand._git_repository_identity(ROOT)

        self.assertEqual(branch, "feature/workflow")
        self.assertEqual(commit, "abcdef1234567890")

    def test_inventory_shards_use_leaf_components_and_keep_shared_paths(self) -> None:
        inventory = {
            "root": str(ROOT),
            "source": "fixture",
            "_all_paths": [
                "README.md",
                "components/a/main.py",
                "components/b/main.py",
            ],
            "_component_root_paths": ["components", "components/a", "components/b"],
            "component_roots": [
                {"path": "components", "file_count": 2},
                {"path": "components/a", "file_count": 1},
                {"path": "components/b", "file_count": 1},
            ],
            "scope_roots": [
                {"path": "components", "file_count": 2},
                {"path": "components/a", "file_count": 1},
                {"path": "components/b", "file_count": 1},
            ],
            "documentation_candidates": ["README.md"],
            "manifest_candidates": [],
            "source_candidates": ["components/a/main.py", "components/b/main.py"],
            "sample_paths": ["README.md", "components/a/main.py", "components/b/main.py"],
        }

        shards = understand.build_inventory_shards(
            inventory,
            components_per_shard=1,
        )

        self.assertEqual(len(shards), 3)
        self.assertEqual(
            [item["component_roots"][0]["path"] for item in shards[:2]],
            ["components/a", "components/b"],
        )
        self.assertEqual(shards[2]["shard"]["label"], "shared-root")
        self.assertEqual(shards[2]["documentation_candidates"], ["README.md"])
        self.assertEqual(shards[0]["_all_paths"], ["components/a/main.py"])
        self.assertEqual(shards[0]["_component_root_paths"], ["components/a"])
        self.assertFalse(shards[0]["complete_coverage_eligible"])

    def test_file_evidence_is_closed_bounded_and_stratified_by_component(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative, content in {
                "components/a/README.md": "a docs\n",
                "components/a/main.py": "print('a')\n",
                "components/b/README.md": "b docs\n",
                "components/b/main.py": "print('b')\n",
                ".env": "TO" + "KEN=private\n",
            }.items():
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            inventory = {
                "root": str(root),
                "_all_paths": [
                    "components/a/README.md",
                    "components/a/main.py",
                    "components/b/README.md",
                    "components/b/main.py",
                    ".env",
                ],
                "_component_root_paths": ["components/a", "components/b"],
            }

            evidence = understand.build_file_evidence(
                inventory,
                max_files=2,
                max_total_bytes=100,
                max_file_bytes=100,
            )

        self.assertTrue(evidence["input_closed"])
        self.assertEqual(evidence["included_file_count"], 2)
        self.assertEqual(
            [item["path"] for item in evidence["files"]],
            ["components/a/README.md", "components/b/README.md"],
        )
        self.assertNotIn(".env", json.dumps(evidence))
        self.assertTrue(all(str(item["content"]).startswith("1: ") for item in evidence["files"]))

    def test_file_evidence_marks_per_file_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "README.md"
            path.write_text("0123456789\n", encoding="utf-8")
            evidence = understand.build_file_evidence(
                {
                    "root": str(root),
                    "_all_paths": ["README.md"],
                    "_component_root_paths": [],
                },
                max_files=1,
                max_total_bytes=5,
                max_file_bytes=5,
            )

        self.assertEqual(evidence["included_bytes"], 5)
        self.assertTrue(evidence["files"][0]["truncated"])
        self.assertEqual(evidence["files"][0]["content"], "1: 01234")

    def test_evidence_prompt_uses_repository_discovery_without_source_dump(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "src" / "main.py"
            path.parent.mkdir(parents=True)
            path.write_text("print('ok')\n", encoding="utf-8")
            prompt = understand.build_evidence_prompt(
                understand.DEFAULT_PROMPT_DIR,
                "理解项目",
                {
                    "root": str(root),
                    "_all_paths": ["src/main.py"],
                    "_component_root_paths": ["src"],
                },
            )

        self.assertIn("task: wb-repo.understand_evidence", prompt)
        self.assertIn(f'target_root: "{root.resolve()}"', prompt)
        self.assertIn("input_mode: repo_discovery", prompt)
        self.assertNotIn('"inventory_paths": [', prompt)
        self.assertNotIn("print('ok')", prompt)
        self.assertIn("自行读取真实文件并核验", prompt)
        self.assertIn("Repository Evidence Model", prompt)
        self.assertIn("observation 与 interpretation", prompt)
        self.assertIn("execution strategy", prompt)

    def test_merge_evidence_reassigns_capability_ids_and_stays_conservative(self) -> None:
        first = valid_evidence()
        second = valid_evidence()
        second["components"][0] = {
            **second["components"][0],
            "name": "worker",
            "path": "src/worker.py",
            "evidence": ["src/worker.py:10"],
        }
        second["capabilities"][0] = {
            **second["capabilities"][0],
            "name": "后台处理",
            "entrypoints": ["src/worker.py:main"],
            "code_evidence": ["src/worker.py:10"],
        }

        merged = json.loads(
            understand.merge_evidence_json(
                [
                    json.dumps(first, ensure_ascii=False),
                    json.dumps(second, ensure_ascii=False),
                ]
            )
        )

        self.assertEqual(
            [item["id"] for item in merged["capabilities"]],
            ["CAP-001", "CAP-002"],
        )
        self.assertEqual(len(merged["document_sources"]), 1)
        self.assertEqual(len(merged["components"]), 2)
        self.assertFalse(merged["coverage"]["complete"])

    def test_report_projection_is_input_closed_and_hard_bounded(self) -> None:
        payload = valid_evidence()
        payload["capabilities"] = [
            {
                **payload["capabilities"][0],
                "id": f"CAP-{index:03d}",
                "name": f"能力 {index}",
                "description": "x" * 2000,
                "code_evidence": [f"src/cli.py:{index}"] * 20,
            }
            for index in range(1, 101)
        ]
        payload["coverage"]["covered_paths"] = [
            f"src/file_{index}.py" for index in range(500)
        ]

        projected_text = understand.project_evidence_for_report(
            json.dumps(payload, ensure_ascii=False),
            max_chars=12_000,
        )
        projected = json.loads(projected_text)

        self.assertLessEqual(len(projected_text), 12_000)
        self.assertTrue(projected["projection"]["input_closed"])
        self.assertTrue(projected["projection"]["truncated"])
        self.assertEqual(
            projected["projection"]["original_counts"]["capabilities"],
            100,
        )
        self.assertGreater(
            projected["projection"]["omitted_counts"]["capabilities"],
            0,
        )
        self.assertFalse(projected["coverage"]["complete"])

        production_text = understand.project_evidence_for_report(
            json.dumps(payload, ensure_ascii=False)
        )
        production = json.loads(production_text)
        self.assertLessEqual(
            len(production_text),
            understand.REPORT_EVIDENCE_MAX_CHARS,
        )
        self.assertGreaterEqual(len(production["capabilities"]), 12)
        self.assertGreaterEqual(len(production["components"]), 1)
        capability_names = {
            item["name"] for item in production["capabilities"]
        }
        self.assertIn("能力 1", capability_names)
        self.assertTrue(
            any(int(name.split()[-1]) > 50 for name in capability_names)
        )

    def test_complete_coverage_rejects_missing_inventory_component_root(self) -> None:
        payload = valid_evidence()
        inventory = {
            "root": str(ROOT),
            "_all_paths": ["README.md", "src/cli.py", "tests/test_cli.py", "service/main.go"],
            "_component_root_paths": ["src", "service"],
            "complete_coverage_eligible": True,
        }

        with self.assertRaisesRegex(understand.UnderstandError, "component roots: service"):
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )

    def test_complete_coverage_rejects_large_repository_claim(self) -> None:
        payload = valid_evidence()
        inventory = {
            "root": str(ROOT),
            "_all_paths": ["README.md", "src/cli.py", "tests/test_cli.py"],
            "_component_root_paths": ["src", "tests"],
            "complete_coverage_eligible": False,
            "complete_coverage_reason": "file_count exceeds threshold",
        }

        with self.assertRaisesRegex(understand.UnderstandError, "不允许完整声明"):
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )

    def test_evidence_rejects_nonexistent_inventory_path(self) -> None:
        payload = valid_evidence()
        payload["components"][0]["path"] = "missing/service.py"
        inventory = {
            "root": str(ROOT),
            "_all_paths": ["README.md", "src/cli.py", "tests/test_cli.py"],
            "_component_root_paths": ["src", "tests"],
            "complete_coverage_eligible": True,
        }

        with self.assertRaisesRegex(understand.UnderstandError, "不在 deterministic inventory"):
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )

    def test_evidence_rejects_git_identity_drift(self) -> None:
        payload = valid_evidence()
        inventory = {
            "root": str(ROOT),
            "branch": "main",
            "commit": "different",
        }

        with self.assertRaisesRegex(
            understand.UnderstandError,
            "repository.commit 与 deterministic inventory 不一致",
        ):
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )

    def test_evidence_drops_only_nonexistent_unread_candidates(self) -> None:
        payload = valid_evidence()
        payload["coverage"]["complete"] = False
        payload["coverage"]["unread_relevant_paths"] = [
            "tests/test_cli.py",
            "missing/local.json",
        ]
        inventory = {
            "root": str(ROOT),
            "_all_paths": ["README.md", "src/cli.py", "tests/test_cli.py"],
            "_component_root_paths": ["src", "tests"],
            "complete_coverage_eligible": True,
        }

        normalized = json.loads(
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )
        )

        self.assertEqual(
            normalized["coverage"]["unread_relevant_paths"],
            ["tests/test_cli.py"],
        )
        self.assertIn(
            "1 个模型建议路径不在 deterministic inventory 中",
            normalized["open_questions"][-1],
        )

    def test_evidence_drops_command_misplaced_in_usage_refs(self) -> None:
        payload = valid_evidence()
        payload["coverage"]["complete"] = False
        payload["capabilities"][0]["usage_refs"] = [
            "README.md:20",
            "python -m example --help",
        ]
        inventory = {
            "root": str(ROOT),
            "_all_paths": ["README.md", "src/cli.py", "tests/test_cli.py"],
            "_component_root_paths": ["src", "tests"],
            "complete_coverage_eligible": True,
        }

        normalized = json.loads(
            understand.normalize_evidence_json(
                json.dumps(payload, ensure_ascii=False),
                inventory=inventory,
            )
        )

        self.assertEqual(
            normalized["capabilities"][0]["usage_refs"],
            ["README.md:20"],
        )
        self.assertIn(
            "1 个 usage_refs 不是 deterministic inventory 路径",
            normalized["open_questions"][-1],
        )

    def test_git_inventory_excludes_tracked_paths_deleted_from_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "present.py").write_text("print('ok')\n", encoding="utf-8")
            listed = subprocess.CompletedProcess(
                args=["git"],
                returncode=0,
                stdout="deleted.py\0present.py\0",
                stderr="",
            )
            with mock.patch.object(understand.subprocess, "run", return_value=listed):
                inventory = understand.build_repository_inventory(root)

        self.assertEqual(inventory["file_count"], 1)
        self.assertEqual(inventory["_all_paths"], ["present.py"])
        self.assertNotIn("deleted.py", inventory["sample_paths"])


if __name__ == "__main__":
    unittest.main()
