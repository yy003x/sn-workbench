from __future__ import annotations

from pathlib import Path
import unittest


SKILL_DIR = Path(__file__).resolve().parents[1]


class CliOpsContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        cls.frontmatter = cls.text.split("---", 2)[1]

    def test_identity_does_not_use_session_as_skill_name(self) -> None:
        self.assertIn("name: sn-cli-ops", self.frontmatter)
        self.assertNotIn("name: sn-session", self.frontmatter)
        self.assertNotIn("会话", self.frontmatter)

    def test_current_public_namespaces_are_documented(self) -> None:
        for namespace in ("profile", "session", "job", "server"):
            self.assertIn(f"sn-cli help {namespace}", self.text)

    def test_private_tmux_carrier_is_not_a_public_namespace(self) -> None:
        self.assertIn("没有公共 `tmux` namespace", self.text)
        self.assertIn("session attach", self.text)

    def test_optional_cli_and_readback_are_explicit(self) -> None:
        self.assertIn("可选外部 CLI", self.text)
        self.assertIn("回读", self.text)
        self.assertIn("sn-model", self.text)


if __name__ == "__main__":
    unittest.main()
