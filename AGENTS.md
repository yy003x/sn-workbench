# sn-workbench：AI 协作规则

本文件是本仓库唯一的 AI 协作规则，`CLAUDE.md` 是指向它的链接。

## 项目

sn-workbench 是本机 AI 执行底座：服务层（`apps/`，Go）通过 ACP 驱动执行层（`agents/`）里的 AI 工具，交互层（`clients/`，TypeScript）通过 HTTP 操控服务层。设计见 `docs/architecture.md`。

## 目录与语言

| 目录 | 职责 | 语言 |
|---|---|---|
| `apps/` | 服务层 | Go |
| `clients/` | 交互层：网页、TUI 和 run 命令、编辑器 ACP 桥 | TypeScript |
| `agents/` | 执行层：ACP 执行器及其公共库 | TypeScript、Python |
| `scripts/` | 开发和维护脚本 | shell、Python |
| `docs/` | 文档 | Markdown、JSON |

- 仓库外数据在 `~/.sn/workbench/`，可以用 `SN_WORKBENCH_HOME` 指定别的位置。
- 只读写这个目录，不碰 `~/.sn` 下的其他内容。

## 依赖方向

- clients 只通过 HTTP 访问服务层，类型只用 `make gen` 生成的。
- apps 只在运行时通过 ACP 启动执行器，不引用 agents 和 clients 的源码。
- agents 不依赖 apps 和 clients。
- 产品代码不依赖 scripts。
- 生产代码里只有 `apps/internal/acpclient` 使用 ACP Go SDK；端到端测试 `apps/e2e` 用它做独立的客户端。

`make check` 的 layout 步骤会检查这些规则。

## 开发命令

| 命令 | 说明 |
|---|---|
| `make setup` | 安装全部依赖：npm、uv、Go |
| `make gen` | 导出 `apps/api/openapi.yaml`，生成 `clients/api-client/src/schema.d.ts` |
| `make build` | 构建执行层和交互层，再编译嵌入网页的 `bin/sn-workbench` |
| `make test` | Go、Vitest、pytest 单元测试 |
| `make check` | 格式、静态检查、测试、OpenAPI 一致性、目录规则 |
| `make e2e` | 用构建好的可执行文件跑端到端测试（mock 执行器） |
| `make e2e-web` | 网页冒烟（Playwright） |
| `make e2e-real` | 真实执行器冒烟，会产生费用 |
| `make e2e-user` | 用户示例：curl 和网页各执行一次，需要服务已在运行，会产生费用 |
| `make web-dev` | 网页开发服务器，127.0.0.1:5679，代理到运行中的服务 |
| `make start`、`stop`、`status`、`logs` | 后台服务管理 |
| `make probe AGENT=<id>` | 实测一个执行器 |

- 每次改动完成前，`make check` 必须通过。
- 改了 API，要运行 `make gen`，并提交 `apps/api/openapi.yaml` 和 `clients/api-client/src/schema.d.ts`。
- 改执行器注册表之前，先用 `make probe` 实测，结论写进 `docs/agents.md` 和 `docs/agents.json`。

## 约定

- 不写版本相等判断，只做能力探测。
- 依赖写精确版本，并提交锁文件。
- 测试只用临时数据目录，不占用 8790 端口。
- 密钥不进仓库。
- 新增根目录条目时，同时修改 `scripts/check-layout.py` 的白名单和本文件。

## Git

- 改动前运行 `git status --short`。
- 只暂存本任务的文件，用显式路径，不用 `git add --all` 或不带路径的 `git add .`。
- 只在用户要求时提交。
- 不 push，不改写历史。
