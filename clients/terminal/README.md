# @snw/terminal：run 命令和终端界面

- `sn-workbench run`：在脚本和终端里执行一轮任务。过程写到 stderr，结果写到 stdout。
- `sn-workbench tui`：终端界面。可以看会话列表和实时过程，也可以新建会话、审批、取消、追问。

两者都由 `sn-workbench` 启动：它确认服务在运行（不在运行就先启动），再用 node 运行 `clients/terminal/dist/main.js`。
`sn-workbench` 自己的参数写在子命令前面，例如 `sn-workbench --data-dir <目录> run …`。数据目录默认是 `~/.sn/workbench`。

## run

```
sn-workbench run --agent <id> [选项] <指令>
sn-workbench run --session <会话 id> [选项] <指令>
```

不带 `--session` 时新建会话，执行一轮。带 `--session` 时对已有会话追问。

指令写成一个参数。多个参数会用空格拼起来。指令写成 `-` 或者不写时，从标准输入读取，这时标准输入不能是终端。

| 选项 | 说明 |
|---|---|
| `--agent <id>` | 执行器，新建会话时必填 |
| `--workspace <目录>` | 工作区，默认是当前目录；相对路径按当前目录解析 |
| `--model <模型>` | 模型，可选值见执行器的探测结果 |
| `--effort <强度>` | 推理强度 |
| `--mode <权限档>` | `read-only`（默认）、`workspace-write`、`ask`、`full-access` |
| `--session <id>` | 对已有会话追问。不能再给 `--agent`、`--workspace`；给了 `--model`、`--effort`、`--mode` 时先修改会话 |
| `--json` | stdout 每行一个事件（JSON），不再输出结果文本 |
| `--no-stream` | 不显示过程，结束时只输出结果 |
| `--timeout <时长>` | 这一轮超过这个时长还没结束，就取消它并以 1 退出。例如 `90s`、`10m`、`1h30m`；只写数字时单位是秒 |
| `--tcp` | 通过 TCP 连接服务（带 token），默认走 Unix socket |
| `-h`、`--help` | 显示用法 |

### 输出

- stdout 只放结果。成功时是最终回答，失败时什么都不写。
- 过程写到 stderr，包括会话和轮次、思考、工具调用、计划、审批、错误。
- 回答会实时显示。stdout 是终端时，回答直接写在 stdout 上，结束时不再重复。stdout 被重定向时，回答实时写到 stderr，结束后再把完整结果写到 stdout。
- 写到终端时按 Markdown 渲染。不是终端时，原样输出纯文本。设置 `NO_COLOR` 可以关掉颜色。
- `--json` 时，stdout 每行是一个事件，格式和 `GET /api/sessions/{id}/events` 返回的一样。stderr 上只有审批、提示和错误。

### 审批

执行器需要审批时（`--mode ask`，或者策略要求询问）：

- 标准输入是终端：在终端里询问 `允许吗？[y/n]`。`y` 允许一次，`n` 拒绝一次。
- 标准输入不是终端：把待审批的内容写到 stderr，然后以 3 退出。内容包括操作、位置、选项、截止时间，以及会话、轮次、审批的 id。这一轮会继续等待，可以在 `sn-workbench tui` 或网页里处理，也可以调用 `POST /api/sessions/{id}/permissions/{pid}`。超过审批时限没人处理，服务按拒绝处理。

### Ctrl-C

按一次 Ctrl-C，先取消这一轮，等服务确认后以 130 退出。再按一次就立即退出，这一轮可能还在服务里运行。

### 退出码

| 退出码 | 含义 |
|---|---|
| 0 | 这一轮成功 |
| 1 | 这一轮失败或被中断，连不上服务，请求被拒绝，或者超时 |
| 2 | 参数错误，或者缺少指令 |
| 3 | 需要审批，但没法交互 |
| 130 | 这一轮被取消（Ctrl-C，或者在别处取消） |

### 例子

```sh
# 在当前目录里只读地看看项目
sn-workbench run --agent claude "看看这个项目实现了什么"

# 结果交给别的命令处理，过程仍然显示在终端上
sn-workbench run --agent codex --workspace ~/code/app "列出所有 TODO" > todo.md

# 指令从文件或管道读取
cat task.md | sn-workbench run --agent claude --mode workspace-write

# 只要事件：每行一个 JSON
sn-workbench run --agent claude --json "解释 main.go" | jq -r 'select(.type == "turn.finished") | .data.result_text'

# 在脚本里：需要审批时停下来，交给人处理
sn-workbench run --agent claude --mode ask --timeout 30m "修复失败的测试" < /dev/null
case $? in
  0) echo 完成 ;;
  3) echo "等待审批：在 sn-workbench tui 里处理" ;;
  130) echo 已取消 ;;
  *) echo 失败 ;;
esac

# 对上一个会话追问（会话 id 在 stderr 的第一行）
sn-workbench run --session ses_XXXX "再补上单元测试"
```

## tui

```
sn-workbench tui [--tcp]
```

标准输入和标准输出都要是终端。界面在终端的备用屏幕上，退出后恢复原来的内容。Ctrl-C 随时退出。

### 会话列表

等待审批的会话排在最前，标题栏显示有几个会话在等。其余的按更新时间排列，每 2 秒刷新。

| 按键 | 作用 |
|---|---|
| ↑ ↓（或 k j） | 选择 |
| 回车 | 打开会话 |
| n | 新建会话 |
| s | 按状态筛选（全部、启动中、就绪、运行中、已断开、失败、已关闭，循环切换） |
| a | 按执行器筛选（循环切换） |
| r | 立即刷新 |
| q、Esc | 退出 |

### 会话详情

实时显示每一轮的指令、回答（Markdown）、思考、工具调用、计划、审批记录和错误。有待审批项时，底部弹出审批框，显示操作、位置、选项和剩余时间。

| 按键 | 作用 |
|---|---|
| a | 允许（仅本次） |
| d | 拒绝（仅本次） |
| 1–9 | 选择审批框里的某个选项，例如「总是允许」 |
| / | 输入追问，回车发送，Esc 取消。输入时审批的按键不起作用 |
| c | 取消这个会话里运行中和排队中的轮次 |
| ↑ ↓、PgUp PgDn | 滚动 |
| g、G | 跳到最上面、回到最下面 |
| q、Esc | 返回列表 |

### 新建会话

字段和网页一致：工作区、执行器、模型、推理强度、权限档、标题、指令。打开时光标在「指令」上，其他字段已经填好默认值：工作区是启动 tui 的目录，执行器是第一个可用的，权限档是只读。

| 按键 | 作用 |
|---|---|
| Tab、↓ / Shift-Tab、↑ | 下一个 / 上一个字段 |
| ← →、空格 | 切换执行器、模型、推理强度、权限档 |
| 回车 | 到下一个字段；在「指令」上创建会话 |
| Esc | 返回列表 |

- 指令留空时，只创建会话，不开始执行。
- 工作区可以写 `~` 开头的路径，或者相对于启动目录的路径。
- 选到不可用的执行器时，界面显示原因和安装方法，这时不能提交。

## 开发

在 `clients/` 下：

| 命令 | 说明 |
|---|---|
| `npm run build -w @snw/terminal` | 编译到 `dist/` |
| `npm run typecheck -w @snw/terminal` | 类型检查 |
| `npm test -w @snw/terminal` | 单元测试，用假的服务（`src/testing/`）和 ink-testing-library |
| `npm run test:e2e -w @snw/terminal` | 端到端测试：在临时目录里启动真实服务和 mock 执行器，通过 `bin/sn-workbench` 运行 run，再让 TUI 接上同一个服务。需要先 `make build` |

代码结构：`src/run/` 是 run 命令，`src/tui/` 是终端界面（Ink），`src/lib/` 放两者共用的格式化、Markdown、审批和连接逻辑。
