from __future__ import annotations

import errno
import os
from pathlib import Path
import pty
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[3]
COMMIT = ROOT / ".bin" / "commit"
VALID_MESSAGE = "feat(cli): 增加独立提交入口\n\n- 通过单文件执行本地提交\n- 保留暂存范围和提交消息结构\n"


class CommitEntrypointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.scratch = Path(self.temp_dir.name).resolve()
        self.repo = self.scratch / "中文 repo"
        self.nested = self.repo / "nested" / "path"
        self.nested.mkdir(parents=True)
        self.command = self.scratch / "standalone 'bin" / "commit"
        self.command.parent.mkdir()
        shutil.copy2(COMMIT, self.command)
        self.env = {
            **os.environ,
            "PATH": "/usr/bin:/bin",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        self.git("init", "-q")
        self.git("config", "user.name", "Commit Test")
        self.git("config", "user.email", "commit-test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "change.txt").write_text("initial\n", encoding="utf-8")

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env,
            text=True, capture_output=True, check=check,
        )

    def run_commit(
        self, *args: str, cwd: Path | None = None, message: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(self.command), *args],
            cwd=cwd or self.nested, env=self.env, input=message,
            text=True, capture_output=True, check=False,
        )

    def run_plan(
        self, plan: str, *args: str, mutate: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        # 直接验证真实的解析与 Git 执行函数，不替换 Codex 或伪造 Provider。
        shell = (
            'source "$1"; shift; parse_options "$@"; prepare; collect_context; '
            'response="$(cat)"; parse_plan "$response"; '
        )
        if mutate:
            shell += "printf 'concurrent change\\n' >> change.txt; "
        shell += "apply_plan"
        return subprocess.run(
            ["/bin/bash", "-c", shell, "commit-unit", str(self.command), *args],
            cwd=self.nested, env=self.env, input=plan,
            text=True, capture_output=True, check=False,
        )

    def plan(self, *groups: str) -> str:
        return "".join(f"BEGIN\nFILES {ids}\n{VALID_MESSAGE}END\n" for ids in groups)

    def run_correction(self, initial: str, corrected: str) -> subprocess.CompletedProcess[str]:
        # 验证真实解析器的两次输入和 Git 写入边界，不替换模型调用。
        return subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; parse_options; prepare; collect_context; '
             'if parse_plan "$2"; then exit 99; else code=$?; fi; '
             '[[ $code -eq 2 && ${#batch_members[@]} -eq 0 && ${#batch_messages[@]} -eq 0 ]]; '
             'render_generation_prompt "$2"; parse_plan "$3"; apply_plan',
             "correction-test", str(self.command), initial, corrected],
            cwd=self.repo, env=self.env, text=True, capture_output=True, check=False,
        )

    def test_progress_ticks_after_five_seconds_and_stops_promptly(self) -> None:
        started = time.monotonic()
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; trap stop_progress EXIT; start_progress 测试进度; sleep 6; stop_progress',
             "progress-test", str(self.command)],
            env=self.env, text=True, capture_output=True, timeout=9,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr.splitlines(), [
            "commit: 测试进度…", "commit: 测试进度…（已等待 5 秒）",
        ])
        self.assertLess(time.monotonic() - started, 9)

    def test_progress_cleanup_preserves_failure_without_waiting_for_tick(self) -> None:
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; trap \'finish "$?"\' EXIT; start_progress 测试失败; sleep 0.1; exit 7',
             "progress-test", str(self.command)],
            env=self.env, text=True, capture_output=True, timeout=3,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stderr, "commit: 测试失败…\n")

    def test_commit_output_contains_summary_without_git_details_or_message_body(self) -> None:
        result = self.run_plan(self.plan("1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("feat(cli): 增加独立提交入口", result.stdout)
        self.assertIn("所选范围已提交", result.stdout)
        self.assertNotIn("通过单文件执行本地提交", result.stdout)
        self.assertNotIn("create mode", result.stdout)
        self.assertNotIn("root-commit", result.stdout)
        self.assertEqual(self.git("show", "-s", "--format=%B", "HEAD").stdout.strip(), VALID_MESSAGE.strip())

    def test_terminal_commit_exits_without_waiting_for_configured_pager(self) -> None:
        # 使用真实终端和 less，覆盖管道捕获输出时不会触发的分页行为。
        self.git("config", "core.pager", "less -N")
        pid, terminal = pty.fork()
        if pid == 0:
            os.chdir(self.repo)
            os.execve("/bin/bash", [
                "/bin/bash", "-c",
                'source "$1"; trap \'finish "$?"\' EXIT; parse_options; prepare; '
                'collect_context; parse_plan "$2"; start_progress 正在提交并校验; apply_plan',
                "terminal-test", str(self.command), self.plan("1"),
            ], {**self.env, "TERM": "xterm", "GIT_PAGER": "less -N", "LESS": ""})
        output = bytearray()
        status = None
        deadline = time.monotonic() + 8
        try:
            while time.monotonic() < deadline:
                if select.select([terminal], [], [], 0.1)[0]:
                    try:
                        chunk = os.read(terminal, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        chunk = b""
                    output.extend(chunk)
                finished, child_status = os.waitpid(pid, os.WNOHANG)
                if finished:
                    status = child_status
                    break
            self.assertIsNotNone(status, "提交被分页器阻塞，未自动退出")
            self.assertEqual(os.waitstatus_to_exitcode(status), 0, output.decode())
            self.assertIn("所选范围已提交", output.decode())
            self.assertIn("feat(cli): 增加独立提交入口", output.decode())
        finally:
            if status is None:
                os.killpg(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
            os.close(terminal)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_help_from_outside_repository_needs_no_companion_files(self) -> None:
        result = self.run_commit("--help", cwd=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No companion files", result.stdout)
        self.assertEqual(list(self.command.parent.iterdir()), [self.command])

    def test_preview_works_without_codex_and_preserves_git_state(self) -> None:
        before = self.git("status", "--porcelain=v1").stdout
        result = self.run_commit("--dry-run", "优先按功能分批")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("codex -a never exec --sandbox read-only --ephemeral --enable shell_tool", result.stdout)
        self.assertIn("--model gpt-6-sol -c model_reasoning_effort=medium", result.stdout)
        self.assertIn("--ignore-user-config --disable plugins --disable memories --disable chronicle", result.stdout)
        self.assertIn("mcp_servers={}", result.stdout)
        self.assertIn("reading_mode: grouped", result.stdout)
        self.assertIn("scope: whole_worktree", result.stdout)
        self.assertIn("优先按功能分批", result.stdout)
        self.assertIn("FILES 1 2", result.stdout)
        self.assertNotIn("+initial", result.stdout)
        self.assertNotIn("AGENT_TASK_V1", result.stdout)
        self.assertNotIn("sn-cli", result.stdout)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)

    def test_paths_are_literal_normalized_and_repo_relative(self) -> None:
        result = self.run_commit("--print-prompt", "--path", "./nested//path", "--path", "change.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scope: paths", result.stdout)
        self.assertIn("file_id 1: change.txt", result.stdout)
        self.assertNotIn("file_id: 2", result.stdout)

    def test_command_preview_overrides_inherited_codex_home(self) -> None:
        self.env["CODEX_HOME"] = str(self.scratch / "other-codex-home")
        result = self.run_commit("--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        import shlex
        arguments = shlex.split(result.stdout)
        self.assertEqual(arguments[0], f"CODEX_HOME={os.environ['HOME']}/.codex-aip")
        self.assertEqual(arguments[1], "codex")
        self.assertIn("--ignore-user-config", arguments)
        self.assertIn("--ephemeral", arguments)
        self.assertNotIn(self.env["CODEX_HOME"], result.stdout)

    def test_large_file_and_rule_bodies_do_not_expand_the_prompt(self) -> None:
        marker = "UNIQUE_FILE_BODY_NOT_FOR_PROMPT"
        rule_marker = "UNIQUE_RULE_BODY_NOT_FOR_PROMPT"
        (self.repo / "change.txt").write_text((marker + "\n") * 70000)
        (self.repo / "AGENTS.md").write_text(rule_marker + "\n")
        before = self.git("status", "--porcelain=v1").stdout
        result = self.run_commit("--print-prompt", "--path", "change.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(marker, result.stdout)
        self.assertNotIn(rule_marker, result.stdout)
        self.assertNotIn("diff --git", result.stdout)
        self.assertIn("applicable_rule_path:", result.stdout)
        self.assertIn("file_id 1: change.txt", result.stdout)
        self.assertLess(len(result.stdout.encode()), 16000)
        self.assertIn("reading_mode: grouped", result.stdout)
        self.assertNotIn("small_read_command（", result.stdout)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)

    def test_prompt_contains_paths_without_tracked_or_untracked_bodies(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        (self.repo / "change.txt").write_text("updated tracked content\n")
        name = "新 文件'$(touch injected).txt"
        (self.repo / name).write_text("new untracked content\n")
        before = self.git("status", "--porcelain=v1").stdout
        result = self.run_commit("--print-prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("file_id 1: change.txt", result.stdout)
        self.assertIn("新 文件", result.stdout)
        self.assertNotIn("updated tracked content", result.stdout)
        self.assertNotIn("new untracked content", result.stdout)
        self.assertFalse((self.repo / "injected").exists())
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")

    def test_many_small_files_include_complete_metadata_without_bodies(self) -> None:
        for index in range(40):
            (self.repo / f"small-{index:02d}.txt").write_text("one line\n")
        result = self.run_commit("--print-prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("selected_file_count: 41", result.stdout)
        self.assertIn("reading_mode: grouped", result.stdout)
        self.assertIn("manifest_mode: embedded", result.stdout)
        self.assertNotIn("+one line", result.stdout)
        self.assertLessEqual(len(result.stdout.encode()), 131072)

    def test_small_binary_change_uses_grouped_read(self) -> None:
        (self.repo / "image.bin").write_bytes(b"\x00\x01\x02")
        before = self.git("status", "--porcelain=v1").stdout
        result = self.run_commit("--print-prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reading_mode: grouped", result.stdout)
        self.assertNotIn("small_read_command（", result.stdout)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)

    def test_staged_preview_identifies_index_scope_without_any_body(self) -> None:
        (self.repo / "change.txt").write_text("UNIQUE_STAGED_BODY\n")
        self.git("add", "--", "change.txt")
        (self.repo / "change.txt").write_text("UNIQUE_WORKTREE_BODY\n")
        result = self.run_commit("--print-prompt", "--staged")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scope: staged_only", result.stdout)
        self.assertIn("staged_ids: 1", result.stdout)
        self.assertIn("initially_staged: yes", result.stdout)
        self.assertNotIn("UNIQUE_STAGED_BODY", result.stdout)
        self.assertNotIn("UNIQUE_WORKTREE_BODY", result.stdout)

    def test_rule_paths_are_provided_without_small_or_large_rule_bodies(self) -> None:
        rule = self.repo / "AGENTS.md"
        rule.write_text("UNIQUE_RULE: 使用中文提交说明\n")
        small = self.run_commit("--print-prompt", "--path", "change.txt")
        self.assertEqual(small.returncode, 0, small.stderr)
        self.assertIn("reading_mode: grouped", small.stdout)
        self.assertIn("applicable_rule_path:", small.stdout)
        self.assertNotIn("UNIQUE_RULE", small.stdout)
        rule.write_text("UNIQUE_LARGE_RULE\n" * 10000)
        large = self.run_commit("--print-prompt", "--path", "change.txt")
        self.assertEqual(large.returncode, 0, large.stderr)
        self.assertIn("reading_mode: grouped", large.stdout)
        self.assertNotIn("UNIQUE_LARGE_RULE", large.stdout)
        self.assertLessEqual(len(large.stdout.encode()), 131072)

    def test_full_prompt_limit_includes_unicode_and_additional_instructions(self) -> None:
        (self.repo / "change.txt").write_text("数据变化\n" * 6500)
        result = self.run_commit("--print-prompt", "附加说明" * 3500)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reading_mode: grouped", result.stdout)
        self.assertNotIn("+数据变化", result.stdout)
        self.assertLessEqual(len(result.stdout.encode()), 131072)
        self.assertIn("--enable shell_tool", self.run_commit("--print-command", "附加说明" * 3500).stdout)

    def test_oversized_instructions_fail_before_codex_and_git_writes(self) -> None:
        before = self.git("status", "--porcelain=v1").stdout
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; trap \'finish "$?"\' EXIT; parse_options; instructions=("$(cat)"); '
             'prepare; collect_context; generate_plan',
             "oversized-prompt", str(self.command)],
            input="说明" * 24000, cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("128 KiB", result.stderr)
        self.assertIn("本次请求未发送", result.stderr)
        self.assertNotIn("command not found", result.stderr)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")

    def test_correction_does_not_echo_large_model_response(self) -> None:
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; parse_options; prepare; collect_context; missing_ids=(1); '
             'prepare_prompt "$(cat)"; printf "%s" "$prompt_text"',
             "correction-budget", str(self.command)],
            input="MODEL_RESPONSE_NOT_TO_ECHO" * 10000,
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout.encode()), 131072)
        self.assertNotIn("MODEL_RESPONSE_NOT_TO_ECHO", result.stdout)
        self.assertIn("确定遗漏的文件", result.stdout)
        self.assertIn("required_file_ids: 1", result.stdout)

    def test_large_manifest_and_correction_preserve_paths_and_cleanup_on_failure(self) -> None:
        directory = self.repo / ("目录" * 30) / ("a" * 100) / ("b" * 100)
        directory.mkdir(parents=True)
        names = [f"file-{index:03d}.txt" for index in range(320)]
        names.append("换行\n制表\t引号'$(touch injected).txt")
        for name in names:
            (directory / name).write_text("BODY_NOT_FOR_PROMPT\n")
        self.git("add", "--", "change.txt")
        before = self.git("status", "--porcelain=v1").stdout
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; trap \'finish "$?"\' EXIT; parse_options; prepare; collect_context; '
             'prepare_prompt ""; printf "%s" "$prompt_text"; '
             'printf "\\nMANIFEST_PATH\\n%s\\nMANIFEST_DATA\\n" "$manifest_dir/files.txt"; '
             'cat "$manifest_dir/files.txt"; missing_ids=(1 "${#files[@]}"); '
             'message_errors=("第 1 批提交说明不合格：正文条数错误"); prepare_prompt previous; '
             'printf "\\nCORRECTION_PROMPT\\n%s\\nCORRECTION_DATA\\n" "$prompt_text"; '
             'cat "$manifest_dir/files.txt"; exit 7',
             "large-manifest", str(self.command)],
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 7, result.stderr)
        prompt, rest = result.stdout.split("\nMANIFEST_PATH\n", 1)
        manifest_path, rest = rest.split("\nMANIFEST_DATA\n", 1)
        manifest, rest = rest.split("\nCORRECTION_PROMPT\n", 1)
        correction, corrected_manifest = rest.split("\nCORRECTION_DATA\n", 1)
        self.assertIn("manifest_mode: file", prompt)
        self.assertIn("selected_file_count: 322", prompt)
        self.assertIn("从 1 到 322 的全部整数", prompt)
        self.assertLessEqual(len(prompt.encode()), 131072)
        self.assertLessEqual(len(correction.encode()), 131072)
        self.assertGreater(len(manifest.encode()), 131072)
        self.assertEqual(manifest.count("file_id "), 322)
        self.assertEqual(len(manifest.splitlines()), 644)
        self.assertIn("state: A ; initially_staged: yes", manifest)
        for name in names[:-1]:
            self.assertIn(name, manifest)
        self.assertIn("file_id 322:", manifest)
        self.assertIn("遗漏 2 个文件，1 个说明格式错误", correction)
        self.assertTrue(corrected_manifest.startswith(manifest))
        self.assertIn("确定遗漏的文件：\nfile_id 1: change.txt", corrected_manifest)
        self.assertIn("正文条数错误", corrected_manifest)
        self.assertNotIn("BODY_NOT_FOR_PROMPT", result.stdout)
        self.assertFalse(Path(manifest_path).parent.exists())
        self.assertFalse((self.repo / "injected").exists())
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)

    def test_auto_prompt_prioritizes_traceable_cohesive_batches(self) -> None:
        result = self.run_commit("--print-prompt")
        self.assertEqual(result.returncode, 0, result.stderr)
        for requirement in (
            "首要目标是便于以后追溯、搜索和回滚", "不同功能或独立修复应分别提交",
            "同一功能的源码、配置、测试、文档", "有依赖的批次依次排列",
            "不为凑批次数强拆", "便于 git log 搜索的业务关键词",
        ):
            self.assertIn(requirement, result.stdout)

    def test_unsafe_or_conflicting_selectors_are_rejected(self) -> None:
        for args in (
            ("--path", "."), ("--path", "././"), ("--path", "/tmp"),
            ("--path", "../other"), ("--path", ":(glob)*"),
            ("--staged", "--path", "change.txt"),
            ("--path", "change.txt", "--staged"), ("--path",),
        ):
            with self.subTest(args=args):
                self.assertNotEqual(self.run_commit("--dry-run", *args).returncode, 0)

    def test_extra_instructions_are_data_not_shell_code(self) -> None:
        marker = self.repo / "injected"
        result = self.run_commit("--print-prompt", "$(touch injected) `touch injected`\n--staged")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scope: whole_worktree", result.stdout)
        self.assertFalse(marker.exists())

    def test_outside_git_and_repository_override_are_rejected(self) -> None:
        result = self.run_commit("--print-prompt", cwd=self.scratch)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not inside a Git repository", result.stderr)
        result = self.run_commit("--repo", str(self.scratch))
        self.assertNotEqual(result.returncode, 0)

    def test_staged_and_path_noop_do_not_need_codex(self) -> None:
        for args in (("--staged",), ("--path", "missing.txt")):
            with self.subTest(args=args):
                result = self.run_commit(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("no-op", result.stdout)

    def test_missing_codex_stops_before_git_writes(self) -> None:
        self.assertIsNone(shutil.which("codex", path=self.env["PATH"]))
        before = self.git("status", "--porcelain=v1").stdout
        result = self.run_commit()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("codex is not available", result.stderr)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, before)

    def test_invalid_messages_do_not_change_index_or_create_commits(self) -> None:
        self.git("add", "--", "change.txt")
        before = self.git("diff", "--cached", "--binary").stdout
        for message in (
            "", "update\n\n- a\n- b\n", VALID_MESSAGE.replace("入口\n", "入口。\n"),
            VALID_MESSAGE.replace("\n\n", "\n", 1),
            "fix(cli): 修复提交\n\n- 只有一条\n",
            VALID_MESSAGE + "\n- 多余空行\n",
            VALID_MESSAGE + "Co-Authored-By: Someone\n",
            VALID_MESSAGE + "- 三\n- 四\n- 五\n- 六\n",
        ):
            with self.subTest(message=message):
                result = self.run_commit("--commit-message", message=message)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("diff", "--cached", "--binary").stdout, before)
                self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_real_commit_preserves_subject_body_and_unstaged_content(self) -> None:
        self.git("add", "--", "change.txt")
        (self.repo / "change.txt").write_text("later unstaged\n", encoding="utf-8")
        result = self.run_commit("--commit-message", message=VALID_MESSAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("show", "-s", "--format=%B").stdout.rstrip(), VALID_MESSAGE.rstrip())
        self.assertEqual(self.git("show", "HEAD:change.txt").stdout, "initial\n")
        self.assertEqual((self.repo / "change.txt").read_text(), "later unstaged\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")

    def test_message_bullet_count_reports_actual_count_without_git_writes(self) -> None:
        self.git("add", "--", "change.txt")
        before = self.git("diff", "--cached", "--binary").stdout
        for count in (0, 1, 7):
            with self.subTest(count=count):
                message = "fix(cli): 修复提交\n\n" + "- 保留变化\n" * count
                result = self.run_commit("--commit-message", message=message)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"body must contain 2 to 5 bullets (got {count})", result.stderr)
                self.assertEqual(self.git("diff", "--cached", "--binary").stdout, before)
                self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_all_repository_commit_hooks_are_disabled(self) -> None:
        hooks = self.repo / ".git" / "hooks"
        for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
            hook = hooks / name
            hook.write_text("#!/bin/sh\ntouch hook-ran\nexit 97\n", encoding="utf-8")
            hook.chmod(0o755)
        self.git("add", "--", "change.txt")
        result = self.run_commit("--commit-message", message=VALID_MESSAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.repo / "hook-ran").exists())

    def test_index_lock_and_in_progress_merge_block_helper(self) -> None:
        self.git("add", "--", "change.txt")
        for state in ("index.lock", "MERGE_HEAD"):
            with self.subTest(state=state):
                path = self.repo / ".git" / state
                path.write_text("blocked\n", encoding="utf-8")
                result = self.run_commit("--commit-message", message=VALID_MESSAGE)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(path.exists())
                path.unlink()

    def test_empty_index_is_not_committed(self) -> None:
        result = self.run_commit("--commit-message", message=VALID_MESSAGE)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no staged changes", result.stderr)

    def test_real_two_batch_plan_covers_all_files(self) -> None:
        (self.repo / "另一 个'file.txt").write_text("second change\n", encoding="utf-8")
        result = self.run_plan(self.plan("1", "2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "2")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")
        self.assertEqual(self.git("show", "HEAD:另一 个'file.txt").stdout, "second change\n")

    def test_single_preview_selects_one_message_without_split_instructions(self) -> None:
        for args in (("--single",), ("--single", "--path", "change.txt"), ("--staged",)):
            with self.subTest(args=args):
                result = self.run_commit("--print-prompt", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("batch_mode: single", result.stdout)
                self.assertIn("不比较拆分方案", result.stdout)
                self.assertNotIn("不预设批次数", result.stdout)
        self.assertIn("batch_mode: auto", self.run_commit("--print-prompt").stdout)

    def test_single_rejects_multiple_batches_before_staging(self) -> None:
        (self.repo / "z.txt").write_text("another intent\n")
        result = self.run_plan(self.plan("1", "2"), "--single")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--single requires exactly one", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")

    def test_single_path_commit_preserves_outside_changes(self) -> None:
        (self.repo / "outside.txt").write_text("unrelated\n")
        result = self.run_plan(self.plan("1"), "--single", "--path", "change.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "1")
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").stdout, "change.txt\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "?? outside.txt\n")

    def test_bulk_staging_uses_two_git_calls_and_literal_paths(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        (self.repo / "change.txt").write_text("updated\n")
        names = [f"new-{index:03d}.txt" for index in range(80)]
        names += ["colon: name.txt", ":(glob)*", "line\nbreak.txt", "quote'$(touch injected).txt"]
        for name in names:
            (self.repo / name).write_text("new content\n")
        trace = self.scratch / "git-trace.log"
        self.env["GIT_TRACE"] = str(trace)
        ids = " ".join(str(index) for index in range(1, len(names) + 2))
        result = self.run_plan(self.plan(ids), "--single")
        self.assertEqual(result.returncode, 0, result.stderr)
        add_calls = [line for line in trace.read_text().splitlines() if "built-in: git add " in line]
        self.assertEqual(len(add_calls), 2, add_calls)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")
        committed = self.git("ls-tree", "-z", "--name-only", "HEAD").stdout.rstrip("\0").split("\0")
        self.assertEqual(set(committed), {"change.txt", *names})
        self.assertFalse((self.repo / "injected").exists())

    def test_index_mode_drift_blocks_commit_with_unchanged_worktree(self) -> None:
        self.git("config", "core.filemode", "false")
        self.git("add", "--", "change.txt")
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; parse_options; prepare; '
             'git update-index --chmod=+x -- change.txt; check_unchanged',
             "index-drift-test", str(self.command)],
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("index content changed", result.stderr)
        self.assertEqual((self.repo / "change.txt").read_text(), "initial\n")

    def test_fingerprint_checks_cover_files_after_first_chunk(self) -> None:
        for index in range(130):
            (self.repo / f"part-{index:03d}.txt").write_text("initial\n")
        (self.repo / "z-last.txt").write_text("initial\n")
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; parse_options; prepare; printf "changed\\n" > z-last.txt; check_unchanged',
             "chunk-drift-test", str(self.command)],
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("file changed during commit: z-last.txt", result.stderr)

    def test_symlink_target_drift_is_detected_without_following_target(self) -> None:
        (self.repo / "link").symlink_to("change.txt")
        result = subprocess.run(
            ["/bin/bash", "-c",
             'source "$1"; parse_options; prepare; ln -sf missing-target link; check_unchanged',
             "symlink-drift-test", str(self.command)],
            cwd=self.repo, env=self.env, text=True, capture_output=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("file changed during commit: link", result.stderr)
        self.assertEqual((self.repo / "change.txt").read_text(), "initial\n")

    def test_invalid_plan_is_rejected_before_any_staging(self) -> None:
        (self.repo / "z.txt").write_text("second change\n", encoding="utf-8")
        for plan in (
            self.plan("1"), self.plan("1", "1 2"), self.plan("1 3"),
            self.plan("0 1 2"), self.plan("01 2"), self.plan("1;touch injected 2"),
            "```\n" + self.plan("1 2") + "```\n", self.plan("1 2").removesuffix("END\n"),
            "ABORT 无法安全分批\n",
        ):
            with self.subTest(plan=plan):
                result = self.run_plan(plan)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")
                self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)
                self.assertFalse((self.repo / "injected").exists())

    def test_initial_index_cannot_be_reordered_by_model(self) -> None:
        (self.repo / "z.txt").write_text("pre-staged\n", encoding="utf-8")
        self.git("add", "--", "z.txt")
        initial_index = self.git("diff", "--cached", "--binary").stdout
        records = self.git("status", "--porcelain=v1", "--no-renames", "-z").stdout.split("\0")
        ids = {record[3:]: str(index + 1) for index, record in enumerate(records) if record}
        rejected = self.run_plan(self.plan(ids["change.txt"], ids["z.txt"]))
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("initially staged files", rejected.stderr)
        self.assertEqual(self.git("diff", "--cached", "--binary").stdout, initial_index)
        accepted = self.run_plan(self.plan(ids["z.txt"], ids["change.txt"]))
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_missing_files_are_reported_and_initial_index_is_preserved(self) -> None:
        (self.repo / "z 空白.txt").write_text("second change\n")
        self.git("add", "--", "change.txt", "z 空白.txt")
        initial_index = self.git("diff", "--cached", "--binary").stdout
        result = self.run_plan(self.plan("1"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("仅覆盖 1/2 个文件", result.stderr)
        self.assertIn("file_id 2", result.stderr)
        self.assertIn("z 空白.txt", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--binary").stdout, initial_index)
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_corrected_plan_replaces_partial_plan_and_covers_full_manifest(self) -> None:
        (self.repo / "z.txt").write_text("second change\n")
        result = self.run_correction(self.plan("1"), self.plan("1", "2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("selected_file_count: 2", result.stdout)
        self.assertIn("required_file_ids: 1 2", result.stdout)
        self.assertIn("确定遗漏的文件：\nfile_id 2: z.txt", result.stdout)
        self.assertIn("不要只输出遗漏部分", result.stdout)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "2")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_correction_containing_only_missing_files_still_cannot_commit(self) -> None:
        (self.repo / "z.txt").write_text("second change\n")
        result = self.run_correction(self.plan("1"), self.plan("2"))
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("file_id 1: change.txt", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_invalid_later_message_blocks_all_batches_and_reports_batch(self) -> None:
        (self.repo / "z.txt").write_text("second change\n")
        self.git("add", "--", "change.txt")
        before = self.git("diff", "--cached", "--binary").stdout
        for message, error in (
            ("fix(cli): 修复提交\n\n- 只有一条\n", "got 1"),
            (VALID_MESSAGE.replace("feat(cli)", "unknown(cli)"), "subject must be"),
        ):
            with self.subTest(error=error):
                result = self.run_plan(self.plan("1") + f"BEGIN\nFILES 2\n{message}END\n")
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("第 2 批提交说明不合格", result.stderr)
                self.assertIn(error, result.stderr)
                self.assertEqual(self.git("diff", "--cached", "--binary").stdout, before)
                self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_format_correction_uses_diagnostic_without_echoing_model_body(self) -> None:
        initial = "BEGIN\nFILES 1\nfix(cli): 修复提交\n\n- MODEL_BODY $(touch injected)\nEND\n"
        result = self.run_correction(initial, self.plan("1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("第 1 批提交说明不合格", result.stdout)
        self.assertIn("body must contain 2 to 5 bullets (got 1)", result.stdout)
        self.assertNotIn("MODEL_BODY", result.stdout + result.stderr)
        self.assertNotIn("确定遗漏的文件", result.stdout)
        self.assertLessEqual(len(result.stdout.encode()), 131072)
        self.assertFalse((self.repo / "injected").exists())
        self.assertEqual(self.git("show", "-s", "--format=%B").stdout.strip(), VALID_MESSAGE.strip())
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "1")

    def test_invalid_format_correction_preserves_index_without_committing(self) -> None:
        self.git("add", "--", "change.txt")
        before = self.git("diff", "--cached", "--binary").stdout
        initial = "BEGIN\nFILES 1\nfix(cli): 修复提交\n\n- 只有一条\nEND\n"
        corrected = "BEGIN\nFILES 1\nfix(cli): 修复提交\n\n" + "- 仍未通过\n" * 7 + "END\n"
        result = self.run_correction(initial, corrected)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("got 7", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--binary").stdout, before)
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_correction_reports_message_errors_and_missing_files_together(self) -> None:
        (self.repo / "z.txt").write_text("second change\n")
        initial = "BEGIN\nFILES 1\nfix(cli): 修复提交\n\n- 只有一条\nEND\n"
        result = self.run_correction(initial, self.plan("1", "2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("第 1 批提交说明不合格", result.stdout)
        self.assertIn("确定遗漏的文件：\nfile_id 2: z.txt", result.stdout)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "2")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_message_error_does_not_make_invalid_plan_boundaries_retryable(self) -> None:
        (self.repo / "z.txt").write_text("second change\n")
        initial = "BEGIN\nFILES 1\nfix(cli): 修复提交\n\n- 只有一条\nEND\n"
        for suffix in (self.plan("1 2"), self.plan("3"), "ABORT 无法安全分批\n", "BEGIN\n"):
            with self.subTest(suffix=suffix):
                result = self.run_correction(initial + suffix, self.plan("1 2"))
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")
                self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def test_staged_plan_preserves_later_unstaged_content(self) -> None:
        self.git("add", "--", "change.txt")
        (self.repo / "change.txt").write_text("later unstaged\n", encoding="utf-8")
        result = self.run_plan(self.plan("1"), "--staged")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("show", "HEAD:change.txt").stdout, "initial\n")
        self.assertEqual((self.repo / "change.txt").read_text(), "later unstaged\n")

    def test_staged_deletion_commits_without_staging_the_missing_path_again(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        self.git("rm", "--", "change.txt")
        result = self.run_plan(self.plan("1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("show", "--format=", "--name-status", "HEAD").stdout, "D\tchange.txt\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_unstaged_deletion_is_staged_and_committed(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        (self.repo / "change.txt").unlink()
        result = self.run_plan(self.plan("1"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("show", "--format=", "--name-status", "HEAD").stdout, "D\tchange.txt\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_staged_deletion_does_not_block_later_additions_and_modifications(self) -> None:
        (self.repo / "existing.txt").write_text("before\n")
        self.git("add", "--", "change.txt", "existing.txt")
        self.git("commit", "-qm", "initial")
        self.git("rm", "--", "change.txt")
        (self.repo / "existing.txt").write_text("after\n")
        (self.repo / "new.txt").write_text("new content\n")
        result = self.run_plan(self.plan("1", "2 3"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").stdout.strip(), "3")
        self.assertEqual(self.git("show", "HEAD:existing.txt").stdout, "after\n")
        self.assertEqual(self.git("show", "HEAD:new.txt").stdout, "new content\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_staged_rename_preserves_both_sides(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        self.git("mv", "--", "change.txt", "renamed.txt")
        result = self.run_plan(self.plan("1 2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").stdout, "renamed.txt\n")
        self.assertEqual(self.git("show", "HEAD:renamed.txt").stdout, "initial\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_unstaged_rename_stages_both_sides(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        (self.repo / "change.txt").rename(self.repo / "renamed.txt")
        result = self.run_plan(self.plan("1 2"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").stdout, "renamed.txt\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "")

    def test_staged_only_deletion_preserves_recreated_untracked_file(self) -> None:
        self.git("add", "--", "change.txt")
        self.git("commit", "-qm", "initial")
        self.git("rm", "--", "change.txt")
        (self.repo / "change.txt").write_text("recreated\n")
        result = self.run_plan(self.plan("1"), "--staged")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").stdout, "")
        self.assertEqual((self.repo / "change.txt").read_text(), "recreated\n")
        self.assertEqual(self.git("status", "--porcelain=v1").stdout, "?? change.txt\n")

    def test_scoped_plan_keeps_outside_changes_and_rejects_outside_index(self) -> None:
        (self.repo / "outside.txt").write_text("preserve\n", encoding="utf-8")
        self.git("add", "--", "outside.txt")
        rejected = self.run_plan(self.plan("1"), "--path", "change.txt")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("outside the selected scope", rejected.stderr)

    def test_scoped_plan_preserves_untracked_outside_files(self) -> None:
        (self.repo / "outside.txt").write_text("preserve\n", encoding="utf-8")
        result = self.run_plan(self.plan("1"), "--path", "change.txt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("outside.txt", self.git("status", "--porcelain=v1").stdout)
        self.assertEqual(self.git("ls-tree", "--name-only", "HEAD").stdout, "change.txt\n")

    def test_drift_blocks_staging_and_keeps_user_changes(self) -> None:
        result = self.run_plan(self.plan("1"), mutate=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("file changed during commit", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")
        self.assertEqual((self.repo / "change.txt").read_text(), "initial\nconcurrent change\n")

    def test_commit_message_is_data_and_never_executed(self) -> None:
        message = VALID_MESSAGE.replace("增加独立提交入口", "保留字面量 $(touch injected)")
        result = self.run_plan(f"BEGIN\nFILES 1\n{message}END\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.repo / "injected").exists())
        self.assertIn("$(touch injected)", self.git("show", "-s", "--format=%s").stdout)

    def test_real_git_failure_keeps_index_and_does_not_claim_success(self) -> None:
        self.git("config", "user.name", "")
        result = self.run_plan(self.plan("1"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git commit failed", result.stderr)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "change.txt\n")

    def test_sensitive_diff_is_blocked_before_model_input(self) -> None:
        (self.repo / "change.txt").write_text("ghp_" + "A" * 25 + "\n", encoding="utf-8")
        result = self.run_commit("--dry-run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("possible credential", result.stderr)
        self.assertNotIn("A" * 25, result.stdout + result.stderr)

    def test_sk_fragment_inside_opaque_string_is_not_treated_as_a_key(self) -> None:
        for prefix in ("opaque", "opaque_", "opaque-", "opaque9"):
            with self.subTest(prefix=prefix):
                (self.repo / "change.txt").write_text(prefix + "sk-" + "A" * 100 + "\n")
                result = self.run_commit("--dry-run")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")

    def test_standalone_sk_keys_are_still_blocked_without_disclosing_values(self) -> None:
        key = "sk-" + "A" * 30
        for text in (key, f"API_KEY={key}", f'{{"api_key":"{key}"}}', f"token: {key}"):
            with self.subTest(text=text):
                (self.repo / "change.txt").write_text(text + "\n")
                result = self.run_commit("--dry-run")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("possible credential", result.stderr)
                self.assertNotIn(key, result.stdout + result.stderr)
                self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, "")


if __name__ == "__main__":
    unittest.main()
