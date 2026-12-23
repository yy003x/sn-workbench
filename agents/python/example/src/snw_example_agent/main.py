"""snw-example-agent 命令入口：在 stdin/stdout 上运行示例执行器，stdin 关闭后退出。"""

from snw_agent_kit import run_stdio

from .agent import ExampleAgent


def main() -> None:
    run_stdio(ExampleAgent())
