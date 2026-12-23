# 执行层

执行层放 ACP 执行器及其公共库，按语言分两个目录：

| 目录 | 内容 | 工具链 |
|---|---|---|
| `typescript/` | `@snw/agent-kit`、`@snw/mock-agent`，以及三个 ACP 适配器的精确版本依赖 | npm workspaces |
| `python/` | `snw-agent-kit`、`snw-example-agent` | uv workspace |

服务层按 `apps/conf/agents.yaml` 的注册表启动执行器，命令的查找顺序是：绝对路径、`typescript/node_modules/.bin/`、`python/.venv/bin/`、`PATH`。所以注册表不需要区分执行器用什么语言写。

## TypeScript（`typescript/`）

npm workspaces 根，成员 `kit`、`mock`。三个现成适配器是根 `package.json` 的精确版本依赖，`make setup` 后命令在 `node_modules/.bin/`：`claude-agent-acp`、`codex-acp`、`pi-acp`。

| 目录 | 包 | 内容 |
|---|---|---|
| `kit/` | `@snw/agent-kit` | `runStdioAgent`、`sendText` 等辅助函数，ACP SDK 以命名空间 `acp` 导出；子路径 `@snw/agent-kit/testkit` 提供 `spawnAgent` |
| `mock/` | `@snw/mock-agent` | 测试执行器，命令 `snw-mock-agent`（`dist/main.js`） |

ACP SDK（`@agentclientprotocol/sdk` 2.16.0）用 `agent()`、`client()` 注册处理函数并建立连接，旧的 `AgentSideConnection`、`ClientSideConnection` 已经移除。

**新增现成适配器**：在 `typescript/` 运行 `npm install --save-exact <包>@<版本>`，提交 `package.json` 和 `package-lock.json`，再在 `apps/conf/agents.yaml` 登记命令名（服务层会在 `node_modules/.bin/` 找到它）。

**新增自写执行器**：新建 `<名字>/` 并加入根 `workspaces`；`package.json` 只依赖 `@snw/agent-kit`（`*`），`bin` 指向 `dist/main.js`，入口第一行写 `#!/usr/bin/env node`。用 `acp.agent()` 注册处理函数，`runStdioAgent(() => app)` 运行；用 testkit 写 Vitest 测试，驱动构建产物。

**mock 场景**：指令第一行写 `scenario:<名称> [参数]`，不写时为 echo。状态目录为 `SNW_MOCK_STATE_DIR`（默认 `<系统临时目录>/snw-mock-agent`），其中 `calls.jsonl` 记录客户端发来的每个请求（含原始参数和结果）和通知。`SNW_MOCK_NO_LOAD=1`、`SNW_MOCK_NO_RESUME=1` 分别关掉 load、resume。

| 场景 | 行为 |
|---|---|
| `echo` | 按 8 个字符切片回显；回复带 `usage`，并发 `usage_update` |
| `think` | 两段思考，再两段消息 |
| `tools` | read 工具调用 → completed → plan → 消息 |
| `edit-in` / `edit-out` | 申请编辑 `<cwd>/mock.txt` / `/tmp/snw-mock-outside.txt`，允许后经 `fs/write_text_file` 写入 |
| `exec` / `fetch` / `switch` | 申请 execute / fetch / switch_mode（switch 允许后切到 acceptEdits） |
| `fs-direct` | 不经审批写 `<cwd>/mock-direct.txt` |
| `fs-read [line] [limit]` | 经 `fs/read_text_file` 读 `<cwd>/mock.txt`（补充场景） |
| `env` | 每行一个收到的环境变量名，不含取值 |
| `slow [毫秒]` | 每 100 毫秒一个片段，默认 30 秒；取消后以 cancelled 结束 |
| `burst` | 连发 100 个片段 `[000]`…`[099]` |
| `crash` | 发一个片段后以退出码 3 退出 |
| `error` | 回复 JSON-RPC 错误 -32603 |

## Python（`python/`）

uv 虚拟工作区（根 `pyproject.toml` 没有 `[project]`），`.python-version` 为 3.15，`requires-python >=3.13`：

| 成员 | 包（导入名） | 内容 |
|---|---|---|
| `kit/` | `snw-agent-kit`（`snw_agent_kit`） | `run_stdio`、辅助函数、`testkit` |
| `example/` | `snw-example-agent`（`snw_example_agent`） | 示例执行器，命令 `snw-example-agent` |

安装：在 `python/` 运行 `uv sync --all-packages --locked`，命令装到 `python/.venv/bin/`。检查：`uv run pytest`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run ty check`。

**用 kit 写 Python 执行器**

1. 新建 uv 成员（加进根 `pyproject.toml` 的 `members`），依赖 `snw-agent-kit`（`[tool.uv.sources] snw-agent-kit = { workspace = true }`），在 `[project.scripts]` 声明命令。
2. agent 类在 `on_connect(conn)` 保存连接，实现 `initialize`、`new_session`、`prompt`、`cancel`；其他 ACP 方法按 `acp.Agent` 的同名签名按需实现，每个方法都收 `**kwargs`。不要继承 `acp.Agent`：SDK 只路由真实存在的方法，没实现的回复 Method not found。
3. 在 `prompt` 里用 `send_text`、`send_thought`、`start_tool_call`、`update_tool_call`、`send_plan`、`request_permission` 发更新和审批。`locations` 写绝对路径，服务层按 kind 和 locations 做决定；收到 cancel 后尽快返回 `cancelled`。
4. 入口 `main()` 调 `run_stdio(Agent())`。stdout 只走 ACP 消息，日志写 stderr。
5. 测试用 `testkit.spawn(command, cwd=tmp, on_permission=testkit.pick("allow_once"))` 启动装好的命令，断言 `updates`、`permissions`、`fs_calls`，只用临时目录。
6. 接入服务层前先用 `make probe` 实测，再登记到 `apps/conf/agents.yaml`。

**示例执行器**：不支持 load、resume，支持 `session/close`；配置项 `model`（category model）只有 `example-small`；没有原生模式。指令第一行写 `scenario:<名称>` 选场景，不写时为 echo：

| 场景 | 行为 |
|---|---|
| `echo` | 全文切成最多 4 段回显，以 end_turn 结束，用 `PromptResponse.usage` 报告用量 |
| `edit-in` | 申请编辑 `<cwd>/example.txt`（kind edit，四个选项）；允许后经 `fs/write_text_file` 写入，拒绝时消息里含 rejected |
| `slow` | 30 秒内每 0.5 秒输出一段；收到 `session/cancel` 立即以 cancelled 结束 |
