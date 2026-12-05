from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from apps.agent.context_project_summary import build_project_summary_prompt

from apps.api.main import app


class ProjectContextTest(unittest.TestCase):
    def test_project_summary_prompt_uses_safe_local_context(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "AGENTS.md").write_text("项目协作约定", encoding="utf-8")
            (root / ".env").write_text("BAILIAN_API_KEY=SECRET_VALUE", encoding="utf-8")
            (root / "documents" / "designs" / "contracts").mkdir(parents=True)
            (root / "documents" / "designs" / "contracts" / "ai-workbench-architecture.md").write_text(
                "通用执行由 sn-cli 负责。\n", encoding="utf-8",
            )
            (root / "apps" / "api").mkdir(parents=True)
            (root / "apps" / "api" / "README.md").write_text("FastAPI 服务入口", encoding="utf-8")
            (root / "wb" / "cli").mkdir(parents=True)
            (root / "wb" / "__init__.py").write_text("", encoding="utf-8")
            (root / "wb" / "task").mkdir(parents=True)
            (root / "wb" / "task" / "sn_cli.py").write_text("# thin client\n", encoding="utf-8")
            (root / "skills" / "demo").mkdir(parents=True)
            (root / "skills" / "demo" / "SKILL.md").write_text("# Demo Skill\nbody", encoding="utf-8")

            payload = build_project_summary_prompt(root, "看下当前项目实现了什么")

        prompt = payload["prompt"]
        self.assertIn("看下当前项目实现了什么", prompt)
        self.assertIn("项目协作约定", prompt)
        self.assertIn("FastAPI 服务入口", prompt)
        self.assertIn("documents/designs/contracts/ai-workbench-architecture.md", payload["sources"])
        self.assertIn("wb/task/sn_cli.py", prompt)
        self.assertIn("skills/demo/SKILL.md: Demo Skill", prompt)
        self.assertNotIn("SECRET_VALUE", prompt)
        self.assertGreater(payload["context_bytes"], 0)

    def test_project_summary_route_is_registered(self) -> None:
        paths = {getattr(route, "path", "") for route in app.routes}
        self.assertIn("/api/runtime/project-summary", paths)


if __name__ == "__main__":
    unittest.main()
