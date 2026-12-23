# sn-workbench

sn-workbench 是一个本机 AI 执行底座：在你选定的工作区里，用 Claude Code、Codex、OpenCode 或 Pi 执行任务，可以通过 curl、网页、命令行 `run`、TUI 或编辑器来操控，过程实时可见，改文件、执行命令前可以审批。执行器统一经 ACP 接入，历史保存在 `~/.sn/workbench/`。

## 环境要求

- Go 1.27 以上
- Node.js 22.19 以上和 npm
- uv（会自动准备 Python 3.15）
- 已登录的 `claude`、`codex`；`opencode`、`pi` 可选
- macOS 或 Linux

## 快速开始

```sh
make setup              # 安装依赖
make build              # 构建 bin/sn-workbench（内嵌网页）
make start              # 在后台启动服务
bin/sn-workbench open   # 登录并打开网页
```

## 用 curl 执行任务

走 Unix socket，不需要 token：

```sh
S=~/.sn/workbench/workbench.sock
curl -sS --unix-socket $S -X POST 'http://local/api/sessions?wait=10m' \
  -H 'Content-Type: application/json' \
  -d '{"agent":"claude","workspace":"/path/to/project","mode":"read-only","prompt":"看看当前项目实现了什么"}'
```

走 TCP 时，加上 `-H "Authorization: Bearer $(cat ~/.sn/workbench/token)"`，地址改为 `http://127.0.0.1:8790`。

## 其他入口

| 入口 | 用法 |
|---|---|
| 命令行 | `bin/sn-workbench run --agent claude "看看当前项目实现了什么"` |
| TUI | `bin/sn-workbench tui` |
| 编辑器 | 在支持 ACP 的编辑器里，命令填 `bin/sn-workbench` 的绝对路径，参数填 `acp --agent claude` |

## 目录

| 目录 | 职责 | 语言 |
|---|---|---|
| `apps/` | 服务层 | Go |
| `clients/` | 交互层：网页、TUI 和 run 命令、编辑器 ACP 桥 | TypeScript |
| `agents/` | 执行层：ACP 执行器及其公共库 | TypeScript、Python |
| `scripts/` | 开发和维护脚本 | shell、Python |
| `docs/` | 文档 | Markdown、JSON |

## 文档

见 [`docs/README.md`](docs/README.md)。
