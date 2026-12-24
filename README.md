# sn-workbench

sn-workbench 是一个本机 AI 执行底座：在你选定的工作区里，用 Claude Code、Codex、OpenCode 或 Pi 执行任务。可以通过 curl、网页、命令行 `run`、TUI 或编辑器操控，过程实时可见，改文件、执行命令之前可以审批。执行器统一经 ACP 接入，会话和历史保存在 `~/.sn/workbench/`。

## 环境要求

- macOS 或 Linux
- Go 1.27 以上
- Node.js 22.19 以上和 npm
- uv（会自动准备 Python 3.15）
- 至少一个已登录的执行器：`claude`、`codex`、`opencode` 或 `pi`
- 只有跑网页的端到端测试时才需要 Chrome

## 安装

```sh
make setup   # 安装依赖：npm（执行层、交互层）、uv（Python 执行器）、Go 模块
make build   # 构建执行层和交互层，再编译内嵌网页的 bin/sn-workbench
```

拉取新代码后重新运行 `make build`，再 `bin/sn-workbench restart`。

## 启动和停止

```sh
bin/sn-workbench start    # 在后台启动；已在运行时直接返回
bin/sn-workbench status   # 进程号、运行时长、版本、连接方式；不在运行时退出码为 3
bin/sn-workbench open     # 在浏览器里打开网页（自动登录）
bin/sn-workbench logs -f  # 跟踪服务日志
bin/sn-workbench stop     # 停止
bin/sn-workbench doctor   # 检查运行环境：数据目录、配置、端口、构建产物、node、执行器
```

`make start`、`make stop`、`make status`、`make logs` 效果相同。

服务同时监听两处：

- Unix socket `~/.sn/workbench/workbench.sock`：权限 0600，只有你自己能连，不需要 token；
- TCP `127.0.0.1:8790`：给浏览器用，需要 token 或登录 cookie。

`open` 会取一个一次性登录码（60 秒内有效），打开 `http://127.0.0.1:8790/auth?code=…`，浏览器拿到 cookie 后就不再需要它。`open --print-url` 只打印网址。

## 用 curl 执行任务

走 Unix socket，不需要 token。先查 Claude 当前的模型取值和显示名（取值会变，见[执行器和权限档](#执行器和权限档)一节末尾；这里用了 jq）：

```sh
S=~/.sn/workbench/workbench.sock
curl -sS --unix-socket $S http://local/api/agents | jq -r '.agents[] | select(.id=="claude")
  | .config_options[] | select(.category=="model") | .options[] | "\(.value)\t\(.name)"'
```

用显示名为「Opus 5.5」的取值执行任务，等结果（最多 10 分钟）。写这份说明时它是 `opus`：

```sh
curl -sS --unix-socket $S -X POST 'http://local/api/sessions?wait=10m' \
  -H 'Content-Type: application/json' \
  -d '{"agent":"claude","workspace":"/path/to/project","model":"opus","mode":"read-only","prompt":"看看当前项目实现了什么"}'
```

返回 `{session, turn, pending_permissions}`，结果在 `turn.result_text`，状态在 `turn.status`（`succeeded`、`failed`、`canceled`……）。

`scripts/user-example.sh` 把这两步合在一起：按显示名选 Opus 5.5，在本仓库里执行这条指令，成功时打印会话 ID 和结果。

其他用法：

| 想做的事 | 请求 |
|---|---|
| 实时看过程（SSE） | 把 `?wait=10m` 换成 `?stream=1` |
| 不等，立刻返回 | 去掉 `?wait`，返回 202 和 `{session, turn}` |
| 追问 | `POST /api/sessions/<会话ID>/turns`，body `{"prompt":"…"}`，同样支持 `?wait`、`?stream=1` |
| 查看会话 | `GET /api/sessions/<会话ID>`；列表 `GET /api/sessions?agent=claude` |
| 订阅事件 | `GET /api/sessions/<会话ID>/events`，请求头 `Accept: text/event-stream`；断线后带 `Last-Event-ID` 续传 |
| 审批 | `POST /api/sessions/<会话ID>/permissions/<审批ID>`，body `{"optionId":"…"}`；待审批的列表在 `pending_permissions` 里 |
| 取消 | `POST /api/sessions/<会话ID>/cancel` |
| 关闭会话 | `DELETE /api/sessions/<会话ID>`：结束执行器进程，历史保留 |
| 删除会话 | `DELETE /api/sessions/<会话ID>?purge=true`：先关闭，再删除轮次、事件、审批记录和 stderr 日志，不能恢复 |
| 执行器和可选值 | `GET /api/agents`：可用性、开放的权限档、模型和推理强度的可选值 |
| 完整接口 | `GET /api/openapi.json`，或 `bin/sn-workbench openapi`；仓库里的副本是 `apps/api/openapi.yaml` |

走 TCP 时，地址改为 `http://127.0.0.1:8790`，并加上 token：

```sh
curl -sS http://127.0.0.1:8790/api/sessions \
  -H "Authorization: Bearer $(cat ~/.sn/workbench/token)"
```

出错时返回 `application/problem+json`，`code` 字段说明原因，例如 `agent_unavailable`、`mode_not_supported`、`invalid_option_value`（`detail` 里列出允许的取值）、`session_busy`。

## 命令行和 TUI

```sh
bin/sn-workbench run --agent claude --model opus "看看当前项目实现了什么"
bin/sn-workbench run --agent codex --mode workspace-write --workspace /path/to/project "修复失败的测试"
bin/sn-workbench run --session <会话ID> "继续"                   # 对已有会话追问
bin/sn-workbench run --agent claude --json "用一句话说明这个目录"  # stdout 每行一个事件
bin/sn-workbench tui                                             # 终端界面
```

- `run` 默认权限档是 `read-only`，工作区默认是当前目录。过程写到 stderr，最终结果写到 stdout，可以直接接管道。
- `--model` 填执行器的取值；不在当前列表里时以 1 退出，并列出全部可选取值。
- 需要审批时：终端里用 y/n 回答；stdin 不是终端时，打印待审批的内容并以 3 退出，轮次保持等待，可以在网页或 TUI 里继续审批。
- 退出码：0 成功；1 失败（包括连不上服务）；2 参数错误；3 需要审批但无法交互；130 已取消（Ctrl-C 会先取消当前轮次）。
- TUI：`n` 新建，回车打开，`/` 追问，`c` 取消，`a` 允许，`d` 拒绝，`1`–`9` 选具体选项，`q` 返回或退出。

完整说明见 [`clients/terminal/README.md`](clients/terminal/README.md)。

## 编辑器

`bin/sn-workbench acp --agent <执行器>` 在 stdio 上扮演一个 ACP agent。以 Zed 为例，在 `settings.json` 里加：

```json
{
  "agent_servers": {
    "sn-workbench (claude)": {
      "type": "custom",
      "command": "/path/to/sn-workbench/bin/sn-workbench",
      "args": ["acp", "--agent", "claude"]
    }
  }
}
```

编辑器里开的会话在网页里也能看到和继续。默认权限档是 `ask`，可以加 `--mode <权限档>`。限制见 [`clients/editor/README.md`](clients/editor/README.md)。

## 执行器和权限档

每个会话选一个权限档，服务层按它自动处理执行器的审批请求：

| 权限档 | 读文件 | 改工作区内的文件 | 改工作区外的文件 | 执行命令 | 联网 |
|---|---|---|---|---|---|
| `read-only` | 允许 | 拒绝 | 拒绝 | 拒绝 | 拒绝 |
| `workspace-write` | 允许 | 允许 | 拒绝 | 拒绝 | 拒绝 |
| `ask` | 允许 | 问你 | 拒绝 | 问你 | 问你 |
| `full-access` | 允许 | 允许 | 允许 | 允许 | 允许 |

- 表格是服务层对执行器审批请求的处理。Codex 在 `read-only`、`workspace-write` 下会在自带的沙箱里直接执行命令，不发审批请求；沙箱拦住工作区外的写入和联网。
- 联网在 `read-only`、`workspace-write` 下可以用配置 `policy.allow_fetch: true` 放开。
- `full-access` 默认关闭，要在配置里设 `policy.allow_full_access: true`。
- 只有实测能可靠做到的档位才对一个执行器开放：

| 执行器 | 开放的权限档 | 说明 |
|---|---|---|
| `claude` | read-only、workspace-write、ask | 以受限模式运行：没有执行命令的工具和 WebFetch，文件工具只能访问工作区 |
| `codex` | read-only、workspace-write、full-access | 命令在 Codex 自带的沙箱里执行；ask 档做不到「执行前先问」，所以不开放 |
| `opencode` | 全部四档 | |
| `pi` | full-access | Pi 从不发审批请求，只能开放 full-access |

模型取值来自执行器自己，而且会变：Claude 的别名 `opus` 在同一天里先后显示为 Opus 5.5 和 Opus 5.6，`claude-opus-5-5` 这样带版本号的取值也出现过又消失。以当前的探测结果为准：`GET /api/agents`，或网页的执行器页（鼠标停在可选值上显示取值）。服务启动时探测一次，之后在两种情况下自动重新探测，离上次探测至少隔 5 分钟：
- 请求里的 `model`、`effort` 不在缓存的列表里时，先重新探测一次再判定，所以执行器新增的取值不用重启服务就能用；
- 新会话里执行器返回的配置项和缓存不一致时，在后台重新探测，网页上的可选值随之更新。

想立即刷新，在执行器页点「重新探测」或 `POST /api/agents/<id>/probe`。各执行器的实测记录见 [`docs/agents.md`](docs/agents.md)。

## 配置和数据目录

数据目录默认是 `~/.sn/workbench/`，可以用 `--data-dir` 或环境变量 `SN_WORKBENCH_HOME` 换到别处。sn-workbench 只读写这个目录，不碰 `~/.sn` 下的其他内容。如果你用的其他工具会整体清理 `~/.sn`，请把 `SN_WORKBENCH_HOME` 设到别处。

| 路径 | 内容 |
|---|---|
| `workbench.db` | 会话、轮次、事件、审批（SQLite） |
| `workbench.sock` | Unix socket（0600） |
| `token` | TCP 用的 token（0600） |
| `endpoint.json` | 服务的连接方式，客户端靠它找到服务 |
| `config.yaml` | 可选的用户配置 |
| `logs/server.log` | 服务日志 |
| `logs/sessions/<会话ID>.stderr.log` | 执行器的 stderr，排错时先看这里；删除会话时一起删除 |

配置文件的查找顺序：`--config`、`SN_WORKBENCH_CONFIG`、`~/.sn/workbench/config.yaml`，没写的字段用内置默认值（见 [`apps/conf/defaults.yaml`](apps/conf/defaults.yaml)）。常用的几项：

```yaml
listen:
  tcp: 127.0.0.1:8790          # 写 "" 不开 TCP（网页随之不可用）
workspace_roots: ["~"]         # 只允许在这些目录下选工作区
policy:
  allow_full_access: false
  allow_fetch: false
limits:
  max_running_turns: 3         # 同时运行的轮次
  approval_timeout: 10m        # 审批超时后按拒绝处理
agents_file: ""                # 换成自己的执行器注册表（整体替换 apps/conf/agents.yaml）
```

改配置后运行 `bin/sn-workbench restart`。

## 常见问题

- **执行器显示未登录或不可用**：在终端里先启动一次对应的工具并完成登录（例如 `claude`、`codex login`）。网页的执行器页和 `GET /api/agents` 会显示原因和安装提示，登录后点「重新探测」。
- **TLS 或证书错误**：公司代理或自签证书时，在启动服务的环境里设置 `NODE_EXTRA_CA_CERTS=<证书文件>` 或 `NODE_USE_SYSTEM_CA=1`，然后 `restart`。这两个变量会透传给执行器。
- **端口 8790 被占用**：在配置里改 `listen.tcp`，或者写 `""` 只用 Unix socket。`doctor` 会报告端口状态。
- **socket 路径过长**：Unix socket 路径不能超过 100 字节。把 `SN_WORKBENCH_HOME` 换到更短的路径，或在配置里设置 `listen.unix`。
- **提示「未构建：先运行 make build」或网页还是旧的**：运行 `make build`，再 `bin/sn-workbench restart`。
- **找不到执行器或网页文件**：可执行文件按自己的位置（`bin/` 的上一级）找仓库。把它复制到别处时，在配置里设置 `root_dir` 为仓库路径。
- **任务失败**：看轮次的 `error.code` 和 `logs/sessions/<会话ID>.stderr.log`。

## 开发

规则和命令见 [`AGENTS.md`](AGENTS.md)。常用的：`make test`（单元测试）、`make check`（格式、静态检查、测试、OpenAPI 一致性、目录规则）、`make e2e`（端到端，mock 执行器）、`make web-dev`（网页开发服务器，127.0.0.1:5679）、`make probe AGENT=<id>`（实测一个执行器）。

## 目录

| 目录 | 职责 | 语言 |
|---|---|---|
| `apps/` | 服务层：HTTP API、会话管理、ACP 客户端、进程监管 | Go |
| `clients/` | 交互层：网页、TUI 和 run 命令、编辑器 ACP 桥 | TypeScript |
| `agents/` | 执行层：ACP 执行器及其公共库 | TypeScript、Python |
| `scripts/` | 开发和维护脚本 | shell、Python |
| `docs/` | 文档 | Markdown、JSON |

## 文档

见 [`docs/README.md`](docs/README.md)。
