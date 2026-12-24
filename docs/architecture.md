# sn-workbench 架构设计：服务层 · 交互层 · 执行层

| 项 | 内容 |
|---|---|
| 状态 | v1 已实施，与执行计划的差异见第 11 章 |
| 日期 | 2026-12-23 |
| 落位 | 本仓库，见第 7 章 |
| 执行计划 | `docs/plans/three-layer-rebuild.md` |
| 读者 | 维护者，以及实施本系统的人或 agent |

---

## 1. 这个系统做什么

**一句话**：在本机用统一的方式驱动各种 AI 编程工具执行任务，并且可以通过 HTTP、网页、终端和编辑器来操控。

sn-workbench 是一个纯粹的执行底座：
- 不依赖 sn-cli、sn-code、sn-runtime，也不设版本门禁。
- 原来的 Python 平台不再保留，包括 Skill 治理、知识库、内容、调度、学习、专家工作台和任务体系。

**典型场景**

- 用 curl 让 Claude Opus 5.5 在 `/Users/yang/sinan/sn-workbench` 里「看看当前项目实现了什么」，同步拿到结果。
- 在网页里选工作区、工具、模型、推理强度和权限，实时看执行过程。工具要改文件时点「允许」或「拒绝」，做完接着追问。
- 在终端界面（TUI）或编辑器里查看、继续同一批会话。

**v1 范围**

- 执行器：Claude Code、Codex、OpenCode、Pi，全部通过 ACP 接入。
- 入口：HTTP API（含 curl）、网页、命令行 `run`、TUI、编辑器 ACP 桥。
- 能力：多轮会话、实时过程、运行中审批、取消、历史、服务重启后续接。
- 权限分四档：只读、可写工作区、逐项询问、完全放开。最后一档默认关闭。

**v1 不做**
- 多用户和远程访问；
- 云端部署；
- 自研 agent（只做设计，见 5.10）；
- 桌面 App（见 6.8）；
- 计费。

---

## 2. 设计原则

1. **按变化速度分层，每层的语言固定。**
   - 服务层要多年稳定、负责管理进程，只用 Go。
   - 交互层只用 TypeScript，网页、终端、编辑器桥共用一份 API 客户端。
   - 执行层用 TypeScript 和 Python：AI 工具的 SDK 和 agent 框架主要在这两种语言里，ACP 两边都有官方 SDK。
2. **层与层之间只靠标准协议，不互相引用源码。** 服务层和执行层之间用 ACP；交互层和服务层之间用 HTTP + OpenAPI + SSE。任何一层都可以单独替换。
3. **服务层不碰 AI。** 服务层不依赖任何模型或 agent SDK，只认 ACP。新增一个 AI 工具，只需要改配置。
4. **状态只存在服务层。** 网页、TUI、编辑器都是无状态客户端，关掉再打开，看到的是同一份数据。
5. **代码和数据分开。** 仓库里只有代码和文档；会话、日志、token 都放在仓库外的 `~/.sn/workbench/`。
6. **默认安全。**
   - 只在本机监听；
   - 默认只读；
   - 隔离用户级的 MCP、连接器和插件；
   - 写文件和执行命令都要经过策略或用户审批。
7. **只做能力探测，不做版本门禁。** 代码里不写「版本必须等于 X」这种判断。依赖版本由锁文件固定；运行时只检查三件事：命令在不在、握手能不能成功、方法支不支持。
8. **一个命令入口。** 用户只用 `sn-workbench` 这一个命令。其中 `tui`、`run`、`acp` 三个子命令只是把当前进程交给交互层的 TypeScript 程序，服务层本身不含界面代码。

---

## 3. 总体架构

```
┌──────────────────── 交互层（clients/，TypeScript）────────────────────┐
│  网页(React)    TUI 和 run(Ink)    编辑器桥(ACP)    curl/脚本            │
└──────┬───────────────┬──────────────────┬──────────────┬─────────────┘
   本机 HTTP（Unix socket 免 token，或 TCP 加 token），OpenAPI 定义，SSE 推送
       ▼               ▼                  ▼              ▼
┌──────────────── 服务层（apps/，Go，sn-workbench serve）──────────────────┐
│  HTTP API · 会话/轮次状态机 · 调度与并发 · 执行器进程监管                  │
│  权限策略与审批 · 事件日志与分发 · SQLite 存储 · 能力探测 · 配置           │
└────────────────────────────────┬────────────────────────────────────────┘
            ACP（JSON-RPC 2.0 over stdio），每个会话一个执行器进程
                                 ▼
┌──────────────── 执行层（agents/，全部是 ACP agent）─────────────────────┐
│  现成执行器：claude-agent-acp · codex-acp · opencode acp · pi-acp         │
│  自有代码：TypeScript（kit、mock）· Python（kit、example）                 │
│  以后按需：自定义适配器 · 自研 agent（两种语言都可以）                      │
└─────────────────────────────────────────────────────────────────────────┘
```

### 3.1 层与协议

| 层 | 目录 | 语言 | 对上提供 | 对下使用 |
|---|---|---|---|---|
| 交互层 | `clients/` | TypeScript | 用户界面；编辑器一侧的 ACP | 服务层 HTTP API |
| 服务层 | `apps/` | Go | HTTP API（OpenAPI 3.1 + SSE） | ACP 客户端 |
| 执行层 | `agents/` | TypeScript、Python（任何能说 ACP 的程序都能接入） | ACP agent | 各 AI 工具、模型 API、MCP |

### 3.2 核心概念

| 概念 | 含义 |
|---|---|
| 工作区（Workspace） | 任务运行的目录，必须在配置的允许根目录内 |
| 执行器（Agent） | 一个能说 ACP 的程序，例如 `claude-agent-acp`；在注册表 `agents.yaml` 里登记 |
| 会话（Session） | 一个执行器在一个工作区里的一段连续对话，对应一个 ACP session，可以有多轮 |
| 轮次（Turn） | 会话里的一次「提问 → 执行 → 回答」，对应一次 ACP `session/prompt` |
| 事件（Event） | 执行过程中产生的每一条记录：消息、思考、工具调用、计划、状态变化、审批等，全局递增编号 |
| 审批（Permission） | 执行器在做敏感操作前发来的 `session/request_permission`，由策略自动决定或交给用户 |
| 权限档（Mode） | 会话级的权限设置：`read-only`、`workspace-write`、`ask`、`full-access`（默认关闭） |

### 3.3 一次任务的完整流程

1. 客户端调用 `POST /api/sessions`，带上执行器、工作区、模型、权限档和第一条指令。
2. 服务层校验参数，记录会话和轮次（状态 `queued`），把事件写入存储。
3. 调度器拿到并发名额后，在独立进程组里启动执行器进程。
4. 服务层通过 ACP 握手，依次执行：
   1. `initialize`；
   2. `session/new`，传入工作区路径和空的 MCP 列表；
   3. 按需用 `session/set_mode` 和 `session/set_config_option` 设置模式、模型和推理强度。
5. 服务层发送 `session/prompt`，轮次进入 `running`。
6. 执行器持续发来 `session/update`，包括消息片段、思考、工具调用和计划。服务层给每条更新编号，**先落库，再推送**给所有订阅的客户端。
7. 执行器要写文件或执行命令时，有两种情况：
   - 它把读写交给客户端：会发 `fs/write_text_file`，由服务层检查路径和权限档。
   - 它要请求许可：会发 `session/request_permission`。服务层按策略自动决定；需要用户决定时，把轮次置为 `awaiting_approval`，等用户在网页、TUI、编辑器或 API 里处理。
8. `session/prompt` 返回结束原因后，轮次进入终态（`succeeded`、`failed` 或 `canceled`），结果文本和用量写入存储。
9. 执行器进程保持空闲，等待下一轮。空闲超时后进程被回收，会话变为 `detached`。
10. 下一轮到来时，进程还在就直接发 `session/prompt`。进程不在就启动新进程，并按执行器能力用 `session/resume` 或 `session/load` 接回原会话。

---

## 4. 服务层（`apps/`，Go）

### 4.1 做什么，不做什么

**做什么**

- 对外提供 HTTP API，接收所有客户端的请求。
- 管理会话和轮次的状态、排队与并发。
- 启动、监视、取消、回收执行器进程。
- 执行权限策略，处理审批。
- 记录所有事件，并实时推送给多个客户端。
- 探测各执行器的可用性和能力，比如支持哪些模型、模式、推理强度。
- 守住安全边界：工作区范围、访问控制、环境变量白名单。

**不做什么**

- 不调用任何模型 API，不依赖任何 agent SDK。
- 不包含界面代码：只托管网页的构建产物；`tui`、`run`、`acp` 子命令只负责启动交互层的程序。
- 不理解某个 AI 工具的私有协议，一切都按 ACP 处理。

### 4.2 负责的核心

1. **会话与轮次状态机**：系统里唯一的状态权威。
2. **执行器进程的生命周期**：启动、握手、空闲回收、崩溃处理、取消。
3. **权限与审批**：所有写文件和执行命令的许可都在这里决定。
4. **事件日志**：保证事件有序、不丢、可以断点续传。
5. **API 契约**：OpenAPI 由服务层代码导出，是交互层唯一的依据。

### 4.3 选型与原因

| 组件 | 选型 | 原因 |
|---|---|---|
| 语言 | Go 1.27 | 并发和进程管理顺手；编译成一个静态可执行文件；常驻内存约 10–20 MB；依赖少；代码直白，几年后也好改 |
| HTTP | 标准库 `net/http` + Huma v2（v2.41） | 标准库自 1.22 起支持按方法和路径参数路由。Huma 从 Go 类型生成 OpenAPI 3.1、校验请求、按 RFC 9457 返回错误、支持 SSE；底层仍是标准库 |
| 实时推送 | SSE | 单向推送就够用；浏览器原生支持；断线后用 `Last-Event-ID` 续传；curl 也能直接看 |
| 存储 | SQLite（WAL 模式），驱动 `modernc.org/sqlite`（v1.64） | 单文件、事务可靠；纯 Go 驱动，不需要 CGO，交叉编译不受影响 |
| ACP 客户端 | `github.com/coder/acp-go-sdk`（v0.20） | 由官方 schema 生成，覆盖全部稳定方法：初始化；新建、加载、续接、列出、关闭会话；prompt；取消；模式和配置项；审批和更新。它是社区库，所以只允许 `internal/acpclient` 一个包依赖它 |
| 配置 | YAML（`go.yaml.in/yaml/v3`） | 方便手工编辑；注册表和配置用同一种格式 |
| 日志 | 标准库 `log/slog` | 结构化日志，不引入依赖 |
| 网页托管 | `embed`，用编译标签 `webembed` 控制 | 网页打包进可执行文件；不带标签编译时显示提示页，Go 测试不依赖前端构建 |
| 命令行 | 标准库 `flag` 加一个小的子命令分发器 | 子命令不多，不需要额外框架 |
| 启动交互层 | `syscall.Exec` 把进程交给 `node` | 编辑器桥要求 stdout 只有 ACP 消息，直接替换进程最干净，中间不多一层进程 |
| 测试 | `go test -race`、`net/http/httptest`，用 mock 执行器做集成测试 | 不调用真实模型也能测完整流程 |

### 4.4 关键设计

#### 4.4.1 状态机

**会话**

```
starting ──握手成功──► ready ⇄ busy
   │                    │  ▲
   │                空闲超时/服务重启
   │                    ▼  │ 新轮次到来，resume/load 成功
   │                 detached
   ▼
failed（启动失败、resume/load 不支持或失败）

任意状态 ──用户关闭──► closed
```

**轮次**

```
queued ──拿到并发名额──► running ⇄ awaiting_approval
                           │
          ┌────────────────┼──────────────┬────────────┐
          ▼                ▼              ▼            ▼
      succeeded          failed        canceled    interrupted（服务重启时仍在运行）
```

规则：同一会话里的轮次严格串行；轮次处于 `queued` 时取消，直接变为 `canceled`，不会启动执行器。

#### 4.4.2 调度与并发

- 全局并发上限 `max_running_turns`（默认 3），超出的轮次按先后排队。
- 在线进程上限 `max_live_sessions`（默认 8），启动前预留名额。满额时回收最久没用的空闲会话，使其变为 `detached`，没有空闲会话时等待。进程退出后释放名额。
- 空闲回收时间 `idle_timeout`（默认 15 分钟）。
- 每个会话最多排队 `max_queued_turns` 个轮次（默认 10）。

#### 4.4.3 执行器进程监管

- 每个执行器进程放在独立进程组里（`Setpgid`），并记录进程组号。
- 环境变量走白名单，只传以下几类变量，再加上注册表里给该执行器声明的变量：
  - `HOME`、`PATH`、语言、终端、临时目录；
  - XDG 目录；
  - 代理和证书相关变量。

  父进程里的其他变量一律不传，包括宿主 AI 工具自己的会话变量和各种 API key。基础白名单写在 `apps/conf/defaults.yaml` 的 `agent_env.allow` 里（完整清单见执行计划 §4），实测工具 `scripts/probe-agent.py` 也从这里读取。
- stderr 写入 `~/.sn/workbench/logs/sessions/<会话ID>.stderr.log`，同时取最后几行作为错误摘要。
- **取消顺序**：
  1. 先发 ACP `session/cancel`，等 5 秒；
  2. 没结束就给进程组发 SIGTERM，再等 5 秒；
  3. 还没结束就发 SIGKILL。
- **崩溃**：进程意外退出时，当前轮次变为 `failed`，会话变为 `detached`，错误摘要写入事件。
- **防止残留进程**：会话的执行器进程和能力探测启动的进程都登记在 `processes` 表里。服务启动时检查这些进程组，只有在进程组仍然存活、并且启动时间和命令都与记录一致时才结束它们，以免误杀复用了进程号的其他程序。

#### 4.4.4 权限与审批

**四档权限**

| 权限档 | 含义 |
|---|---|
| `read-only` | 不能改任何文件，不能执行命令 |
| `workspace-write` | 可以改工作区内的文件；不批准任何执行命令的请求。自带沙箱的执行器（如 Codex）在沙箱里执行命令时不走审批，不受影响 |
| `ask` | 写文件、执行命令、联网都问用户 |
| `full-access` | 服务层不加限制，等同执行器自己的最高权限模式。默认关闭，只有配置了 `policy.allow_full_access: true` 才能选，界面上用红色警示。主要给 Pi 这类自身没有权限控制的执行器用 |

**四个把关点**

1. **执行器原生模式**：按注册表的映射设置对应的模式或配置项，比如 Claude 的 default、acceptEdits，OpenCode 的配置项 mode。
   - 会话新建、续接、加载之后都重新设置一次：有的执行器起始模式很宽松（Claude 是 auto，Codex 是 agent-full-access），有的续接后会重置模式（Codex）。
   - 注册表还可以带 `session_meta`，作为 ACP 的 `_meta` 原样发给执行器。Claude 用它关闭 bypassPermissions，并禁用能绕过审批的工具。
2. **`session/request_permission`**：按下面的决策表处理。
   - 允许时只选执行器给出的「仅本次允许」（`allow_once`），拒绝时只选「仅本次拒绝」（`reject_once`），不替用户留下永久规则。
   - 找不到对应选项就回复取消。
3. **ACP 文件能力**：服务层声明支持 `fs.readTextFile` 和 `fs.writeTextFile`。
   - 执行器把读写交给服务层时，服务层先解析符号链接，再检查路径必须在工作区内。
   - `read-only` 下拒绝一切写入。
4. **不能保证的档位不开放**：某个执行器在某个权限档下无法被可靠约束时，注册表里就不为它开放这一档，界面上也选不到。

**审批决策表**

按 ACP 工具调用的 `kind` 字段和 `locations` 中的路径判断，未知类型按 other 处理。判断路径时先解析已存在部分的符号链接；含 `..` 段的路径一律算在工作区外，因为 `<工作区>/链接/../x` 词法上在工作区内，经过指向外部的符号链接后实际在外面。

| 工具调用类型 | read-only | workspace-write | ask | full-access |
|---|---|---|---|---|
| read / search / think | 允许 | 允许 | 允许 | 允许 |
| fetch（联网读取） | 拒绝¹ | 拒绝¹ | 问用户 | 允许 |
| edit / delete / move，路径全部在工作区内 | 拒绝 | 允许 | 问用户 | 允许 |
| edit / delete / move，有路径在工作区外或没给路径 | 拒绝 | 拒绝 | 拒绝 | 允许 |
| execute（执行命令） | 拒绝 | 拒绝 | 问用户 | 允许 |
| switch_mode（执行器要求切换模式） | 拒绝 | 拒绝 | 问用户 | 允许 |
| other | 拒绝 | 拒绝 | 问用户 | 允许 |

¹ 配置 `policy.allow_fetch: true` 后改为允许。默认拒绝是为了防止提示词注入把工作区内容发到外部网址。

「问用户」时：
- 轮次进入 `awaiting_approval`，并发出 `permission.requested` 事件。
- 用户通过 API 选择执行器给出的某个选项（`optionId`）。
- 超过 `approval_timeout`（默认 10 分钟）没有决定，按拒绝处理。

执行器在审批被拒后，常常自己以 `cancelled` 结束这一轮（Codex、OpenCode、Claude 都会）。服务层没有发过取消时，这一轮记为 `failed`，错误码是 `permission_rejected`（本轮有审批被拒）或 `agent_cancelled`，和用户主动取消的 `canceled` 区分开。

#### 4.4.5 隔离

- `session/new` 一律传空的 `mcpServers`。
- 注册表为每个执行器声明关闭用户级 MCP、连接器、插件和扩展所需的参数或环境变量。v1 的取值见 5.6、5.7 和 `docs/agents.md`。
- ACP 没有通用的「列出工具」接口，所以隔离效果靠实测确认：
  - 能确认的，在注册表里标 `isolation: full`；
  - 不能确认的标 `partial`，界面上显示警示。

#### 4.4.6 能力探测

- **可用性**：检查执行器命令，以及它依赖的外部命令（比如 `pi`、`opencode`）是否存在。
- **能力**：在一个固定的空目录里执行 `initialize` 和 `session/new`，读取以下信息，然后关闭会话：
  - `agentCapabilities`，比如是否支持 load、resume；
  - 会话配置项，包括模型、模式、推理强度及其可选值。
- **结果**：缓存在 `agent_probes` 表里，通过 `GET /api/agents` 提供给界面。
  - **模型列表来自执行器自己**，不在服务层写死。
  - 服务启动时探测一次；用户可以手动重新探测。
- **自动刷新**：模型列表会在服务运行期间变化，所以缓存在两种情况下自动刷新，离上次探测至少隔 5 分钟（`ReprobeMinInterval`），以免反复启动执行器：
  - 校验 `model`、`effort` 时取值不在缓存的列表里，先重新探测一次再判定；
  - 新会话的 `session/new` 返回的配置项（不含当前取值）和缓存不一致时，在后台重新探测。成功后对相同差异去重，失败时保留原缓存，过了刷新间隔可以重试。
  - 缓存始终来自探测目录，不用会话返回的配置项直接覆盖。

#### 4.4.7 事件模型与实时推送

- **服务事件**：
  - `session.created`、`session.status`；
  - `turn.queued`、`turn.started`、`turn.finished`（带状态、结束原因、用量）；
  - `permission.requested`、`permission.resolved`；
  - `agent.stderr`（限流）、`error`。
- **执行器事件**：`agent.update`，原样保存 ACP `session/update` 的内容，按 `sessionUpdate` 字段区分类型，包括：
  - `agent_message_chunk`、`agent_thought_chunk`；
  - `tool_call`、`tool_call_update`、`plan`；
  - `available_commands_update`、`current_mode_update`、`config_option_update` 等。
- 每条事件都有全局递增的 `seq`，**先写入 SQLite，再推送**。50 毫秒内连续到达的消息片段（或思考片段）合并成一条事件，减少写入量。
- **SSE 格式**：
  - 每条事件写成 `id: <seq>`、`event: <类型>`、`data: <JSON>`。
  - 客户端断线重连时，带上 `Last-Event-ID` 或 `?after=`，补发漏掉的事件。
  - 每 15 秒发一次 `ping` 事件，保持连接。
  - 用 `?stream=1` 只订阅一个轮次时，轮次结束后发 `event: end` 并关闭连接。
  - 会话被删除时，订阅它的连接直接关闭。
- 轮次的结果文本由该轮所有 `agent_message_chunk` 的文本拼接而成，轮次结束时写入 `turns.result_text`。

#### 4.4.8 存储

**数据目录**

- 默认是 `~/.sn/workbench/`，权限 0700；可以用环境变量 `SN_WORKBENCH_HOME` 或参数 `--data-dir` 改。
- `~/.sn/` 是司南系工具共用的家目录，目前主要由 sn-cli 使用。sn-workbench 只使用其中的 `workbench/`，不读写 `~/.sn` 下的其他内容，也不依赖 sn-cli。
- 代码在仓库里，数据在用户目录里，这和 Claude、Codex 把会话存在 `~/.claude`、`~/.codex` 是同一个思路。

| 文件 | 内容 |
|---|---|
| `workbench.db` | SQLite 数据库（WAL 模式） |
| `workbench.sock` | Unix socket（0600） |
| `token` | TCP 访问用的 token（0600，首次启动时生成） |
| `endpoint.json` | 当前服务的 socket 路径、TCP 地址、进程号（0600），客户端靠它找到服务 |
| `server.pid` | 后台运行时的进程号 |
| `config.yaml` | 可选的用户配置 |
| `logs/server.log` | 后台运行时的服务日志 |
| `logs/sessions/<会话ID>.stderr.log` | 执行器的 stderr |
| `probe-workspace/` | 能力探测用的固定空目录 |

数据库的迁移脚本嵌入可执行文件，按 `PRAGMA user_version` 逐个执行。

| 表 | 主要字段 |
|---|---|
| sessions | id, agent_id, workspace, mode, model, effort, title, acp_session_id, status, last_error, created_at, updated_at, closed_at |
| turns | id, session_id, idx, prompt, status, stop_reason, result_text, error_json, usage_json, created_at, started_at, finished_at |
| events | seq（主键，自增）, session_id, turn_id, type, data_json, created_at；索引 (session_id, seq) |
| permissions | id, session_id, turn_id, tool_call_json, options_json, status, decision_option_id, decided_by（policy/user/timeout/shutdown）, created_at, expires_at, decided_at |
| agent_probes | agent_id, probed_at, available, unavailable_reason, capabilities_json, config_options_json, modes_json, error |
| processes | id, session_id（会话的执行器）或 probe_agent（能力探测启动的进程）, pid, pgid, started_at, command（用来清理残留进程） |

历史默认一直保留，不按时间自动清理。用户可以删除单个会话（`DELETE /api/sessions/{id}?purge=true`）：
- 先按关闭会话的流程取消轮次、结束执行器进程，空闲回收中的进程也要等它结束；
- 再把关闭过程发布的事件写完，在一个事务里删除会话的轮次、事件、审批记录和进程记录；
- 最后删除执行器的 stderr 日志，并结束订阅这个会话的事件流；
- 之后访问这个会话返回 404。工作区里的文件不受影响。

#### 4.4.9 API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康状态、版本 |
| GET | `/api/config` | 当前生效的配置（不含 token） |
| GET | `/api/agents` | 执行器清单、可用性、能力、可选的模型/模式/推理强度、隔离状态 |
| POST | `/api/agents/{id}/probe` | 重新探测该执行器 |
| GET | `/api/fs/dirs?path=&hidden=` | 浏览允许根目录内的子目录（给工作区选择器用） |
| POST | `/api/sessions[?wait=\|?stream=1]` | 新建会话，可以同时带第一条指令，返回方式见下 |
| GET | `/api/sessions?status=&agent=&workspace=&cursor=` | 会话列表，按游标分页 |
| GET | `/api/sessions/{id}` | 会话详情，含最近几轮和待审批项 |
| PATCH | `/api/sessions/{id}` | 修改模型、模式、推理强度或标题 |
| POST | `/api/sessions/{id}/turns[?wait=\|?stream=1]` | 追问，开始新一轮 |
| GET | `/api/sessions/{id}/turns/{turnId}` | 轮次详情和结果 |
| GET | `/api/sessions/{id}/events` | 事件。`Accept: text/event-stream` 时走 SSE，否则返回 JSON 分页（`after`、`limit`） |
| POST | `/api/sessions/{id}/cancel` | 取消运行中和排队中的轮次 |
| POST | `/api/sessions/{id}/permissions/{permissionId}` | 审批，请求体 `{"optionId": "..."}` |
| DELETE | `/api/sessions/{id}[?purge=true]` | 关闭会话，结束进程，保留历史；带 `purge=true` 时关闭后删除会话（见 4.4.8） |
| GET | `/api/openapi.json` | OpenAPI 3.1 文档 |
| POST | `/api/auth/code` | 生成一次性登录码（60 秒有效，只能用一次），给 `open` 命令用 |
| GET | `/auth?code=` | 网页登录：用登录码换 HttpOnly cookie，然后跳转首页 |

新建会话和追问都有三种返回方式：
- 不带参数：返回 202 和 `Location`。
- `wait=1` 或 `wait=10m`：等到该轮结束或需要审批，最长 `max_wait`（默认 30 分钟），超时返回 202。
- `stream=1`：用 SSE 推送该轮全过程。

**新建会话的请求体**

```json
{
  "agent": "claude",
  "workspace": "/Users/yang/sinan/sn-workbench",
  "prompt": "看看当前项目实现了什么",
  "model": "opus",
  "effort": "high",
  "mode": "read-only",
  "title": "可选"
}
```

`model`、`effort` 填执行器自己的取值，以探测结果（`GET /api/agents`）为准，不在列表里时返回 400 `invalid_option_value`。取值会变：Claude 的别名 `opus` 在同一天里先后显示为 Opus 5.5 和 Opus 5.6，`claude-opus-5-5` 这样带版本号的取值也出现过又消失（见 `docs/agents.md`）。上面的 `opus` 是用户示例运行时 Opus 5.5 的取值。

- 未知字段一律拒绝。
- `model`、`effort` 省略时，使用执行器的默认值。
- 它们的取值必须在探测得到的可选值里；不在缓存的列表里时，先按 4.4.6 的规则重新探测一次再判定。
- 错误按 RFC 9457 格式（`application/problem+json`）返回。

#### 4.4.10 安全

| 风险 | 措施 |
|---|---|
| 同机其他用户、本机的虚拟机或容器调用接口（它们可能访问得到本机的 127.0.0.1） | Unix socket 文件权限 0600，本人进程免 token。TCP 只监听 127.0.0.1，必须带 token（`Authorization: Bearer` 或 cookie）。token 文件权限 0600，不出现在网址里，网页用一次性登录码登录 |
| 本人的其他进程 | 它们和本人权限相同，无法隔离。能执行任意命令的执行器本来就拥有本人的全部权限，包括 `ask` 下获批的命令和 `full-access`，所以默认档位不允许执行命令 |
| 恶意网页利用浏览器发请求（DNS 重绑定、CSRF） | Host 必须是 loopback；POST、PATCH、DELETE 带 Origin 时必须同源；cookie 设为 `SameSite=Strict` 和 HttpOnly；写操作只接受 `application/json` |
| 越出工作区 | 工作区和文件路径都先解析符号链接，再检查是否在允许根目录或工作区内 |
| 提示词注入诱导执行器越权 | 四档权限加四个把关点；默认只读；默认不允许联网和执行命令；未知类型的工具调用一律拒绝 |
| 用户级 MCP、连接器绕过限制 | 见 4.4.5 |
| 密钥泄露 | 环境变量走白名单；日志和事件里不写环境变量值；stderr 落盘前过滤常见密钥格式 |
| 过大的输入 | 指令不超过 200 KB；请求体不超过 1 MB |

#### 4.4.11 配置

查找顺序如下，配置文件里写了的字段覆盖默认值：

1. `--config` 参数；
2. 环境变量 `SN_WORKBENCH_CONFIG`；
3. 数据目录里的 `config.yaml`（存在时）；
4. 可执行文件内置的默认配置 `apps/conf/defaults.yaml`。

数据目录只能用参数或环境变量指定，不写在配置文件里。

```yaml
listen:
  tcp: 127.0.0.1:8790        # 空字符串表示不开 TCP
  unix: ""                   # 空字符串表示 <数据目录>/workbench.sock
root_dir: ""                 # sn-workbench 代码根目录；空字符串表示可执行文件所在目录的上一级
workspace_roots: ["~"]
agents_file: ""              # 空字符串表示内置注册表；否则整体替换
agent_env:
  allow: [HOME, PATH, …]     # 执行器环境变量的基础白名单，见 4.4.3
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

`root_dir` 有两个用途：
- 到 `agents/` 下找执行器命令（见 5.6）；
- 到 `clients/` 下找交互层程序（见 4.4.13）。

#### 4.4.12 重启恢复

- **启动时**：
  - 所有 `running` 或 `awaiting_approval` 的轮次标为 `interrupted`，待审批项同时标为 `expired`；
  - `queued` 的轮次按原顺序重新排队；
  - 在线会话标为 `detached`；
  - 按 4.4.3 的条件清理残留进程。
- **追问一个 `detached` 会话时**：启动新进程，然后按执行器能力选择：
  1. 支持 `session/resume`，就用它，不重放历史；
  2. 只支持 `session/load`，就用它；
  3. 两者都不支持，返回明确的错误，提示用户新建会话。

#### 4.4.13 启动交互层

`sn-workbench tui`、`sn-workbench run …`、`sn-workbench acp …` 不在 Go 里实现。服务层依次做这几件事：
1. 在 `<root_dir>/clients/` 下找到对应程序的构建产物；不存在时提示运行 `make build`，以退出码 2 结束。
2. 检查 `node` 是否存在。版本是否够用由 `doctor` 报告。
3. 确认服务在运行，不在运行就按 `start` 的流程拉起。
4. 把环境变量 `SN_WORKBENCH_HOME` 设为当前的数据目录，交互层程序据此找到服务。
5. 用 `syscall.Exec` 把当前进程交给 `node`，参数原样传过去。

整个过程不往 stdout 写任何内容，以免破坏编辑器桥的 ACP 消息流。全局参数 `--data-dir`、`--config` 要写在子命令前面，例如 `sn-workbench --data-dir /tmp/x run …`。

### 4.5 目录骨架

```
apps/                                # 服务层：只放 Go，一个 module
├── go.mod / go.sum                  # module sn-workbench/apps
├── cmd/sn-workbench/main.go         # 唯一可执行文件：serve | start | stop | restart | status | logs | open | doctor | openapi | version；tui | run | acp 交给 clients/
├── embed.go                         # 根包：把 conf/*.yaml 嵌入可执行文件（Go 的 embed 不能引用上级目录）
├── conf/
│   ├── defaults.yaml                # 内置默认配置
│   └── agents.yaml                  # 内置执行器注册表
├── api/openapi.yaml                 # 由代码导出的 API 契约，入 Git；clients/ 据此生成类型
├── internal/
│   ├── app/                         # 组装和生命周期：加载配置、构建各模块、启动、优雅退出
│   ├── config/                      # 配置模型、默认值、校验、合并覆盖层、数据目录
│   ├── apitypes/                    # 对外数据结构（OpenAPI 的来源）
│   ├── httpapi/                     # Huma 操作定义、路由、SSE、中间件（token、Host、Origin、JSON）、/auth
│   ├── session/                     # 会话和轮次状态机、调度队列、并发控制、取消、空闲回收、重启恢复
│   ├── acpclient/                   # 唯一依赖 ACP SDK 的包：建连接、发请求、映射更新、实现 fs 能力、转发审批
│   ├── agents/                      # 执行器注册表：读取 agents.yaml、解析命令路径、能力探测和缓存
│   ├── supervisor/                  # 子进程：进程组、环境变量白名单、stderr 日志、信号、超时、残留清理
│   ├── policy/                      # 四档权限、审批决策表、路径边界检查
│   ├── workspace/                   # 工作区解析、允许根目录、目录浏览
│   ├── events/                      # 事件类型、序号、发布订阅、批量写入
│   ├── store/                       # SQLite：migrations/*.sql 嵌入，各表的读写
│   ├── webui/                       # 网页托管：带 webembed 标签时嵌入 dist/（构建时从 clients/web 复制，不入 Git），否则显示提示页
│   ├── daemon/                      # 服务管理：start、stop、restart、status、logs、open、doctor
│   ├── launch/                      # 启动交互层：确认服务在运行，找到 clients/ 的构建产物，用 node 接管当前进程
│   └── testutil/                    # 测试辅助：临时数据目录、测试注册表、进程内服务
└── e2e/                             # 端到端测试（构建标签 e2e）：真实可执行文件 + 测试执行器
```

---

## 5. 执行层（`agents/`，TypeScript 和 Python）

### 5.1 做什么，不做什么

**做什么**：
- 接收 ACP 会话请求，驱动 AI 工具或模型完成任务；
- 把过程以 `session/update` 流式回报；
- 需要许可时发 `session/request_permission`。

**不做什么**：不排队、不存历史、不做权限决定、不渲染界面。这些都是服务层和交互层的事。

### 5.2 负责的核心

1. **协议正确**：完整、准确地实现 ACP agent 端。
2. **能力映射**：把工具自己的模式、模型、推理强度，暴露为 ACP 的会话模式和配置项。
3. **隔离开关**：提供关闭用户级 MCP、连接器、插件的手段。
4. **结果语义**：正确报告结束原因（end_turn、cancelled、refusal 等）和用量。

### 5.3 选型与原因

| 组件 | 选型 | 原因 |
|---|---|---|
| 层间接口 | ACP v1（JSON-RPC 2.0 over stdio） | 开放标准，有官方注册表（2026-01 上线，40 多个 agent），Zed、JetBrains 等编辑器都支持；需要的能力都已稳定（见 5.8） |
| 现成执行器 | ACP 注册表里的官方或社区适配器 | 零代码；由 ACP 官方组织或工具方维护，跟着工具一起更新 |
| 自有代码语言 | TypeScript 7.1（Node.js 26）和 Python 3.15 | 厂商 agent SDK 和 agent 框架集中在这两种语言：TypeScript 最全（Claude、Codex、OpenCode、Pi 都有），Python 有 Claude Agent SDK 和主流 agent 框架；两种语言都有 ACP 官方 SDK |
| ACP SDK | TypeScript：`@agentclientprotocol/sdk` 2.16；Python：`agent-client-protocol` 1.1（导入名 `acp`，提供 `run_agent`、`connect_to_agent`、`spawn_agent_process` 等） | 都是官方实现 |
| TypeScript 工具链 | npm workspaces、tsc、Vitest 5 | 和交互层一致 |
| Python 工具链 | uv 0.13（workspace 和 `uv.lock`）、ruff 0.17、ty 1.5、pytest 9.2 加 pytest-asyncio 1.5 | uv 一条命令装好 Python 版本、虚拟环境和锁定的依赖；ruff 和 ty 与 uv 同属一家，速度快 |
| 自研 agent（待定） | TypeScript：AI SDK 7 + MCP TS SDK；Python：Claude Agent SDK 或 Pydantic AI | 按需求选语言，两种都按 ACP 对外 |
| 安装方式 | 适配器作为 `agents/typescript/package.json` 的依赖，由 `package-lock.json` 锁定；Python 依赖由 `agents/python/uv.lock` 锁定 | 版本可复现，不需要全局安装 |

### 5.4 为什么用 ACP 统一接入

| | **ACP（采用）** | 服务层直接调各家 SDK | AI SDK 7 的 harness 层 |
|---|---|---|---|
| 统一在哪里 | 进程加协议，和语言无关 | 服务层的代码里 | TypeScript 库，在同一进程内 |
| 新增一个工具 | 改配置 | 写一份适配代码 | 写少量代码 |
| 功能深度 | 公共能力都有；厂商特有功能要写自定义适配器 | 最深 | 中等 |
| 对服务层语言的约束 | 没有 | 服务层只能用 TS 或 Python | 只能用 TypeScript |
| 附带好处 | 执行器崩溃不影响服务；编辑器可以直接接入；执行器可以用任何语言写 | — | 和 Vercel 生态打通 |

「SDK 接入」和「ACP 接入」并不冲突。SDK 只在自己写 ACP agent（自定义适配器或自研 agent）时，用来实现内部逻辑，可以是 TypeScript 的 SDK，也可以是 Python 的。服务层看到的永远是 ACP。

### 5.5 执行器分四类

| 类型 | 做法 | 位置 | v1 |
|---|---|---|---|
| 现成执行器 | 直接用注册表里的 agent 或适配器 | npm 包装在 `agents/typescript/node_modules/`，Python 包装在 `agents/python/.venv/`；本机命令（如 `opencode`）直接用 | 有 |
| 自定义适配器 | 官方适配器缺功能时，用厂商 SDK 写一个 ACP agent | `agents/<typescript\|python>/<工具名>/` | 没有，需要时再加 |
| 自研 agent | 自己实现模型调用和工具循环，对外是 ACP agent | `agents/<typescript\|python>/<名字>/` | 只做设计 |
| 测试执行器 | 不调用模型，按场景输出 | `agents/typescript/mock/`、`agents/python/example/` | 有 |

### 5.6 执行器注册表（`apps/conf/agents.yaml`）

```yaml
agents:
  - id: claude
    name: Claude Code
    command: claude-agent-acp     # 查找顺序见下
    args: []
    requires: []                  # 依赖的外部命令，只检查存在（例如 pi 执行器写 [pi]）
    env:
      pass: [CLAUDE_CONFIG_DIR]   # 在基础白名单之外额外透传的变量
      set:                        # 固定设置的变量（隔离用）
        CLAUDE_CODE_SAFE_MODE: "1"
        CLAUDE_CODE_RESTRICTED: "1"
        ENABLE_CLAUDEAI_MCP_SERVERS: "false"
    session_meta:                 # 可选：作为 ACP 的 _meta 随 session/new、resume、load 原样发送
      claudeCode:
        options:
          allowDangerouslySkipPermissions: false
          disallowedTools: [EnterPlanMode, EnterWorktree, ExitWorktree, SendMessage, …]
    modes:                        # 服务层权限档 → 执行器原生模式（acp_mode）和配置项（config）；没列出的档位不开放
      read-only: { acp_mode: default }
      workspace-write: { acp_mode: acceptEdits }
      ask: { acp_mode: default }
    sandboxed_exec: false         # 执行器是否在自带沙箱里执行命令（只用于界面说明）
    isolation: full               # full | partial，由实测确认
    install_hint: "make setup"
    notes: "…"                    # 界面上显示的说明
```

**命令查找顺序**

1. 绝对路径直接用；
2. `<root_dir>/agents/typescript/node_modules/.bin/<command>`；
3. `<root_dir>/agents/python/.venv/bin/<command>`；
4. `PATH`。

所以注册表不区分执行器是用什么语言写的。上面是 v1 里 Claude 的实际配置（`disallowedTools` 有省略），完整内容见 `apps/conf/agents.yaml`。注册表可以被 `agents_file` 指向的文件整体替换；改注册表之前先用 `make probe` 实测。

### 5.7 v1 执行器

| id | 名称 | 启动方式 | 依赖 | 维护方 |
|---|---|---|---|---|
| claude | Claude Code | `claude-agent-acp`（npm `@agentclientprotocol/claude-agent-acp`） | 本机 Claude 登录 | ACP 官方组织 |
| codex | Codex | `codex-acp`（npm `@agentclientprotocol/codex-acp`，自带 `@openai/codex`） | 本机 Codex 登录 | ACP 官方组织 |
| opencode | OpenCode | `opencode acp`（原生支持） | `opencode` 命令 | OpenCode |
| pi | Pi | `pi-acp`（npm `pi-acp`） | `pi` 命令 | 社区 |

2026-12-23 的实测结果如下，详见 `docs/agents.md`，机器可读版本是 `docs/agents.json`。

| id | 开放的权限档（原生模式或配置） | 隔离 | 续接 | 要点 |
|---|---|---|---|---|
| claude | read-only（default）、workspace-write（acceptEdits）、ask（default） | full | resume、load | 受限模式加安全模式：没有 Bash 和 WebFetch，文件工具只能访问工作区，禁用 EnterPlanMode 等能绕过审批的工具；因此不开放 full-access。安全模式下不读项目里的 CLAUDE.md |
| codex | read-only、workspace-write、full-access（agent-full-access） | partial | resume、load | 命令在 Codex 自带沙箱里执行，不走审批；做不到「执行前先问」，所以不开放 ask。关闭网页搜索、插件、钩子；用户 config.toml 里的 MCP 服务器仍会加载 |
| opencode | 四档都开放（配置项 mode：read-only 用 plan，其余用 build） | partial | resume、load | 用 `OPENCODE_CONFIG_CONTENT` 让所有工具先询问；全局配置里的 MCP 和插件没有通用开关 |
| pi | full-access | partial | load | 从不发审批请求，只能开放 full-access（默认关闭）；用户的扩展会加载 |

四个执行器都不把文件读写交给客户端（不使用 ACP 的 fs 能力），所以审批是服务层唯一的把关点；Codex 另有自带沙箱。

### 5.8 ACP 能力对照

| 需要的能力 | ACP 里对应的功能 |
|---|---|
| 选工作区 | `session/new` 的 `cwd` |
| 选模型、推理强度、模式 | 会话配置项（2026-02 稳定）、模型类配置（2026-06 稳定），以及 `session/set_mode` |
| 实时过程 | `session/update`：消息、思考、工具调用及其更新、计划 |
| 审批 | `session/request_permission` |
| 文件读写交给客户端 | 客户端能力 `fs/read_text_file`、`fs/write_text_file` |
| 取消 | `session/cancel` |
| 历史和续接 | `session/list`（2026-03 稳定）、`session/resume`（2026-04 稳定）、`session/load` |

### 5.9 TypeScript 和 Python 怎么分工

- **两种语言平级。** 注册表不区分语言，服务层只看 ACP。
- **选哪种语言：** 要用的 SDK 或框架只有一种语言有，就用那种；两种都有时用 TypeScript，因为现成适配器和主要测试执行器都在 TypeScript 这边。
- **各有一个 kit，提供同样的东西：**
  - 写 ACP agent 的骨架；
  - 发送消息、思考、工具调用、计划和审批请求的辅助函数；
  - 测试工具：启动一个 agent 子进程，记录它发来的更新，按设定自动回答审批，并实现 fs 读写。
- **测试执行器分工：**
  - TypeScript 的 `mock` 覆盖全部测试场景，是服务层集成测试的主力。
  - Python 的 `example` 只覆盖最基本的场景：回显、一次审批后在工作区写文件、可取消的长任务。它证明 Python 这条路是通的，同时也是用 Python 写执行器的示范。

### 5.10 自研 agent（待定，只做设计）

- **形态**：一个独立的 ACP agent 进程，放在 `agents/<typescript|python>/<名字>/`，和现成执行器一样登记进注册表。
- **模型**：
  - TypeScript 版用 AI SDK 7 的 provider 接口；
  - Python 版用 Claude Agent SDK 或 Pydantic AI；
  - 都要同时支持 Anthropic、OpenAI 和兼容接口。
- **工具**：
  - 读写文件、执行命令，通过 ACP 的客户端能力（`fs/*`、`terminal/*`）交给服务层执行，**权限和工作区边界由服务层统一把关**；
  - 外部工具通过 MCP 接入，由会话的 `mcpServers` 指定。
- **状态**：会话历史由 agent 自己按会话 ID 保存，以支持 `session/load`；服务层不依赖它。
- **触发条件**：现成执行器满足不了需求时，再立项实施。比如需要特定的模型组合、自定义工具或成本控制。

### 5.11 目录骨架

```
agents/                              # 执行层：TypeScript 和 Python；先按语言分，因为两边的工具链、锁文件、产物各不相同
├── README.md                        # 执行层说明，以及如何用两种语言新增执行器
├── typescript/                      # TypeScript 执行器（npm workspaces 根）
│   ├── package.json                 # workspaces ["kit", "mock"]；dependencies 锁定 claude-agent-acp、codex-acp、pi-acp
│   ├── package-lock.json
│   ├── tsconfig.base.json
│   ├── kit/                         # @snw/agent-kit：agent 骨架、更新和审批辅助函数、testkit
│   │   ├── package.json
│   │   └── src/
│   └── mock/                        # @snw/mock-agent：测试执行器（bin snw-mock-agent → dist/main.js）
│       ├── package.json
│       └── src/
└── python/                          # Python 执行器（uv workspace 根）
    ├── pyproject.toml               # [tool.uv.workspace] members = ["kit", "example"]；ruff、ty、pytest 配置
    ├── uv.lock
    ├── .python-version              # 3.15
    ├── kit/                         # snw-agent-kit（import snw_agent_kit）：基于 acp 的 agent 骨架和 testkit
    │   ├── pyproject.toml
    │   ├── src/snw_agent_kit/
    │   └── tests/
    └── example/                     # snw-example-agent：示例执行器（命令 snw-example-agent）
        ├── pyproject.toml
        ├── src/snw_example_agent/
        └── tests/
```

以后新增的自定义适配器和自研 agent，按语言放进 `typescript/<名字>/` 或 `python/<名字>/`，同时加入该语言的 workspace。

---

## 6. 交互层（`clients/`，TypeScript）

### 6.1 做什么，不做什么

**做什么**：把服务层的状态和事件呈现给用户，把用户的操作转成 API 调用。用户的操作包括：新建、追问、审批、取消、关闭、改配置。

**不做什么**：不保存业务状态，不直接接触执行器，不做权限判断。

### 6.2 负责的核心

1. **实时渲染**：流式 Markdown、思考过程、工具调用、diff、计划，以及断线后的续传。
2. **审批交互**：醒目、不会漏看，并显示倒计时。
3. **契约一致**：所有界面只通过生成的类型调用 API，不手写接口定义。
4. **体验一致**：网页、TUI、编辑器桥对同一个会话展示的是同一条时间线。

### 6.3 与服务层的契约

- OpenAPI 3.1 由服务层代码导出到 `apps/api/openapi.yaml`。
- 类型和 API 客户端放在 `clients/api-client/`，三个界面共用：
  - 用 `openapi-typescript`（7.13）生成类型，用 `openapi-fetch`（0.17）调用。
  - openapi-typescript 目前只支持 TypeScript 5，而项目用的是 TypeScript 7，所以它单独装在 `clients/openapi-gen/`（配 TypeScript 5.9.3），不进 npm workspaces。
- 「事件 → 时间线」的整理逻辑也在 `api-client` 里，网页和 TUI 共用同一份。
- 实时事件走 SSE：
  - 网页用 `EventSource`（同源，带 cookie）；
  - Node 程序（TUI、run、编辑器桥）用 fetch 读取事件流，用 `eventsource-parser`（4.1）解析。
- 连接方式：
  - Node 程序默认通过 `endpoint.json` 找到 Unix socket，免 token。`undici`（8.14）的 `Agent` 支持 `socketPath`，fetch 可以直接走 socket。
  - 网页走 TCP 加 cookie。

### 6.4 网页

| 组件 | 选型 | 原因 |
|---|---|---|
| 框架 | React 19.3 + TypeScript 7.1 | 生态最大；Markdown、代码、diff、聊天类组件都有现成的；AI 写 React 也最熟练 |
| 构建 | Vite 8 | 开发服务器快。产物输出到 `clients/web/dist`，`make build` 再把它复制进服务层用于嵌入 |
| 路由和数据 | TanStack Router 1.171（在代码里定义路由，不用文件路由插件）+ TanStack Query 5 | 类型安全的路由；缓存、重试、失效处理都现成 |
| 样式和组件 | Tailwind CSS 4.3 + shadcn/ui | shadcn 组件以源码形式复制进项目，不是运行时依赖，可以随意修改 |
| 流式 Markdown | Streamdown 2.8 + Shiki 4 | Streamdown 专为流式输出设计，能正确渲染还没写完的 Markdown；Shiki 负责代码高亮 |
| 测试 | Vitest 5（组件）、Playwright 1.66（端到端冒烟，用本机 Chrome） | — |

**页面**

| 页面 | 内容 |
|---|---|
| 会话列表（首页） | 按状态、执行器、工作区筛选；待审批的会话排在最前并高亮 |
| 新建会话 | 见下面的说明 |
| 会话详情 | 按时间排列的过程：消息、思考（可折叠）、工具调用（参数、输出、diff）、计划。另有审批卡片、追问输入框、取消、关闭、切换模型和模式、复制 curl |
| 执行器 | 每个执行器的可用性、隔离状态、能力、可选值、最近一次探测时间，可以手动重新探测 |
| 设置 | 只读显示允许根目录、并发上限、数据目录 |

新建会话页包括：
- 工作区：输入框、目录浏览器、最近使用；
- 执行器：不可用的置灰，并显示原因和安装提示；
- 模型、推理强度：选项来自探测结果；
- 权限档：选项来自注册表和配置，`full-access` 用红色警示；
- 指令输入：⌘↩ 提交；
- 复制等价的 curl 命令。

**登录**

1. `sn-workbench open` 先通过 Unix socket 申请一次性登录码；
2. 再用浏览器打开 `http://127.0.0.1:8790/auth?code=…`；
3. 服务写入 cookie 后跳转首页，之后网页请求都带这个 cookie。

cookie 的值由 token 派生，换了 token 就自动失效。没登录时，网页提示运行 `open` 命令。

### 6.5 TUI

| 组件 | 选型 | 原因 |
|---|---|---|
| 框架 | Ink 8 + @inkjs/ui 2 | 用 React 写终端界面，和网页同一套写法、同一个 api-client；Claude Code、Gemini CLI 都用 Ink |
| Markdown | marked 18 + marked-terminal 8 | 在终端里把 Markdown 渲染成带颜色的文本 |
| 测试 | ink-testing-library 4 + Vitest | 不需要真实终端就能测界面 |

界面包括：会话列表、会话详情（实时过程）、新建会话表单、审批弹窗（单键选择允许或拒绝）、取消、追问。

启动方式：`sn-workbench tui`。

### 6.6 命令行 run

```sh
sn-workbench run --agent claude --workspace /Users/yang/sinan/sn-workbench \
  --model opus --mode read-only "看看当前项目实现了什么"
```

- 过程实时输出到 stderr，最终结果输出到 stdout。
- 加 `--json` 时，每行输出一个事件。
- 遇到审批时，直接在终端里问用户；没有终端可交互时打印待审批的内容后退出，轮次保持等待，可以在网页或 TUI 里继续审批。
- 退出码：

| 退出码 | 含义 |
|---|---|
| 0 | 成功 |
| 1 | 失败，包括连不上服务、`--timeout` 到期 |
| 2 | 参数错误 |
| 3 | 需要审批但无法交互 |
| 130 | 已取消（包括 Ctrl-C，以及在别处被取消） |

### 6.7 编辑器 ACP 桥

`sn-workbench acp --agent claude`：对编辑器扮演 ACP agent，对服务层扮演普通客户端。它用 ACP 官方 TypeScript SDK 实现，和执行层用的是同一个 SDK。

- 编辑器发来 `session/new` 时，在服务层创建一个会话，工作区用编辑器给的 `cwd`。
- `session/prompt` 在服务层开始新一轮，服务层的事件转换成 `session/update` 回给编辑器。
- 服务层的待审批项转成 `session/request_permission` 发给编辑器，编辑器的选择再提交回服务层。
- 编辑器里的「模式」就是服务层的权限档，只列这个执行器开放的档位；配置项只暴露模型和推理强度。在编辑器里修改时，调用服务层的 PATCH 接口。执行器原生的模式更新不转发给编辑器。
- 会话列表只列这个执行器的会话；加载会话时按顺序回放历史，包括用户发过的指令。
- 它用 ACP TypeScript SDK 2.16 的 `agent()` / `client()` 写法（这一版已经去掉了 `AgentSideConnection`、`ClientSideConnection`）。

**好处**：Zed、JetBrains 等编辑器不用写插件就能使用。这些会话也会出现在网页和 TUI 里，历史、审批和权限策略都由服务层统一管理。

### 6.8 桌面 App（后续）

需要托盘图标、系统通知、全局快捷键时，再用 Tauri 2 包一层同样的网页界面，`sn-workbench` 作为它附带的后台进程。Tauri 的安装包只有几 MB，还可以扩展到移动端。

备选方案：
- Electron：最成熟，但安装包超过 100 MB；
- Wails v3：纯 Go，但各来源对它稳定版的状态说法不一。

### 6.9 目录骨架

```
clients/                             # 交互层：只放 TypeScript（npm workspaces 根）
├── package.json                     # workspaces ["api-client", "web", "terminal", "editor"]
├── package-lock.json
├── tsconfig.base.json
├── api-client/                      # @snw/api-client：三个界面共用
│   └── src/                         # schema.d.ts（生成，入 Git）、client.ts、sse.ts、connect.ts（socket 或 TCP）、timeline.ts（事件→时间线）、testing.ts（测试用：启动临时服务）
├── web/                             # @snw/web：React 网页
│   ├── index.html
│   ├── vite.config.ts               # 产物到 dist/；开发服务器（5679）按 endpoint.json 代理 /api、/auth
│   ├── dev-proxy.ts                 # 校验开发页面的来源和回环地址后附加同一数据目录的 token
│   ├── components.json              # shadcn 配置
│   ├── src/
│   │   ├── main.tsx
│   │   ├── router.tsx
│   │   ├── routes/                  # 首页、新建、会话详情、执行器、设置
│   │   ├── features/                # sessions、session-detail（timeline、tool-call、permission-card、composer）、new-session、agents
│   │   ├── components/              # ui/（shadcn）、markdown、code-block、diff-view、status-badge
│   │   └── lib/
│   ├── tests/                       # Vitest 组件测试
│   └── e2e/                         # Playwright 冒烟测试
├── terminal/                        # @snw/terminal：TUI 和 run 命令（Ink）
│   └── src/                         # main.ts（子命令分发）、tui/、run/
├── editor/                          # @snw/editor：编辑器 ACP 桥
│   └── src/                         # main.ts、bridge.ts
└── openapi-gen/                     # openapi-typescript + TypeScript 5.9.3，单独安装，不在 workspaces 内
```

---

## 7. 整体目录骨架

```
sn-workbench/
├── apps/                            # 服务层：只放 Go（见 4.5）
├── clients/                         # 交互层：只放 TypeScript（见 6.9）
├── agents/                          # 执行层：TypeScript 和 Python（见 5.11）
├── scripts/                         # 开发和维护脚本：shell 和 Python
│   ├── check.sh                     # make check 的执行脚本：依次运行各项检查，输出步骤摘要
│   ├── check-layout.py              # 检查根目录白名单、各目录的语言、层间引用、执行器实测结果的一致性
│   ├── check-drift.sh               # 检查 openapi.yaml 和生成的类型是否与代码一致
│   ├── probe-agent.py               # 用 ACP Python SDK 实测执行器（PEP 723 声明依赖，uv run 运行）
│   ├── user-example.sh              # 用 curl 运行用户示例
│   └── *.py.lock                    # Python 脚本的依赖锁（uv lock --script 生成）
├── docs/                            # 文档：Markdown 和 JSON
│   ├── README.md                    # 文档索引
│   ├── architecture.md              # 本文
│   ├── agents.md                    # 各执行器的实测结论
│   ├── agents.json                  # 同一份实测结果的机器可读版本
│   └── plans/                       # 执行计划（three-layer-rebuild.md）
├── Makefile                         # 唯一开发入口
├── README.md
├── AGENTS.md                        # 唯一的 AI 协作规则
├── CLAUDE.md                        # 指向 AGENTS.md 的链接
├── .gitignore
└── bin/sn-workbench                 # 构建产物（不入 Git）
```

**目录规则**

| 目录 | 放什么 | 不放什么 |
|---|---|---|
| `apps/` | Go 源码，以及它嵌入或导出的配置、SQL、OpenAPI 文件 | TypeScript、Python、shell 源码；界面代码 |
| `clients/` | TypeScript 源码，以及网页需要的 HTML、CSS、配置 | Go、Python、shell 源码；业务状态 |
| `agents/` | TypeScript 和 Python 写的 ACP 执行器及其公共库 | 服务层和界面代码；Go、shell 源码 |
| `scripts/` | 开发和维护用的 shell、Python 脚本 | 产品运行时会用到的代码 |
| `docs/` | Markdown 和 JSON 文档 | 代码；其他文件的副本（比如 OpenAPI 只在 `apps/api/`） |
| 仓库外 `~/.sn/workbench/` | 会话、事件、日志、token、配置 | 代码 |

仓库里没有 `outputs/`、`runs/`、`rules/` 目录，各类产出分别放在：
- 文档：`docs/`；
- 构建产物：`bin/` 和各包的 `dist/`；
- 运行数据：`~/.sn/workbench/`；
- 测试截图和日志：系统临时目录；
- 执行器改动的文件：留在用户选的工作区里。

---

## 8. 跨层约定

- **依赖方向**（由 `scripts/check-layout.py` 在 `make check` 里检查）：

  | 方向 | 允许的方式 | 不允许 |
  |---|---|---|
  | clients → apps | 只走 HTTP；类型由 `apps/api/openapi.yaml` 生成 | 引用 `apps/` 或 `agents/` 的源码 |
  | apps → agents | 运行时通过 ACP 启动执行器 | 引用源码 |
  | apps → clients | 两种：`tui`、`run`、`acp` 子命令启动 clients 的构建产物；构建时把 `clients/web/dist` 复制进 `apps/internal/webui/dist` | 引用源码 |
  | agents | — | 依赖 apps 或 clients |
  | 各层 → scripts | — | 产品运行时依赖 scripts；scripts 可以调用各层的命令 |
- **版本**：不写版本相等的判断。依赖版本都由锁文件固定：
  - Go：`go.sum`；
  - npm：`clients/package-lock.json`、`agents/typescript/package-lock.json`；
  - Python：`agents/python/uv.lock`；
  - 脚本：`scripts/*.py.lock`。

  运行时只做能力探测。
- **ACP 演进**：v2 草案已在 2026-07 发布。ACP 相关代码只放在四处，v2 稳定后集中迁移：
  - `apps/internal/acpclient`；
  - `clients/editor`；
  - `agents/typescript/kit`；
  - `agents/python/kit`。
- **API 演进**：只增加字段和接口，不改变已有字段的含义。必须做破坏性修改时，新增一个接口，旧接口保留一个版本周期。
- **错误**：HTTP 错误用 RFC 9457 格式；事件里的错误带 `code` 和 `message`；错误信息里不包含密钥和环境变量的值。
- **日志**：服务层用 slog 输出结构化日志到 stderr；执行器的 stderr 按会话单独存放。

---

## 9. 开发与运行

**开发命令**：统一通过根目录的 `Makefile`。

| 命令 | 作用 |
|---|---|
| `make setup` | 安装 `clients/`、`agents/typescript/` 的 npm 依赖（包括三个适配器），`agents/python/` 的 uv 依赖，`clients/openapi-gen/`，以及 Go 依赖 |
| `make gen` | 导出 `apps/api/openapi.yaml`，生成 `clients/api-client` 的类型 |
| `make build` | 先构建执行层和交互层的 TypeScript，再把网页产物复制进服务层，最后带 `webembed` 标签编译 `bin/sn-workbench` |
| `make test` | `go test -race`、Vitest（clients 和 agents/typescript）、pytest（agents/python） |
| `make check` | 依次检查：格式和静态检查（gofmt、go vet、ruff、ty、tsc）、test、OpenAPI 一致性、目录语言和层间引用 |
| `make e2e`、`make e2e-web`、`make e2e-real`、`make e2e-user` | 端到端测试：mock 执行器、网页冒烟、真实执行器、用户示例 |
| `make web-dev` | 网页开发服务器（5679） |
| `make start`、`stop`、`restart`、`status`、`logs` | 后台服务管理，实际调用 `bin/sn-workbench` 的同名子命令 |
| `make probe AGENT=<id>` | 用 `scripts/probe-agent.py` 实测一个执行器 |

**使用**

| 命令 | 作用 |
|---|---|
| `bin/sn-workbench open` | 登录并打开网页 |
| `bin/sn-workbench tui` | 打开 TUI |
| `bin/sn-workbench run …` | 命令行执行一个任务 |
| 编辑器配置 | 命令填 `bin/sn-workbench` 的绝对路径，参数填 `acp --agent claude` |

**curl 示例**（走 Unix socket，免 token）

```sh
S=~/.sn/workbench/workbench.sock
curl -sS --unix-socket $S -X POST 'http://local/api/sessions?wait=10m' \
  -H 'Content-Type: application/json' \
  -d '{"agent":"claude","workspace":"/Users/yang/sinan/sn-workbench","model":"opus","mode":"read-only","prompt":"看看当前项目实现了什么"}'
```

`scripts/user-example.sh` 发的就是这个请求，只是模型取值不写死：从探测结果里按显示名找 Opus 5.5。

走 TCP 时，加上 `-H "Authorization: Bearer $(cat ~/.sn/workbench/token)"`，地址改为 `http://127.0.0.1:8790`。

---

## 10. 演进路线

| 阶段 | 内容 |
|---|---|
| v1 | 本文所述：服务层、4 个现成执行器、两种语言的执行层骨架、网页、命令行 run、TUI、编辑器桥 |
| v1.x | 按需用 TypeScript 或 Python 写自定义适配器；每个任务一个 git worktree；为没有沙箱的执行器加系统沙箱（macOS Seatbelt、Linux Landlock）；实现 `terminal/*` 客户端能力；按时间自动清理历史 |
| v2 | 自研 agent；Tauri 桌面 App；ACP v2；通过 Tailscale 等方式远程访问，并配套更强的认证；MCP 服务器的管理界面 |

---

## 11. 实施结果：与执行计划的差异

v1 已按执行计划实施（2026-12-23），每个任务的完成情况见 `docs/plans/three-layer-rebuild.md` 末尾的「执行结果」。和计划不同的地方如下，正文已经按实际实现改过。

**执行器接入**

- Claude 只靠参数和环境变量约束不住：plan、default、acceptEdits 下都会不经审批执行命令和联网。改为受限模式加安全模式，并通过 ACP 的 `_meta` 关闭 bypassPermissions、禁用能绕过审批的工具；因此注册表新增可选字段 `session_meta`，Claude 不开放 full-access。
- 权限档映射在会话新建、续接、加载之后都重新设置，计划里只在开始时设置一次。
- Codex 不开放 ask；Pi 只开放 full-access；OpenCode 没有 ACP 模式，用配置项 mode，并在 plan 里禁用 bash 和 edit。
- 模型和推理强度按配置项的类别（`model`、`thought_level`）查找，不按 id。模型的取值会变：T5 实测时 Opus 5.5 是 `claude-opus-5-5`，运行用户示例时列表里已经没有它，Opus 5.5 变成了 `opus`。所以用户示例按显示名选取值，计划里写死的 `claude-opus-5-5` 不再使用。
- 执行器自己以 `cancelled` 结束一轮时（多见于审批被拒之后），记为 `failed`，错误码 `permission_rejected` 或 `agent_cancelled`。

**服务层**

- 含 `..` 段的路径一律算在工作区外。
- SSE 用自己写的 writer，没有用 huma 的 sse 包。
- 错误码比计划多：`validation_failed`（422）、`method_not_allowed`（405）、`tcp_disabled`、`request_timeout`，以及上面的 `permission_rejected`、`agent_cancelled`。
- 退出时主动关闭还没发请求的连接（浏览器的预连接），否则要多等 5 秒。
- 绑定 Unix socket 时不再在子进程可能启动的窗口里修改进程的 umask。
- 能力探测启动的进程也登记进 `processes` 表（迁移 0002），服务在探测中途被强行杀掉后，下次启动一并清理。
- 探测缓存会自动刷新（4.4.6）：校验时取值不在缓存的列表里，或新会话的配置项和缓存不一致时重新探测。计划里只在启动时和手动时探测，服务常驻期间模型列表一变，新取值就会被拒绝。
- 可以删除会话（`DELETE /api/sessions/{id}?purge=true`，见 4.4.8），网页的会话页有「删除」按钮。计划里 v1 永久保留历史，长期使用时数据库和日志会一直累积。

**交互层**

- ACP TypeScript SDK 2.16 去掉了 `AgentSideConnection`、`ClientSideConnection`，执行层和编辑器桥都改用 `agent()`、`client()`。
- `run` 多一个退出码 2（参数错误）；需要审批但无法交互时以 3 退出，轮次保持等待，不自动拒绝。
- 编辑器桥：模式就是权限档，只暴露模型和推理强度，会话列表按执行器过滤；轮次之外的 update 不实时转发。
- 网页：shadcn 组件生成后不保留 shadcn 包本身；Markdown 不渲染执行器输出里的原始 HTML。

**依赖**

- 新增计划依赖表里没有的：`@testing-library/dom`（`@testing-library/react` 必需的 peer），以及 shadcn 生成组件需要的 `class-variance-authority`、`cn`、`tw-animate-css`。全部是精确版本。

## 附录 A：选型对比

### A.1 服务层语言

| | **Go（采用）** | Rust | TypeScript（Node/Bun） | Python |
|---|---|---|---|---|
| 进程监管和并发 | goroutine 加 context，简单可靠 | tokio 能力强，但异步写法复杂 | 单线程事件循环，够用 | asyncio 容易出错：一处阻塞会卡住整个服务，取消也绕 |
| 分发 | 一个静态可执行文件 | 一个静态可执行文件 | 要带运行时，或打包成较大的文件 | 要带解释器和虚拟环境 |
| 常驻内存（量级） | 10–20 MB | 5–15 MB | 50–100 MB | 50–100 MB |
| 依赖和供应链 | 依赖很少 | 中等 | 依赖多，近年多次大规模投毒 | 中等 |
| 修改成本 | 低 | 高 | 最低 | 低 |
| ACP SDK | 社区版，覆盖全部稳定方法 | 官方 | 官方 | 官方 |

### A.2 执行层自有代码语言

| | **TypeScript（采用）** | **Python（采用）** | Go | Rust |
|---|---|---|---|---|
| 厂商 agent SDK | Claude、Codex、OpenCode、Pi 都有 | Claude 有；Codex、OpenCode 还是测试版；Pi 没有 | 都没有 | 都没有 |
| ACP SDK | 官方 | 官方 | 社区 | 官方 |
| agent 框架 | AI SDK 7、OpenAI Agents SDK | Pydantic AI、LangGraph、ADK | ADK Go 1.0、Eino | 较少 |
| 结论 | 主力：现成适配器、mock、多数自定义适配器 | 需要 Python 生态（Claude Agent SDK、Python agent 框架）时使用 | 缺厂商 SDK | 缺厂商 SDK |

### A.3 交互层和服务层之间的协议

| | **REST + OpenAPI + SSE（采用）** | Connect RPC | WebSocket 上的 JSON-RPC | tRPC / oRPC |
|---|---|---|---|---|
| 用 curl 调用 | 最方便 | 能用，但不直观 | 不方便 | 不方便 |
| 多语言客户端代码生成 | 有 | 最强 | 要手写 | 只支持 TS |
| 结论 | 采用 | 客户端语言很多时再考虑 | 确实需要双向交互时作为补充 | 服务端不是 TS，用不了 |

### A.4 TUI

| | **Ink（采用）** | Bubble Tea v2 | OpenTUI | Ratatui |
|---|---|---|---|---|
| 语言 | TypeScript（React） | Go | Zig 内核 + TypeScript（需要 Bun） | Rust |
| 谁在用 | Claude Code、Gemini CLI | Charm 系工具 | OpenCode | Codex |
| 结论 | 交互层只用 TypeScript；和网页共用 api-client、时间线逻辑和 React 写法 | 交互层不放 Go | 多一个 Bun 运行时 | 语言不符 |

### A.5 目录命名

| 位置 | 采用 | 考虑过 | 理由 |
|---|---|---|---|
| 交互层 | `clients/` | `ui/`、`frontends/` | 这里的程序都是服务 API 的客户端，网页、TUI、编辑器桥都算；`ui/` 容易让人只想到图形界面 |
| 执行层 | `agents/` | `executors/`、`execution/` | 和 ACP 的叫法、API（`/api/agents`）、注册表（`agents.yaml`）用同一个词，一个概念只用一个名字。和根目录的 `AGENTS.md` 名字相近，在 README 里说明 |
| 执行层内部 | 先按语言分（`typescript/`、`python/`） | 按执行器分，两种语言混在同一层 | 两边的包管理、锁文件、虚拟环境、构建产物都不同；命令查找也正好对应两个目录 |

---

## 附录 B：参考资料

- Agent Client Protocol：https://github.com/agentclientprotocol
- ACP Python SDK：https://github.com/agentclientprotocol/python-sdk
- ACP 注册表上线（Zed）：https://zed.dev/blog/acp-registry
- ACP 稳定化公告：https://agentclientprotocol.com/updates（会话配置项、模型类配置、session/list、session/resume）
- ACP 社区库：https://agentclientprotocol.com/libraries/community.md
- coder/acp-go-sdk：https://github.com/coder/acp-go-sdk
- Huma：https://github.com/danielgtaylor/huma
- Ink：https://github.com/vadimdemedes/ink
- uv：https://docs.astral.sh/uv/
- PEP 723（脚本内联依赖）：https://peps.python.org/pep-0723/
- AI SDK 7：https://vercel.com/blog/ai-sdk-7
- Tauri 与 Electron 对比：https://tech-insider.org/tauri-vs-electron-2026/
- 版本核对：2026-12-23 通过 `go list -m -versions`、`npm view` 和 PyPI 获取，见执行计划的 Research Findings
