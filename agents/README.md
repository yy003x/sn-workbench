# 执行层

执行层放 ACP 执行器及其公共库，按语言分两个目录：

| 目录 | 内容 | 工具链 |
|---|---|---|
| `typescript/` | `@snw/agent-kit`、`@snw/mock-agent`，以及三个 ACP 适配器的精确版本依赖 | npm workspaces |
| `python/` | `snw-agent-kit`、`snw-example-agent` | uv workspace |

服务层按 `apps/conf/agents.yaml` 的注册表启动执行器，命令的查找顺序是：绝对路径、`typescript/node_modules/.bin/`、`python/.venv/bin/`、`PATH`。

T3、T4 完成后补全各部分的说明。
