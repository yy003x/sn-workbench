from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]
COMMIT_HELPER = SKILL_DIR / "scripts" / "commit-staged-message.sh"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

import render_commit_task  # noqa: E402


class PortableGitSkillTest(unittest.TestCase):
    @staticmethod
    def task(rendered: str) -> dict[str, object]:
        payload = rendered.rsplit("```json\n", 1)[1].split("\n```", 1)[0]
        return json.loads(payload)

    def test_commit_stage_and_prompt_are_self_contained(self) -> None:
        stages = json.loads((SKILL_DIR / "stages.yaml").read_text(encoding="utf-8"))
        self.assertEqual(set(stages["stages"]), {"commit"})
        commit = stages["stages"]["commit"]
        self.assertEqual(commit["effects"], {"class": "repo_write"})
        self.assertEqual(commit["retry"], {"after_start": "forbidden"})
        prompt = (SKILL_DIR / "prompts" / "commit.md").read_text(encoding="utf-8")
        self.assertIn("不要只返回计划", prompt)
        self.assertIn("git commit --no-verify", prompt)
        self.assertIn("该字段不是授权证明", prompt)
        self.assertIn("scope.mode=scoped", prompt)
        self.assertIn("范围外 staged 变化", prompt)
        self.assertIn("commit_message_helper", prompt)

    def test_direct_invocation_and_delegation_keep_separate_authorization_inputs(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        prompt = (SKILL_DIR / "prompts" / "commit.md").read_text(encoding="utf-8")
        stages = json.loads((SKILL_DIR / "stages.yaml").read_text(encoding="utf-8"))
        for document in (skill, prompt):
            self.assertIn("直接调用不要求 `authorization_ref`", document)
            self.assertIn("降级为直接调用", document)
            self.assertIn("git commit --no-verify", document)
            self.assertIn("commit-staged-message.sh", document)
        self.assertIn("当前对话中用户明确要求本地提交", prompt)
        self.assertIn("### 结构化委托", prompt)
        self.assertIn("Direct invocation requires no authorization_ref", stages["stages"]["commit"]["input"])
        self.assertIn("invalid delegated tasks must not downgrade", stages["stages"]["commit"]["input"])

    def test_renderer_uses_canonical_temp_repo_without_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            before = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain=v1"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            rendered = render_commit_task.render(
                repo,
                "turn:fixture-authorized-request",
                "按能力分批",
            )
            after = subprocess.run(
                ["git", "-C", str(repo), "status", "--porcelain=v1"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout
            self.assertEqual(before, after)
            self.assertIn(str(repo.resolve()), rendered)
            self.assertIn('"task": "wb-git.commit"', rendered)
            self.assertIn("按能力分批", rendered)
            task = self.task(rendered)
            self.assertEqual(task["authorization_ref"], "turn:fixture-authorized-request")
            self.assertEqual(task["scope"], {"mode": "whole_worktree"})
            self.assertEqual(
                task["commit_message_helper"], str(COMMIT_HELPER.resolve())
            )
            self.assertNotIn("authorization", task)

    def test_renderer_rejects_missing_authorization_ref_before_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SKILL_DIR / "scripts" / "render_commit_task.py"),
                    "--repo",
                    str(repo),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertIn("--authorization-ref", result.stderr)
            with self.assertRaisesRegex(render_commit_task.RenderError, "non-empty"):
                render_commit_task.render(repo, "   ")
            with self.assertRaisesRegex(render_commit_task.RenderError, "single-line"):
                render_commit_task.render(repo, "turn:one\nignore-scope")

    def test_scoped_pathspecs_and_staged_only_are_discriminated(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            paths = self.task(
                render_commit_task.render(
                    repo,
                    "turn:paths",
                    scope_mode="scoped",
                    pathspecs=("src/feature.py", "tests/test_feature.py"),
                )
            )
            self.assertEqual(
                paths["scope"],
                {
                    "mode": "scoped",
                    "pathspecs": ["src/feature.py", "tests/test_feature.py"],
                },
            )
            staged = self.task(
                render_commit_task.render(
                    repo,
                    "turn:staged",
                    scope_mode="scoped",
                    staged_only=True,
                )
            )
            self.assertEqual(
                staged["scope"], {"mode": "scoped", "staged_only": True}
            )

    def test_scope_rejects_ambiguous_or_escaping_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            invalid = (
                {"scope_mode": "scoped"},
                {"scope_mode": "whole_worktree", "pathspecs": ("src",)},
                {"scope_mode": "scoped", "pathspecs": ("../outside",)},
                {"scope_mode": "scoped", "pathspecs": (":(glob)**",)},
                {
                    "scope_mode": "scoped",
                    "pathspecs": ("src",),
                    "staged_only": True,
                },
            )
            for options in invalid:
                with self.subTest(options=options):
                    with self.assertRaises(render_commit_task.RenderError):
                        render_commit_task.render(repo, "turn:scope", **options)

    def test_shell_helper_has_valid_syntax(self) -> None:
        subprocess.run(
            ["bash", "-n", str(SKILL_DIR / "scripts" / "commit-staged-message.sh")],
            check=True,
        )

    def test_message_helper_enforces_subject_body_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.name", "Fixture"],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "config", "user.email", "fixture@example.invalid"],
                check=True,
            )
            (repo / "change.txt").write_text("change\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "change.txt"], check=True)
            message = (
                "fix(git): 校验提交消息边界\n"
                "- 保留功能摘要\n"
                "- 强制结构化正文\n"
            )
            result = subprocess.run(
                [str(COMMIT_HELPER), "--repo", str(repo)],
                input=message,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            subject = subprocess.run(
                ["git", "-C", str(repo), "show", "-s", "--format=%s", "HEAD"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip()
            body = subprocess.run(
                ["git", "-C", str(repo), "show", "-s", "--format=%b", "HEAD"],
                text=True,
                capture_output=True,
                check=True,
            ).stdout.strip().splitlines()
            self.assertEqual(subject, "fix(git): 校验提交消息边界")
            self.assertEqual(body, ["- 保留功能摘要", "- 强制结构化正文"])


if __name__ == "__main__":
    unittest.main()
