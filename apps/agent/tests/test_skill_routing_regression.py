from __future__ import annotations

import unittest

from apps.agent import skill_routing_regression


class RoutingRegressionCompatibilityTest(unittest.TestCase):
    def test_compatibility_cli_uses_portable_evaluation(self) -> None:
        self.assertEqual(skill_routing_regression.main(["--fixture", "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
