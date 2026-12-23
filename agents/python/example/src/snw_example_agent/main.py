"""示例执行器入口。T4 实现 echo、edit-in、slow 三个场景。"""

import sys


def scenario_of(prompt: str) -> str:
    """指令第一行写 scenario:<名称> 选择场景，不写时为 echo。"""
    first = prompt.split("\n", 1)[0].strip()
    return first.removeprefix("scenario:").strip() if first.startswith("scenario:") else "echo"


def main() -> None:
    sys.stderr.write("snw-example-agent: 未实现\n")
    raise SystemExit(2)
