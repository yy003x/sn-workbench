#!/usr/bin/env python3
"""Compatibility CLI: portable route regression is the deterministic evaluator."""

from __future__ import annotations

from apps.agent import skill_routing_evaluate


def main(argv: list[str] | None = None) -> int:
    return skill_routing_evaluate.main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
