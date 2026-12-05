"""Read-only Agent-facing tool registry metadata.

This module owns tool discovery, schema rendering, visible metadata, and
diagnostics for the Agent control plane. Actual tool calls, capability checks,
dangerous-action handling, and external command execution belong to ``sn-cli``.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from apps.workspace.paths import WB_ROOT
from typing import Any

from apps.workspace.yaml_lite import load_yaml


ROOT = WB_ROOT
DEFAULT_TOOL_DIRS = (ROOT / "apps" / "agent" / "conf" / "tools",)


@dataclass(frozen=True)
class ToolMetadata:
    name: str
    description: str
    schema: dict[str, Any]
    kind: str
    capability: str
    dangerous: bool
    source: str

    def as_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.schema,
            "kind": self.kind,
            "capability": self.capability,
            "dangerous": self.dangerous,
            "source": self.source,
        }

    def as_visible_metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "capability": self.capability,
            "dangerous": self.dangerous,
            "source": self.source,
        }


BUILTIN_TOOL_METADATA = (
    ToolMetadata(
        name="echo",
        description="返回传入参数，用于验证 sn-cli tool 执行链路。",
        schema={"type": "object"},
        kind="function",
        capability="",
        dangerous=False,
        source="apps.agent.default",
    ),
    ToolMetadata(
        name="require-capability",
        description="需要 capability 的测试工具，用于验证 sn-cli capability gate。",
        schema={"type": "object"},
        kind="function",
        capability="tool.execute",
        dangerous=False,
        source="apps.agent.default",
    ),
    ToolMetadata(
        name="run-agent",
        description="声明一个外部 Agent Run；执行、capability gate 和外部命令处理归 sn-cli。",
        schema={"type": "object"},
        kind="external",
        capability="shell",
        dangerous=True,
        source="apps.agent.default",
    ),
)


class AgentToolRegistry:
    """Read-only registry for tool metadata visible to the Agent layer."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolMetadata] = {}
        self._errors: list[dict[str, str]] = []

    @classmethod
    def load(
        cls,
        *,
        tools_dirs: list[str | Path] | None = None,
        include_builtin: bool = True,
    ) -> "AgentToolRegistry":
        registry = cls()
        if include_builtin:
            for item in BUILTIN_TOOL_METADATA:
                registry._tools[item.name] = item
        for directory in tools_dirs if tools_dirs is not None else DEFAULT_TOOL_DIRS:
            registry.register_dir(directory)
        return registry

    def register_dir(self, directory: str | Path) -> None:
        root = Path(directory)
        if not root.is_absolute():
            root = ROOT / root
        if root.is_file():
            self._load_external_yaml(root)
            return
        if not root.exists():
            return
        if not root.is_dir():
            self._errors.append({"path": _display_path(root), "error": "tool root is not a directory"})
            return
        for path in [*sorted(root.glob("*.tool.yaml")), *sorted(root.glob("*/tool.yaml"))]:
            self._load_external_yaml(path)

    def doctor(self) -> dict[str, Any]:
        external = [tool for tool in self._tools.values() if tool.source != "apps.agent.default"]
        return {
            "ok": not self._errors,
            "loaded": len(self._tools),
            "builtin": len(BUILTIN_TOOL_METADATA),
            "external": len(external),
            "tool_roots": [_display_path(path) for path in DEFAULT_TOOL_DIRS],
            "errors": self._errors,
            "execution_owner": "sn-cli",
        }

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.as_schema() for tool in sorted(self._tools.values(), key=lambda item: item.name)]

    def visible_metadata(self) -> list[dict[str, Any]]:
        return [tool.as_visible_metadata() for tool in sorted(self._tools.values(), key=lambda item: item.name)]

    def get(self, name: str) -> ToolMetadata:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"unknown tool metadata: {name}") from exc

    def _load_external_yaml(self, path: Path) -> None:
        try:
            raw = load_yaml(path) or {}
            if not isinstance(raw, dict):
                raise ValueError("tool yaml root must be an object")
            name = str(raw.get("name") or "").strip()
            if not name:
                raise ValueError("tool yaml must contain name")
            kind = str(raw.get("kind") or "external").strip() or "external"
            if kind != "external":
                raise ValueError("agent tool registry only accepts metadata for kind: external")
            schema = raw.get("schema") or {}
            if not isinstance(schema, dict):
                raise ValueError("schema must be an object")
            self._tools[name] = ToolMetadata(
                name=name,
                description=str(raw.get("description") or ""),
                schema=schema,
                kind=kind,
                capability=str(raw.get("capability") or ""),
                dangerous=bool(raw.get("dangerous", True)),
                source=_display_path(path),
            )
        except Exception as exc:  # noqa: BLE001 - bad metadata must not break all registry reads.
            self._errors.append({"path": _display_path(path), "error": f"{type(exc).__name__}: {exc}"})


def _display_path(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _load_from_args(args: argparse.Namespace) -> AgentToolRegistry:
    return AgentToolRegistry.load(tools_dirs=args.tools_dir, include_builtin=not args.no_builtin)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent tools",
        description="Agent tool metadata registry; execution stays in sn-cli.",
    )
    parser.add_argument("--tools-dir", action="append", default=None, help="external tool metadata dir or file")
    parser.add_argument("--no-builtin", action="store_true", help="hide built-in runtime tool metadata")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check readable tool metadata")
    doctor.add_argument("--json", action="store_true")

    schemas = sub.add_parser("schemas", help="render tool schemas")
    schemas.add_argument("--json", action="store_true")

    visible = sub.add_parser("visible", help="render Agent-visible tool metadata")
    visible.add_argument("--json", action="store_true")

    list_cmd = sub.add_parser("list", help="list tool names")
    list_cmd.add_argument("--json", action="store_true")

    metadata = sub.add_parser("metadata", help="show one tool metadata record")
    metadata.add_argument("name")
    metadata.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    registry = _load_from_args(args)

    if args.command == "doctor":
        payload = registry.doctor()
        if args.json:
            _print_json(payload)
        else:
            print(f"ok: {payload['ok']}")
            print(f"loaded: {payload['loaded']}")
            print(f"execution_owner: {payload['execution_owner']}")
        return 0 if payload["ok"] else 1
    if args.command == "schemas":
        payload = {"ok": True, "tools": registry.schemas(), "doctor": registry.doctor()}
        if args.json:
            _print_json(payload)
        else:
            for tool in payload["tools"]:
                print(f"{tool['name']}\t{tool['kind']}\t{tool['capability']}")
        return 0
    if args.command == "visible":
        payload = {"ok": True, "tools": registry.visible_metadata(), "doctor": registry.doctor()}
        if args.json:
            _print_json(payload)
        else:
            for tool in payload["tools"]:
                print(f"{tool['name']}\t{tool['kind']}\t{tool['source']}")
        return 0
    if args.command == "list":
        names = [tool["name"] for tool in registry.visible_metadata()]
        if args.json:
            _print_json({"ok": True, "tools": names, "doctor": registry.doctor()})
        else:
            print("\n".join(names))
        return 0
    if args.command == "metadata":
        try:
            tool = registry.get(args.name).as_schema()
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if args.json:
            _print_json({"ok": True, "tool": tool})
        else:
            print(f"{tool['name']}\t{tool['kind']}\t{tool['capability']}")
            print(tool["description"])
        return 0
    return 2


__all__ = ["AgentToolRegistry", "BUILTIN_TOOL_METADATA", "ToolMetadata", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
