#!/usr/bin/env python3
"""Exercise real Public Skill release units outside the Workbench checkout."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from apps.agent import skill_scope


ROOT = Path(__file__).resolve().parents[3]


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        if path.is_symlink():
            digest.update(b"L\0" + relative + b"\0" + os.readlink(path).encode("utf-8") + b"\0")
        elif path.is_dir():
            digest.update(b"D\0" + relative + b"\0")
        elif path.is_file():
            digest.update(b"F\0" + relative + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class PublicSkillPortabilityTests(unittest.TestCase):
    maxDiff = None

    def _portable_env(self, sandbox: Path) -> dict[str, str]:
        home = sandbox / "home"
        temporary = sandbox / "tmp"
        cache = sandbox / "cache"
        for path in (home, temporary, cache):
            path.mkdir(parents=True, exist_ok=True)
        return {
            "PATH": "/usr/bin:/bin",
            "HOME": str(home),
            "TMPDIR": str(temporary),
            "XDG_CACHE_HOME": str(cache),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "PYTHONPATH": "",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
        }

    def _run(self, argv: list[str], *, cwd: Path, env: dict[str, str], skill: str) -> None:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"{skill}: {' '.join(argv)}\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )

    def test_registered_public_release_units_run_outside_workbench(self) -> None:
        identities = skill_scope.load_identities(
            ROOT / "configs" / "skills.yaml",
            root=ROOT,
        )
        public = [
            identity
            for identity in identities.values()
            if identity.enabled and identity.scope == "public"
        ]
        self.assertTrue(public, "registry must contain at least one Public Skill")

        with tempfile.TemporaryDirectory() as directory:
            sandbox = Path(directory)
            non_git_cwd = sandbox / "foreign-non-git"
            git_cwd = sandbox / "foreign-empty-git"
            non_git_cwd.mkdir()
            git_cwd.mkdir()
            env = self._portable_env(sandbox)
            self._run(
                ["git", "init", "--quiet"],
                cwd=git_cwd,
                env=env,
                skill="fixture",
            )

            for identity in sorted(public, key=lambda item: item.name):
                with self.subTest(skill=identity.name):
                    copied = sandbox / "release-units" / identity.name
                    copied.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(identity.source, copied, symlinks=True)
                    copied_identity = skill_scope.SkillIdentity(
                        **{**identity.__dict__, "source": copied}
                    )
                    findings = skill_scope.public_portability_findings(copied_identity)
                    self.assertEqual(
                        findings,
                        [],
                        [finding.as_dict() for finding in findings],
                    )

                    python_files = sorted(
                        path for path in copied.rglob("*.py") if "__pycache__" not in path.parts
                    )
                    shell_files = sorted(copied.rglob("*.sh"))
                    test_files = sorted((copied / "tests").glob("test_*.py"))
                    if python_files or shell_files:
                        self.assertTrue(
                            test_files,
                            f"{identity.name}: executable release unit needs portable tests",
                        )

                    before = _tree_digest(copied)
                    for cwd in (non_git_cwd, git_cwd):
                        if python_files:
                            self._run(
                                [
                                    sys.executable,
                                    "-I",
                                    "-B",
                                    "-c",
                                    (
                                        "import pathlib,sys; "
                                        "[compile(pathlib.Path(p).read_text(encoding='utf-8'), "
                                        "p, 'exec') for p in sys.argv[1:]]"
                                    ),
                                    *[str(path) for path in python_files],
                                ],
                                cwd=cwd,
                                env=env,
                                skill=identity.name,
                            )
                        if shell_files:
                            self._run(
                                ["bash", "-n", *[str(path) for path in shell_files]],
                                cwd=cwd,
                                env=env,
                                skill=identity.name,
                            )
                        if test_files:
                            self._run(
                                [
                                    sys.executable,
                                    "-I",
                                    "-B",
                                    "-m",
                                    "unittest",
                                    "discover",
                                    "-s",
                                    str(copied / "tests"),
                                    "-p",
                                    "test_*.py",
                                ],
                                cwd=cwd,
                                env=env,
                                skill=identity.name,
                            )
                    self.assertEqual(
                        _tree_digest(copied),
                        before,
                        f"{identity.name}: portable checks mutated the copied release unit",
                    )


if __name__ == "__main__":
    unittest.main()
