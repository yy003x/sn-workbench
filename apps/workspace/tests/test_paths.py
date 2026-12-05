from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.workspace import paths


class WorkspacePathsTest(unittest.TestCase):
    def test_runtime_bin_dirs_sort_node_versions_semantically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            node_root = home / ".nvm" / "versions" / "node"
            for version in ("v9.11.2", "v20.18.0", "v22.0.0-rc.1", "v22.0.0"):
                (node_root / version / "bin").mkdir(parents=True)

            with patch.object(paths.Path, "home", return_value=home):
                node_bins = [
                    item
                    for item in paths.wb_runtime_bin_dirs()
                    if node_root in item.parents
                ]

        self.assertEqual(
            [item.parent.name for item in node_bins],
            ["v22.0.0", "v22.0.0-rc.1", "v20.18.0", "v9.11.2"],
        )


if __name__ == "__main__":
    unittest.main()
