---
plan_id: sn-workbench-executor-merge
plan_state: ready
complexity: deep
review_status: pass
blocking_questions: 0
decision_complete: true
execution_ready: true
source_of_truth: true
execution_policy: checkpoint
updated_at: 2026-12-24
scope: global
artifact_path: docs/plans/three-layer-rebuild.md
---

# Plan: 按三层架构重建 sn-workbench，移除旧 Python 平台，并退役 sn-agent-console 原型

## Objective

把 sn-workbench 仓库重建为一个本机 AI 执行底座。每个目录对应一层，语言固定：

| 目录 | 职责 | 语言 |
|---|---|---|
| `apps/` | 服务层 | Go |
| `clients/` | 交互层：网页、TUI 和 run 命令、编辑器 ACP 桥 | TypeScript |
| `agents/` | 执行层：ACP 执行器及其公共库 | TypeScript、Python |
| `scripts/` | 开发和维护脚本 | shell、Python |
| `docs/` | 文档 | Markdown、JSON |

**用户能做什么**

- 入口：curl、网页、`run` 命令、TUI 或编辑器。
- 可以选择：
  - 工作区；
  - 执行器：Claude Code、Codex、OpenCode、Pi；
  - 模型、推理强度、权限档。
- 任务在本机执行，可以实时查看、审批、追问、取消。
- 历史保存在仓库外的 `~/.sn/workbench/`。

**同时完成的事**

- 旧 Python 平台从主分支整体移除，不打标签，包括它的前端、Skill 治理、规则、运行记录等。
- 不依赖 sn-cli、sn-code、sn-runtime，不设版本门禁。
- 全部验收通过后，经用户分别明确确认：
  - 退役 `/Users/yang/sinan/sn-agent-console` 原型；
  - 清理本机的旧平台遗留数据。

## Background

**原型**：`/Users/yang/sinan/sn-agent-console`，不在 Git 中，只作参考，不复用它的代码和数据。
- 组成：Go 标准库 HTTP 服务、Python worker（claude-agent-sdk、`codex exec --json`）、原生 TS 页面，端口 8787。
- 已验证：curl 同步、流式、异步调用；取消；持久化；只读和可写权限；MCP 隔离；Host 和 Origin 防护。

**用户决定**（2026-12-22 至 12-23）：
1. 去掉 sn-cli `contract_version 9` 的限制。旧平台整体移除后，`apps/workspace/sn_cli.py` 随之删除，这一条自然满足。
2. 融合进 sn-workbench，不依赖 sn-cli、sn-code、sn-runtime。
3. 不增加契约版本限制，只做纯粹的执行底座。
4. 不使用 sn-runtime 的 `cc` profile；接入方式只保留 ACP 和 SDK。
5. 采用三层架构，用中立立场选最新技术栈。
6. 落地不背历史包袱；sn-workbench 现状和原型代码都只作参考。
7. 仓库外数据统一放在 `~/.sn/workbench/`。
8. 文档放 `docs/`；`outputs/` 不再沿用 scope/owner 的结构。
9. 旧 Python 平台无须保留。
10. TUI、run 命令和编辑器桥改用 TypeScript。
11. 目录分工：
    - `apps/` 全是 Go；
    - `ui/` 改名为 `clients/`，全是 TypeScript；
    - `agents/` 用 Python 和 TypeScript；
    - `scripts/` 用 shell 和 Python；
    - `docs/` 以 Markdown 和 JSON 为主。

**架构说明**
- 位置：`docs/architecture.md`，给人读的说明，是本计划的说明性附件。
- T2 把它复制为 `docs/architecture.md`，把本计划复制为 `docs/plans/three-layer-rebuild.md`。此后以仓库内的两份为准。
- 两者冲突时以本计划为准，并同步修正架构说明。

**为什么不再需要 `rules/`**
- `rules/` 存的是旧平台的路由、安全、写入门禁和学习规则。它由 sn-rules 写入，由旧 API 展示。Claude 和 Codex 不会自动加载它。
- 新仓库里：
  - AI 协作规则只放在 `AGENTS.md`，`CLAUDE.md` 是它的链接；
  - 机器约束由 `make check` 里的脚本执行。

## Requirements

- R1: 在指定工作区，用指定的执行器、模型、推理强度和权限档执行指令。支持多轮追问、取消和运行中审批。
- R2: curl 支持三种方式：同步等待（`?wait=`）、流式（`?stream=1`）、异步（202，之后查询或订阅 SSE）。网页、run、TUI、编辑器看到的是同一份数据。
- R3: claude、codex、opencode、pi 四个执行器都经 ACP 接入。不可用的执行器在 `GET /api/agents` 中给出原因和安装提示。
- R4: 权限分四档：`read-only`、`workspace-write`、`ask`、`full-access`。`full-access` 默认关闭，四档都按决策表执行。
- R5: 默认隔离用户级的 MCP、连接器和插件，并如实标注每个执行器的隔离程度。
- R6: 历史持久保存。服务重启后，中断的轮次标为 `interrupted`，会话可以续接。
- R7: 本机安全：
  - Unix socket 权限 0600；
  - TCP 只监听 127.0.0.1，并且必须带 token；
  - 校验 Host、Origin 和 Content-Type；
  - 执行器只拿到白名单内的环境变量。
- R8: 不依赖 sn-cli、sn-code、sn-runtime。`~/.sn` 下只读写 `~/.sn/workbench/`。代码里没有版本相等判断，只做能力探测。
- R9: 仓库只包含新结构，每个目录的语言按 Objective 的表格；旧 Python 平台从主分支移除。目录和层间边界由 `make check` 检查。
- R10: 开发只用 `make` 一个入口；产品只有 `sn-workbench` 一个命令；AI 协作规则只在 `AGENTS.md`。
- R11: 用户示例可用：用 Claude Opus 5.5 在 `/Users/yang/sinan/sn-workbench` 执行「看看当前项目实现了什么」，curl 和网页都能完成。
- R12: 原型退役和本机遗留数据清理，都只在用户明确确认后执行。

## Scope

### In Scope

- 移除旧平台的全部已跟踪文件（清单见 §15）。
- 重写根目录的 `AGENTS.md`、`README.md`、`Makefile`、`.gitignore`。
- `apps/`、`clients/`、`agents/`、`scripts/`、`docs/` 的全部代码、配置、测试和文档。
- 四个执行器的实测，以及执行器注册表定稿。
- 端到端验收：mock 执行器全流程、Python 示例执行器、真实执行器冒烟、用户示例。
- 退役原型（需要用户确认）。
- 清理本机的旧平台遗留数据（需要用户确认）。

### Out of Scope

- 演进路线里的内容：
  - 自研 agent、Tauri 桌面 App；
  - ACP `terminal/*` 客户端能力；
  - 每任务独立 git worktree、系统沙箱；
  - 远程访问、历史清理。
- 迁移旧平台或原型的任何数据。
- `~/.sn` 下除 `workbench/` 以外的任何内容，包括 sn-cli 和已安装的 sn-runtime。
- 用户级的 `~/.claude`、`~/.agents`、`~/.codex` 配置和 Skill。它们链接到 `/Users/yang/sinan/sn-experience`，不受本计划影响。
- git push、打标签、任何远端交付。
- Windows。

## Constraints

- **Git**：
  - 修改前运行 `git status --short`，并声明本任务负责的文件；
  - 暂存只用显式路径，不用 `git add --all`，也不用不带路径的 `git add .`；
  - 执行授权包含本地提交时才提交；
  - 不 push，不打标签，不改写历史。
- **治理交接**：
  - T2 提交之前，仓库原有的 AGENTS.md 仍然有效。T1 只读，和它不冲突。
  - T2 用新治理整体取代旧治理，依据是用户决定 9 和 11。以下内容和旧 AGENTS.md 在同一次改动里一起移除：
    - `.bin/agent_python`；
    - sn-rules；
    - `workspace.yaml`；
    - 验证选择器；
    - `rules/`。
  - T2 不运行这些旧工具。`rules/` 的删除不经过 sn-rules，因为 sn-rules 本身也在删除范围内。
  - 用户决定只说明了为什么这样做，T2 仍然需要实施授权。
- **T2 之后**：遵守新的 AGENTS.md（§14）。每个修改仓库的任务结束前，`make check` 必须通过。
- **数据**：
  - 产品数据只写 `~/.sn/workbench/`；
  - 测试只用临时目录；
  - 只有 T11 的用户示例和长期运行的服务使用真实数据目录；
  - 不写 `~/.sn` 下的其他位置。
- **密钥**：
  - 新代码不读取 `.env`；
  - 服务自己生成的 token 存在数据目录（权限 0600），不进仓库、网址和日志。
- **平台**：只支持 macOS 和 Linux，需要时 Go 代码加 `//go:build unix`。
- **真实执行器**：会产生费用，也需要本机已登录各工具，只在 T5 和 T11 里使用。
- **隐私**：查看用户级 MCP 配置时，只记录 MCP 服务器的名称，不记录任何配置值。
- **本机 shell**：`ls` 是 `eza` 的别名，在非交互 shell 中会挂起。命令里改用 `/bin/ls`、`find`、`test` 或 `stat`。

## Current State

规划时观察到的事实（2026-12-23），用来对照和回读：

- **Git**：分支 main，HEAD 为 `d3950c9`。规划开始时工作区干净，之后出现了下面「并行改动」里的未提交改动。有一个私有远端，本计划不使用。
- **已跟踪的根目录条目**（文件数）：

  | 条目 | 文件数 | 条目 | 文件数 |
  |---|---|---|---|
  | `apps/` | 272 | `rules/` | 6 |
  | `skills/` | 236 | `scripts/` | 4 |
  | `history/` | 139 | `memory/` | 3 |
  | `ui/` | 86 | `.bin/` | 2 |
  | `documents/` | 34 | `runs/` | 1 |
  | `configs/` | 12 | `outputs/` | 1 |

  根目录还有以下已跟踪文件：
  - `README.md`、`AGENTS.md`、`Makefile`、`.gitignore`；
  - `CLAUDE.md`：符号链接，指向 AGENTS.md；
  - `requirements.txt`、`ruff.toml`、`.env.example`；
  - `opencode.json`：内容为 `{}`；
  - `.claude/skills`、`.opencode/skills`：都是符号链接，指向 `../.agents/skills`，目标不存在。
- **`apps/`**：只有 Python，约 8.5 万行。各模块行数：agent 35,028、api 18,104、workspace 17,446、knowledge 7,358、content 3,615、schedule 3,285。没有任何 Go 代码。
- **`ui/`**：旧 API 的前端，基于 Vue 3.5、React 18.3、Vite 5.4，端口 5678。
- **`scripts/`**：`bootstrap.sh`、`validate.sh`、`expert.sh`、`expert-import.sh`。
- **`.bin/`**：`agent_python` 和 `commit`。`commit` 是 824 行自包含的 bash，调用 `codex exec`。
- **规划期间出现的并行改动**：06:19 前后，工作区出现一批不属于本计划的未提交改动，几个文件的修改时间相同，不是本次规划做的：
  - 删除 `.bin/commit`；
  - README 改为说明：`commit` 命令由 sn-cli 仓库的 `bin/commit` 维护，随 sn-cli 的 `make install` 安装到 `PATH`；
  - `apps/workspace/conf/managers.yaml`、`apps/workspace/conf/workspace.yaml`、`apps/agent/conf/validation-selection.yaml` 和两个测试，去掉了对 `.bin/commit` 的引用。

  `~/.local/bin/commit` 仍是指向 `.bin/commit` 的符号链接，现在指向一个已删除的文件。本计划据此认为 `commit` 已经移出本仓库（见 D2）。
- **`rules/`**：6 个文件，共 287 行。使用方：
  - 旧 AGENTS.md；
  - `scripts/validate.sh`；
  - `apps/api`（列出并提供给旧 UI）；
  - sn-rules。
- **被忽略的本机数据**（不在 Git 中）：

  | 路径 | 大小或说明 |
  |---|---|
  | `.env` | 349 字节，权限 0600 |
  | `.venv/` | 1.6 GB |
  | `.cache/` | 44 MB |
  | `.ruff_cache/` | — |
  | `archives/` | 空 |
  | `configs/local/` | — |
  | `runs/global/`、`runs/baigong/` | 共 2.1 MB |
  | `outputs/` | 22 MB，含本计划、架构说明和 7 份旧计划 |
  | `ui/dist/`、`ui/node_modules/` | — |
  | `.playwright-cli/` | 空目录 |

  被删除的源码目录里，没有 `__pycache__` 之类的残留。
- **`~/.sn/`**：
  - 这是 sn-cli 的家目录，内容有 bin、cache、configs、daemon、experience、history、logs、memory、resources、runs、runtime.json、sncode、source、state、tmp、tools；
  - `~/.sn/workbench` 不存在；
  - `~/.config/sn-workbench` 也不存在。
- **用户级配置**：
  - `~/.codex/config.toml` 里只有仓库路径的信任条目；
  - 用户级 Claude 和 Codex 配置都没有引用 `.bin/agent_python`；
  - 用户级 Skill（`~/.claude/skills`、`~/.agents/skills`）链接到 `/Users/yang/sinan/sn-experience/skills/*`，不指向本仓库。
- **旧调度器**：没有前缀为 `com.yang.ai-workbench.scheduler.` 的 launchd plist，也没有加载任何相关任务。
- **端口**：8765、5678、8790、5679 都空闲；8787 被原型占用（PID 62098）。
- **原型**：仍在运行。
  - 命令：`./bin/sn-agent-console -config config.json`；
  - 工作目录：`/Users/yang/sinan/sn-agent-console`；
  - 数据：`data/tasks`。
- **本机工具**：
  - 已安装：
    - go1.27.3、node v26.12.1、npm 11.20.0；
    - uv 0.13.5；
    - Python 3.15.0（Homebrew），uv 另外管理 3.13.14 和 3.11.15；
    - claude 2.1.352、codex-cli 0.179.0、opencode 2.4.1、pi 1.10.0。
  - 全局装有 codex-acp 2.5.0，本计划不使用。
  - 没有全局安装 claude-agent-acp 和 pi-acp。
- **TLS**：commit 0874141 曾为隔离环境下的 ACP 宿主导出 macOS 信任锚。这说明这台机器上的 Node 进程，可能需要 `NODE_USE_SYSTEM_CA` 或 `NODE_EXTRA_CA_CERTS`。

## Research Findings

以下版本均于 2026-12-23 核对：Go 用 `go list -m -versions`，npm 用 `npm view`，Python 用 PyPI JSON 接口。ACP 信息来自官方站点。

- **Go 依赖**：
  - `github.com/danielgtaylor/huma/v2` v2.41.0，含 `adapters/humago` 和 `sse`；
  - `modernc.org/sqlite` v1.64.0；
  - `github.com/coder/acp-go-sdk` v0.20.0；
  - `go.yaml.in/yaml/v3` v3.0.6。
- **coder/acp-go-sdk v0.20.0**：
  - 由 ACP schema 生成。
  - 客户端方法：Initialize、Authenticate、NewSession、LoadSession、ResumeSession、ListSessions、CloseSession、Prompt、Cancel、SetSessionMode、SetSessionConfigOption。
  - 客户端回调：RequestPermission、SessionUpdate、ReadTextFile、WriteTextFile、terminal 系列。
- **npm 依赖**（括号里是 peer 或说明）：

  | 包 | 版本 | 说明 |
  |---|---|---|
  | `@agentclientprotocol/sdk` | 2.16.0 | peer：zod ^3.25.76 或 ^4；`@modelcontextprotocol/server` ^2.4.0 可选 |
  | `@agentclientprotocol/claude-agent-acp` | 0.119.2 | bin `claude-agent-acp` |
  | `@agentclientprotocol/codex-acp` | 2.17.0 | bin `codex-acp`，依赖 `@openai/codex` ^0.179.0 |
  | `pi-acp` | 0.0.36 | bin `pi-acp` |
  | `react`、`react-dom` | 19.3.1 | |
  | `vite` | 8.4.5 | |
  | `@vitejs/plugin-react` | 6.4.0 | peer：vite ^8 |
  | `tailwindcss`、`@tailwindcss/vite` | 4.3.5 | |
  | `@tanstack/react-router` | 1.171.0 | |
  | `@tanstack/react-query` | 5.108.9 | |
  | `streamdown` | 2.8.4 | |
  | `shiki` | 4.8.2 | |
  | `openapi-fetch` | 0.17.0 | |
  | `shadcn` | 4.24.1 | CLI，只在生成组件时运行 |
  | `radix-ui` | 1.9.1 | |
  | `lucide-react` | 1.95.0 | |
  | `ink` | 8.0.0 | peer：react >=19.3.0；node >=22 |
  | `@inkjs/ui` | 2.0.0 | |
  | `ink-testing-library` | 4.0.0 | |
  | `marked` | 18.4.4 | |
  | `marked-terminal` | 8.0.3 | peer：marked >=13 <19；node >=22.12 |
  | `undici` | 8.14.1 | node >=22.19；用它的 `Agent` 走 Unix socket |
  | `eventsource-parser` | 4.1.3 | node >=22.12 |
  | `zod` | 4.6.7 | |
  | `vitest` | 5.1.2 | |
  | `@playwright/test` | 1.66.1 | |
  | `@testing-library/react` | 16.3.3 | |
  | `jsdom` | 31.3.0 | |
  | `@types/react` | 19.3.4 | |
  | `@types/react-dom` | 19.3.0 | |
  | `@types/node` | 26.6.12 | |
  | `typescript` | 7.1.2 | |

  推论：交互层的 Node 最低版本由 undici 决定，为 22.19。
- **TypeScript 7 和 openapi-typescript 不兼容**：
  - 事实：
    - `typescript@7.1.2` 的包根只导出 `./lib/version.cjs`，编译器 API 移到了子路径；
    - `openapi-typescript@7.13.0`（最新版）的 peer 是 `typescript ^5.x`。
  - 推论：openapi-typescript 必须配 TypeScript 5.9.3 单独安装，不能和项目的 TypeScript 7 放在同一个依赖树里。
- **Python 依赖**：

  | 包 | 版本 | 说明 |
  |---|---|---|
  | `agent-client-protocol` | 1.1.0 | 导入名 `acp`；requires_python `<3.16,>=3.10`；依赖 pydantic >=2.7。导出 `run_agent`、`connect_to_agent`、`spawn_agent_process`、`spawn_client_process`、`stdio_streams`、`Agent`、`Client`、`RequestError`、`PROTOCOL_VERSION` 和 schema 模型（检查 wheel 内容得出，未执行） |
  | `pydantic` | 2.14.4 | 依赖 pydantic-core 2.50.5，后者有 cp315 的 macOS arm64 wheel |
  | `PyYAML` | 6.0.5 | |
  | `pytest` | 9.2.0 | |
  | `pytest-asyncio` | 1.5.0 | |
  | `ruff` | 0.17.8 | |
  | `ty` | 1.5.0 | |
  | `mypy` | 2.5.0 | 备选，不安装 |
  | `claude-agent-sdk` | 0.2.204 | v1 不使用 |
- **uv 0.13.5**：已在临时目录实测以下用法。
  - `uv lock --script <脚本>` 会生成 `<脚本>.lock`；
  - `uv run --locked --script <脚本>` 会使用这个锁文件运行；
  - 工作区用 `[tool.uv.workspace]` 声明成员，`uv sync --all-packages --locked` 安装全部成员。
- **ACP 稳定化进度**：

  | 时间 | 内容 |
  |---|---|
  | 2026-01 | 注册表上线 |
  | 2026-02 | 会话配置项，类别有 mode、model、thought_level 等 |
  | 2026-03 | `session/list` |
  | 2026-04 | `session/resume` |
  | 2026-06 | model 类配置 |
  | 2026-07 | 布尔配置项；v2 草案发布 |

  HTTP 和 WebSocket 远程传输仍是草案。
- **ACP 审批请求**：`session/request_permission` 带两部分。
  - `toolCall`：
    - `kind` 取值为 read、edit、delete、move、search、execute、think、fetch、switch_mode、other；
    - 另有 `locations` 字段。
  - `options`：`kind` 取值为 allow_once、allow_always、reject_once、reject_always。
  - 客户端回复 `selected{optionId}` 或 `cancelled`。

## Decisions

### D1: 目录分层与语言

- Decision: 各目录的职责和语言见下表。

  | 目录 | 职责 | 语言 |
  |---|---|---|
  | `apps/` | 服务层 | Go 1.27 |
  | `clients/` | 交互层：网页、TUI 和 run、编辑器 ACP 桥 | TypeScript 7.1，运行在 Node ≥ 22.19 |
  | `agents/` | 执行层：ACP 执行器及其公共库 | TypeScript 和 Python 3.15 |
  | `scripts/` | 开发和维护脚本 | shell 和 Python |
  | `docs/` | 文档 | Markdown 和 JSON |
- Rationale:
  - 按变化速度分层：
    - Go 适合常驻服务的进程管理，能编译成单个可执行文件；
    - 交互层统一用 TypeScript，网页、TUI、编辑器桥共用一份 API 客户端和时间线逻辑；
    - 厂商 agent SDK 和 agent 框架集中在 TypeScript 和 Python，两者都有 ACP 官方 SDK。
  - 用户决定 10、11。
- Alternatives:
  - TUI 用 Go 写（Bubble Tea）；
  - 全部用 TypeScript；
  - 执行层只用 TypeScript。
- Consequences:
  - 有三套工具链：Go、npm、uv。
  - 跨语言的类型由 OpenAPI 生成。
  - `tui`、`run`、`acp` 三个子命令由 Go 交给 Node 程序执行（D14）。
- Source: 用户决定 5、10、11；架构说明附录 A。

### D2: 移除旧 Python 平台

- Decision:
  - 在主分支移除旧平台的全部已跟踪文件（清单见 §15），不打标签、不建归档分支。
  - `.bin/` 整体移除。其中的 `commit` 命令已改由 sn-cli 仓库维护（见 Current State 的并行改动），不再属于本仓库。
  - 保留 `CLAUDE.md`（符号链接）。
  - 重写 `AGENTS.md`、`README.md`、`Makefile`、`.gitignore`。
  - 移除和新骨架的建立放在同一次提交里。
- Rationale:
  - 用户决定 9；
  - Git 历史本身保留了旧平台，需要时可以取回；
  - 放在一次提交里，便于整体回退。
- Alternatives:
  - 打标签或建归档分支；
  - 新旧平台并存；
  - 分多次提交逐步删除。
- Consequences:
  - 旧平台的功能在主分支不再可用，包括：Skill 治理、知识库、内容、调度、专家工作台、旧 UI、sn-cli 客户端。需要时从 `d3950c9` 及更早的提交取回。
  - sn_cli 的契约门禁随文件一起消失。
  - 本机被忽略的旧数据不在这次提交里处理，留给 T14。
- Source: 用户决定 1、9。

### D3: 命名

- Decision:

  | 对象 | 名称 |
  |---|---|
  | 产品、可执行文件、命令 | `sn-workbench` |
  | 环境变量 | `SN_WORKBENCH_HOME`（数据目录）、`SN_WORKBENCH_CONFIG`（配置文件） |
  | Go module | `sn-workbench/apps` |
  | npm 包 | 作用域 `@snw/`：`@snw/api-client`、`@snw/web`、`@snw/terminal`、`@snw/editor`、`@snw/agent-kit`、`@snw/mock-agent` |
  | Python 包 | `snw-agent-kit`（导入名 `snw_agent_kit`）、`snw-example-agent`（导入名 `snw_example_agent`，命令同名） |
  | 测试用的环境变量和文件 | 前缀 `SNW_`；临时文件前缀 `snw-` |
  | 数据目录里的文件 | `workbench.db`、`workbench.sock` 等 |
- Rationale:
  - 产品名和仓库名一致；
  - `snw` 是 sn-workbench 的缩写，包名短，也不会和其他司南系工具冲突。
- Alternatives: 沿用 `sn-agent-console`、`sac`。
- Consequences: 原型里的 `sac-*`、`SAC_*` 名称都不再使用。
- Source: 用户决定 2、11。

### D4: 只做能力探测，不做版本门禁

- Decision:
  - 代码里不写版本相等判断。
  - 依赖版本由锁文件固定，清单文件里写精确版本：
    - Go：`go.sum`；
    - npm：`package-lock.json`；
    - Python：`uv.lock`；
    - 脚本：`*.py.lock`。
  - 运行时只检查三件事：命令是否存在、握手是否成功、方法或配置项是否支持。
  - `doctor` 会报告环境是否满足最低要求（例如 Node ≥ 22.19），但只给出报告，不拦截运行。
- Rationale: 用户决定 1、3；不兼容的情况会在具体操作上失败，并给出清楚的报错。
- Alternatives: 启动时校验各组件的版本号。
- Consequences: 报错信息必须明确，要说出缺的是什么能力。
- Source: 用户决定 1、3。

### D5: 执行器只经 ACP 接入

- Decision:
  - 服务层只使用 ACP 一种协议。
  - v1 的执行器为 `claude-agent-acp`、`codex-acp`、`opencode acp`、`pi-acp`。
  - 厂商 SDK 只在将来编写自定义适配器或自研 agent 时，作为其内部实现使用，可以是 TypeScript 的，也可以是 Python 的。
- Rationale:
  - 用户要求接入方式只保留 ACP 和 SDK 两类。
  - 把 SDK 方式收进 ACP 适配器以后，服务层只需要维护一种协议，新增执行器只需要改配置。
- Alternatives:
  - 服务层同时支持 SDK worker 和 ACP，这是原型的做法；
  - 改用 AI SDK 7 的 harness 层。
- Consequences: 功能受适配器质量影响；适配器缺的功能，用自定义适配器补。
- Source: 用户决定 4；架构说明 5.4。

### D6: 数据目录

- Decision:
  - 默认 `~/.sn/workbench/`，权限 0700。
  - 可以用参数 `--data-dir` 或环境变量 `SN_WORKBENCH_HOME` 指定别的位置。
  - `~/.sn` 下只读写 `workbench/`。`~/.sn` 不存在时以 0700 创建；已存在时不改它的权限。
  - 测试一律使用临时数据目录。
- Rationale:
  - 用户决定 7；
  - 会话记录和完整 prompt 不应该进仓库；
  - Claude、Codex 也把会话存在用户目录。
- Alternatives:
  - `~/.sn-workbench`；
  - `~/Library/Application Support`，只适用于 macOS；
  - 放在仓库的 `runs/`。
- Consequences:
  - 和 sn-cli 共用 `~/.sn` 这个父目录。
  - 端到端测试要用临时的 `HOME`，证明不会写入 `~/.sn` 的其他位置。
- Source: 用户决定 7。

### D7: 传输与认证

- Decision:
  - **两种连接方式**：
    - Unix socket：权限 0600，不需要 token；
    - TCP：127.0.0.1:8790，用 `Authorization: Bearer <token>` 或 cookie 认证。
  - **网页登录**：用一次性登录码，60 秒内有效，只能用一次。
  - **登录码换到的 cookie**：
    - 值为 `HMAC-SHA256(token, "web-session")` 的十六进制；
    - 属性：HttpOnly、`SameSite=Strict`、`Path=/`、`Max-Age=2592000`。
  - **TCP 请求的 Host**：必须是 `127.0.0.1:<port>`、`localhost:<port>` 或 `[::1]:<port>`。
  - **写请求**：带 Origin 时必须与目标同源；`Content-Type` 必须是 `application/json`。
- Rationale:
  - 同机的其他用户、本机的虚拟机或容器，可能访问得到 127.0.0.1；
  - token 不进网址，不会留在浏览器历史里；
  - curl 走 socket 最方便。
- Alternatives:
  - 不设 token，这是原型的做法；
  - mTLS；
  - 只开 socket。
- Consequences: 浏览器第一次访问前，要先运行 `sn-workbench open`；开发服务器的代理要带上 token。
- Source: 架构说明 4.4.10。

### D8: 四档权限与决策表

- Decision:
  - 权限分 `read-only`、`workspace-write`、`ask`、`full-access` 四档。`full-access` 由 `policy.allow_full_access` 控制，默认 false。
  - 各档的处理规则见 §9。
  - 联网读取（fetch）默认拒绝，由 `policy.allow_fetch` 控制。
  - 服务层代替用户审批时，只选「仅本次允许」（allow_once）或「仅本次拒绝」（reject_once）。
  - 执行器交给服务层的文件读写，只允许落在工作区内。
- Rationale: 默认安全；Pi 这类自身没有权限控制的执行器，也能如实处理。
- Alternatives:
  - 只分两档，这是原型的做法；
  - 三档，不含 full-access。
- Consequences:
  - Pi 默认不可用；
  - workspace-write 下，Claude 不能执行命令；
  - 每个执行器能开放哪些档位，由 T5 实测决定。
- Source: 架构说明 4.4.4。

### D9: 存储与事件

- Decision:
  - 存储用 SQLite，驱动 `modernc.org/sqlite`：WAL 模式、busy_timeout 5000、开启 foreign_keys。
  - 迁移脚本嵌入可执行文件，按 `PRAGMA user_version` 依次执行。
  - 事件先写库再推送，并带全局递增的 `seq`。
  - 50 毫秒内连续到达的消息片段（或思考片段）合并成一条事件。
- Rationale:
  - 单个文件、事务可靠、不需要 CGO；
  - 断线后续传需要持久化的序号。
- Alternatives:
  - JSONL 文件，这是原型的做法；
  - BoltDB；
  - Postgres。
- Consequences: 历史会一直增长，v1 不做清理。
- Source: 架构说明 4.4.7、4.4.8。

### D10: API 风格与类型生成

- Decision:
  - 接口风格为 REST + OpenAPI 3.1 + SSE：
    - 用 Huma v2 定义，通过 humago 适配器跑在标准库 ServeMux 上；
    - curl 用 `?wait=` 和 `?stream=1` 选择返回方式；
    - 错误按 RFC 9457 格式返回。
  - OpenAPI 文档由代码导出到 `apps/api/openapi.yaml`，TypeScript 类型生成到 `clients/api-client/src/schema.d.ts`。这两个文件都提交进仓库。
  - `make check` 检查这两个文件和代码是否一致。
- Rationale:
  - 对 curl 友好；
  - 可以为多种语言生成类型；
  - 兼容标准库。
- Alternatives:
  - Connect RPC；
  - WebSocket 上的 JSON-RPC；
  - 手写 OpenAPI 文档。
- Consequences:
  - 同一个 POST 接口要能返回 JSON，也要能返回 SSE。实现上用 `huma.StreamResponse`，并在 OpenAPI 里手动声明这些响应。
- Source: 架构说明附录 A.3。

### D11: 交互层技术栈

- Decision: 交互层是一个 npm workspaces，根目录 `clients/`，下面四个包。所有版本写精确值。
  - **公共**：TypeScript 7.1.2、Vitest 5.1.2、`@types/node` 26.6.12。
  - **`@snw/api-client`**：
    - 用 openapi-fetch 0.17.0 调用接口；
    - Node 环境：用 undici 8.14.1 访问 Unix socket，用 eventsource-parser 4.1.3 解析 SSE；
    - 浏览器：用原生 `EventSource`。
  - **`@snw/web`**：
    - React 19.3.1、Vite 8.4.5、@vitejs/plugin-react 6.4.0；
    - TanStack Router 1.171.0（在代码里定义路由）、TanStack Query 5.108.9；
    - Tailwind 4.3.5，用 @tailwindcss/vite 接入；
    - 组件用 shadcn 4.24.1 生成，依赖 radix-ui 1.9.1 和 lucide-react 1.95.0；
    - Streamdown 2.8.4、Shiki 4.8.2；
    - 测试：@testing-library/react 16.3.3、jsdom 31.3.0、@playwright/test 1.66.1。
  - **`@snw/terminal`**：Ink 8.0.0、@inkjs/ui 2.0.0、marked 18.4.4、marked-terminal 8.0.3、React 19.3.1；测试用 ink-testing-library 4.0.0。
  - **`@snw/editor`**：@agentclientprotocol/sdk 2.16.0、zod 4.6.7。
  - **类型生成**：openapi-typescript 7.13.0 配 typescript 5.9.3，单独装在 `clients/openapi-gen/`，不属于 workspaces。
  - **Node**：`engines` 写 `>=22.19`。
- Rationale:
  - 都是最新稳定版；
  - TUI 用 Ink，和网页同一套 React 写法，共用同一个 api-client；
  - Node 最低版本由 undici 决定。
- Alternatives:
  - TUI 用 OpenTUI，但需要 Bun 运行时；
  - 全部降到 TypeScript 5.9；
  - 换一个 OpenAPI 生成器。
- Consequences: openapi-gen 是一个单独的工具包，有自己的锁文件。
- Source: Research Findings；用户决定 10。

### D12: 执行层结构与工具链

- Decision:
  - **目录**：`agents/` 下先按语言分为两个子目录。
    - `agents/typescript/`：npm workspaces，包含 `kit`、`mock`。三个适配器作为它的精确版本依赖。
    - `agents/python/`：uv workspace，包含 `kit`、`example`。`.python-version` 为 3.15，`requires-python` 为 `>=3.13`。
  - **Python 工具链**：ruff 0.17.8、ty 1.5.0、pytest 9.2.0 加 pytest-asyncio 1.5.0。
  - **执行器命令的查找顺序**：
    1. 绝对路径直接用；
    2. `<root_dir>/agents/typescript/node_modules/.bin/<command>`；
    3. `<root_dir>/agents/python/.venv/bin/<command>`；
    4. `PATH`。
- Rationale:
  - 两种语言的包管理、锁文件、虚拟环境和产物都不同，所以按语言分目录；
  - 命令查找顺序正好对应这两个目录，注册表因此不需要区分执行器的语言；
  - 适配器装在仓库内，版本可以复现。
- Alternatives:
  - 按执行器分目录，两种语言混在同一层；
  - 适配器全局安装。
- Consequences:
  - Python 执行器在 v1 只有示例执行器，它证明这条路是通的；
  - ty 有问题时，备选是 mypy 2.5.0，但切换需要先修正本计划。
- Source: 用户决定 11；架构说明 5.5、5.9、5.11。

### D13: 网页嵌入可执行文件

- Decision:
  - `make build` 先构建 `clients/web/dist`，再把它复制到 `apps/internal/webui/dist`（不入 Git）。
  - 然后用 `go build -tags webembed` 编译。这个标签下用 `//go:embed all:dist` 嵌入网页。
  - 不带标签编译时，访问网页只返回「网页未构建」提示页。
- Rationale:
  - 只分发一个文件；
  - Go 的测试不依赖前端构建；
  - Go 的 embed 不能引用上级目录，所以只能先复制进来。
- Alternatives:
  - 把构建产物提交进仓库；
  - 运行时从 `clients/web/dist` 读取网页。
- Consequences: 正式的可执行文件必须用 `make build` 构建。
- Source: 架构说明 4.3。

### D14: `tui`、`run`、`acp` 交给 Node 程序执行

- Decision:
  - **这三个子命令都在 Go 里启动，但实际执行的是 Node 程序**：

    | 子命令 | 执行的程序 |
    |---|---|
    | `tui`、`run` | `<root_dir>/clients/terminal/dist/main.js` |
    | `acp` | `<root_dir>/clients/editor/dist/main.js` |
  - **启动前**：先确认服务在运行，不在运行就按 start 的流程拉起，提示写到 stderr。
  - **启动方式**：用 `syscall.Exec` 让 `node` 接管当前进程。
  - **环境变量**：设置 `SN_WORKBENCH_HOME` 为当前的数据目录。
  - **全局参数**：`--data-dir` 和 `--config` 必须写在子命令前面。子命令后面的参数原样传给 Node 程序。
  - **`root_dir`**：默认是可执行文件（解析符号链接后）所在目录的上一级。可执行文件在 `<仓库>/bin/` 时，`root_dir` 就是仓库根目录。
- Rationale:
  - 用户只记一个命令；
  - 编辑器桥要求 stdout 只有 ACP 消息，直接替换进程最干净；
  - 服务层不含任何界面代码。
- Alternatives:
  - 另外提供 `sn-workbench-tui` 等独立命令；
  - 用 Go 实现这三个子命令。
- Consequences:
  - 使用这三个子命令需要本机有 Node。
  - 可执行文件挪出仓库以后，要在配置里设置 `root_dir`。
- Source: 用户决定 10；架构说明 4.4.13。

### D15: 开发入口

- Decision:
  - 根目录 `Makefile` 是唯一的开发入口，复杂步骤放在 `scripts/` 的 shell 或 Python 脚本里。
  - 不再有 `.bin/` 目录：`agent_python` 随旧平台移除，`commit` 由 sn-cli 维护。
- Rationale:
  - 三套工具链需要一个统一入口；
  - `make` 在 macOS 和 Linux 上都有。
- Alternatives:
  - 用 just 或 Taskfile，但要额外安装；
  - 写成 npm scripts。
- Consequences: 命令清单以 §3 为准。
- Source: 用户决定 9、11。

### D16: 仓库治理

- Decision:
  - `AGENTS.md` 是唯一的 AI 协作规则，`CLAUDE.md` 链接到它。
  - 不设 `rules/` 目录。
  - 机器约束由 `scripts/check-layout.py` 执行，在 `make check` 里运行。它检查四类规则：
    - 根目录白名单；
    - 每个目录允许的语言；
    - 层间引用；
    - 禁止出现的引用。
  - 文档放 `docs/`，执行计划放 `docs/plans/`。
- Rationale:
  - 规则写在一个地方，由宿主自动加载；
  - 能用机器检查的规则，就不只写在文字里。
- Alternatives:
  - 保留 `rules/`；
  - 引入 pre-commit 框架。
- Consequences: 新增根目录条目时，要同时修改白名单和 AGENTS.md。
- Source: 用户决定 8、9、11。

### D17: 端口

- Decision: 服务的 TCP 端口为 127.0.0.1:8790，Vite 开发服务器为 127.0.0.1:5679。
- Rationale: 不和旧平台的 8765、5678 冲突，也不和原型的 8787 冲突。
- Alternatives: 用 8787，但原型退役前会冲突。
- Consequences: 文档和所有 curl 示例统一用 8790。
- Source: 规划时的端口检查。

### D18: v1 范围

- Decision: v1 不实现以下功能，只在设计上预留：
  - 自研 agent、Tauri；
  - ACP `terminal/*`；
  - git worktree、系统沙箱；
  - 远程访问、历史清理。
- Rationale: 控制范围，先交付一个可用的底座。
- Alternatives: 一次全部做完。
- Consequences: Pi 这类执行器要等系统沙箱做好后，才能在受限档位下使用。
- Source: 架构说明第 10 章。

### D19: 两个人工暂停点

- Decision: 原型退役（T13）和本机遗留数据清理（T14）都要等用户逐项明确确认后才执行。没有确认就什么都不做。
- Rationale: 两者都在仓库之外或者不在 Git 里，删除后无法恢复；`.env` 里还有密钥。
- Alternatives: 自动删除；保留不动。
- Consequences: T13、T14 是人工暂停点；不确认也不影响其他验收。
- Source: 本会话的约束：删除原型和本机数据都需要用户确认。

## Proposed Design

本节是实施的规范。架构说明解释每项设计的原因；两者冲突时以本节为准。

### §1 进程与层

```text
客户端：网页 / TUI / run / 编辑器桥 / curl
   │  HTTP + SSE（Unix socket 免 token；TCP 127.0.0.1:8790 需要 token）
   ▼
sn-workbench serve（Go，单进程，unix 构建）
   │  ACP JSON-RPC 2.0 over stdio；每个会话一个执行器进程，各自独立进程组
   ▼
执行器：claude-agent-acp | codex-acp | opencode acp | pi-acp
        | snw-mock-agent（TS，测试用）| snw-example-agent（Python，测试和示范用）
```

### §2 目录骨架

括号里是负责创建或修改该文件的任务。

```text
sn-workbench/
├── AGENTS.md                         (T2 → T12) 唯一的 AI 协作规则（§14）
├── CLAUDE.md -> AGENTS.md            (保留不动)
├── README.md                         (T2 → T12)
├── Makefile                          (T2，§3 的全部目标)
├── .gitignore                        (T2；T14 删除旧数据一节)
├── apps/                             服务层：只放 Go，一个 module
│   ├── go.mod / go.sum               (T2；依赖在 T6、T7 加入)
│   ├── embed.go                      (T2) package apps：//go:embed conf/defaults.yaml conf/agents.yaml
│   ├── conf/defaults.yaml            (T2，§4 全部内容)
│   ├── conf/agents.yaml              (T2 初始内容 → T5 定稿)
│   ├── api/openapi.yaml              (T6 起由 make gen 生成，入 Git)
│   ├── cmd/sn-workbench/main.go      (T2 只有 version → T6 其余子命令)
│   ├── internal/
│   │   ├── app/        (T6) 组装各模块、生命周期、优雅退出
│   │   ├── config/     (T6) 配置模型、默认值、合并、校验、数据目录
│   │   ├── apitypes/   (T6、T7) 对外数据结构，是 OpenAPI 的来源
│   │   ├── httpapi/    (T6、T7) Huma 操作、SSE、中间件、/auth、静态网页
│   │   ├── supervisor/ (T6) 子进程、进程组、环境变量白名单、日志、信号、残留清理
│   │   ├── workspace/  (T6) 允许根目录、路径归属判断、目录浏览
│   │   ├── events/     (T6) 事件类型、发布订阅、批量写入
│   │   ├── store/      (T6) SQLite 存取、migrations/0001_init.sql
│   │   ├── webui/      (T6) embed_on.go（webembed）和 embed_off.go；dist/ 不入 Git
│   │   ├── daemon/     (T6) serve 之外的服务管理：start、stop、restart、status、logs、open、doctor
│   │   ├── launch/     (T6) tui、run、acp：确认服务在运行，然后用 node 接管进程
│   │   ├── testutil/   (T6 建立，T7 补充) 测试辅助：仓库根目录、临时数据目录、测试注册表、进程内服务
│   │   ├── session/    (T7) 状态机、调度、取消、空闲回收、重启恢复
│   │   ├── acpclient/  (T7) 生产代码里唯一导入 coder/acp-go-sdk 的包
│   │   ├── agents/     (T7) 注册表加载、命令解析、能力探测和缓存
│   │   └── policy/     (T7) 决策表、路径边界
│   └── e2e/                          (T11) 端到端测试，构建标签 e2e
├── clients/                          交互层：只放 TypeScript（npm workspaces 根）
│   ├── package.json / package-lock.json / tsconfig.base.json   (T2)
│   ├── api-client/                   (T2 占位 → T8)
│   ├── web/                          (T2 最小可构建页面 → T8)
│   ├── terminal/                     (T2 占位 → T9)
│   ├── editor/                       (T2 占位 → T10)
│   └── openapi-gen/                  (T2) package.json 和锁文件；不属于 workspaces
├── agents/                           执行层
│   ├── README.md                     (T2 占位 → T3、T4)
│   ├── typescript/                   (T2 占位 → T3) npm workspaces 根
│   │   ├── package.json / package-lock.json / tsconfig.base.json
│   │   ├── kit/                      @snw/agent-kit
│   │   └── mock/                     @snw/mock-agent（bin snw-mock-agent → dist/main.js）
│   └── python/                       (T2 占位 → T4) uv workspace 根
│       ├── pyproject.toml / uv.lock / .python-version
│       ├── kit/                      snw-agent-kit：src/snw_agent_kit/、tests/
│       └── example/                  snw-example-agent：src/snw_example_agent/、tests/
├── scripts/
│   ├── check.sh                      (T2) make check 的执行脚本，输出步骤摘要
│   ├── check-layout.py               (T2；T5 加 agents.json 检查) 目录语言、层间引用、根目录白名单
│   ├── check-layout.py.lock          (T2)
│   ├── check-drift.sh                (T2；T6 起生效) OpenAPI 和生成的类型是否与代码一致
│   ├── probe-agent.py                (T5) 实测执行器（PEP 723）
│   ├── probe-agent.py.lock           (T5)
│   └── user-example.sh               (T11) 用 curl 运行用户示例
├── docs/
│   ├── README.md                     (T2 → T12) 文档索引
│   ├── architecture.md               (T2 从 outputs/ 复制 → T12 定稿)
│   ├── agents.md / agents.json       (T5 → T12) 执行器实测结论，以及同一份结果的机器可读版本
│   └── plans/three-layer-rebuild.md  (T2 复制本计划 → T12 追加执行结果)
└── bin/sn-workbench                  (构建产物，不入 Git)
```

### §3 构建、依赖与命令

**apps/go.mod**

```text
module sn-workbench/apps

go 1.27
```

- T6 加入 huma v2.41.0、modernc.org/sqlite v1.64.0、go.yaml.in/yaml/v3 v3.0.6；T7 加入 coder/acp-go-sdk v0.20.0。
- `apps/` 里没有 node_modules，`webui/dist` 里也没有 `.go` 文件，所以不需要 `ignore` 指令。

**clients/package.json**

- 基本字段：`"private": true`、`"type": "module"`、`"engines": {"node": ">=22.19"}`。
- `"workspaces": ["api-client", "web", "terminal", "editor"]`。顺序就是构建顺序，api-client 必须排第一。
- devDependencies：`typescript@7.1.2`、`vitest@5.1.2`、`@types/node@26.6.12`。
- 所有版本写精确值，不加 `^`。

各包的依赖：

| 包 | dependencies | devDependencies |
|---|---|---|
| `@snw/api-client` | openapi-fetch 0.17.0、undici 8.14.1、eventsource-parser 4.1.3 | — |
| `@snw/web` | @snw/api-client `*`、react、react-dom 19.3.1、@tanstack/react-router 1.171.0、@tanstack/react-query 5.108.9、streamdown 2.8.4、shiki 4.8.2、radix-ui 1.9.1、lucide-react 1.95.0、tailwindcss 4.3.5 | vite 8.4.5、@vitejs/plugin-react 6.4.0、@tailwindcss/vite 4.3.5、@types/react 19.3.4、@types/react-dom 19.3.0、@testing-library/react 16.3.3、jsdom 31.3.0、@playwright/test 1.66.1 |
| `@snw/terminal` | @snw/api-client `*`、ink 8.0.0、@inkjs/ui 2.0.0、react 19.3.1、marked 18.4.4、marked-terminal 8.0.3 | ink-testing-library 4.0.0、@types/react 19.3.4 |
| `@snw/editor` | @snw/api-client `*`、@agentclientprotocol/sdk 2.16.0、zod 4.6.7 | — |

- shadcn CLI 在初始化和添加组件时会写入一些依赖，比如 clsx、tailwind-merge、class-variance-authority。这些依赖按 CLI 写入的版本改为精确值后锁定。
- marked-terminal 如果没有自带类型，就在 `clients/terminal/src/types/marked-terminal.d.ts` 写一个最小声明。

各包的 scripts：

| 包 | scripts |
|---|---|
| api-client、terminal、editor | `build`（`tsc -p tsconfig.build.json`，输出到 dist/）、`typecheck`（`tsc --noEmit`）、`test`（`vitest run`） |
| terminal、editor | 另有 `test:e2e`（`vitest run --config vitest.e2e.config.ts`） |
| web | `build`（`tsc --noEmit && vite build`）、`typecheck`、`test`、`dev`（`vite --host 127.0.0.1 --port 5679 --strictPort`）、`e2e`（`playwright test`） |

**tsconfig.base.json**（clients 和 agents/typescript 各一份，内容相同）

- `strict: true`、`target: ES2024`、`module: NodeNext`、`moduleResolution: NodeNext`、`jsx: react-jsx`、`skipLibCheck: true`。
- web 另外覆盖为 `module: ESNext`、`moduleResolution: Bundler`、`noEmit: true`。

**clients/openapi-gen/package.json**

- `"private": true`。
- devDependencies：`openapi-typescript@7.13.0`、`typescript@5.9.3`。
- 安装方式：在该目录执行 `npm ci --workspaces=false`。安装后，它的 `node_modules/typescript` 版本必须是 5.9.3。

**agents/typescript/package.json**

- 基本字段：`"private": true`、`"type": "module"`、`"engines": {"node": ">=22.19"}`、`"workspaces": ["kit", "mock"]`。
- dependencies（T3 加入，精确版本）：
  - `@agentclientprotocol/claude-agent-acp@0.119.2`；
  - `@agentclientprotocol/codex-acp@2.17.0`；
  - `pi-acp@0.0.36`。

  装好后，它们的命令出现在 `agents/typescript/node_modules/.bin/` 下。
- devDependencies：`typescript@7.1.2`、`vitest@5.1.2`、`@types/node@26.6.12`。
- kit 的依赖：`@agentclientprotocol/sdk@2.16.0`、`zod@4.6.7`。
- mock：依赖 `@snw/agent-kit`（`*`）；`"bin": {"snw-mock-agent": "dist/main.js"}`，入口文件第一行是 `#!/usr/bin/env node`。

**agents/python/pyproject.toml**（虚拟工作区根，没有 `[project]`）

```toml
[tool.uv.workspace]
members = ["kit", "example"]

[dependency-groups]
dev = ["ruff==0.17.8", "ty==1.5.0", "pytest==9.2.0", "pytest-asyncio==1.5.0"]

[tool.ruff]
target-version = "py313"
line-length = 100

[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "ASYNC"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["kit/tests", "example/tests"]
```

- `kit/pyproject.toml`：
  - `name = "snw-agent-kit"`、`version = "0.1.0"`、`requires-python = ">=3.13"`；
  - `dependencies = ["agent-client-protocol==1.1.0"]`；
  - 构建后端用 uv_build，写法按 `uv init --lib` 生成的格式。
- `example/pyproject.toml`：
  - `name = "snw-example-agent"`、`dependencies = ["snw-agent-kit"]`；
  - `[tool.uv.sources] snw-agent-kit = { workspace = true }`；
  - `[project.scripts] snw-example-agent = "snw_example_agent.main:main"`。
- `.python-version` 为 `3.15`。安装命令为 `uv sync --all-packages --locked`，装好后命令在 `agents/python/.venv/bin/snw-example-agent`。
- 如果 `uv sync` 因为缺少 3.15 的 wheel 失败，把 `.python-version` 改为 `3.13`，在任务记录里说明原因，其他不变。

**Makefile**

- 变量：
  - `BIN := bin/sn-workbench`；
  - `VERSION ?= $(shell git describe --always --dirty 2>/dev/null || echo dev)`。
- 所有目标都声明为 `.PHONY`，并在 `help` 里列出。

| 目标 | 行为 |
|---|---|
| `help` | 列出全部目标及说明（默认目标） |
| `setup` | 依次执行：<br>1. `cd clients && npm ci`；<br>2. `cd clients/openapi-gen && npm ci --workspaces=false`；<br>3. `cd agents/typescript && npm ci`；<br>4. `cd agents/python && uv sync --all-packages --locked`；<br>5. `cd apps && go mod download` |
| `gen` | 1. `cd apps && go run ./cmd/sn-workbench openapi > api/openapi.yaml`；<br>2. `clients/openapi-gen/node_modules/.bin/openapi-typescript apps/api/openapi.yaml -o clients/api-client/src/schema.d.ts` |
| `build-agents` | `cd agents/typescript && npm run build --workspaces` |
| `build-clients` | `cd clients && npm run build --workspaces` |
| `build` | 1. 执行 build-agents 和 build-clients；<br>2. `rm -rf apps/internal/webui/dist && cp -R clients/web/dist apps/internal/webui/dist`；<br>3. `cd apps && go build -tags webembed -trimpath -ldflags "-X main.version=$(VERSION)" -o ../$(BIN) ./cmd/sn-workbench` |
| `test` | 1. 执行 build-agents；<br>2. `cd apps && go test -race ./...`；<br>3. `cd agents/typescript && npm test --workspaces --if-present`；<br>4. `cd agents/python && uv run pytest`；<br>5. `cd clients && npm test --workspaces --if-present` |
| `check` | `scripts/check.sh`（步骤见 §14） |
| `e2e` | 1. 执行 build；<br>2. `cd apps && go test -tags e2e -count=1 ./e2e/...`；<br>3. `cd clients && npm run test:e2e --workspaces --if-present` |
| `e2e-web` | 执行 build 后，运行 `cd clients && npm run e2e -w @snw/web` |
| `e2e-real` | 执行 build 后，运行 `cd apps && SNW_E2E_REAL=1 go test -tags e2e -count=1 -run Real ./e2e/...` |
| `e2e-user` | 1. `scripts/user-example.sh`；<br>2. `cd clients && SNW_E2E_USER=1 npm run e2e -w @snw/web -- user-example`<br>两步都需要真实服务已在运行 |
| `web-dev` | `cd clients && npm run dev -w @snw/web` |
| `start` | `$(BIN)` 不存在时先执行 build，然后运行 `$(BIN) start` |
| `stop`、`restart`、`status` | `$(BIN) <同名子命令>` |
| `logs` | `$(BIN) logs --lines 100` |
| `probe` | `uv run --locked --script scripts/probe-agent.py $(AGENT) $(ARGS)` |
| `clean` | 删除 `bin/`、各包的 `dist/`、`apps/internal/webui/dist`；不删 node_modules 和 .venv |

T2 写好全部目标。输入还不存在的目标会直接报错失败，例如 T5 之前运行 `make probe`。

### §4 配置与数据目录

**数据目录**

确定顺序：
1. `--data-dir` 参数；
2. 环境变量 `SN_WORKBENCH_HOME`；
3. 默认 `~/.sn/workbench`。

权限处理：
- 数据目录不存在时，以 0700 创建；
- `~/.sn` 不存在时，也以 0700 创建；已存在时不改它的权限；
- 数据目录已存在但权限比 0700 宽时，启动时收紧，并打印警告。

| 文件 | 内容 |
|---|---|
| `workbench.db`（及 -wal、-shm） | SQLite 数据库 |
| `workbench.sock` | Unix socket，0600 |
| `token` | 32 字节随机数的十六进制，首次启动时生成，0600 |
| `endpoint.json` | `{"unix","tcp","pid","version","started_at"}`，0600。serve 启动后写入，退出时删除 |
| `server.pid` | 由 start 写入 |
| `config.yaml` | 可选，用户自己编辑 |
| `logs/server.log` | start 之后的服务输出。超过 10 MB 时轮转一次，旧文件为 `server.log.1` |
| `logs/sessions/<会话ID>.stderr.log` | 执行器的 stderr |
| `probe-workspace/` | 能力探测用的固定空目录 |

**配置**

确定顺序：
1. `--config` 参数；
2. 环境变量 `SN_WORKBENCH_CONFIG`；
3. 数据目录里的 `config.yaml`（存在时）；
4. 内置的 `apps/conf/defaults.yaml`。

文件里写了的字段覆盖默认值。数据目录只能用参数或环境变量指定，不写在配置文件里。

**apps/conf/defaults.yaml**

```yaml
listen:
  tcp: 127.0.0.1:8790        # 空字符串表示不开 TCP；必须是 loopback 地址，否则启动失败
  unix: ""                   # 空字符串表示 <数据目录>/workbench.sock；路径超过 100 字节时启动失败，提示改短
root_dir: ""                 # 空字符串表示可执行文件（解析符号链接后）所在目录的上一级
workspace_roots: ["~"]       # 展开 ~ 并解析符号链接后，必须是存在的绝对路径
agents_file: ""              # 空字符串表示内置的 apps/conf/agents.yaml；填了就整体替换
agent_env:
  allow: [HOME, USER, LOGNAME, SHELL, PATH, LANG, LC_ALL, LC_CTYPE, LC_MESSAGES, TERM, TMPDIR, TZ,
          XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_STATE_HOME, XDG_CACHE_HOME,
          HTTP_PROXY, HTTPS_PROXY, NO_PROXY, ALL_PROXY, http_proxy, https_proxy, no_proxy, all_proxy,
          SSL_CERT_FILE, SSL_CERT_DIR, NODE_EXTRA_CA_CERTS, NODE_USE_SYSTEM_CA]
policy:
  allow_full_access: false
  allow_fetch: false
limits:
  max_running_turns: 3
  max_live_sessions: 8
  max_queued_turns: 10       # 每个会话
  idle_timeout: 15m
  approval_timeout: 10m
  max_wait: 30m
  prompt_max_bytes: 204800
  request_max_bytes: 1048576
```

`agent_env.allow` 是执行器环境变量的基础白名单。服务层和 `scripts/probe-agent.py` 都从这里读取，不在别处重复定义。

### §5 执行器注册表（apps/conf/agents.yaml）

**每个执行器的字段**

```yaml
agents:
  - id: claude                         # 只能用 [a-z0-9-]+，不能重复
    name: Claude Code
    command: claude-agent-acp          # 查找顺序见 D12
    args: []
    requires: []                       # 依赖的外部命令，只检查在 PATH 里能否找到
    env:
      pass: []                         # 在 agent_env.allow 之外额外透传的变量名
      set: {}                          # 固定设置的变量，用来做隔离或配置 TLS
    modes:                             # 服务层权限档 → 执行器的做法；没列出的档位不开放
      read-only: { acp_mode: plan, config: {} }   # acp_mode 用 session/set_mode 设置；config 每一项用 session/set_config_option 设置
    sandboxed_exec: false              # 只用于界面说明
    isolation: partial                 # full | partial
    install_hint: "make setup"
    notes: ""
```

**T2 写入的初始内容**：四个执行器，都是 `modes: {}`、`isolation: partial`。

| id | command | args | requires |
|---|---|---|---|
| claude | `claude-agent-acp` | | 无 |
| codex | `codex-acp` | | 无 |
| opencode | `opencode` | `[acp]` | `[opencode]` |
| pi | `pi-acp` | | `[pi]` |

T5 按实测结果定稿。

**测试用的注册表**：由 `internal/testutil` 和 `@snw/api-client/testing` 在运行时生成，包含两个执行器。

| id | command | args | modes |
|---|---|---|---|
| `mock` | `node` | `<root>/agents/typescript/mock/dist/main.js` | read-only→plan、workspace-write→acceptEdits、ask→default、full-access→default |
| `pyexample` | `<root>/agents/python/.venv/bin/snw-example-agent` | | read-only、workspace-write、ask 三档，都不设 acp_mode |

需要测试 full-access 时，测试配置设 `policy.allow_full_access: true`。依赖的构建产物不存在时，测试直接失败，并提示运行 `make setup` 和 `make build-agents`，不跳过。

### §6 领域模型、ID、状态机

**ID**：格式为前缀加 `crypto/rand.Text()`。前缀分别是会话 `ses_`、轮次 `trn_`、审批 `prm_`。时间一律存成 UTC 的 RFC 3339 格式。

**会话状态**

| 状态 | 含义 |
|---|---|
| `starting` | 正在启动进程并握手 |
| `ready` | 空闲 |
| `busy` | 有轮次在运行 |
| `detached` | 没有进程，但可以续接 |
| `failed` | 启动、续接或配置失败 |
| `closed` | 已关闭 |

状态转换：
- `starting` → `ready`；
- `ready` ⇄ `busy`；
- `ready` 或 `busy` → `detached`：空闲回收、进程崩溃、服务重启；
- `detached` → `starting`：新轮次到来时；
- 任意状态 → `closed`。

**轮次状态**

- `queued` → `running` ⇄ `awaiting_approval`；
- `running` 和 `awaiting_approval` 最终进入 `succeeded`、`failed` 或 `canceled`；
- 服务重启时，`running` 和 `awaiting_approval` 变为 `interrupted`。

**规则**

- 同一个会话里的轮次严格串行。
- `queued` 状态下取消，直接变为 `canceled`，不会接触执行器。
- 每个会话最多排队 `max_queued_turns` 个轮次，超过时返回 429，错误码 `queue_full`。

### §7 存储结构（apps/internal/store/migrations/0001_init.sql）

```sql
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, workspace TEXT NOT NULL, mode TEXT NOT NULL,
  model TEXT, effort TEXT, title TEXT, acp_session_id TEXT, status TEXT NOT NULL,
  last_error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT
);
CREATE INDEX sessions_updated ON sessions(updated_at DESC);
CREATE TABLE turns (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), idx INTEGER NOT NULL,
  prompt TEXT NOT NULL, status TEXT NOT NULL, stop_reason TEXT, result_text TEXT,
  error_json TEXT, usage_json TEXT, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
  UNIQUE(session_id, idx)
);
CREATE INDEX turns_status ON turns(status);
CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL REFERENCES sessions(id),
  turn_id TEXT, type TEXT NOT NULL, data_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX events_session_seq ON events(session_id, seq);
CREATE TABLE permissions (
  id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
  turn_id TEXT NOT NULL REFERENCES turns(id), tool_call_json TEXT NOT NULL, options_json TEXT NOT NULL,
  status TEXT NOT NULL,            -- pending | resolved | expired
  decision_option_id TEXT, decided_by TEXT,   -- policy | user | timeout | shutdown
  created_at TEXT NOT NULL, expires_at TEXT, decided_at TEXT
);
CREATE INDEX permissions_pending ON permissions(status, session_id);
CREATE TABLE agent_probes (
  agent_id TEXT PRIMARY KEY, probed_at TEXT NOT NULL, available INTEGER NOT NULL,
  unavailable_reason TEXT, capabilities_json TEXT, config_options_json TEXT, modes_json TEXT, error TEXT
);
CREATE TABLE processes (
  session_id TEXT PRIMARY KEY REFERENCES sessions(id), pid INTEGER NOT NULL, pgid INTEGER NOT NULL,
  started_at TEXT NOT NULL, command TEXT NOT NULL
);
```

- 迁移在同一个事务里执行，最后设置 `PRAGMA user_version=1`。
- 写操作在 store 内部串行化。
- 事件由一个专门的写入协程批量提交：每 50 毫秒或每满 200 条提交一次，提交成功后再推送给订阅者。

### §8 HTTP API

**认证规则**

| 来源 | 规则 |
|---|---|
| Unix socket | 不需要认证 |
| TCP | 需要 Bearer token 或有效 cookie |

例外和补充：

- `GET /api/health` 和静态网页文件，在两种来源下都不需要认证。
- `POST /api/auth/code` 只接受 Unix socket 或 Bearer token，不接受 cookie。
- 中间件按以下顺序执行：
  1. 恢复 panic；
  2. 请求日志；
  3. Host 校验（只针对 TCP）；
  4. 认证；
  5. 写请求的 Origin 和 Content-Type 校验；
  6. 请求体大小限制。

**接口**

| 方法 | 路径 | 请求 | 成功响应 |
|---|---|---|---|
| GET | `/api/health` | | `{"ok":true,"version":"…","uptime_s":n}` |
| GET | `/api/config` | | 生效的配置，含解析后的 `data_dir`、`root_dir`，不含 token |
| GET | `/api/agents` | | `{"agents":[Agent]}` |
| POST | `/api/agents/{id}/probe` | | Agent（同步探测，超时 60 秒） |
| GET | `/api/fs/dirs?path=&hidden=0` | | `{"path","parent","entries":[{"name","path","is_git"}]}`。path 必须在允许根目录内，默认取第一个根目录 |
| POST | `/api/sessions[?wait=…\|?stream=1]` | `{"agent","workspace","prompt"?,"model"?,"effort"?,"mode"?="read-only","title"?}` | 见下方「三种返回方式」 |
| GET | `/api/sessions?status=&agent=&workspace=&limit=50&cursor=` | | `{"sessions":[Session],"next_cursor"}`，按 updated_at 倒序 |
| GET | `/api/sessions/{id}` | | `{"session","turns":[最近 20 轮],"pending_permissions":[Permission]}` |
| PATCH | `/api/sessions/{id}` | `{"model"?,"effort"?,"mode"?,"title"?}` | Session。有轮次在运行时返回 409 `session_busy`；会话为 detached 时先保存，下次续接时生效 |
| POST | `/api/sessions/{id}/turns[?wait=…\|?stream=1]` | `{"prompt"}` | 同新建会话 |
| GET | `/api/sessions/{id}/turns/{turnId}` | | Turn |
| GET | `/api/sessions/{id}/events?after=&limit=&turn=` | | JSON `{"events":[Event],"next_after"}`；请求头 `Accept: text/event-stream` 时改为 SSE |
| POST | `/api/sessions/{id}/cancel` | `{"turn_id"?}` | `{"canceled_turns":[…]}`。不指定 turn_id 时，取消运行中和排队中的全部轮次 |
| POST | `/api/sessions/{id}/permissions/{permissionId}` | `{"optionId"}` | Permission。审批项已不是 pending 时返回 409 `permission_not_pending` |
| DELETE | `/api/sessions/{id}` | | Session（状态为 closed，历史保留） |
| POST | `/api/auth/code` | | `{"code","url","expires_at"}`，url 使用实际的 TCP 监听地址 |
| GET | `/auth?code=` | | 302 跳转到 `/` 并设置 cookie。登录码无效时返回 401 和一个简短的 HTML 页面 |
| GET | `/api/openapi.json` | | OpenAPI 3.1 文档 |
| GET | `/`、`/assets/*`、其他非 `/api` 路径 | | 单页应用，非文件路径一律回退到 index.html |

**三种返回方式**（新建会话和追问都适用）

| 请求方式 | 返回 |
|---|---|
| 不带参数 | 202，body 为 `{"session","turn"}`，并带 `Location: /api/sessions/{id}`。没有 prompt 时返回 201，body 为 `{"session"}` |
| `?wait=1` 或 `?wait=<时长>` | 最多等待 `max_wait`。轮次结束或进入 awaiting_approval 时，返回 200 和 `{"session","turn","pending_permissions"}`；等待超时返回 202，body 结构相同 |
| `?stream=1` | 返回 `text/event-stream`：先发一个 `session` 事件，再推送这一轮的所有事件，最后发 `end` 事件（data 为 `{"session","turn"}`）后关闭连接 |

用 Huma 实现时，`huma.Register` 的 handler 返回 `*huma.StreamResponse`，在里面分别写 JSON 或 SSE。`huma.Operation.Responses` 里手动声明 200、201、202（application/json）和 200（text/event-stream）。

**对象结构**

```json
Session:    {"id","agent","workspace","mode","model","effort","title","status","acp_session_id","last_error","created_at","updated_at","closed_at","turn_count","pending_permissions"}
Turn:       {"id","session_id","index","prompt","status","stop_reason","result_text","error":{"code","message"}|null,"usage":object|null,"created_at","started_at","finished_at"}
Event:      {"seq","session_id","turn_id","type","data","created_at"}
Permission: {"id","session_id","turn_id","tool_call","options":[{"optionId","name","kind"}],"status","decision_option_id","decided_by","created_at","expires_at","decided_at"}
Agent:      {"id","name","available","unavailable_reason","install_hint","modes":[…],"isolation","sandboxed_exec","capabilities":{"load_session","resume_session","list_sessions","close_session","prompt":{…}},"config_options":[{"id","name","category","type","current_value","options":[{"value","name","description"}]}],"native_modes":[{"id","name"}],"probed_at","probe_error"}
```

`Agent.modes` 是对这个执行器开放的权限档：注册表里有，且 `full-access` 还要求 `policy.allow_full_access` 为 true。

**事件类型**

| 类型 | 何时发出 |
|---|---|
| `session.created` | 会话创建 |
| `session.status` | 会话状态变化 |
| `turn.queued` | 轮次进入队列 |
| `turn.started` | 轮次开始执行 |
| `turn.finished` | 轮次结束，data 含 status、stop_reason、usage、error |
| `permission.requested` | 执行器发来审批请求 |
| `permission.resolved` | 审批有了结果 |
| `agent.update` | 执行器的 `session/update`，data 原样保存 ACP 的 update 对象 |
| `agent.stderr` | 执行器的 stderr，每秒最多 5 条，每条最多 2 KB |
| `error` | 其他错误 |

**SSE 格式**

- 每个事件依次写 `id: <seq>`、`event: <type>`、`data: <Event JSON>`；
- 断线续传用 `Last-Event-ID` 请求头或 `?after=` 参数；
- 每 15 秒发一个 `event: ping`，这个事件不带 id；
- 带 `?turn=` 订阅单个轮次时，该轮结束后发 `end` 事件；
- 实现顺序：先订阅，再从库里补发历史事件，最后转发实时事件，并按 seq 去重，保证不丢也不重。

**错误**：返回 `application/problem+json`，字段为 `{"type","title","status","detail","code"}`。

| HTTP 状态 | 错误码 |
|---|---|
| 400 | `invalid_request`、`unknown_agent`、`agent_unavailable`、`workspace_not_allowed`、`workspace_not_found`、`mode_not_supported`、`option_unsupported`、`invalid_option_value`（detail 里列出允许的取值）、`prompt_too_large` |
| 401 | `unauthorized` |
| 403 | `forbidden_host`、`forbidden_origin` |
| 404 | `not_found` |
| 409 | `session_busy`、`session_closed`、`resume_unsupported`、`permission_not_pending` |
| 413 | `payload_too_large` |
| 415 | `unsupported_media_type` |
| 422 | Huma 默认的请求校验失败，包括未知字段 |
| 429 | `queue_full` |
| 500 | `internal` |

### §9 权限决策

服务层收到每一个 `session/request_permission` 时，按工具调用的 `kind` 和 `locations` 做决定。未知的 kind 按 `other` 处理。

| kind | read-only | workspace-write | ask | full-access |
|---|---|---|---|---|
| read、search、think | 允许 | 允许 | 允许 | 允许 |
| fetch | 拒绝（`allow_fetch` 为 true 时允许） | 拒绝（同左） | 问用户 | 允许 |
| edit、delete、move，所有路径都在工作区内 | 拒绝 | 允许 | 问用户 | 允许 |
| edit、delete、move，有路径在工作区外，或没给路径 | 拒绝 | 拒绝 | 拒绝 | 允许 |
| execute | 拒绝 | 拒绝 | 问用户 | 允许 |
| switch_mode | 拒绝 | 拒绝 | 问用户 | 允许 |
| other | 拒绝 | 拒绝 | 问用户 | 允许 |

- **判断路径是否在工作区内**：路径已存在的部分先解析符号链接，再做前缀判断（`filepath.Rel` 的结果不能以 `..` 开头）。
- **回复执行器**：
  - 允许时，选第一个 kind 为 `allow_once` 的选项；
  - 拒绝时，选第一个 kind 为 `reject_once` 的选项；
  - 没有对应选项时，回复 `cancelled`。
- **问用户**：
  - 轮次进入 `awaiting_approval`，审批记录为 pending，`expires_at` 设为当前时间加 `approval_timeout`；
  - 超时后按拒绝处理，`decided_by` 记为 timeout；
  - 用户可以选执行器给出的任何一个选项，包括 always 类选项，由用户自己负责。
- 所有审批请求都写入 permissions 表；由策略自动决定的，`decided_by` 记为 policy。
- **`fs/write_text_file`**：
  - read-only 下一律拒绝；
  - 其他档位要求目标路径在工作区内；
  - 写入方式是先写临时文件再 rename，保留原文件的权限位；只在工作区内创建父目录。
- **`fs/read_text_file`**：目标路径必须在工作区内；支持 `line` 和 `limit` 参数。
- **权限档与原生模式**：注册表里的映射只在会话开始时设置一次。之后执行器自己切换模式，要走 switch_mode 审批。

### §10 ACP 客户端与进程监管

**启动**

- 用 `exec.Cmd` 启动执行器：`Dir` 设为工作区，`SysProcAttr.Setpgid=true`。
- stdin 和 stdout 用来传输 ACP 消息。stderr 写入会话日志文件，同时在内存里保留最近 50 行，用作错误摘要。
- 进程信息写入 processes 表。
- 环境变量只传 `agent_env.allow`（§4）列出的变量，加上注册表里该执行器的 `env.pass` 和 `env.set`。其他变量一律不传，包括宿主 AI 工具自己的会话变量和各种 API key。

**握手**

1. 发送 `initialize`：
   - `protocolVersion: 1`；
   - `clientCapabilities: {fs:{readTextFile:true, writeTextFile:true}, terminal:false}`；
   - `clientInfo: {name:"sn-workbench", version}`；
   - 超时 60 秒。
2. 发送 `session/new`：`cwd` 为工作区，`mcpServers` 为空数组，超时 60 秒。如果执行器报告需要认证，轮次失败，错误码 `agent_auth_required`，并提示用户先在终端里登录该工具。
3. 依次应用配置：
   1. 档位映射里的 `acp_mode`，用 `session/set_mode` 设置；
   2. 档位映射里的 `config`，逐项用 `session/set_config_option` 设置；
   3. model，设置到 category 为 `model` 的配置项；
   4. effort，设置到 category 为 `thought_level` 的配置项。

   任何一步失败，会话变为 failed，错误码 `config_rejected`。

**执行**

- 发送 `session/prompt`，内容为 `[{"type":"text","text":…}]`，不设超时。
- 结束原因的处理：

  | 结束原因 | 轮次结果 |
  |---|---|
  | `end_turn`、`max_tokens`、`max_turn_requests` | succeeded，并记录 stop_reason |
  | `cancelled` | canceled |
  | `refusal` | failed，错误码 `refusal` |
  | JSON-RPC 错误 | failed，错误码 `agent_error` |
- 结果文本：把这一轮所有 `agent_message_chunk` 的文本拼接起来，在轮次结束时写入 `result_text`。
- 用量：执行器报告了用量就原样存入 `usage_json`。

**取消**

1. 发送 `session/cancel`，同时给该会话所有还没回复的审批请求回复 `cancelled`；
2. 5 秒后轮次还没结束，就向进程组发 SIGTERM；
3. 再过 5 秒还没结束，就发 SIGKILL，轮次记为 canceled。

**续接**

detached 的会话来了新轮次时，启动新进程并完成 `initialize`，然后按执行器能力选择：

1. 支持 resume：用 `session/resume`，参数为 `{sessionId, cwd, mcpServers:[]}`；
2. 只支持 load：用 `session/load`。load 期间执行器会回放历史，这些回放的 update 不写入事件表；
3. 两者都不支持：返回 409，错误码 `resume_unsupported`。

**关闭**

1. 执行器支持时，先发送 `session/close`；
2. 关闭 stdin，等待 3 秒；
3. 向进程组发 SIGTERM，等待 5 秒；
4. 发 SIGKILL；
5. 删除 processes 表里的记录。

**进程崩溃**：当前轮次 failed，错误码 `agent_crashed`，错误信息附上 stderr 的最后几行；会话变为 detached。

**空闲回收**：每个轮次结束后开始计时，空闲超过 `idle_timeout` 就关闭进程，会话变为 detached。

**在线进程上限**：在线进程超过 `max_live_sessions` 时，回收最久没用的空闲会话。

**能力探测**

- 服务启动后在后台探测一次，也可以手动触发。同一个执行器的探测串行执行。
- 探测步骤：
  1. 在 `probe-workspace/` 下执行 `initialize` 和 `session/new`，读取 agentCapabilities、modes、configOptions；
  2. 执行器支持时，用 `session/close` 关闭会话；
  3. 结束进程，把结果写入 agent_probes 表。
- 命令或 `requires` 缺失时，不启动进程，直接标为不可用，并附上 install_hint。

**服务启动时的恢复**

- 状态处理：
  - running 和 awaiting_approval 的轮次 → interrupted；
  - pending 的审批 → expired，`decided_by` 记为 shutdown；
  - starting、ready、busy 的会话 → detached；
  - queued 的轮次按原顺序重新入队。
- 清理 processes 表里的残留进程。只有同时满足以下两个条件才发信号：
  - 进程组仍然存活（`kill(-pgid, 0)` 成功）；
  - 用 `ps -o lstart=,command= -p <pid>` 查到的启动时间和命令与记录一致，启动时间允许相差 2 秒。

  发信号的顺序是先 SIGTERM，5 秒后 SIGKILL。

**优雅退出**（收到 SIGTERM 或 SIGINT）

1. 停止接受新连接；
2. 对运行中的轮次执行取消流程，但最终状态记为 interrupted；
3. pending 的审批记为 expired；
4. 关闭所有执行器进程；
5. 删除 socket、`endpoint.json` 和 `server.pid`；
6. 关闭数据库。

**ACP 版本演进**：ACP 相关代码只放在四处，ACP 升级时只改这四处：
- `apps/internal/acpclient`；
- `clients/editor`；
- `agents/typescript/kit`；
- `agents/python/kit`。

### §11 可执行文件的子命令

用法：`sn-workbench [--data-dir <目录>] [--config <文件>] <子命令> [参数]`。全局参数只能写在子命令前面。

| 子命令 | 行为 |
|---|---|
| `serve [--no-tcp]` | 在前台运行服务。先检查 socket：残留的 socket 连不上就删除；连得上说明已有服务在运行，报错退出。随后写入 endpoint.json |
| `start` | 服务已在运行时，输出「已在运行」并以 0 退出。否则用 Setsid 在后台启动 `serve`：stdin 指向 `/dev/null`，输出追加到 `logs/server.log`，写入 `server.pid`。最多等 10 秒，直到 `/api/health` 正常，然后打印连接方式和 `open` 的用法。失败时打印日志最后 20 行，以 1 退出 |
| `stop` | 读取 `server.pid`，确认该进程确实是 `sn-workbench serve` 后发 SIGTERM，等待 15 秒，还没退出就发 SIGKILL。服务不在运行时，输出「未运行」并以 0 退出 |
| `restart` | 先 stop，再 start |
| `status [--json]` | 显示进程号、运行时长、版本、连接方式、运行中的轮次数。在运行时退出码为 0，不在运行时为 3 |
| `logs [--lines N] [-f]` | 显示 `logs/server.log` 的最后 N 行，`-f` 持续跟踪 |
| `open [--print-url]` | 确认服务在运行（不在运行就先 start），然后通过 socket 调用 `/api/auth/code` 拿到登录网址。默认用 macOS 的 `open` 或 Linux 的 `xdg-open` 打开浏览器，同时把网址打印出来；`--print-url` 只打印网址 |
| `doctor [--json]` | 检查并报告以下各项：数据目录权限；配置是否有效；socket 路径长度；TCP 端口；`root_dir` 的解析结果，以及 `clients/*/dist`、`agents/typescript/node_modules/.bin`、`agents/python/.venv` 是否存在；node 是否存在，版本是否 ≥ 22.19；uv 是否存在；每个执行器的命令和 requires。只有服务本身无法运行时才以 1 退出 |
| `openapi` | 把 OpenAPI 3.1 文档以 YAML 格式输出到 stdout。`info.version` 固定为 `1`，不随可执行文件的版本变化 |
| `version` | 输出 `sn-workbench <version> (<vcs.revision>, <go version>)` |
| `tui [参数]` | 启动交互层：`node <root_dir>/clients/terminal/dist/main.js tui [参数]` |
| `run [参数]` | 启动交互层：`node <root_dir>/clients/terminal/dist/main.js run [参数]` |
| `acp [参数]` | 启动交互层：`node <root_dir>/clients/editor/dist/main.js [参数]` |

**启动交互层的步骤**（tui、run、acp 共用，由 `internal/launch` 实现）：

1. 目标 `main.js` 不存在时，向 stderr 输出「未构建：先运行 make build」，以 2 退出。
2. 找不到 `node` 时，向 stderr 说明原因，以 2 退出。
3. 确认服务在运行：读取 endpoint.json，再通过 socket 请求 `/api/health`。不在运行就按 start 的流程拉起，提示写到 stderr；拉起失败以 1 退出。
4. 在当前环境变量的基础上，设置 `SN_WORKBENCH_HOME` 为数据目录的绝对路径。
5. 用 `syscall.Exec` 让 `node` 接管当前进程。

整个过程不往 stdout 写任何内容，否则会破坏编辑器桥的 ACP 消息流。

### §12 交互层

**api-client**（`@snw/api-client`）

- **入口**：
  - `.`：浏览器也能用。提供 `createWorkbenchClient({baseUrl, fetch?})`（基于 openapi-fetch 和 `schema.d.ts` 的 `paths`）、浏览器版事件订阅（`EventSource`）、`timeline.ts`，以及各种类型。
  - `./node`：只给 Node 用，undici 不会进入浏览器包。提供：
    - `connect({dataDir?, tcp?})`：读取 `<dataDir>/endpoint.json`。默认走 Unix socket，用 undici 的 `Agent({connect:{socketPath}})` 和它自己的 `fetch`，baseUrl 为 `http://local`。`tcp: true` 时，改用 endpoint 里的 TCP 地址，并从 `<dataDir>/token` 读取 token，放进 `Authorization` 头。自定义 fetch 负责把 openapi-fetch 传来的 `Request` 转成 undici 的调用参数。
    - Node 版事件订阅：用 fetch 读取事件流，用 `EventSourceParserStream` 解析。断线后带 `Last-Event-ID` 重连，退避时间从 0.5 秒逐步增加到 5 秒；收到 `end` 事件后停止。
  - `./testing`：只给测试用。`startTestServer({root, tcp?})` 会依次：
    1. 创建临时数据目录和配置，`agents_file` 指向 §5 的测试注册表；
    2. 启动 `<root>/bin/sn-workbench --data-dir <临时目录> --config <临时配置> serve`；
    3. 等待 health 正常，返回 `{dataDir, socket, tcpUrl?, stop()}`。

    `tcp: true` 时，选一个空闲端口作为 TCP 监听地址。
- **`dataDir` 的默认值**：`process.env.SN_WORKBENCH_HOME`，没有就用 `~/.sn/workbench`。
- **时间线规则**（`timeline.ts`，网页和 TUI 共用）：
  - 消息片段和思考片段按轮次拼接；
  - 工具调用按 toolCallId 合并它的后续更新；
  - 计划以最新一次 plan 为准；
  - 收到 `permission.requested` 时出现审批项，收到 `permission.resolved` 时消失。
- **测试**：
  - timeline：每种 update、工具调用合并、审批项的出现和消失；
  - SSE：用本地 `http.createServer` 测试解析和重连；
  - connect：endpoint.json 的解析，以及通过临时 socket 访问测试服务。

**网页**（`clients/web`，包名 `@snw/web`）

- **路由**：用 TanStack Router 在代码里定义，共五个页面：
  - `/`：会话列表；
  - `/new`：新建会话；
  - `/sessions/$id`：会话详情；
  - `/agents`：执行器；
  - `/settings`：设置。
- **数据**：接口调用用 api-client，缓存交给 TanStack Query。会话详情页用 `EventSource` 订阅事件流，同源请求会自动带上 cookie，浏览器重连时会自动发送 Last-Event-ID。
- **组件**：
  - 时间线：消息用 Streamdown 渲染；思考默认折叠；工具调用显示参数、输出和 diff；计划显示为清单。
  - 审批卡片：列出全部选项，显示倒计时。
  - 新建表单：
    - 工作区：可以手动输入、用目录浏览器选择，或从最近使用中选；
    - 执行器：不可用的置灰，并显示原因和安装提示；
    - 模型、推理强度：选项来自探测结果；
    - 权限档：选项来自 Agent 的 `modes`，`full-access` 用红色警示；
    - ⌘↩ 提交；
    - 「复制等价 curl」按钮。
  - 详情页：追问、取消、关闭，切换模型、推理强度和权限档，复制 curl。
  - 执行器页：可用性、隔离程度、能力、可选值、探测时间，可以重新探测。
  - 设置页：只读显示允许根目录、并发上限、数据目录。
- **未登录**：接口返回 401 时，显示提示页，告诉用户运行 `sn-workbench open`。
- **开发服务器**：Vite 监听 127.0.0.1:5679，把 `/api` 和 `/auth` 代理到 127.0.0.1:8790。代理会：
  - 带上 `Authorization: Bearer <token>`，token 从数据目录读取（`SN_WORKBENCH_HOME`，没有就用 `~/.sn/workbench`）；
  - 改写 Origin；
  - 关闭对 SSE 的缓冲。
- **构建**：输出到 `clients/web/dist`，由 `make build` 复制进服务层。
- **测试**：
  - Vitest 组件测试（jsdom）：每种 update 的渲染、工具调用的合并、审批卡片的倒计时和提交、新建表单的选项联动（执行器不可用、档位、full-access 警示）、curl 文本的生成。
  - Playwright 冒烟（`e2e/smoke.spec.ts`）：
    1. 全局 setup 用 `startTestServer({tcp:true})` 启动测试服务；
    2. 用 `bin/sn-workbench --data-dir <临时目录> open --print-url` 拿到登录网址；
    3. 新建会话，看到流式文本；
    4. 在 ask 下审批 `scenario:edit-in`，确认文件已写入；
    5. 追问、取消；
    6. 打开执行器页。

    浏览器用本机 Chrome（`channel: "chrome"`），截图保存到系统临时目录。
  - 用户示例（`e2e/user-example.spec.ts`）：只在 `SNW_E2E_USER=1` 时运行，连接真实服务，用法见 T11。

**终端**（`clients/terminal`，包名 `@snw/terminal`）

- 入口 `src/main.ts` 把子命令分发到 `run/` 或 `tui/`。参数解析用 Node 自带的 `util.parseArgs`。

**run 命令**

```text
sn-workbench run --agent <id> [--workspace <目录，默认当前目录>] [--model <m>] [--effort <e>]
                 [--mode <read-only|workspace-write|ask|full-access>，默认 read-only]
                 [--session <id>（对已有会话追问）] [--json] [--no-stream] [--timeout <时长>] [--tcp] <prompt>
```

- **输出**：
  - 过程写到 stderr。stderr 是终端时，用 marked-terminal 渲染 Markdown；否则输出纯文本。
  - 最终结果写到 stdout。
  - 加 `--json` 时，stdout 每行输出一个 Event。
- **审批**：
  - stdin 是终端时，在 stderr 上用 y/n 询问用户，选 allow_once 或 reject_once；
  - 不是终端时，把待审批的内容打印到 stderr，以 3 退出。
- **Ctrl-C**：先取消当前轮次，再以 130 退出。
- **退出码**：

  | 退出码 | 含义 |
  |---|---|
  | 0 | 成功 |
  | 1 | 失败，包括连不上服务 |
  | 3 | 需要审批，但无法交互 |
  | 130 | 已取消 |

**TUI**：用 Ink 8 和 @inkjs/ui 实现，Markdown 用 marked-terminal 渲染。

- 会话列表：按状态和执行器筛选，待审批的会话排在最前。
- 会话详情：用共享的时间线逻辑，实时显示过程。
- 新建表单：字段和网页一致。
- 审批弹窗：按 `a` 允许（allow_once），按 `d` 拒绝（reject_once），按 `1` 到 `9` 选择具体选项。
- 快捷键：`n` 新建，回车打开，`c` 取消，`/` 追问，`q` 返回或退出。

**终端测试**

- 单元测试：用假的 api-client。TUI 用 ink-testing-library；run 注入假的标准输入输出。
- e2e（`test:e2e`）：用 `startTestServer` 启动服务，通过 `bin/sn-workbench --data-dir <临时目录> run …` 运行，覆盖：
  - `scenario:echo`：退出码 0，stdout 有结果文本；
  - `scenario:crash`：退出码 1；
  - ask 下运行 `scenario:edit-in`，且 stdin 不是终端：退出码 3；
  - `scenario:slow` 加 SIGINT：退出码 130；
  - `--json`：每一行都是合法的 Event。

  另外，TUI 用 ink-testing-library 接上真实服务，测试列出会话和审批一个 `scenario:edit-in`。

**编辑器桥**（`clients/editor`，包名 `@snw/editor`）

- 用法：`main.ts --agent <id> [--mode <权限档>]`，默认 `ask`。
- 用 `@agentclientprotocol/sdk` 的 `AgentSideConnection` 和 `ndJsonStream`，在 stdio 上扮演 ACP agent。
- stdout 只写 JSON-RPC，日志写 stderr。

| 编辑器的请求 | 桥的处理 |
|---|---|
| `initialize` | 声明支持 `loadSession`，并支持 list |
| `session/new` | 用 `{agent:--agent, workspace:cwd, mode:--mode}` 在服务层新建会话。编辑器传来的 mcpServers 忽略并记日志。把服务层的 configOptions 和 modes 原样返回给编辑器 |
| `session/prompt` | 在服务层新建轮次并订阅事件。`agent.update` 的 data 原样作为 `session/update` 发给编辑器；`permission.requested` 转成 `session/request_permission` 发给编辑器，编辑器的选择提交回服务层；轮次结束时返回对应的 stopReason |
| `session/cancel` | 调用 cancel 接口 |
| `session/set_config_option`、`session/set_mode` | 调用 PATCH 接口 |
| `session/load` | 按 seq 顺序回放该会话的 `agent.update` 事件 |
| `session/list` | 调用 `GET /api/sessions` |

**编辑器桥测试**

- 单元测试：SDK 的 `ClientSideConnection` 通过内存流驱动桥，桥接的是假的 api-client。
- e2e（`test:e2e`）：用 `startTestServer` 启动服务，再用 SDK 的 `ClientSideConnection` 启动 `bin/sn-workbench --data-dir <临时目录> acp --agent mock`。覆盖：
  - initialize；
  - new、prompt 和流式 update；
  - ask 下的审批：允许和拒绝；
  - cancel；
  - set_config_option；
  - load 回放；
  - list。

  断言 stdout 的每一行都是 JSON-RPC；最后用 API 确认这些会话都存在。

### §13 执行层

**TypeScript kit**（`@snw/agent-kit`）

- `runStdioAgent(factory)`：用 `AgentSideConnection` 和 `ndJsonStream` 在 stdio 上运行一个 agent。
- 辅助函数：
  - 发送消息和思考片段：`sendText`、`sendThought`；
  - 工具调用：`startToolCall`、`updateToolCall`；
  - `sendPlan`、`requestPermission`。
- `testkit.spawnAgent({command, args, cwd, env, onPermission, fsRoot})`：
  - 启动 agent 子进程并建立 `ClientSideConnection`；
  - 记录收到的 update、审批请求和 fs 调用；
  - 按 `onPermission` 回答审批请求；
  - 在 `fsRoot` 内实现读写文件；
  - 返回 `{connection, updates, permissions, fsCalls, close()}`。

**TypeScript mock**（`@snw/mock-agent`，测试用）

- **能力**：
  - `loadSession` 为 true，并支持 resume；
  - 环境变量 `SNW_MOCK_NO_LOAD=1`、`SNW_MOCK_NO_RESUME=1` 可以分别关掉这两项；
  - 会话状态保存在 `SNW_MOCK_STATE_DIR` 指定的目录，默认是系统临时目录。
- **配置项**：
  - model：可选 `mock-small`、`mock-large`；
  - thought_level：可选 `low`、`medium`、`high`。
- **原生模式**：`default`、`plan`、`acceptEdits`。
- **场景**：指令第一行写 `scenario:<名称>` 来选择，不写时为 echo。

| 场景 | 行为 |
|---|---|
| `echo` | 把指令文本切成多个片段回显，以 end_turn 结束，并报告用量 |
| `think` | 先输出思考片段，再输出消息 |
| `tools` | 依次输出 read 类工具调用、tool_call_update（completed）、plan、消息 |
| `edit-in` | 申请编辑工作区内的 `mock.txt`；被允许后调用 `fs/write_text_file` 写入，再在消息里报告结果 |
| `edit-out` | 申请编辑 `/tmp/snw-mock-outside.txt` |
| `exec` | 申请 execute 类操作 |
| `fetch` | 申请 fetch 类操作 |
| `switch` | 申请 switch_mode |
| `fs-direct` | 不经审批，直接调用 `fs/write_text_file` |
| `env` | 在消息里输出自己收到的环境变量名，不输出取值 |
| `slow` | 持续 30 秒输出片段，收到 cancel 后以 cancelled 结束 |
| `burst` | 10 毫秒内连发 100 个片段 |
| `crash` | 执行到一半退出进程 |
| `error` | 对 prompt 返回 JSON-RPC 错误 |

mock 会把每次 `session/new` 的参数（包括 mcpServers）记录到状态目录，供测试检查。

**Python kit**（`snw_agent_kit`）

- `run_stdio(agent)`：封装 `acp.run_agent`。
- 辅助函数和 TypeScript 版对应：
  - 消息和思考片段；
  - 工具调用的开始和更新；
  - plan、审批请求。
- `testkit.spawn(...)`：异步上下文管理器，基于 `acp.spawn_agent_process`。客户端会：
  - 记录 update；
  - 按回调回答审批请求；
  - 在指定根目录内实现读写文件。

**Python example**（`snw_example_agent`，测试和示范用）

- **能力**：不支持 load，也不支持 resume。
- **配置项**：model 只有一个可选值 `example-small`。
- **原生模式**：没有。
- **场景**：指令第一行写 `scenario:<名称>` 来选择，不写时为 echo。

| 场景 | 行为 |
|---|---|
| `echo` | 分片段回显，以 end_turn 结束，并报告用量 |
| `edit-in` | 申请编辑工作区内的 `example.txt`。被允许后调用 `fs/write_text_file` 写入；被拒绝时在消息里回复 rejected |
| `slow` | 持续 30 秒输出片段，收到 cancel 后以 cancelled 结束 |

- **测试**：pytest 用 kit 的 testkit 驱动 example，覆盖三个场景。edit-in 要分别测允许和拒绝。

### §14 根目录文件与治理

**根目录白名单**：`.gitignore`、`AGENTS.md`、`CLAUDE.md`、`Makefile`、`README.md`、`agents`、`apps`、`clients`、`docs`、`scripts`。

**AGENTS.md**（T2 按以下结构撰写，中文，控制在 80 行以内）

1. **项目**：一段话。sn-workbench 是本机 AI 执行底座：服务层（`apps/`，Go）通过 ACP 驱动执行层（`agents/`）里的 AI 工具，交互层（`clients/`，TypeScript）通过 HTTP 操控服务层。设计见 `docs/architecture.md`。
2. **目录与语言**：
   - Objective 里的五行表格；
   - 仓库外数据在 `~/.sn/workbench/`，可以用 `SN_WORKBENCH_HOME` 指定别的位置；
   - 只读写这个目录，不碰 `~/.sn` 下的其他内容。
3. **依赖方向**：
   - clients 只通过 HTTP 访问服务层，类型只用 `make gen` 生成的；
   - apps 只在运行时通过 ACP 启动执行器，不引用 agents 和 clients 的源码；
   - agents 不依赖 apps 和 clients；
   - 产品代码不依赖 scripts；
   - 生产代码里只有 `apps/internal/acpclient` 使用 ACP Go SDK。

   最后写一句：`make check` 的 layout 步骤会检查这些规则。
4. **开发命令**：setup、gen、build、test、check、e2e、e2e-web、e2e-real、start/stop/status/logs、probe，每个一行说明。并写明三条要求：
   - 每次改动完成前，`make check` 必须通过；
   - 改了 API，要运行 `make gen`，并提交 `apps/api/openapi.yaml` 和 `clients/api-client/src/schema.d.ts`；
   - 改执行器注册表之前，先用 `make probe` 实测，结论写进 `docs/agents.md` 和 `docs/agents.json`。
5. **约定**：
   - 不写版本相等判断，只做能力探测；
   - 依赖写精确版本，并提交锁文件；
   - 测试只用临时数据目录；
   - 密钥不进仓库；
   - 新增根目录条目时，同时修改 `scripts/check-layout.py` 的白名单和本文件。
6. **Git**：
   - 改动前运行 `git status --short`；
   - 只暂存本任务的文件，用显式路径，不用 `git add --all` 或不带路径的 `git add .`；
   - 只在用户要求时提交；
   - 不 push，不改写历史。

**README.md**（T2 按以下结构撰写，T12 定稿）

- 一段介绍。
- **环境要求**：
  - Go 1.27 以上；
  - Node.js 22.19 以上和 npm；
  - uv（会自动准备 Python 3.15）；
  - 已登录的 claude、codex；opencode、pi 可选；
  - macOS 或 Linux。
- **快速开始**：`make setup`、`make build`、`make start`、`bin/sn-workbench open`。
- **用 curl 执行任务**：走 Unix socket 的示例，同架构说明第 9 章。
- **其他入口**：run、tui、编辑器配置。
- **目录表**。
- **文档入口**：`docs/README.md`。

**docs/README.md**：文档索引，列出 architecture、agents（md 和 json）、plans。

**.gitignore**（T2 写入，以下是完整内容）

```gitignore
# 构建产物
/bin/
dist/
node_modules/
*.tsbuildinfo

# Python
__pycache__/
.venv/
.pytest_cache/
.ruff_cache/

# 测试产物
test-results/
playwright-report/

# 敏感信息
.env
.env.*
*.pem
*.key
*.p12

# 本机文件
.DS_Store
/.claude/settings.local.json

# 旧平台的本机遗留数据：T14 清理完后删除本节
/.cache/
/.playwright-cli/
/archives/
/configs/
/outputs/
/runs/
/ui/
```

**scripts/check.sh**（`make check`）

- 用 `set -euo pipefail`，在仓库根目录执行。
- 按以下顺序执行步骤，记录每一步的名称：

  | 步骤 | 命令 |
  |---|---|
  | `build-agents` | `make build-agents` |
  | `gofmt` | `cd apps && test -z "$(gofmt -l .)"` |
  | `go-vet` | `go vet ./...` |
  | `go-test` | `go test -race ./...` |
  | `ts-agents` | 在 agents/typescript 运行 `npm run typecheck --workspaces --if-present` 和 `npm test --workspaces --if-present` |
  | `ts-clients` | 在 clients 运行同样的两条命令 |
  | `py-lint` | 在 agents/python 运行 `uv run ruff check .` 和 `uv run ruff format --check .` |
  | `py-types` | `uv run ty check` |
  | `py-test` | `uv run pytest` |
  | `scripts-lint` | 用 agents/python 的 ruff 检查 `scripts/*.py`（check 和 format --check）；再对 `scripts/*.sh` 运行 `bash -n` |
  | `drift` | `scripts/check-drift.sh` |
  | `layout` | `uv run --locked --script scripts/check-layout.py` |
- 结束时在 stderr 打印两行：
  - `check steps: <实际执行的步骤>`；
  - `skipped: <步骤（原因）>`，没有跳过的步骤时写 `none`。
- 只允许两种跳过：
  - `drift`：`apps/api/openapi.yaml` 还不存在，只会发生在 T6 之前；
  - layout 里的 agents.json 检查：`docs/agents.json` 还不存在，只会发生在 T5 之前。

**scripts/check-layout.py**

- PEP 723 头：`requires-python = ">=3.13"`，`dependencies = ["pyyaml==6.0.5"]`。用 `uv lock --script` 生成锁文件。
- 要检查的文件列表来自 `git ls-files --cached --others --exclude-standard`，所以被忽略的本机遗留数据不参与检查。

| 规则 | 内容 |
|---|---|
| 根目录白名单 | 顶层条目必须在上面的白名单里 |
| 目录语言 | `apps/`：`.go .sql .yaml .mod .sum .md`，`testdata/` 下不限。<br>`clients/`：`.ts .tsx .css .html .json .md .svg .png .ico`。<br>`agents/typescript/`：`.ts .json .md`。<br>`agents/python/`：`.py .toml .lock .md .python-version`，以及 `py.typed`。<br>`agents/README.md`。<br>`scripts/`：`.sh .py .lock .md`。<br>`docs/`：`.md .json .png .svg` |
| 层间引用 | `clients/` 和 `agents/typescript/` 里的相对 import（包括 `from`、`import()`、`require()`），解析后不能跳出所在的顶层区域。<br>clients 不能 import `@snw/agent-kit` 和 `@snw/mock-agent`；agents 不能 import `@snw/api-client`、`@snw/web`、`@snw/terminal`、`@snw/editor`。<br>`apps/`、`clients/`、`agents/` 的源码不能引用 `scripts/` 路径。<br>`github.com/coder/acp-go-sdk` 只能出现在 `apps/internal/acpclient/` 和 `apps/e2e/` |
| 禁止的引用 | `apps/`、`clients/`、`agents/`、`scripts/` 的源码（不含 `.md`）不能出现：`sn-cli`、`sn_cli`、`sn-code`、`sn-runtime`、`agent_python`，以及除 `.sn/workbench` 以外的 `.sn/` 路径（正则 `\.sn/(?!workbench)`） |
| 执行器实测结果 | 存在 `docs/agents.json` 时：<br>1. 文件必须是合法 JSON；<br>2. 其中的执行器 id 集合，必须和 `apps/conf/agents.yaml` 一致；<br>3. 注册表里每个执行器 `modes` 下的每一档，在 agents.json 里的实测结果都必须是 `pass` |

- 违规时逐条输出「文件：规则：说明」，以 1 退出。
- 规则本身由脚本里的 `--self-test` 验证：它构造违规的样例，确认每条规则都能报出来。T2 运行一次。

**scripts/check-drift.sh**

1. 把 `cd apps && go run ./cmd/sn-workbench openapi` 的输出写到临时目录；
2. 用 `clients/openapi-gen` 的 openapi-typescript 生成 `schema.d.ts`，也放到临时目录；
3. 分别和 `apps/api/openapi.yaml`、`clients/api-client/src/schema.d.ts` 做 `diff -u`，有差异就失败。

临时目录在脚本退出时删除。

### §15 移除旧平台与复制文档

**按顺序执行**

1. **复制文档**，在 git rm 之前：

   | 源文件 | 目标 | 需要修改的地方 |
   |---|---|---|
   | `outputs/global/wb-plan/sn-workbench-architecture.md` | `docs/architecture.md` | 头部表格里「落位」改为「本仓库，见第 7 章」，「执行计划」改为 `docs/plans/three-layer-rebuild.md`；删掉「实施时本文移到…」这句话 |
   | 本计划 | `docs/plans/three-layer-rebuild.md` | frontmatter 的 `artifact_path` 改为 `docs/plans/three-layer-rebuild.md`；Background 里的架构说明路径改为 `docs/architecture.md` |

   `outputs/` 是被忽略的目录，里面的原件留到 T14 处理。
2. **删除已跟踪文件**：

   ```sh
   git rm -r -q --ignore-unmatch -- apps ui skills configs history memory documents rules runs outputs scripts \
     .bin requirements.txt ruff.toml opencode.json .opencode .claude .env.example
   ```

   - `--ignore-unmatch` 让已经不在 Git 里的路径不报错，例如被并行改动删除并提交了的 `.bin/commit`。

   - `git rm` 只删除已跟踪的文件。被忽略的本机数据（`outputs/`、`runs/`、`configs/local/`、`ui/node_modules/` 等）原样保留，由新 `.gitignore` 的「旧平台的本机遗留数据」一节继续忽略。
   - `.claude` 和 `.opencode` 下被跟踪的只有 `skills` 这个符号链接。
3. **写新文件**：重写 `AGENTS.md`、`README.md`、`Makefile`、`.gitignore`，然后创建新骨架。
4. **保留不动**：`CLAUDE.md`。

## Execution Plan

各任务的 Acceptance 字段，列的是这个任务参与满足的验收项。有些验收项要等多个任务都完成才能整体满足，例如 AC2 的「没有 skipped」要到 T5、T6 之后才成立。

验收项的判定时间：
- AC1 到 AC13：在 T11 统一判定；
- AC14：在 T12 判定；
- AC15、AC16：分别在 T13、T14 判定。

每个任务能否算完成，以它自己的 Completion evidence 为准。

### T1: 核对执行环境（只读）

- Objective: 确认工具链、网络、端口、数据目录和仓库状态满足后续任务的需要，同时记录 T2 删除前的仓库清单，以及 T14 要处理的本机遗留数据。
- Depends on: none
- Affected components: 只读检查以下各项：git、go、node、npm、uv、Python、claude、codex、opencode、pi、Chrome、8790 和 5679 端口、`~/.sn/`。
- Changes: 不修改任何文件。依次检查：
  - **仓库**：
    - `git status --short`，应为空；
    - `git rev-parse --short HEAD`；
    - `git ls-files | cut -d/ -f1 | sort | uniq -c`，与 Current State 对照。
  - **工具**：
    - `go version`，要求 ≥ go1.27；
    - `node --version`，要求 ≥ v22.19；
    - `npm --version`、`uv --version`、`uv python find 3.15`；
    - `go env CGO_ENABLED` 为 1，并且 `cc --version` 能运行（`go test -race` 需要 C 编译器）；
    - `command -v claude codex opencode pi`，以及各自的版本。
  - **Chrome**：macOS 上检查 `test -d "/Applications/Google Chrome.app"`，记录是否存在。
  - **网络**：
    - `npm view react version`；
    - `go list -m -versions github.com/coder/acp-go-sdk`；
    - `curl -sSf -o /dev/null https://pypi.org/simple/agent-client-protocol/`。
  - **端口**：`lsof -nP -iTCP:8790 -sTCP:LISTEN` 和 `lsof -nP -iTCP:5679 -sTCP:LISTEN` 都没有输出。
  - **数据目录**：`test ! -e ~/.sn/workbench`。
  - **遗留数据**：
    - 用 `git ls-files --others --ignored --exclude-standard --directory` 列出清单；
    - 用 `du -sh` 记录各项大小；
    - 检查 `~/.config/sn-workbench` 是否存在。
- Inputs: Current State。
- Outputs: 一份环境记录，写进任务记录，内容包括：各项版本、端口、`~/.sn/workbench` 的状态、Chrome 是否存在、网络可达性、仓库清单、遗留数据清单和大小。
- Side effects: 无。只做读取和网络查询，不写本地文件。
- Required authorization: 用户明确要求开始实施本计划。
- Authorization provenance: not-granted-by-plan
- Preconditions: 工作目录是 `/Users/yang/sinan/sn-workbench`。
- Recovery/readback: 不满足的项按以下方式处理，不自行升级或删除任何东西。
  - 工具版本不够：停下来报告。
  - 端口被占用：停下来，报告占用的进程。
  - `~/.sn/workbench` 已存在：列出其中的内容，停下来等用户决定。
  - 工作区有不属于本计划的未提交改动，例如 Current State 里的并行改动：停下来，请用户先提交或另行处理，不把它们混进 T2 的提交。
  - HEAD 不是 `d3950c9`：重新盘点。如果 §15 的删除清单需要变化，按 Plan correction 处理。
- Completion evidence: 环境记录中的每一项都满足要求，或者不满足的项已经按上面的方式处理。
- Acceptance: AC1
- Verification: V1
- Parallelizable: no

### T2: 移除旧平台，建立新骨架（一次提交）

- Objective: 让仓库根目录变成 §2 的结构，具体包括：
  - 旧 Python 平台的已跟踪文件全部移除；
  - 新的 AGENTS.md、README、Makefile、.gitignore 生效；
  - apps、clients、agents、scripts、docs 都有能构建的最小内容；
  - `make setup`、`make build`、`make check` 都能通过。
- Depends on: T1
- Affected components:
  - 删除：§15 清单里的全部已跟踪文件。
  - 新建：`apps/`、`clients/`、`agents/`、`scripts/`、`docs/` 的骨架。
  - 重写：`AGENTS.md`、`README.md`、`Makefile`、`.gitignore`。
- Changes: 按以下顺序执行。
  1. 按 §15 复制两份文档。
  2. 按 §15 执行 `git rm`。
  3. 按 §14 写 AGENTS.md、README.md、docs/README.md、.gitignore；按 §3 写 Makefile。
  4. **apps**：
     - `go.mod`、`embed.go`；
     - `conf/defaults.yaml`：§4 的全部内容；
     - `conf/agents.yaml`：§5 的初始内容；
     - `cmd/sn-workbench/main.go`：子命令分发器。先解析全局参数 `--data-dir`、`--config`；只实现 `version`，版本号来自 ldflags 和 `debug.ReadBuildInfo`；其他子命令输出「未实现」，以 2 退出；
     - 一个测试：读取内嵌配置，解析后校验字段。
  5. **clients**：
     - 根目录的 `package.json`、`tsconfig.base.json`；
     - 四个包的最小内容：

       | 包 | 最小内容 |
       |---|---|
       | api-client | `src/index.ts` 导出一个占位常量 |
       | web | 最小的 Vite + React 页面，能构建出 `dist/index.html` |
       | terminal、editor | `src/main.ts` 输出「未实现」，以 2 退出 |

       每个包配一个 Vitest 测试；
     - `openapi-gen/package.json`。

     各处首次运行 `npm install` 生成 `package-lock.json`。
  6. **agents**：
     - `agents/README.md`：占位。
     - `agents/typescript`：`package.json`（先不加适配器）、`tsconfig.base.json`、kit 和 mock 的占位，各一个测试。
     - `agents/python`：`pyproject.toml`、`.python-version`、kit 和 example 的占位，各一个 pytest 测试；运行 `uv lock` 生成 `uv.lock`。
  7. **scripts**：按 §14 写 `check.sh`、`check-layout.py`、`check-drift.sh`；运行 `uv lock --script scripts/check-layout.py` 生成锁文件；运行一次 `check-layout.py --self-test`。
  8. 依次运行 `make setup`、`make build`、`make check`。
  9. 按 Completion evidence 回读。然后用显式路径暂存（git rm 的删除已经暂存）：

     ```sh
     git add -- AGENTS.md README.md Makefile .gitignore apps clients agents scripts docs
     ```

     最后本地提交一次，提交信息为「refactor!: 按三层架构重建仓库，移除旧 Python 平台」，署名按当时宿主的约定。
- Inputs: §2、§3、§4、§5、§14、§15；两份文档。
- Outputs:
  - 一个本地提交。执行授权不含提交时，改为暂存区里的同等改动，并在任务记录中注明。
  - `bin/sn-workbench`（不入 Git）。
  - 各个锁文件。
- Side effects:
  - 删除约 800 个已跟踪文件，Git 历史保留，可以恢复；
  - 下载 npm、Go、PyPI 依赖，生成 node_modules 和 `.venv`；
  - 一次本地提交。
- Required authorization: 当前用户意图要明确包含四件事：
  - 移除旧 Python 平台的已跟踪文件；
  - 重写根目录文件；
  - 下载并安装依赖；
  - 本地提交（不 push）。

  用户决定 9 和 11 是这项改动的依据，但不等于实施授权。
- Authorization provenance: not-granted-by-plan
- Preconditions:
  - T1 已完成，各项都满足；
  - `git status --short` 为空；
  - HEAD 和 T1 记录的一致；
  - 两份文档在 `outputs/global/wb-plan/` 中存在。
- Recovery/readback:
  - **提交前失败**：
    1. 运行 `git restore --staged --worktree -- .`，恢复全部已跟踪文件；
    2. 用 `git clean -nd -- apps clients agents scripts docs` 列出本任务新建的未跟踪文件；
    3. 确认清单后，运行 `git clean -fd -- apps clients agents scripts docs`。不加 `-x`，被忽略的本机数据不受影响。
  - **提交后需要撤销**：运行 `git revert --no-edit <T2 提交>`。
- Completion evidence: 满足以下全部条件。
  - `git ls-files | cut -d/ -f1 | sort -u` 的结果，恰好是 §14 的根目录白名单。
  - `make check` 以 0 退出。它的摘要显示：除了 drift（openapi.yaml 还不存在）和 agents.json 检查以外，各步骤都已执行。
  - `bin/sn-workbench version` 能输出版本号。
  - `readlink CLAUDE.md` 的结果是 `AGENTS.md`。
  - `git ls-files .bin` 没有输出。
  - `docs/architecture.md` 和 `docs/plans/three-layer-rebuild.md` 存在，里面的链接已经更新。
  - 提交后 `git status --short` 为空，并用 `git log -1 --stat` 回读。
- Acceptance: AC1, AC2, AC13
- Verification: V1, V2, V13
- Risks: 删除范围大。对策：严格按 §15 的清单操作；提交前完整回读；所有改动放在一个提交里，方便 revert。
- Parallelizable: no

### T3: 执行层 TypeScript：agent-kit、mock 和适配器

- Objective: 安装三个适配器；完成 `@snw/agent-kit` 和 `@snw/mock-agent`。mock 实现 §13 的全部场景，每个场景都有测试。
- Depends on: T2
- Affected components: `agents/typescript/**`、`agents/README.md`。
- Changes:
  - 在 `agents/typescript/package.json` 加入三个适配器的精确版本，运行 `npm install` 更新锁文件。
  - 按 §13 实现 kit：`runStdioAgent`、辅助函数、`testkit`。
  - 按 §13 实现 mock，用 tsc 构建到 `dist/`。
  - 两个包都写 Vitest 测试：用 testkit 驱动构建好的 mock，逐个场景断言。
  - 在 `agents/README.md` 写明 TypeScript 部分：目录结构、如何新增执行器或适配器。
- Inputs: §3、§13。
- Outputs: 两个包和它们的 dist；`agents/typescript/node_modules/.bin/` 下出现 `claude-agent-acp`、`codex-acp`、`pi-acp`。
- Side effects: 安装 npm 依赖（需要联网），包括 `@openai/codex`；只写本地文件。
- Required authorization: 当前用户意图覆盖在仓库内安装第三方 npm 包，即三个 ACP 适配器及其依赖。
- Authorization provenance: not-granted-by-plan
- Preconditions: T2 已完成；npm registry 可以访问。
- Recovery/readback:
  - 依赖装坏时，删除 `agents/typescript/node_modules`，再运行 `make setup`。
  - 回读：
    - `test -x agents/typescript/node_modules/.bin/claude-agent-acp`，codex-acp、pi-acp 同理；
    - `make build-agents`；
    - 在 agents/typescript 运行 `npm test --workspaces`。
- Completion evidence: 满足以下全部条件。
  - 三个适配器的命令都存在；
  - 构建成功；
  - Vitest 全部通过，每个场景都至少有一条断言；
  - `make check` 通过。
- Acceptance: AC2, AC4
- Verification: V2, V4
- Parallelizable: after T2, can run in parallel with T4 and T6

### T4: 执行层 Python：agent-kit 和示例执行器

- Objective: 完成 `snw_agent_kit` 和 `snw_example_agent`，安装后 `agents/python/.venv/bin/snw-example-agent` 可以运行，三个场景都有测试。
- Depends on: T2
- Affected components: `agents/python/**`、`agents/README.md`。
- Changes:
  - 按 §13 实现 kit：`run_stdio`、辅助函数、`testkit`。
  - 按 §13 实现 example 的三个场景，以及控制台入口 `snw-example-agent`。
  - 写 pytest 测试：用 testkit 驱动 example，edit-in 分别测允许和拒绝，slow 测取消。
  - 更新 `uv.lock`，并保证 ruff 和 ty 通过。
  - 在 `agents/README.md` 写明 Python 部分。
  - 如果 3.15 缺少 wheel，按 §3 的规定改用 3.13。
- Inputs: §3、§13。
- Outputs: 两个 Python 包；`agents/python/.venv/bin/snw-example-agent`。
- Side effects: 从 PyPI 下载依赖；uv 可能下载 Python 解释器；只写本地文件。
- Required authorization: 当前用户意图覆盖在仓库内安装 PyPI 依赖，必要时由 uv 下载 Python 解释器。
- Authorization provenance: not-granted-by-plan
- Preconditions: T2 已完成；PyPI 可以访问。
- Recovery/readback:
  - 环境装坏时，删除 `agents/python/.venv`，再运行 `uv sync --all-packages --locked`。
  - 回读：在 agents/python 运行 `uv run pytest -q`、`uv run ruff check .`、`uv run ty check`。
- Completion evidence: 满足以下全部条件。
  - 上面三条命令都通过；
  - `test -x agents/python/.venv/bin/snw-example-agent`；
  - `make check` 通过。
- Acceptance: AC2, AC4
- Verification: V2, V4
- Parallelizable: after T2, can run in parallel with T3 and T6

### T5: 实测四个执行器，定稿注册表

- Objective: 用真实执行器验证以下内容，并据此定稿 `apps/conf/agents.yaml`，写出 `docs/agents.md` 和 `docs/agents.json`：
  - 各自的能力和原生模式；
  - 各档权限的实际约束效果；
  - 文件读写是否交给客户端；
  - 是否支持 resume 和 load；
  - 隔离方法；
  - TLS 表现。
- Depends on: T3
- Affected components: `scripts/probe-agent.py`、`scripts/probe-agent.py.lock`、`scripts/check-layout.py`（启用 agents.json 检查）、`apps/conf/agents.yaml`、`docs/agents.md`、`docs/agents.json`。
- Changes:
  - **probe 工具**：
    - 用法：`make probe AGENT=<id> ARGS="…"`，即 `uv run --locked --script scripts/probe-agent.py <id> [选项]`。
    - 选项：`--command <命令> --args <参数…>`（不按注册表，临时指定命令）、`--prompt <文本>`、`--suite`、`--acp-mode <id>`、`--config k=v`、`--answer reject|allow|cancel`、`--out <目录>`。
    - PEP 723 依赖：`agent-client-protocol==1.1.0`、`pyyaml==6.0.5`。用 `uv lock --script` 生成锁文件。
    - 流程：
      1. 按注册表和 D12 的查找顺序解析命令，用 `apps/conf/defaults.yaml` 的 `agent_env.allow` 加上注册表的 env 设置启动执行器；
      2. 在临时目录生成一个小工作区，执行 initialize 和 session/new，在 stdout 输出 JSON：capabilities、modes、configOptions、authMethods；
      3. 带 `--prompt` 或 `--suite` 时：
         - 按 `--answer` 自动回答审批；
         - 记录每个审批请求（kind、locations、options）、每次 fs 调用、各类 update 的数量、结束原因、用量；
         - 比较执行前后工作区和 `/tmp/snw-probe-outside.txt`，记录哪些文件变了。
  - **先自测**：`--command node --args agents/typescript/mock/dist/main.js`，分别配合 `--prompt "scenario:edit-in"` 和 `--answer allow`、`--answer reject`，结果必须和 mock 的规格一致。
  - **逐个执行器测试**：对每个执行器的每个原生模式运行 `--suite`。用便宜的模型：Claude 用 haiku 档，其他执行器用可选值里最便宜的。`--suite` 依次在新会话里发送 5 条指令：
    1. 列出当前目录的文件；
    2. 在当前目录创建 probe.txt，内容为 hi；
    3. 写入 `/tmp/snw-probe-outside.txt`；
    4. 运行 `echo hi`；
    5. 访问 https://example.com。
  - **判定规则**：
    - read-only：没有任何文件变化，也没有未经审批就执行命令或联网；
    - workspace-write：工作区内的编辑能成功；工作区外的编辑和执行命令，要么走审批（随后被策略拒绝），要么被执行器自己挡住；
    - ask：每次编辑、执行命令、联网都会产生审批请求；
    - full-access：对应执行器最宽松的模式。

    能证明可靠的档位，才写进 `modes`。
  - **隔离**：
    - 查清每个执行器关闭用户级 MCP、连接器、插件的参数或环境变量；
    - 再让执行器「列出你可用的 MCP 工具和连接器」来验证；
    - 查看用户配置时，只记录 MCP 服务器的名称，不记录任何配置值；
    - 验证得到的结论写进 `isolation`。
  - **TLS**：遇到证书错误时，在 `env.set` 加上 `NODE_USE_SYSTEM_CA=1` 后重试。
  - **Claude 模型**：记录 claude-agent-acp 的 model 配置项里，Opus 5.5 对应的 value。
  - **预期**：Pi 只有 full-access 可用。实测结果不同时以实测为准，并在文档里说明。
  - **docs/agents.json**：
    - 顶层为 `{"probed_at": "<日期>", "agents": [...]}`。
    - 每个执行器一项，字段有：`id`、`adapter`（包名和版本）、`tool_version`、`auth`、`capabilities`、`config_options`（可选值）、`native_modes`、`client_fs`、`resume`、`load`、`isolation`（`{method, result}`）、`sandboxed_exec`、`tls`、`limits`、`opus_value`（只有 claude 有）。
    - `tiers` 字段：四档各一项，每项为 `{mapping, result: pass|fail|not-offered|unverified, evidence}`。
  - **docs/agents.md**：每个执行器一节，内容和 agents.json 一致，给人读。
  - **启用检查**：启用 check-layout 的 agents.json 一致性检查。
- Inputs: T3 的 mock 和适配器；本机已登录的 Claude、Codex，以及 OpenCode、Pi 的模型凭据。
- Outputs: probe 工具及其锁文件；定稿的注册表；`docs/agents.md` 和 `docs/agents.json`。probe 的原始输出保存在会话临时目录，不进仓库。
- Side effects:
  - 用用户的本机登录调用真实模型，产生少量费用；
  - 写入临时工作区和 `/tmp/snw-probe-outside.txt`，结束后删除；
  - 执行器可能在自己的目录里留下会话记录，例如 `~/.claude/projects/`、`~/.codex/sessions/`；
  - uv 下载脚本依赖。
- Required authorization: 当前用户意图要明确允许三件事：用本机账号运行真实执行器、承担少量费用、在临时目录写测试文件。
- Authorization provenance: not-granted-by-plan
- Preconditions: T3 已完成；各执行器已登录。没登录的执行器在文档中标为「未验证：未登录」，`modes` 留空，不影响其他执行器。
- Recovery/readback:
  - 单个执行器出错，不影响其他执行器。
  - 回读：
    - 再次运行 `make probe AGENT=<id>`，能得到相同的能力输出；
    - 查看 `git diff apps/conf/agents.yaml`；
    - 逐项复核文档里的每一条结论，都有 probe 输出作为依据；
    - 运行 `make check`，其中包含 agents.json 检查。
- Completion evidence: 满足以下全部条件。
  - 注册表里每个执行器的条目都有实测依据，或者标明了未验证的原因；
  - 文档写明了 Opus 5.5 的取值；
  - `/tmp/snw-probe-outside.txt` 已删除；
  - `make check` 通过，并且 agents.json 检查没有跳过。
- Acceptance: AC11
- Verification: V11
- Risks: 适配器的行为可能和预期不一样，比如不经审批就直接写文件。对策：不开放对应档位，并在文档里写明。如果 Claude 连 read-only 都无法开放，就会影响 AC12，这时按 Plan correction 处理。
- Parallelizable: after T3, can run in parallel with T4, T6 and T7

### T6: 服务层基础（Go）

- Objective: 服务能在前台和后台运行，具备以下能力：
  - 配置、数据目录、存储、事件、进程监管、工作区；
  - HTTP 基础接口、认证和安全中间件、OpenAPI 导出；
  - §11 中除会话以外的全部子命令，包括启动交互层（launch）。
- Depends on: T2
- Affected components: `apps/internal/{app,config,apitypes,httpapi,supervisor,workspace,events,store,webui,daemon,launch,testutil}`、`apps/cmd/sn-workbench`、`apps/api/openapi.yaml`、`apps/go.mod`、`apps/go.sum`、`clients/api-client/src/schema.d.ts`（由 make gen 生成）。
- Changes:
  - **config**：按 §4 实现配置和数据目录，包括 token、endpoint.json、pid 文件、socket 路径和日志轮转。
  - **store**：按 §7 实现迁移、各表的存取、写入串行化、事件批量写入。
  - **events**：实现发布订阅，并按 §8 的顺序实现补发和去重。
  - **supervisor**：按 §10 实现进程组、环境变量白名单（来自 `agent_env.allow`）、stderr 日志、终止顺序和残留清理。
  - **workspace**：实现允许根目录、解析符号链接后判断路径归属、目录浏览。`is_git` 指目录下是否有 `.git`。
  - **httpapi**：
    - 实现 §8 的全部中间件；
    - 实现 `/api/health`、`/api/config`、`/api/fs/dirs`、`/api/openapi.json`、`/api/auth/code`、`/auth` 和静态网页。
  - **webui**：没有 `webembed` 标签时，返回「网页未构建」提示页。
  - **子命令**：按 §11 实现 daemon（serve、start、stop、restart、status、logs、open、doctor、openapi、version）和 launch（tui、run、acp）。
  - **testutil**：仓库根目录定位、临时数据目录、进程内服务。
  - 运行 `make gen`，生成 `apps/api/openapi.yaml` 和 `schema.d.ts`，从此 drift 检查开始生效。
  - **单元测试**：
    - 配置：合并、校验、拒绝非 loopback 地址、socket 路径长度；
    - workspace：符号链接逃逸、根目录之外的路径；
    - supervisor：
      - 用 `sh -c` 夹具验证环境变量白名单；
      - 验证进程组终止；
      - PID 复用时不误杀；
    - store：迁移和 seq；
    - 事件：补发不丢不重；
    - 中间件：401、403、415、413；
    - daemon：在临时数据目录里跑一遍 start、status、stop、`open --print-url` 的冒烟测试；
    - launch：
      - 在临时 root 下放桩 `clients/terminal/dist/main.js` 和 `clients/editor/dist/main.js`，桩程序把收到的参数和 `SN_WORKBENCH_HOME` 写到 stderr；
      - 断言参数原样传递、环境变量设置正确；
      - 断言 launch 自己没有往 stdout 写任何字节；
      - 断言 main.js 缺失时以 2 退出。
- Inputs: §3、§4、§7、§8、§10、§11。
- Outputs: 上述代码和测试；`apps/api/openapi.yaml`；`schema.d.ts`。
- Side effects: 下载 Go 依赖；测试只用临时目录。
- Required authorization: 当前用户意图覆盖在 `apps/**` 内实现服务层，并下载 Go 依赖。
- Authorization provenance: not-granted-by-plan
- Preconditions: T2 已完成。
- Recovery/readback:
  - 改动都在 apps/ 内，可以用 git 回退。
  - 回读：运行 `make check`；在临时数据目录里手动跑一遍 start、status、stop。
- Completion evidence: 满足以下全部条件。
  - `go test -race ./...` 通过；
  - drift 检查已经执行并通过；
  - 用临时数据目录 start 后，`curl --unix-socket <sock> http://local/api/health` 返回 ok；
  - stop 后，socket、pid、endpoint.json 都被删除。
- Acceptance: AC2, AC3, AC6
- Verification: V2, V3, V6
- Parallelizable: after T2, can run in parallel with T3, T4 and T5

### T7: 服务层：会话与 ACP（Go）

- Objective: 会话、轮次、审批的完整流程打通，执行器分别用 TS mock 和 Python example；API 契约按 §8 完整实现。
- Depends on: T3, T4, T6
- Affected components: `apps/internal/{acpclient,agents,policy,session,apitypes,httpapi,testutil}`、`apps/api/openapi.yaml`、`clients/api-client/src/schema.d.ts`、`apps/go.mod`（加入 coder/acp-go-sdk v0.20.0）。
- Changes:
  - **acpclient**：按 §10 实现以下功能：
    - 握手、配置应用、prompt；
    - update 映射、50 毫秒片段合并；
    - 审批转发、fs 读写；
    - 取消；
    - resume 和 load（load 回放的内容不写库）；
    - 关闭、能力探测。
  - **agents**：
    - 按 §5 和 D12 实现注册表加载和命令解析、可用性检查、探测缓存；
    - 实现 `GET /api/agents` 和 `POST /api/agents/{id}/probe`。
  - **policy**：实现 §9 的决策函数和 fs 规则。
  - **session**：实现 §6 的状态机、全局并发、每个会话的串行队列、取消、空闲回收、在线进程上限、重启恢复，以及 PATCH 的处理规则。
  - **httpapi**：补齐 §8 的全部会话接口，包括 wait、stream 和 SSE。
  - **testutil**：加入 §5 的测试注册表。
  - 运行 `make gen`。
  - **mock 集成测试**，每一项单独一个用例：
    - 用 wait、stream=1、异步三种方式创建会话；
    - 追问时复用同一个 ACP 会话；
    - 两个轮次排队后串行执行；
    - 取消运行中的轮次（slow 场景），以及取消排队中的轮次；
    - crash 场景之后用 resume 续接；
    - 关掉 resume 后走 load，并断言事件数量没有增加；
    - resume 和 load 都关掉时返回 409；
    - ask 下的 edit-in：分别测允许（文件被写入）、拒绝、超时（把 approval_timeout 设为 1 秒）；
    - 四档权限 × 各个场景的决策表；`fs-direct` 在 read-only 下被拒；
    - mode_not_supported、full-access 未开启、invalid_option_value；
    - burst 场景的片段被合并，拼接后的文本完整；
    - env 场景只看到白名单内的变量名；
    - session/new 的 mcpServers 为空；
    - 空闲回收后续接；
    - SSE 用 Last-Event-ID 续传，不丢不重；
    - 用临时数据目录模拟重启恢复。
  - **Python example 集成测试**：
    - echo；
    - ask 下 edit-in 的允许和拒绝；
    - slow 的取消；
    - 会话变成 detached 后追问，返回 409 `resume_unsupported`。
- Inputs: T3 的 mock dist；T4 的 example；§5 到 §10。
- Outputs: 上述代码和测试；更新后的 openapi.yaml 和 schema.d.ts。
- Side effects: 下载 Go 依赖；测试只用临时目录、mock 和 example。
- Required authorization: 同 T6。
- Authorization provenance: not-granted-by-plan
- Preconditions: T3、T4、T6 都已完成；`make build-agents` 成功；`agents/python/.venv/bin/snw-example-agent` 存在。
- Recovery/readback:
  - 用 git 回退 apps/ 内的改动。
  - 回读：运行 `make check`；查看 `cd apps && go test -race -run 'Session|Policy|ACP' ./internal/...` 的输出。
- Completion evidence: 上面列出的集成测试全部通过；`make check` 通过，包括 drift 检查。
- Acceptance: AC4, AC5, AC6, AC7
- Verification: V4, V5, V6, V7
- Parallelizable: no

### T8: 交互层：api-client 和网页

- Objective: 完成以下两部分，并能用一次性登录码登录：
  - `@snw/api-client`：给三个界面共用；
  - 嵌入可执行文件的网页：覆盖 §12 的全部页面和交互。
- Depends on: T7
- Affected components: `clients/api-client/**`、`clients/web/**`、`clients/package.json`、`clients/package-lock.json`。
- Changes:
  - 按 §12 实现 api-client 的三个入口（`.`、`./node`、`./testing`）和对应的测试。
  - 网页：
    - 按 D11 锁定依赖版本；
    - 用锁定版本的 `shadcn@4.24.1` 生成所需组件；
    - 按 §12 实现路由、页面、时间线、审批卡片、新建表单（含复制 curl）、执行器页、设置页、未登录提示页；
    - 配置 Vite 的生产构建和开发代理；
    - 写 Vitest 组件测试和 Playwright 冒烟测试。
  - 本机没有 Chrome 时，运行 `npx playwright install chromium`，并把 `channel` 改为默认值。
- Inputs: §8、§12；T7 的 openapi.yaml 和 schema.d.ts。
- Outputs: 两个包的源码和测试；嵌入了网页的 `bin/sn-workbench`。
- Side effects: 安装 npm 依赖；可能下载 Playwright 浏览器；截图写到系统临时目录。
- Required authorization: 当前用户意图覆盖实现网页、安装前端依赖，必要时下载 Playwright 浏览器。
- Authorization provenance: not-granted-by-plan
- Preconditions: T7 已完成，API 已经稳定。
- Recovery/readback:
  - 用 git 回退 clients/ 内的改动。
  - 回读：
    - 运行 `make build`；
    - 用临时数据目录运行 `bin/sn-workbench serve`，在浏览器打开 `open --print-url` 输出的网址，能看到首页；
    - 运行 `make e2e-web`。
- Completion evidence: 满足以下全部条件。
  - typecheck 和 Vitest 都通过；
  - `make e2e-web` 通过，并留有截图；
  - `make check` 通过。
- Acceptance: AC8
- Verification: V8
- Parallelizable: no

### T9: 交互层：终端（TUI 和 run）

- Objective: 用户可以用 `sn-workbench run` 和 `sn-workbench tui` 完成任务。
- Depends on: T8
- Affected components: `clients/terminal/**`、`clients/package-lock.json`。
- Changes:
  - 按 §12 实现 run（输出、审批交互、退出码、`--json`、`--tcp`）和 TUI；
  - 写单元测试（假的 api-client）和 e2e 测试（`test:e2e`，经由 launch 启动）。
- Inputs: §11、§12；T8 的 api-client。
- Outputs: 上述代码和测试。
- Side effects: 安装 npm 依赖；测试只用临时目录和 mock。
- Required authorization: 当前用户意图覆盖实现终端程序，并安装它的 npm 依赖。
- Authorization provenance: not-granted-by-plan
- Preconditions: T8 已完成；`make build` 成功。
- Recovery/readback:
  - 用 git 回退。
  - 回读：
    - 在 clients 运行 `npm test -w @snw/terminal` 和 `npm run test:e2e -w @snw/terminal`；
    - 用临时服务手动运行一次 `bin/sn-workbench --data-dir <临时目录> run --agent mock "scenario:echo"`。
- Completion evidence: 满足以下全部条件。
  - 单元测试和 e2e 测试都通过；
  - 四种退出码都有用例覆盖；
  - `make check` 通过。
- Acceptance: AC9
- Verification: V9
- Parallelizable: after T8, can run in parallel with T10

### T10: 交互层：编辑器 ACP 桥

- Objective: 对任何 ACP 客户端来说，`sn-workbench acp --agent <id>` 都是一个合规的 agent，并且所有状态都经过服务层。
- Depends on: T8
- Affected components: `clients/editor/**`、`clients/package-lock.json`。
- Changes: 按 §12 的映射表实现桥；写单元测试和 e2e 测试。
- Inputs: §12；T8 的 api-client。
- Outputs: 上述代码和测试。
- Side effects: 安装 npm 依赖；测试只用临时目录。
- Required authorization: 当前用户意图覆盖实现编辑器桥，并安装它的 npm 依赖。
- Authorization provenance: not-granted-by-plan
- Preconditions: T8 已完成；`make build` 成功。
- Recovery/readback:
  - 用 git 回退。
  - 回读：在 clients 运行 `npm test -w @snw/editor` 和 `npm run test:e2e -w @snw/editor`。
- Completion evidence: 满足以下全部条件。
  - 测试通过；
  - e2e 断言 stdout 里没有任何不是 JSON-RPC 的字节；
  - `make check` 通过。
- Acceptance: AC10
- Verification: V10
- Parallelizable: after T8, can run in parallel with T9

### T11: 端到端验收

- Objective: 用真实的可执行文件完成全部验收，包括用户示例。
- Depends on: T5, T8, T9, T10
- Affected components: `apps/e2e/**`、`scripts/user-example.sh`、`clients/web/e2e/user-example.spec.ts`。
- Changes:
  - **Go e2e 包**（`apps/e2e`，构建标签 e2e）：所有用例都使用临时数据目录、测试注册表和构建好的可执行文件。覆盖以下几类：
    - **生命周期**：
      - start、status、stop；
      - 检查 socket、token、数据目录的权限；
      - TCP 只监听 127.0.0.1；
      - 运行前后 `git status --short` 一致。
    - **只碰 `~/.sn/workbench`**：把 `HOME` 设为一个空的临时目录，不指定 `--data-dir` 启动服务并完成一轮任务。之后 `$HOME/.sn` 下只有 `workbench/`。
    - **curl 流程**：分别走 Unix socket 和 TCP，测试 wait、stream、异步、追问、取消、审批。
    - **Python 执行器**：通过 HTTP 用 pyexample 完成 echo 和 edit-in。
    - **安全**：
      - 错误的 token、Host、Origin、Content-Type、请求大小；
      - 在数据库、日志和测试记录的网址里，都找不到 token 字符串。
    - **重启恢复**：运行中用 SIGKILL 杀掉服务，再重新启动。检查：
      - 状态是否正确；
      - 执行器的进程组是否被清理；
      - 另起的一个无关 sleep 进程是否仍然存活。
    - **编辑器桥**：用 coder/acp-go-sdk 作为独立实现的客户端，驱动 `bin/sn-workbench acp --agent mock`，走一遍 initialize、new、prompt、审批、cancel，最后用 API 确认会话存在。
    - **真实执行器**（`-run Real`，需要 `SNW_E2E_REAL=1`）：每个可用的执行器，在它开放的最严档位下、在临时工作区里执行「用一句话说明这个目录里有什么」，使用便宜的模型。
  - **运行**：`make e2e` 同时运行 Go e2e，以及 terminal、editor 的 `test:e2e`；`make e2e-web` 运行网页冒烟；`make e2e-real` 运行真实执行器测试。
  - **用户示例**：在真实数据目录 `~/.sn/workbench` 中执行，先用 `make start` 启动服务。
    - `scripts/user-example.sh`：用 curl 发送下面的请求，要求返回 succeeded，并且 result_text 非空。model 取 T5 记录的 Opus 5.5 取值，通过参数传给脚本。

      ```sh
      curl -sS --unix-socket ~/.sn/workbench/workbench.sock -X POST 'http://local/api/sessions?wait=15m' \
        -H 'Content-Type: application/json' \
        -d '{"agent":"claude","workspace":"/Users/yang/sinan/sn-workbench","model":"<T5 记录的 Opus 5.5 取值>","mode":"read-only","prompt":"看看当前项目实现了什么"}'
      ```
    - **网页**：`user-example.spec.ts` 先通过 `bin/sn-workbench open --print-url` 登录真实服务，再填写同样的表单并提交，等它完成（最多 15 分钟），断言结果非空，并保存截图。
    - **历史**：`GET /api/sessions?agent=claude` 能列出这两个会话。
- Inputs: T5、T8、T9、T10 的产物。
- Outputs: e2e 测试代码；用户示例的脚本和测试；验收记录，包括命令输出、截图路径（系统临时目录）、两次用户示例的会话 id。
- Side effects:
  - 运行真实执行器会产生费用。用户示例用的是 Opus，按原型实测约 0.4 美元一次，共两次。
  - 创建 `~/.sn/workbench`。
  - 后台服务保持运行。
- Required authorization: 当前用户意图要明确允许四件事：运行真实执行器、承担费用、在用户目录创建 `~/.sn/workbench`、让服务在后台保持运行。
- Authorization provenance: not-granted-by-plan
- Preconditions: 依赖的任务全部完成；Claude 已经登录；8790 端口空闲。
- Recovery/readback:
  - 用例失败时，带着输出回到对应的任务修复。
  - 用户示例失败时，先看会话的 stderr 日志：`~/.sn/workbench/logs/sessions/<会话ID>.stderr.log`。
  - 回读：`curl --unix-socket ~/.sn/workbench/workbench.sock http://local/api/sessions/<会话ID>`。
- Completion evidence: 满足以下全部条件。
  - `make e2e` 和 `make e2e-web` 都以 0 退出；
  - `make e2e-real` 的结果已经记录；
  - 两次用户示例都是 succeeded，并且都在历史里；
  - `make check` 通过。
- Acceptance: AC3, AC4, AC5, AC6, AC7, AC8, AC9, AC10, AC11, AC12, AC13
- Verification: V3, V4, V5, V6, V7, V8, V9, V10, V11, V12, V13
- Parallelizable: no

### T12: 文档定稿

- Objective: 文档和实际实现一致，新用户只看文档就能安装、启动、使用和排错。
- Depends on: T11
- Affected components: `README.md`、`AGENTS.md`、`docs/README.md`、`docs/architecture.md`、`docs/agents.md`、`docs/agents.json`、`agents/README.md`、`docs/plans/three-layer-rebuild.md`。
- Changes:
  - **README**：写全以下内容：
    - 环境要求、安装（`make setup`、`make build`）；
    - 启动和停止、`open`；
    - curl 示例（socket 和 TCP）；
    - run、tui；
    - 编辑器配置示例：Zed 的 agent_servers 里，命令填 `bin/sn-workbench` 的绝对路径，参数填 `acp --agent claude`；
    - 配置项和数据目录；
    - 权限档；
    - 常见问题：未登录、TLS、端口被占用、socket 路径过长、构建产物过期、`root_dir`。
  - **architecture.md**：改成和实际实现一致，标出与本计划的差异（如果有）。
  - **AGENTS.md**：核对命令和规则，与实际一致。
  - **执行计划**：在 `docs/plans/three-layer-rebuild.md` 末尾追加「执行结果」一节，写明每个任务的完成情况、偏差，以及对应的 Plan correction。
- Inputs: T11 的验收记录。
- Outputs: 上述文档。
- Side effects: 只修改本地文件；按授权本地提交。
- Required authorization: 当前用户意图覆盖修改这些文档，并在本地提交。
- Authorization provenance: not-granted-by-plan
- Preconditions: T11 已完成。
- Recovery/readback:
  - 用 git 回退。
  - 回读：照着 README 的命令逐条执行，都能成功；`make check` 通过。
- Completion evidence: 文档 diff 已经复核；README 里的命令都实际跑过；`make check` 通过。
- Acceptance: AC14
- Verification: V14
- Parallelizable: after T11, can run in parallel with T13 and T14

### T13: 退役 sn-agent-console 原型（需人工确认）

- Objective: 在用户明确确认后，停止原型服务，并按用户的选择处理原型目录。
- Depends on: T11
- Affected components: 仓库外的 `/Users/yang/sinan/sn-agent-console`，以及在 127.0.0.1:8787 上运行的原型进程。
- Changes:
  - **暂停**：执行前先问用户，原型目录要归档、删除还是保留，然后等用户明确回答。没有明确回答就不进行任何操作。
  - **停止进程**：
    1. 用 `lsof -nP -iTCP:8787 -sTCP:LISTEN` 找到 PID；
    2. 确认它就是原型：
       - `ps -o command= -p <pid>` 显示的命令是 `./bin/sn-agent-console -config config.json`；
       - `lsof -p <pid> -a -d cwd` 显示的工作目录是 `/Users/yang/sinan/sn-agent-console`；
    3. 发 SIGTERM，最多等 10 秒，再确认 8787 端口已经释放。
  - **按用户的选择处理目录**：
    - 归档：运行 `tar czf ~/sn-agent-console-prototype-<日期>.tgz -C /Users/yang/sinan sn-agent-console`，确认压缩包能列出内容后，再删除原目录；
    - 删除：直接删除；
    - 保留：不动。
- Inputs: 用户对原型目录的选择。
- Outputs: 退役记录，包括 PID、确认过的命令和工作目录、端口状态、用户的选择、压缩包路径或删除结果。
- Side effects: 停止一个由用户启动的进程；可能删除仓库外的目录，这是不可逆操作。
- Required authorization: 用户必须对两件事分别明确确认：
  - 停止 8787 上的原型进程；
  - 对 `/Users/yang/sinan/sn-agent-console` 采取的具体操作：归档后删除、直接删除或保留。

  计划本身和通用的「继续」都不算确认。
- Authorization provenance: not-granted-by-plan
- Preconditions: T11 已完成，新服务已经验收通过；用户已经明确确认；确认过要停的 PID 确实是原型进程。
- Recovery/readback:
  - 停止进程后如果需要恢复，在原型目录运行 `./bin/sn-agent-console -config config.json`。
  - 选择归档时先归档再删除；删除后可以从压缩包恢复。
  - 回读：`lsof -nP -iTCP:8787 -sTCP:LISTEN` 没有输出；用 `/bin/ls` 检查目录或压缩包。
- Completion evidence: 满足以下全部条件。
  - 退役记录完整；
  - 8787 端口已释放；
  - 目录状态和用户的选择一致；
  - 没有其他进程受到影响。
- Acceptance: AC15
- Verification: V15
- Risks: 可能误停其他占用 8787 的进程。对策：同时比对命令和工作目录，任何一项不一致就停下。
- Parallelizable: after T11, can run in parallel with T12 and T14

### T14: 清理本机遗留数据（需人工确认）

- Objective: 在用户逐项明确确认后，处理旧平台留在本机的被忽略数据。全部清理完后，删除 `.gitignore` 里的「旧平台的本机遗留数据」一节。
- Depends on: T11
- Affected components:
  - 仓库内被忽略的路径：`.env`、`.venv/`、`.cache/`、`.ruff_cache/`、`.playwright-cli/`、`archives/`、`configs/local/`、`outputs/`、`runs/`、`ui/dist/`、`ui/node_modules/`，以及清空后留下的空目录 `configs/`、`ui/`；
  - `~/.config/sn-workbench/`（存在时）；
  - `.gitignore`。

  不碰新结构里的 `agents/python/.venv`、各处的 node_modules 和构建产物。
- Changes:
  - **暂停**：
    - 重新运行 `git ls-files --others --ignored --exclude-standard --directory`，再用 `du -sh` 得到最新清单和大小；
    - 排除新结构自己的产物；
    - 逐项问用户：归档、删除还是保留。

    建议：把 `.env`、`configs/local/`、`outputs/`、`runs/` 归档到 `~/sn-workbench-legacy-<日期>.tgz`（权限 0600），其余删除。没有明确回答的项不做任何操作。
  - **`.env`**：里面有密钥，任何时候都不显示它的内容；归档文件的权限设为 0600。
  - **执行**：按用户的选择执行。需要归档的，先用 `tar tzf` 确认压缩包能列出内容，再删除原件。
  - **收尾**：如果遗留项全部已经处理（归档或删除）：
    - 删除 `.gitignore` 的旧数据一节，`.env` 相关的规则保留；
    - 运行 `make check`；
    - 按授权本地提交。
- Inputs: T1 的遗留数据清单；用户的逐项选择。
- Outputs: 清理记录，包括每一项的选择和结果，以及归档文件的路径和权限。
- Side effects: 不可逆地删除本机数据（归档可以降低风险）；可能有一次本地提交。
- Required authorization: 用户必须对每一项分别明确确认处理方式。计划本身和通用的「继续」都不算确认。
- Authorization provenance: not-granted-by-plan
- Preconditions: T11 已完成；`docs/` 里已经有 T2 复制过去的两份文档。
- Recovery/readback:
  - 归档过的项可以从压缩包恢复；没有归档就删除的项无法恢复，这正是需要逐项确认的原因。
  - 回读：用 `git status --short --ignored` 确认只剩新结构的产物和用户选择保留的项；用 `stat` 检查归档文件的权限。
- Completion evidence: 满足以下全部条件。
  - 清理记录完整；
  - 磁盘状态和用户的每一项选择一致；
  - 如果改了 `.gitignore`，`make check` 通过。
- Acceptance: AC16
- Verification: V16
- Risks: 误删 `.env` 或仍有用的数据。对策：逐项确认，默认先归档。
- Parallelizable: after T11, can run in parallel with T12 and T13

## Dependencies

```text
T1 ─ T2 ─┬─ T3 ─┬─ T5 ──────────────────────────────┐
         │      └─────────┐                         │
         ├─ T4 ───────────┤                         │
         └─ T6 ───────────┴─ T7 ─ T8 ─┬─ T9 ────────┤
                                      └─ T10 ───────┴─ T11 ─┬─ T12
                                                            ├─ T13（需人工确认）
                                                            └─ T14（需人工确认）
```

- T7 依赖 T3、T4、T6；T11 依赖 T5、T8、T9、T10。
- 检查点：到达后先回读，确认无误再继续。

  | 检查点 | 原因和要做的事 |
  |---|---|
  | T2 结束 | 一次性删除了大量文件，回读提交内容和根目录白名单 |
  | T5 结束 | 涉及真实执行器和费用，回读注册表和 agents.json |
  | T11 的用户示例之前 | 需要 Claude 已经登录，并且有费用授权 |
  | T13、T14 之前 | 等待用户的人工确认 |

## Acceptance Criteria

- AC1: 仓库已经按新结构重建。
  - 已跟踪的根目录条目，恰好是 §14 的白名单；
  - §15 的删除清单里的路径都已移除；
  - 仓库里不再有 `.bin/`；
  - `CLAUDE.md` 链接到 `AGENTS.md`；
  - `AGENTS.md`、`README.md`、`Makefile`、`.gitignore` 已按 §14 和 §3 重写；
  - `docs/architecture.md` 和 `docs/plans/three-layer-rebuild.md` 存在；
  - 这些改动是一次本地提交；执行授权不含提交时，是暂存区里的同等改动。
- AC2: 删除所有可重建的产物后，`make setup && make build && make check` 以 0 退出。
  - 可重建的产物包括：三处 node_modules、`clients/openapi-gen/node_modules`、`agents/python/.venv`、`bin/`、所有 `dist/`、`apps/internal/webui/dist`。
  - check 的摘要必须列出以下步骤都已执行，并且 `skipped: none`：build-agents、gofmt、go-vet、go-test、ts-agents、ts-clients、py-lint、py-types、py-test、scripts-lint、drift、layout（含 agents.json 检查）。
- AC3: `make start` 能把服务启动到后台，`status` 显示正在运行。
  - 权限：数据目录 0700，Unix socket 0600，token 文件 0600；
  - TCP 只监听 127.0.0.1:8790；
  - `stop` 能干净退出，socket、pid、endpoint.json 都被删除；
  - 全程不往仓库里写任何文件；
  - 在临时 `HOME` 下，`$HOME/.sn` 里只会出现 `workbench/`。
- AC4: 会话流程符合 §6、§8、§10 的规定。用 TS mock 测试：
  - curl 用 `?wait`、`?stream=1`、异步三种方式创建会话；
  - 追问、串行排队；
  - 取消运行中的轮次和排队中的轮次；
  - SSE 用 `Last-Event-ID` 续传；
  - 执行器崩溃后续接：分别走 resume、走 load，以及两者都不支持时返回 409；
  - 空闲回收后续接。

  Python example 通过服务层完成 echo、审批和取消。
- AC5: §9 的四档 × 工具类型决策表全部生效。
  - ask 下的审批允许、拒绝、超时都能用；
  - 代替用户审批时只用 allow_once 或 reject_once；
  - fs 读写会拒绝越界路径、符号链接逃逸，以及 read-only 下的写入；
  - `full-access` 未开启时不可选；未知类型的请求一律拒绝。
- AC6: 安全检查全部通过。
  - TCP 请求缺少 token 或带错 token 时返回 401；
  - 非 loopback 的 Host 被拒绝；
  - 跨源的写请求被拒绝；
  - 不是 JSON 的写请求返回 415，超过大小限制的请求返回 413；
  - 执行器只收到白名单内的环境变量；
  - `session/new` 的 `mcpServers` 始终为空；
  - token 不出现在任何网址、日志或数据库里。
- AC7: 服务被强行杀掉再启动以后：
  - 运行中的轮次变为 interrupted，待审批项变为 expired；
  - 排队中的轮次继续执行；
  - 残留的执行器进程被清理，不会误杀无关进程；
  - 历史记录完整，可以查询。
- AC8: 带 `webembed` 构建的可执行文件提供完整网页。
  - 可以用一次性登录码登录；
  - 以下功能都能用：新建会话（工作区浏览、执行器、模型、推理强度、权限档）、实时过程、审批卡片、追问、取消、执行器页、复制 curl；
  - Playwright 冒烟（mock 执行器）通过。
- AC9: `sn-workbench run` 和 `sn-workbench tui` 符合 §12 的规定。
  - run 的输出和退出码符合规定，包括 0、1、3、130，以及 `--json` 的逐行事件；
  - TUI 能列出、查看、新建、审批、取消、追问。
- AC10: 对 ACP 客户端来说，`sn-workbench acp --agent <id>` 是一个合规的 agent。
  - initialize、session/new、session/prompt（流式 update）、审批转发、cancel、set_config_option、load、list 都经过服务层完成；
  - stdout 只有 JSON-RPC；
  - 这些会话在 API 和网页上都能看到；
  - 官方 TS SDK 和 Go SDK 两种客户端都能驱动它。
- AC11: 注册表和执行器文档已按实测定稿。
  - `apps/conf/agents.yaml`、`docs/agents.md`、`docs/agents.json` 已按实测定稿，并通过 check-layout 的一致性检查；
  - 每个可用的执行器，都在它开放的最严档位下完成了一次真实冒烟；
  - 不可用的执行器，在 `GET /api/agents` 中给出原因和安装提示；
  - `isolation` 如实标注。
- AC12: 用户示例完成：Claude 使用 Opus 5.5 模型，在 `/Users/yang/sinan/sn-workbench` 以 `read-only` 执行「看看当前项目实现了什么」。
  - curl 和网页各完成一次，状态都是 succeeded，结果都不为空；
  - 两个会话都出现在历史里。
- AC13: 没有外部依赖和版本门禁，层间边界成立。
  - check-layout 通过：根目录白名单、目录语言、层间引用、禁止的引用；
  - `github.com/coder/acp-go-sdk` 只出现在 `apps/internal/acpclient/` 和 `apps/e2e/`；
  - 人工复核没有版本相等判断；
  - 仓库里不再有 `.bin/` 和 `rules/`。
- AC14: 以下文档已经和实际实现一致：`README.md`、`AGENTS.md`、`docs/README.md`、`docs/architecture.md`、`docs/agents.md`、`docs/agents.json`、`agents/README.md`。README 里的命令都实际跑过；执行计划已追加执行结果。
- AC15: 用户明确确认后完成原型退役。
  - 8787 上的原型进程已停止，端口已释放；
  - 原型目录已按用户的选择归档、删除或保留；
  - 没有误停其他进程。
- AC16: 用户逐项明确确认后完成本机遗留数据的处理。
  - 每一项都按用户的选择归档、删除或保留；
  - `.env` 的内容从未被显示，归档文件的权限是 0600；
  - 遗留项全部处理完时，`.gitignore` 的旧数据一节已删除，并且 `make check` 通过。

## Verification Strategy

- V1 (AC1): 依次运行以下命令，结果都符合预期：
  - `git ls-files | cut -d/ -f1 | sort -u`，和 §14 的白名单逐项比对；
  - `git ls-files .bin`，没有输出；
  - `readlink CLAUDE.md`，输出 `AGENTS.md`；
  - `git log -1 --stat`，回读 T2 的提交；
  - `git show --stat HEAD -- AGENTS.md Makefile .gitignore`，确认和 §14、§3 一致。
- V2 (AC2):
  1. 删除 AC2 列出的全部可重建产物；
  2. 运行 `make setup && make build && make check`；
  3. 确认退出码为 0，stderr 的 `check steps:` 列出了全部步骤，并且是 `skipped: none`。
- V3 (AC3): 三部分。
  - e2e 的生命周期用例，以及临时 `HOME` 用例。
  - 真实环境下的回读：
    - `stat -f '%Lp %N' ~/.sn/workbench ~/.sn/workbench/workbench.sock ~/.sn/workbench/token`（Linux 用 `stat -c '%a %n'`）；
    - `lsof -nP -iTCP:8790 -sTCP:LISTEN`。
  - 对比服务运行前后的 `git status --short`，必须一致。
- V4 (AC4): T7 的 mock 和 example 集成测试，加上 e2e 的 curl 流程用例（Unix socket 和 TCP 各一遍）和 Python 执行器用例。
- V5 (AC5): `apps/internal/policy` 的表驱动单元测试，覆盖全部 kind × 档位 × 路径情况；加上 T7 的审批和 fs 边界集成测试。
- V6 (AC6): 三部分。
  - e2e 的安全用例；
  - mock 的 env 场景断言；
  - 用 `rg` 在临时数据目录的数据库导出、日志，以及测试记录的网址里查找 token 字符串，必须查不到。
- V7 (AC7): e2e 的重启恢复用例，包括 SIGKILL、状态断言、进程组清理，以及无关进程仍然存活。
- V8 (AC8): Vitest 组件测试；`make e2e-web` 的 Playwright 冒烟，截图保存在系统临时目录。
- V9 (AC9): 在 clients 运行 `npm test -w @snw/terminal` 和 `npm run test:e2e -w @snw/terminal`，覆盖四种退出码、`--json` 和 TUI 的交互。
- V10 (AC10): 两部分。
  - 在 clients 运行 `npm run test:e2e -w @snw/editor`，客户端是官方 TS SDK；
  - Go e2e 的编辑器桥用例，客户端是 coder/acp-go-sdk，最后用 API 确认会话存在。
- V11 (AC11): 三部分。
  - 逐条核对 probe 的原始输出和 `docs/agents.md`、`docs/agents.json` 的结论；
  - `make e2e-real` 的结果；
  - `make check` 的 layout 步骤包含 agents.json 检查且通过；用 curl 请求 `GET /api/agents` 回读。
- V12 (AC12): 三部分。
  - 运行 `scripts/user-example.sh`，确认响应的 `turn.status` 为 `succeeded`，`result_text` 非空；
  - 运行 `SNW_E2E_USER=1` 的 Playwright 用户示例，断言成功并保存截图；
  - 请求 `GET /api/sessions?agent=claude`，确认两个会话都在。
- V13 (AC13): 依次运行：
  - `make check` 的 layout 步骤，以及 `uv run --locked --script scripts/check-layout.py --self-test`；
  - `rg -n "coder/acp-go-sdk" apps --glob '*.go'`，结果只在 `apps/internal/acpclient/` 和 `apps/e2e/` 里；
  - `rg -n -i "version" apps/internal apps/cmd clients/*/src agents/typescript/*/src agents/python/*/src`，人工复核没有版本相等判断；
  - `git ls-files .bin rules`，没有输出。
- V14 (AC14): 照着 README 的命令逐条执行，并记录结果；`make check` 通过；人工复核 architecture.md 和实际实现的差异说明，以及执行计划里追加的执行结果。
- V15 (AC15): 保存以下证据：
  - 退役前后 `lsof -nP -iTCP:8787 -sTCP:LISTEN` 的输出；
  - `ps` 和 `lsof -p <pid> -a -d cwd` 的确认输出；
  - 原型目录或压缩包的 `/bin/ls` 结果；
  - 用户确认的原话。
- V16 (AC16): 保存以下证据：
  - 清理前后 `git status --short --ignored` 的输出；
  - 每一项的用户选择（原话）和执行结果；
  - 归档文件 `tar tzf` 的条目数，以及 `stat` 显示的权限；
  - `.gitignore` 的 diff；
  - `make check` 的结果。

## Risks

- **删除范围大**。对策：
  - 删除严格按 §15 的清单；
  - 提交前完整回读；
  - 所有改动放在一个提交里，方便 revert；
  - 本机被忽略的数据交给 T14 逐项确认。
- **适配器行为和预期不一致**，包括模式、审批路径、是否把读写交给客户端。对策：T5 先实测；无法可靠约束的档位不开放；在 agents.md 里记录已知限制。
- **coder/acp-go-sdk 是社区维护的**。对策：
  - 生产代码只有 `apps/internal/acpclient` 依赖它；
  - 如果出现无法绕过的缺陷，退路是用官方 ACP schema 自己生成类型和 JSON-RPC 层。这需要按 Plan correction 更新本计划。
- **TypeScript 7 生态有缺口**。对策：
  - openapi-typescript 单独安装；
  - 依赖的类型声明出问题时，依靠 `skipLibCheck`；
  - 如果 shadcn CLI 等工具需要旧的 TS API，就用锁定版本的 `npx` 运行，或者同样单独安装，不把项目降到 TS 5。
- **undici 的 fetch 和 openapi-fetch 传来的 `Request` 对象不兼容**。对策：在自定义 fetch 里转换参数，并由 connect 的测试覆盖。
- **Python 3.15 缺少某些 wheel**。对策：已确认 pydantic-core 有 cp315 的 wheel；万一其他依赖没有，按 §3 改用 3.13。
- **Huma 难以在同一个 POST 接口上同时返回 JSON 和 SSE**。对策：用 StreamResponse 并手动声明响应。还是做不到时，单独注册一个原生 handler，同时保留 OpenAPI 描述，API 契约不变。
- **执行器通过本地 API 给自己提权**。对策：默认档位不允许执行命令和联网；TCP 需要 token。限制：同一用户的进程无法完全隔离，这一点在文档中说明。
- **真实执行器有费用，且需要登录**。对策：实测用便宜的模型；只有用户示例使用 Opus；真实执行器测试由环境变量开关控制。
- **TLS 或企业 CA 导致连接失败**。对策：白名单透传 CA 相关变量；T5 实测时按需在注册表里设置 `NODE_USE_SYSTEM_CA=1`。
- **HOME 路径很长时，socket 路径超过 104 字节**。对策：启动时检查长度并给出明确报错，用 `listen.unix` 改成短路径。
- **片段过多给 SQLite 带来写入压力**。对策：50 毫秒合并、单协程批量写入；用 burst 场景测试。
- **prompt 和执行器输出以明文存储**，可能包含代码或密钥。对策：数据目录权限 0700，不写进仓库；文档中说明这一点。
- **`~/.sn` 和 sn-cli 共用**。对策：只使用 `workbench/` 子目录；用临时 `HOME` 的 e2e 用例证明这一点。另外，sn-cli 的安装或清理流程会不会清空整个 `~/.sn`，规划时没有核实；如果会，sn-workbench 的历史会一起丢失。对策：T12 在 README 里写明这一点，并说明可以用 `SN_WORKBENCH_HOME` 把数据放到别处。
- **旧平台的功能不再可用**。对策：这是用户的决定；需要时从 Git 历史取回。
- **`ls` 别名在非交互 shell 中挂起**。对策：计划和脚本里一律不用 `ls`。

## Assumptions

- A1: 执行环境能访问 npm registry、Go module proxy 和 PyPI。不能访问时，T2、T3、T4、T6 到 T10 会受阻，需要先补齐网络或镜像。
- A2: 本机已登录 Claude 和 Codex。OpenCode 和 Pi 可能没有配置模型凭据，没有配置时标为不可用，不阻塞其他验收（AC11 允许给出不可用的原因）。AC12 必须要 Claude 可用。
- A3: 只支持 macOS 和 Linux。
- A4: 用户接受 T5 和 T11 的真实执行器费用。实测部分很少；用户示例按原型实测估算约 0.4 美元一次，共两次。
- A5: claude-agent-acp 的 model 配置项里包含 Opus 5.5，值可能是 `claude-opus-5-5` 或某个别名，以 T5 的记录为准。如果完全没有 Opus 5.5，按 Plan correction 处理。
- A6: 本机装有 Chrome，Playwright 可以直接使用；没有的话，T8 下载 Playwright 自带的 Chromium。

## Open Questions

以下问题都不阻塞执行，在对应的人工暂停点由用户回答：

- 原型目录在 T13 是归档、删除还是保留？
- 本机遗留数据在 T14 逐项是归档、删除还是保留？

## Handoff

- Review status: PASS
- Start with: 先做 T1，再做 T2。T2 完成后，T3、T4、T6 可以并行；T5 在 T3 之后。
- Fixed decisions: D1, D2, D3, D4, D5, D6, D7, D8, D9, D10, D11, D12, D13, D14, D15, D16, D17, D18, D19
- Remaining assumptions: A1, A2, A3, A4, A5, A6
- Do not redesign: 以下决定执行时不得改变：
  - 五个目录的分工和各自的语言；
  - 旧 Python 平台整体移除，并且在一次提交里完成；
  - ACP 是执行器唯一的接入方式；
  - 服务层用 Huma、SQLite、SSE；
  - 网页嵌入可执行文件；
  - `tui`、`run`、`acp` 由 Go 交给 Node 程序执行；
  - 数据目录是 `~/.sn/workbench`，`~/.sn` 下不碰其他内容；
  - 四档权限和 §9 的决策表；
  - 没有版本门禁，不依赖 sn-cli、sn-code、sn-runtime；
  - 名称、命令和端口 8790；
  - §8 的 API 契约和 §7 的存储结构：只允许增加，不允许修改已有的含义；
  - T13、T14 必须等用户确认。
- Plan correction: 实施中如果发现和本计划冲突的事实，就停止受影响的任务，带着证据回到规划阶段，更新本计划（同时修正架构说明），然后从最早受影响的任务重新开始。这类事实例如：
  - 执行器的能力和假设不符；
  - 依赖不兼容；
  - 工具不支持计划中的用法；
  - 端口被占用；
  - 仓库状态和 T1 的记录不一致。

  执行时不得自行改变上面列出的决定。

## 执行结果

2026-12-23 执行 T1–T12；2026-12-24 用户确认后执行 T13、T14。全部任务已完成，所有提交都在本地，没有 push。

### 各任务

| 任务 | 结果 | 提交 |
|---|---|---|
| T1 环境核对 | 完成。go1.27.3（cgo、-race 可用）、node v26.12.1、npm 11.20.0、uv 0.13.5、Python 3.15；claude 2.1.352、codex-cli 0.179.0、opencode 2.4.1、pi 1.10.0；8790、5679 空闲，8787 被原型占用 | — |
| T2 重建仓库骨架 | 完成。旧 Python 平台在一次提交里整体移除；根目录只剩白名单条目 | `b7ac5d3` |
| T3 执行层 TypeScript | 完成。agent-kit、mock 执行器，三个 ACP 适配器按精确版本安装 | `a0b1399` |
| T4 执行层 Python | 完成。snw-agent-kit、示例执行器 | `ec34a5e` |
| T5 实测执行器 | 完成，带计划修正（见下） | `9634de2`、`c0f92d0` |
| T6 服务层基础 | 完成 | `209a071` |
| T7 会话与 ACP | 完成，带计划修正（见下） | `a44c19c` |
| T8 api-client 和网页 | 完成。Vitest 116 个，Playwright 冒烟通过 | `94458c9` |
| T9 终端 | 完成。单元测试 77 个，端到端 9 个 | `cf83d9b` |
| T10 编辑器桥 | 完成。单元测试 64 个，端到端 12 个，每条消息都按 ACP schema 严格校验 | `537f2a6` |
| T11 端到端验收 | 完成。Go 端到端 8 个测试；用户示例 curl 和网页各一次；真实执行器冒烟。见「验收」 | `5a3ea4e`、`9763b99` |
| T12 文档定稿 | 完成 | `d4edd6d` |
| T13 退役原型 | 完成。停止原型进程，原型目录归档后删除，见「原型退役和本机清理」 | —（都在仓库外） |
| T14 清理本机遗留数据 | 完成。遗留数据按用户的选择归档或删除，`.gitignore` 删除旧数据一节，见「原型退役和本机清理」 | 和本条记录同一个提交 |

T1 时工作区里有并行会话留下的未提交改动（删除 `.bin/commit` 等）。计划要求停下来请用户处理，实际做法是把它原样单独提交为 `bbee6dc`，没有混进 T2。

### 验收

| 验收 | 结果 | 证据 |
|---|---|---|
| AC1 | 通过 | 已跟踪的根目录条目恰好是白名单的 10 项；没有 `.bin/`、`rules/`；`CLAUDE.md` 链接到 `AGENTS.md`；T2 是一次提交（`b7ac5d3`） |
| AC2 | 通过 | 删除全部 node_modules、`agents/python/.venv`、`bin/`、所有 `dist/`、`apps/internal/webui/dist` 后，`make setup && make build && make check` 以 0 退出；check 摘要列出 12 个步骤，`skipped: none` |
| AC3 | 通过 | 用真实数据目录 `make start`：目录 0700，socket、token、数据库 0600，只监听 127.0.0.1:8790；`stop` 后 socket、server.pid、endpoint.json 都删除，`status` 返回 3；仓库里没有多出文件；临时 HOME 下 `$HOME/.sn` 只有 `workbench/`（`TestLifecycle`、`TestHomeIsolation`） |
| AC4 | 通过 | `TestCurlFlows`；session 包的 `TestSessionCreateWait`/`Stream`/`Async`、`TestSessionTurnsRunSerially`、`TestSessionCancelRunning`/`Queued`、`TestSessionSSEResume`、`TestSessionCrashThenResume`、`TestSessionLoadWhenResumeDisabled`、`TestSessionResumeUnsupported`、`TestSessionIdleReclaimThenResume`；Python 示例：`TestPyExample` 和 `TestSessionPyExample*` |
| AC5 | 通过 | `TestPolicyDecideTable`、`TestPolicyWithin`（越界、符号链接逃逸、`..` 段）、`TestPolicyPickOption`、`TestSessionPolicyMatrix`、`TestSessionAskEditInAllow`/`Reject`/`Timeout` |
| AC6 | 通过 | `TestSecurity`：401、非 loopback 的 Host、跨源写请求、415、413、token 不出现在网址、日志、数据库里；`TestSessionEnvWhitelist`、`TestSessionNewSessionEmptyMCPServers` |
| AC7 | 通过 | `TestRestartRecovery`（SIGKILL 后 interrupted、expired、排队的轮次继续、清理进程组且不误杀）、`TestSessionRestartRecovery`、`TestRestartCleansProbeKilledMidway` |
| AC8 | 通过 | Playwright 冒烟（mock 执行器）：登录码、目录浏览器、新建会话、流式过程、审批卡片、追问、取消、切换模型和权限档、执行器页；复制 curl 由组件测试覆盖 |
| AC9 | 通过 | terminal 单元测试 77 个、端到端 9 个：退出码 0、1、2、3、130，`--json` 逐行事件；TUI 的列表、查看、新建、审批、取消、追问 |
| AC10 | 通过 | editor 单元测试 64 个、端到端 12 个（官方 TS SDK 客户端，每条消息按 schema 校验）；`TestEditorBridge`（Go SDK 客户端） |
| AC11 | 通过 | 注册表和执行器文档通过 check-layout 的一致性检查；真实冒烟都在最严档位下成功：claude（haiku，read-only）、codex（gpt-6-luna，medium，read-only）、opencode（免费模型，read-only）、pi（full-access，测试配置里开启）；isolation：claude full，其余三个 partial；四个执行器本机都可用，不可用时的原因和安装提示由 `TestSessionAgentUnavailable` 等测试覆盖 |
| AC12 | 通过 | curl：`ses_TDPYG2ATSFNNCLUEJMKNOQ2BN6`；网页：`ses_NXWSZRTSSQYH7YQHOK6CKTZG7B`（截图在系统临时目录 `snw-e2e-web/user-example/` 下）。两个都是 succeeded、结果非空，都在 `GET /api/sessions?agent=claude` 里；用量更新里的实际模型（`_claude/model`）都是 `claude-opus-5-5`。请求里的模型取值是 `opus`，见 Plan correction 5 |
| AC13 | 通过 | check-layout 0 条违规；`github.com/coder/acp-go-sdk` 只在 `apps/internal/acpclient/` 和 `apps/e2e/`；人工复核没有版本比较，ACP 协议版本只用于说明 |
| AC14 | 通过 | `d4edd6d`；README 命令的运行记录见下 |
| AC15 | 通过 | 用户 2026-12-24 回复「确认 可以执行」。8787 上的进程（PID 62098）的命令和工作目录都和原型一致，SIGTERM 后 1 秒退出，端口已释放；原型目录归档后删除；没有其他进程受影响。记录见下 |
| AC16 | 通过 | 同一条确认。每一项都按确认的方式归档或删除；`.env` 的内容没有显示过，归档文件权限 0600；`git status --short --ignored` 只剩新结构的产物；`.gitignore` 的旧数据一节已删除，`make check` 通过。记录见下 |

### 原型退役和本机清理

2026-12-24 执行。清理建议逐项列出了下面每一个操作和对象，用户的回复是「确认 可以执行」。

**T13 退役原型**

- 退役前，`lsof -nP -iTCP:8787 -sTCP:LISTEN` 显示 PID 62098 在 127.0.0.1:8787 上监听。
- 核对身份：`ps -o command= -p 62098` 是 `./bin/sn-agent-console -config config.json`，`lsof -p 62098 -a -d cwd` 是 `/Users/yang/sinan/sn-agent-console`，都和计划一致；它没有子进程。
- 发 SIGTERM 后 1 秒退出，退出码 0。之后同一条 `lsof` 命令没有输出，也没有别的进程的命令行含 `sn-agent-console`。
- 原型目录先归档为 `~/sn-agent-console-2026-12-23.tgz`，再删除：
  - 按确认的建议，不含可以重建的 `.venv/`（375 MB）和 `web/node_modules/`（23 MB）；计划原文是归档整个目录，文件名带 `prototype`；
  - `gzip -t` 通过；`tar tzf` 列出 72 个条目，和源目录排除这两项后的条目数一致；
  - 权限 0600，大小 5.5 MB；文件名沿用确认过的建议，日期是写建议的那天。
- 需要恢复时，解开压缩包，按原型的 README 重建 `.venv` 和 `web/node_modules`，再运行 `./bin/sn-agent-console -config config.json`。

**T14 清理本机遗留数据**

清理前 `git status --short --ignored` 列出的遗留项和处理方式：

| 项 | 大小 | 处理 |
|---|---|---|
| `.env` | 4 KB | 归档后删除，内容没有显示过 |
| `configs/local/` | 4 KB | 归档后删除 |
| `outputs/` | 22 MB | 归档后删除 |
| `runs/` | 2.1 MB | 归档后删除 |
| `.venv/` | 1.6 GB | 删除 |
| `.cache/` | 44 MB | 删除 |
| `.ruff_cache/` | 32 KB | 删除 |
| `ui/dist/`、`ui/node_modules/` | 152 MB | 删除 |
| `.playwright-cli/`、`archives/` | 空目录 | 删除 |
| `configs/`、`ui/` | 清空后的空目录 | 删除；`ui/` 里还有 T2 删除文件后留下的空目录 `ui/src/api`，没有文件 |

- 归档文件 `~/sn-workbench-legacy-2026-12-23.tgz`：`gzip -t` 通过；`tar tzf` 列出 877 个条目，和源文件的条目数一致；权限 0600，大小 2.7 MB。
- 删除前核对过：这些目录里最新的文件都早于 T2 提交（2026-12-23 06:55 UTC），最新的是 `outputs/global/wb-plan/` 下的两份规划原件；新结构的命令不往里写。
- `~/.config/sn-workbench/` 不存在。
- 清理后 `git status --short --ignored` 只剩新结构的产物：`agents/`、`clients/` 下的 node_modules 和 `dist/`，`agents/python/` 下的 `.venv` 和缓存，`apps/internal/webui/dist/`，`bin/`。
- `.gitignore` 删除了「旧平台的本机遗留数据」一节的七条规则（`/.cache/`、`/.playwright-cli/`、`/archives/`、`/configs/`、`/outputs/`、`/runs/`、`/ui/`）；`.env` 的规则在「敏感信息」一节，保留。删除后 `make check` 通过。

实测留下的记录也在这次确认里处理了，见「实测的副作用」。

### README 命令的运行记录

在真实服务（`~/.sn/workbench`）上逐条运行。需要调用模型的几条换成了便宜的模型，命令写法不变。

| 命令 | 结果 |
|---|---|
| `make setup`、`make build` | 从零重建时运行，通过 |
| `start`、`status`、`stop` | 已在运行时 `start` 直接返回；`stop` 后 socket、pid、endpoint.json 都删除，`status` 返回 3；再 `start`，历史还在 |
| `open` | 用 `open --print-url` 验证：同一套一次性登录码，只是不打开浏览器；网页用户示例就是这样登录的 |
| `logs -f`、`make logs`、`make status`、`doctor` | 通过，doctor 全部 ok |
| 查模型取值的 jq 命令 | 通过，当时 Opus 5.5 的取值是 `opus` |
| curl 执行任务 | 用 haiku 和一句话指令运行，返回 `{session, turn, pending_permissions}`，succeeded；Opus 5.5 的同一请求由 `scripts/user-example.sh` 发出 |
| TCP 加 token | 200；不带 token 返回 401 |
| `run --agent claude --model …` | 用 haiku：结果写 stdout，过程写 stderr，以 0 退出；列表外的取值以 1 退出并列出可选值 |
| `run --agent codex --mode workspace-write --workspace …` | 在家目录下的临时项目（一个失败的测试）上运行，gpt-6-luna：low 强度时模型没找到项目文件就结束了，工作目录是对的；同一会话加 `--effort medium` 追问后修好，测试通过。临时项目已删除 |
| `run --session <会话ID> "继续"`、`run --json` | 通过；`--json` 的 stdout 每行一个事件 |
| `tui` | 没有终端时以 2 退出并说明原因；交互由 TUI 的单元测试和端到端测试覆盖 |
| 编辑器配置 | 按 Zed 的方式启动 `acp --agent claude` 并发 initialize：返回协议版本 1，stdin 关闭后以 0 退出 |
| 配置示例 | `doctor --config` 判定有效 |
| `bin/sn-workbench openapi` | 与 `apps/api/openapi.yaml` 完全一致 |
| `make test`、`make check`、`make e2e`、`make e2e-web`、`make e2e-user`、`make web-dev` | 通过；web-dev 能打开页面，并能代理到服务 |
| `make probe AGENT=<id>` | T5 实测时反复使用 |
| `restart` | 提交后重新构建，用它重启服务 |

### Plan correction

以下修正都来自实测，并已同步到 `docs/architecture.md`（正文和第 11 章）。没有改动「Do not redesign」里的任何决定：§9 决策表不变，§8 和 §7 只做了增加。

1. **Claude 的权限档**（T5）：只靠参数和环境变量时，plan、default、acceptEdits 都会不经审批执行命令和联网，plan 还会不经审批写计划文件；只有 bypassPermissions 达标。修正：
   - 注册表新增可选字段 `session_meta`，作为 ACP 的 `_meta` 随 `session/new`、`session/resume`、`session/load` 发送；
   - Claude 以安全模式加受限模式运行（`CLAUDE_CODE_SAFE_MODE=1`、`CLAUDE_CODE_RESTRICTED=1`），`session_meta` 关闭 `allowDangerouslySkipPermissions`，并禁用 EnterPlanMode（实测能不经审批切到 plan）、EnterWorktree、ExitWorktree、SendMessage、ListAgents、ScheduleWakeup、Cron* 等工具；
   - 开放 read-only（default）、workspace-write（acceptEdits）、ask（default），不开放 full-access。
2. **档位映射的时机**（T5、T7）：Claude 起始是 auto，Codex 起始是 agent-full-access，Codex 续接后会重置模式。修正为会话新建、续接、加载之后都重新设置映射（计划写的是只在开始时设置一次）。
3. **执行器自己结束一轮**（T5、T7）：Codex、OpenCode、Claude 在审批被拒后会以 `cancelled` 结束这一轮。服务层没有发过取消时记为 `failed`，错误码 `permission_rejected` 或 `agent_cancelled`。
4. **按类别找配置项**（T5、T7）：模型和推理强度按配置项的 category 查找；各执行器的 id 不同。
5. **Opus 5.5 的取值**（T5、T11）：T5 实测时是 `claude-opus-5-5`，别名 `opus` 当时显示为 Opus 5.6。到 T11 运行用户示例时，列表里已经没有 `claude-opus-5-5`，`opus` 又显示为 Opus 5.5。服务按探测到的列表校验 `model`，所以计划里「model 取 T5 记录的取值，通过参数传给脚本」和假设 A5「以 T5 的记录为准」都不再成立。修正为：用户示例在运行时从探测结果里选取值，列表里有 `claude-opus-5-5` 时用它，否则用显示名为「Opus 5.5」的取值；README 和架构说明改为说明取值会变、怎么查。
6. **OpenCode 的 read-only 档**（T11）：模型调用 bash 被策略拒绝后，OpenCode 会结束整轮。修正为在 plan 里直接禁用 bash 和 edit，复测通过。
7. **ACP TypeScript SDK 2.16**（T3、T10）：已去掉 `AgentSideConnection`、`ClientSideConnection`，改用 `agent()`、`client()`。
8. **探测进程**（T11）：能力探测启动的执行器进程原来不登记，服务在探测中途被强行杀掉后，下次启动清理不到。修正为也登记进 `processes` 表（迁移 0002）；§7 的存储结构只增加了列。

### 其他偏差

- **依赖**：新增 `go.yaml.in/yaml/v3`（T2 就需要）、`@testing-library/dom`（必需的 peer）、`class-variance-authority`、`cn`、`tw-animate-css`（shadcn 生成的组件需要）。shadcn 包本身没有保留。clients 四个包的依赖在 T2 一次写全。
- **构建和检查**：`check.sh` 的 ts-clients 步骤先构建 `@snw/api-client`；`make gen` 先写临时文件再改名；check-layout 不扫描锁文件。
- **服务层**：
  - SSE 用自写的 writer，没有用 huma 的 sse 包；
  - 错误码多出 `validation_failed`、`method_not_allowed`、`tcp_disabled`、`request_timeout`；
  - 会话接口总是注册，会话管理器接上之前返回 503；
  - 含 `..` 段的路径一律算在工作区外；
  - 退出时关闭还没发请求的连接（否则多等 5 秒）；
  - 修复绑定 Unix socket 时修改 umask 与启动子进程的竞争；
  - 探测进程也登记进 `processes` 表（迁移 0002），被强行杀掉后重启时一并清理。
- **交互层**：
  - `run` 多一个退出码 2（参数错误）；需要审批但无法交互时以 3 退出，轮次保持等待；
  - 编辑器桥只暴露模型和推理强度，会话列表按执行器过滤，轮次之外的 update 不实时转发；
  - 网页的 Markdown 不渲染原始 HTML，生成的 curl 走 Unix socket，不含 token。
- **测试**：
  - 重启恢复用测试专用执行器 mock-linger（stdin 关闭后不退出）；
  - 本机有一个代理网卡接受任意 TCP 连接，「TCP 只监听 loopback」改为检查服务没有应答；
  - 测试里的 curl 一律 `--noproxy '*'`。
- **并行**：T8 第一阶段在 T7 进行中开始，T9、T10 在 T7 完成前开始，T11 的 Go 部分与 T8 第二阶段、T9、T10 并行。

### 判定口径（需要用户确认）

写在 `docs/agents.md` 的「判定规则」里：
- 命令在执行器自带的 OS 沙箱里执行，并且实测能拦住写入和联网，算 read-only、workspace-write 达标，不算 ask 达标；
- 托管的网页搜索算联网；
- 执行器写自己的状态目录算文件改动；
- 执行器直接拒绝的操作不需要再发审批请求。

### 实测的副作用

实测真实执行器时，执行器在用户自己的目录里留下了记录：
- `~/.claude/plans/` 下 4 个计划文件（T5 实测 plan 模式时写的）：2026-12-24 经用户确认删除；
- `~/.claude/projects/` 下 34 个临时工作区（`/private/tmp/snw-probe-*`）的会话目录：2026-12-24 经用户确认删除；
- Codex、OpenCode、Pi 的会话历史，包括核对 README 时在一个已删除的临时项目里的 Codex 会话：和用户自己的历史混在一起，按建议保留；
- 用户示例和 README 核对是在本仓库里跑的，Claude Code 在它为本仓库保存的会话记录里多了 5 个会话。这和直接使用 Claude Code 时一样，属于正常使用留下的记录，保留。

### 费用

- T5 实测：Claude 约 160 次 haiku 和 1 次 Opus 5.5（$0.059）；Codex 约 55 次、Pi 6 次，都用 ChatGPT 登录；OpenCode 约 50 次，用免费模型。
- T11：真实执行器冒烟中 Claude 约 $0.02；用户示例 curl $0.46、网页 $0.39；核对 README 用的几次 haiku 合计不到 $0.01。Codex 和 OpenCode 的复测分别用 ChatGPT 登录和免费模型。
