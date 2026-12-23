#!/usr/bin/env python3
# /// script
# requires-python = ">=3.13"
# dependencies = ["pyyaml==6.0.5"]
# ///
"""sn-workbench 的目录规则检查，由 make check 的 layout 步骤运行。

检查五类规则：
  root-whitelist  顶层条目必须在白名单里
  language        每个目录只放允许的文件类型
  layer           层间引用：TS 相对 import 不跳出所在区域、@snw 包的方向、
                  源码不引用 scripts/、ACP Go SDK 只在 acpclient 和 e2e
  forbidden       源码里不出现旧平台和外部司南工具的引用，以及 ~/.sn 下除 workbench 以外的路径
  agents-json     docs/agents.json 存在时，和 apps/conf/agents.yaml 一致，开放的档位实测为 pass

用法：
  uv run --locked --script scripts/check-layout.py [--root <仓库根目录>]
  uv run --locked --script scripts/check-layout.py --self-test

文件列表来自 git ls-files --cached --others --exclude-standard，被忽略的文件不参与检查。
违规时逐条输出「文件：规则：说明」，以 1 退出。
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT_ALLOW = {
    ".gitignore",
    "AGENTS.md",
    "CLAUDE.md",
    "Makefile",
    "README.md",
    "agents",
    "apps",
    "clients",
    "docs",
    "scripts",
}

# 目录前缀 → 允许的扩展名。按前缀从长到短匹配。
LANGUAGE = {
    "apps/": {".go", ".sql", ".yaml", ".mod", ".sum", ".md"},
    "clients/": {".ts", ".tsx", ".css", ".html", ".json", ".md", ".svg", ".png", ".ico"},
    "agents/typescript/": {".ts", ".json", ".md"},
    "agents/python/": {".py", ".toml", ".lock", ".md"},
    "scripts/": {".sh", ".py", ".lock", ".md"},
    "docs/": {".md", ".json", ".png", ".svg"},
}
# 没有扩展名、但允许出现的文件名。
LANGUAGE_NAMES = {"agents/python/": {".python-version", "py.typed"}}

TS_AREAS = ("clients/", "agents/typescript/")
TS_FORBIDDEN_PACKAGES = {
    "clients/": ("@snw/agent-kit", "@snw/mock-agent"),
    "agents/typescript/": ("@snw/api-client", "@snw/web", "@snw/terminal", "@snw/editor"),
}
SOURCE_AREAS = ("apps/", "clients/", "agents/", "scripts/")
ACP_GO_SDK = "github.com/coder/acp-go-sdk"
ACP_GO_SDK_ALLOWED = ("apps/internal/acpclient/", "apps/e2e/")

# 写成字符类，避免本文件匹配到自己。
FORBIDDEN = [
    (re.compile(r"(?<![\w-])sn[-_]cli\b"), "外部司南工具"),
    (re.compile(r"(?<![\w-])sn[-]code\b"), "外部司南工具"),
    (re.compile(r"(?<![\w-])sn[-]runtime\b"), "外部司南工具"),
    (re.compile(r"agent[_]python"), "旧平台的执行入口"),
    (re.compile(r"\.sn[/](?!workbench)"), "~/.sn 下除 workbench 以外的路径"),
]
SCRIPTS_REF = re.compile(r"(?<![\w.-])scripts/")
TS_IMPORT = re.compile(r"""(?:\bfrom|\bimport|\brequire)\s*\(?\s*['"]([^'"\n]+)['"]""")

TEXT_SUFFIXES = {
    ".go",
    ".sql",
    ".yaml",
    ".yml",
    ".mod",
    ".ts",
    ".tsx",
    ".css",
    ".html",
    ".json",
    ".py",
    ".toml",
    ".sh",
}
# 生成的锁文件不是源码，不做内容检查。
LOCK_NAMES = {"package-lock.json", "go.sum", "uv.lock"}
TIERS = ("read-only", "workspace-write", "ask", "full-access")


@dataclass(frozen=True)
class Violation:
    path: str
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path}：{self.rule}：{self.detail}"


def list_files(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode()
    files = {p for p in out.split("\0") if p}
    # 已从工作区删除、但还在索引里的文件不检查。
    return sorted(p for p in files if os.path.lexists(root / p))


def suffix_of(path: str) -> str:
    name = posixpath.basename(path)
    return posixpath.splitext(name)[1] if not name.startswith(".") or name.count(".") > 1 else ""


def is_source(path: str) -> bool:
    name = posixpath.basename(path)
    if name in LOCK_NAMES or name.endswith(".lock"):
        return False
    return suffix_of(path) in TEXT_SUFFIXES


def read_text(root: Path, path: str) -> str:
    try:
        return (root / path).read_text(encoding="utf-8", errors="replace")
    except (IsADirectoryError, FileNotFoundError):
        return ""


def check_root(files: list[str]) -> list[Violation]:
    out = []
    for top in sorted({p.split("/", 1)[0] for p in files}):
        if top not in ROOT_ALLOW:
            out.append(Violation(top, "root-whitelist", f"顶层条目 {top} 不在白名单里"))
    return out


def check_language(files: list[str]) -> list[Violation]:
    out = []
    for p in files:
        if p.startswith("apps/") and "/testdata/" in f"/{p}":
            continue
        if p.startswith("agents/") and p.count("/") == 1:
            if p != "agents/README.md":
                out.append(Violation(p, "language", "agents/ 下只能有 README.md 和两个语言目录"))
            continue
        prefix = next((k for k in sorted(LANGUAGE, key=len, reverse=True) if p.startswith(k)), None)
        if prefix is None:
            if p.startswith("agents/"):
                out.append(Violation(p, "language", "agents/ 下只有 typescript/ 和 python/"))
            continue
        name = posixpath.basename(p)
        if name in LANGUAGE_NAMES.get(prefix, set()):
            continue
        if suffix_of(p) not in LANGUAGE[prefix]:
            allowed = " ".join(sorted(LANGUAGE[prefix]))
            out.append(Violation(p, "language", f"{prefix} 只允许 {allowed}"))
    return out


def check_layers(root: Path, files: list[str]) -> list[Violation]:
    out = []
    for p in files:
        area = next((a for a in TS_AREAS if p.startswith(a)), None)
        if area and suffix_of(p) in {".ts", ".tsx"}:
            text = read_text(root, p)
            for spec in TS_IMPORT.findall(text):
                if spec.startswith("./") or spec.startswith("../"):
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(p), spec))
                    if not target.startswith(area):
                        out.append(Violation(p, "layer", f"相对 import {spec} 跳出了 {area}"))
                    continue
                for pkg in TS_FORBIDDEN_PACKAGES[area]:
                    if spec == pkg or spec.startswith(pkg + "/"):
                        out.append(Violation(p, "layer", f"{area} 不能 import {pkg}"))
        if p.startswith(("apps/", "clients/", "agents/")) and is_source(p):
            if SCRIPTS_REF.search(read_text(root, p)):
                out.append(Violation(p, "layer", "产品代码不能引用 scripts/"))
        if p.startswith("apps/") and p.endswith(".go") and not p.startswith(ACP_GO_SDK_ALLOWED):
            if ACP_GO_SDK in read_text(root, p):
                out.append(
                    Violation(p, "layer", "ACP Go SDK 只能在 apps/internal/acpclient/ 和 apps/e2e/")
                )
    return out


def check_forbidden(root: Path, files: list[str]) -> list[Violation]:
    out = []
    for p in files:
        if not p.startswith(SOURCE_AREAS) or not is_source(p):
            continue
        text = read_text(root, p)
        for pattern, why in FORBIDDEN:
            m = pattern.search(text)
            if m:
                line = text.count("\n", 0, m.start()) + 1
                out.append(Violation(f"{p}:{line}", "forbidden", f"{why}（{m.group(0)}）"))
    return out


def check_agents_json(root: Path) -> list[Violation]:
    path = root / "docs/agents.json"
    if not path.exists():
        return []
    rel = "docs/agents.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [Violation(rel, "agents-json", f"不是合法 JSON：{e}")]
    registry = yaml.safe_load((root / "apps/conf/agents.yaml").read_text(encoding="utf-8")) or {}
    reg_agents = {a["id"]: a for a in registry.get("agents") or []}
    probed = {a.get("id"): a for a in data.get("agents") or [] if isinstance(a, dict)}
    out = []
    if set(reg_agents) != set(probed):
        out.append(
            Violation(
                rel,
                "agents-json",
                f"执行器 id 和注册表不一致：注册表 {sorted(reg_agents)}，"
                f"实测 {sorted(map(str, probed))}",
            )
        )
    for agent_id, entry in reg_agents.items():
        for tier in entry.get("modes") or {}:
            result = ((probed.get(agent_id) or {}).get("tiers") or {}).get(tier, {}).get("result")
            if result != "pass":
                out.append(
                    Violation(
                        rel,
                        "agents-json",
                        f"{agent_id} 开放了 {tier}，但实测结果是 {result or '缺失'}，应为 pass",
                    )
                )
    return out


def run_checks(root: Path, files: list[str]) -> list[Violation]:
    return [
        *check_root(files),
        *check_language(files),
        *check_layers(root, files),
        *check_forbidden(root, files),
        *check_agents_json(root),
    ]


def self_test() -> int:
    """构造每条规则的违规样例和一组合规样例，确认规则都能报出来，且没有误报。"""
    cli = "sn" + "-cli"
    samples = {
        # 合规样例
        "AGENTS.md": "",
        "apps/go.mod": "module sn-workbench/apps\n",
        "apps/internal/acpclient/client.go": f'import "{ACP_GO_SDK}"\n',
        "apps/internal/config/testdata/any.bin": "",
        "apps/conf/defaults.yaml": "data: ~/.sn/workbench\n",
        "clients/web/package.json": '{"scripts": {"build": "vite build"}}\n',
        "clients/web/src/ok.ts": 'import { a } from "./a.js";\nimport "@snw/api-client";\n',
        "agents/README.md": "",
        "agents/python/.python-version": "3.15\n",
        "agents/python/kit/src/snw_agent_kit/py.typed": "",
        "scripts/check.sh": "echo scripts/x\n",
        # 违规样例：每一行后面的注释是期望报出的规则
        "stray.txt": "",  # root-whitelist
        "apps/main.py": "",  # language
        "clients/web/src/x.js": "",  # language
        "agents/notes.txt": "",  # language
        "clients/web/src/escape.ts": 'import x from "../../../apps/x.js";\n',  # layer
        "clients/web/src/kit.ts": 'import { k } from "@snw/agent-kit";\n',  # layer
        "agents/typescript/kit/src/api.ts": 'const m = await import("@snw/api-client/node");\n',
        "apps/internal/app/run.go": 'var s = "scripts/check.sh"\n',  # layer
        "apps/internal/app/sdk.go": f'import "{ACP_GO_SDK}"\n',  # layer
        "clients/terminal/src/old.ts": f'const c = "{cli}";\n',  # forbidden
        "scripts/old.py": 'HOME = "~/.sn' + '/runtime"\n',  # forbidden
        "docs/agents.json": '{"agents": [{"id": "a", "tiers": {"ask": {"result": "fail"}}}]}',
        "apps/conf/agents.yaml": (
            "agents:\n  - id: a\n    modes: {ask: {}}\n  - id: b\n    modes: {}\n"
        ),
    }
    expected = {
        ("stray.txt", "root-whitelist"),
        ("apps/main.py", "language"),
        ("clients/web/src/x.js", "language"),
        ("agents/notes.txt", "language"),
        ("clients/web/src/escape.ts", "layer"),
        ("clients/web/src/kit.ts", "layer"),
        ("agents/typescript/kit/src/api.ts", "layer"),
        ("apps/internal/app/run.go", "layer"),
        ("apps/internal/app/sdk.go", "layer"),
        ("clients/terminal/src/old.ts:1", "forbidden"),
        ("scripts/old.py:1", "forbidden"),
        ("docs/agents.json", "agents-json"),
    }
    with tempfile.TemporaryDirectory(prefix="snw-layout-") as tmp:
        root = Path(tmp)
        for rel, text in samples.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        found = run_checks(root, sorted(samples))
    got = {(v.path, v.rule) for v in found}
    missing = expected - got
    unexpected = got - expected
    agents_json = [v for v in found if v.rule == "agents-json"]
    ok = not missing and not unexpected and len(agents_json) == 2
    for v in found:
        print(f"  {v}")
    if missing:
        print(f"self-test：没有报出 {sorted(missing)}", file=sys.stderr)
    if unexpected:
        print(f"self-test：误报 {sorted(unexpected)}", file=sys.stderr)
    if len(agents_json) != 2:
        print("self-test：agents-json 应报出 id 不一致和档位不是 pass 两条", file=sys.stderr)
    print("self-test：" + ("通过" if ok else "失败"), file=sys.stderr)
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="sn-workbench 的目录规则检查")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--self-test", action="store_true", help="验证每条规则都能报出违规")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    root = args.root.resolve()
    violations = run_checks(root, list_files(root))
    for v in violations:
        print(v)
    if not (root / "docs/agents.json").exists():
        print("layout：docs/agents.json 不存在，跳过 agents.json 检查", file=sys.stderr)
    print(f"layout：{len(violations)} 条违规", file=sys.stderr)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
