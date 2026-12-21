# 专家工作台

一套工作台管理多个专家。每个 Task 绑定一个 Workspace 和创建时冻结的流程。工作台的编排助手可调用 LLM API 修改草稿、查询和控制任务。步骤由配置在 Stage 上的执行器完成，Python 持有执行权、接纳结果和恢复记录。

## 启动和使用

从仓库根目录执行以下命令。首次准备开发环境时安装 Python 和前端依赖。

```sh
.bin/agent_python doctor --fix
npm --prefix ui ci
make start
```

访问 [本机控制台](http://127.0.0.1:5678)。默认 API 位于本机 8765 端口。可用 `make start API_PORT=18765 WEB_PORT=15678` 指定端口。Shell 客户端使用同一后端。

```sh
scripts/expert.sh services
scripts/expert.sh chat
scripts/expert.sh chat --resume 已有会话ID
scripts/expert.sh catalog
scripts/expert.sh workspace basic-example info
scripts/expert.sh workspace basic-example list '{"page":1,"pageSize":20}'
```

终端对话使用 `curl` 和 `jq`。它与浏览器共享会话、草稿、权限确认和任务记录，输入 `/exit` 可离开会话。

在「设置」里配置编排助手的请求地址和模型。密钥放在工作台进程环境或仓库本机的 `.env`，设置页填写环境变量引用，例如 `${MY_API_KEY}`。支持 OpenAI Chat Completions、OpenAI Responses 和 Anthropic Messages。运行环境可用 `PI_EXPERT_LLM_BASE_URL`、`PI_EXPERT_LLM_PROTOCOL`、`PI_EXPERT_LLM_MODEL` 和 `PI_EXPERT_LLM_API_KEY` 覆盖本机设置。升级时，工作台将数据库里的旧密钥迁入当前用户配置目录下的私有 `.env` 并保留引用，设置接口的 `envFile` 返回实际路径。查询任务和直接运行已发布流程可独立使用。

对话页可以选择专家及编排或问题解决角色。编排会话可编辑、保存和发布流程草稿。在「流程」可以查看和导出已发布版本，在「任务」可以查看专家任务、Runtime 执行记录、阶段进度和交付。浏览器确认卡绑定操作目标和 Run，同一张卡再次提交会返回原回执。

「资产」展示所选项目的知识、文档、Skill、已有输出及专家 Task 交付物。可预览文本和下载文件。工作台只读取本仓显式登记的项目，新页面默认使用 global。

显式登记的项目可以使用 `/api/p/<project>/…` 查询原记录。`/api/…` 专家接口指向全局工作区。会话、流程、确认卡和任务按项目存储，对话模型连接由同一台工作台共享。

编排助手可检索已登记 Workspace 和设置中允许的读取目录。目录搜索支持文本和正则表达式，逐个文件检查权限。读取大文件时可用返回的 `nextOffset` 接续 UTF-8 内容。

## ACP 任务会话

在「任务 → 新建 ACP 任务」填写资料目录和目标。通用任务可选择 Codex、Claude 或 Pi 及模型。已登记的流程沿用各 Stage 的工具、模型和 Skill 快照。通用任务用独立 Attempt 目录交付，资料目录供读取。已登记步骤可另行声明可写业务路径。当前需使用业务 Task ID 解析器或专属执行器扩展的流程，仍从原 Workspace 入口运行。

### 从浏览器执行一次任务

1. 打开[本机任务列表](http://127.0.0.1:5678/tasks?project=global)，点击「新建 ACP 任务」。测试普通目录时，可以在目录里放一份 `brief.md`，把目标填为「阅读 brief.md，把其中的校验词原样写入 result.md」。选好执行工具，点「开始执行」。
2. 浏览器进入带有任务 ID 的会话地址，可以核对实际采用的资料目录。「执行步骤」显示每步的工具、实际使用的模型和状态。「执行记录」显示派发、工具调用和接纳进度。可以保存地址，也可以从任务列表重新打开。
3. 需要改变执行要求时，选择「整个任务及后续步骤」或一个正在执行的 Attempt，填写「补充要求」并发送。任务级要求会出现在本页，并进入后续步骤的输入。执行记录分别显示排队和实际投递回执。
4. 遇到权限请求时，核对完整操作、网络和文件范围后再答复。超长、含凭据或范围不明的请求只能拒绝。「查看权限回执」显示请求 ID、选择和送达状态。已领取但尚未确认写入适配器连接的决定需要核对。「取消执行」作用于页面加载的 Run。关闭标签页后，任务继续在本机宿主运行。
5. 在「已接纳的交付文件」按 Stage 和 Step 找到对应的 `result.md`。点击「查看正文」在当前页阅读，或点击「下载」保存工作台已接纳的版本。文件正文在点击时加载。

如果任务页显示「异常待恢复」，可点击「核对执行记录」。工作台按本次 Run 校验原请求、候选结果和文件摘要，列出副作用仍待确认的 Attempt ID。用户可以据此核对实际发生的写入。这个操作仅核对已有执行。

Python 使用项目虚拟环境中的 `agent-client-protocol`。运行主机需要 Node.js、已登录的执行工具和相应的 ACP 适配器。工作台先在仓库私有安装目录查找适配器，再检查服务进程的 PATH。下列 Pi 和 Claude 适配器支持已发布 Stage 的工具白名单。Pi 需要支持 `auth print-bearer-token` 的本机 CLI，Codex 使用本机 `codex app-server`。宿主管理 Pi 和 Codex 的凭据交接，Claude 使用原登录存储，每次 Attempt 单独保存会话与缓存。

macOS 使用 sandbox-exec 限定读取、写入和本机网络访问。Linux 需要 bubblewrap 和 pasta，分别挂载本步可见路径并创建独立网络命名空间。执行器读取资料目录、已接纳的上游输入和运行依赖，不能连接宿主的回环控制服务。仅部署在宿主回环地址上的模型或代理也受此限制。

```sh
.bin/agent_python doctor --fix
npm install --prefix .venv/acp-adapters --no-save --no-package-lock \
  @agentclientprotocol/codex-acp@2.5.0 @agentclientprotocol/claude-agent-acp@0.115.0 pi-acp@0.0.35
```

浏览器和终端共用主会话，可以一边运行、一边从另一端查看或干预。以下命令中的 ID 取自首次启动的输出。退出 watch 或关闭网页后，独立的 Python 宿主继续运行。

```sh
session=$(scripts/expert.sh acp start --cwd /path/to/material --runner codex '阅读需求，交付实现建议')
scripts/expert.sh acp start --workspace my-expert '按登记的流程执行'
scripts/expert.sh acp watch "$session"
scripts/expert.sh acp steer "$session" '补充要求，后续步骤都要遵守'
scripts/expert.sh acp steer "$session" --attempt "$attempt" '仅补充本分支'
scripts/expert.sh acp answer "$session" "$permission" "$option"
scripts/expert.sh acp receipt "$session" "$permission"
scripts/expert.sh acp cancel "$session"
```

对外的 ACP v1 WebSocket 地址为 `/api/acp`，项目地址为 `/api/p/<project>/acp`。连接先发送 `initialize`，通过 `session/new` 创建主会话，再用 `session/prompt` 提交目标。每个 Attempt 单独绑定工具签发的子会话 ID。重新连接使用原目录、主会话 ID 和 `session/load`。Workbench 在加载回复前回放已保存的进度。通过 `_meta.workbench.after` 可指定已读事件序号；`GET /api/acp/sessions/<id>` 可查询原目录、状态和交付链接。

权限决定通过 `session/request_permission` 单次交还给原 Attempt。任务级或分支级补充使用 `_workbench/steer`，停止使用 `session/cancel` 或带回执的 `_workbench/cancel`。这些操作校验加载时的 Run。适配器声明可实时插入时，页面显示实际投递回执，其它适配器在同一子会话的下一回合处理。任务级补充同时进入后续步骤的输入快照。

`_workbench/state` 携带首批交付或 `fetchSnapshot` 标记。收到标记时重新 GET 会话状态，用 `nextFile` 作为 `offset`，带上 `run_id` 从会话的 `/files` 子路径读取后续交付。会话的 `/permissions?request_id=<ID>` 返回该项权限回执。CLI 的 start 和 answer 以宿主确认作为成功退出条件，断线时可用 watch 或 receipt 核对。

每次派发只用 `request.md` 交接。它以一行一条记录列出输入快照和已接纳的上游文件，同名文件按来源 Attempt 区分。实际首轮提示最多附带 8 KiB 的指令和路径，执行器可分页读取完整清单。每次接纳要求实际存在非空 UTF-8 `result.md`。普通步骤直接写 Markdown，需要附件和 Batch 的步骤可使用 YAML front matter 中的 `artifacts` 和 `batches`。使用终态脚本的步骤另在头部填写宿主返回的 `callId`。工作台将文件内容连同 Run、Attempt、子会话身份和摘要冻结后，才推进下一步。

macOS ACP 宿主默认从系统信任域与公共 TLS 根清单的交集中导出 CA，并纳入本机明确对 TLS 服务端生效的私有 CA。按应用或主机限制、被拒绝的根会从通用 PEM 中排除。运维显式设置的 `SSL_CERT_FILE` 优先；Pi 使用 Node 的 OpenSSL CA 模式加载该文件。

## 登记现有 Workspace

登记时提供自己的业务 Workspace。Python 读取其中的 `expert.yaml`、`workflow.yaml`、Agent、Skill、上下文与显式声明的业务脚本。业务脚本使用其声明的本机解释器。该命令可重复执行，已有 Task 继续使用其冻结的流程。

```sh
scripts/expert-import.sh --workspace /path/to/business-workspace --name my-expert
scripts/expert.sh workspace my-expert help
scripts/expert.sh workspace my-expert start '{"input":"本次任务输入"}'
scripts/expert.sh workspace my-expert status '{"taskId":"返回的 Task ID"}'
scripts/expert.sh workspace my-expert result '{"taskId":"返回的 Task ID"}'
```

Pi 使用本机 `pi --mode rpc`，Codex 使用本机 `codex app-server`，Claude 使用 `claude-agent-sdk`。使用前按相应工具的方式完成登录。每个 Attempt 创建独立会话，并把会话 ID 绑定到步骤。Stage 可指定模型、提供方和推理级别。

Pi 使用 macOS 的 `sandbox-exec` 或 Linux 的 `bwrap` 限制当步写入范围。Linux 的业务路径须预先存在，以便挂载。Pi 在每次 Attempt 专用的临时目录中读取账号和模型配置。

业务步骤可以声明输入映射、文件、上游 Batch 和并行执行。Task 内的业务文件在 Python 私有工作副本中交接。显式声明的 Workspace 共享业务路径可供不同 Task 使用，按步骤声明区分只读和可写，已接纳的产物按内容冻结。带 `completion` 映射的步骤可以选择 Skill 目录中随专家登记的脚本，由 Python 传入业务输入文件、捕获终态 JSON stdout 并保存调用回执。独立的 `invoke` 入口按 Workspace 声明直接运行脚本，适合文本统计、查询等确定性操作。

## 接续历史 Task

先停止原 Workspace 的任务调度并释放原 Writer。当前偃师将权威状态保存在业务 Workspace 的 `tasks/<Task ID>/state.json`，外部私有分区中的 `workspace.json` 记录 Workspace 归属。导入命令读取原文件，新的任务状态写入工作台。接管后由新工作台继续调度该任务。

```sh
scripts/expert-import.sh --workspace /path/to/business-workspace --name my-expert \
  --task my-task
scripts/expert.sh workspace my-expert status '{"taskId":"my-task"}'
scripts/expert.sh workspace my-expert continue '{"taskId":"my-task","expectedRunId":"上一步返回的 Run ID"}'
```

`--task` 可重复。要导入全部历史 Task，可显式指定 `--history-root /path/to/business-workspace`。带归属记录的独立归档也可作为来源。只指定 `--workspace` 时仅登记专家。导入器核对 Workspace 归属、权威状态摘要、原进程与 Writer 退出证据、当前 Run 的请求和已提交文件。无法核实的回执会阻止接管。原 Task ID 和 Run ID 保留，Python 接续时增加 Writer 代次。

宿主退出后，`repair` 会核对已落盘的候选回执。可恢复的已停止任务会继续执行。失败任务可使用工作台模型单独做只读诊断，明确的暂时性失败可在同一 Run 内重试，源码和业务归因不明的问题交给操作者。查询结果请使用 `status` 或 `result`。从头 `restart` 创建新 Run，指定 `stage` 时保留已成功提交且产物可验证的前缀。业务副作用未获终态确认时，工作台记录不确定的 Attempt，供操作者核查。

## 数据位置

新入口位于偃师中心的「模型」和「任务」页。`SN_WORKBENCH_RUNTIME_MODE` 管理旧专家工作台，默认值为 `active`。用 `drain` 重启后，专家入口停止受理新消息、新 Task 和新业务调用；已有 Run 可以继续、答复审批或取消，已受理消息仍可按原请求 ID 核对回执。排空后用 `read-only` 重启，可从原项目入口查询历史。请保留原数据目录、交付文件与 SQLite WAL。

常规服务启动和重启会在停止旧 API 前核对将失去控制入口的项目。若有在途 Task 或等待处理的会话，先在原服务排空，或在 `configs/projects/` 显式登记对应项目后使用 `drain`。切到 `read-only` 时会核对所有项目。

同一服务的通用 Runtime 由独立入口管理。在上述两种迁移模式下，`POST /api/runtime/runs` 仍可提交 Run，`POST /api/config/runtime` 仍可写入配置。整台服务下线前需单独停止这些入口的调用并排空 Runtime Run。

默认私有数据目录为 `runs/global/api/state/current/experts/`，可用 `SN_EXPERT_DATA_DIR` 独立配置。全局历史沿用该目录，业务项目数据位于其 `projects/<project>/` 子目录。各项目的 SQLite 保存专家定义、会话、修订、Task、Attempt 和交付字节，`tasks/` 保存各宿主的运行目录。项目的 `catalog/<名称>.md` 可以补充设计器 Skill。显式发布本机文件可通过 `SN_EXPERT_PUBLISH_ROOTS` 设置允许的根目录，多个目录按系统路径分隔符分隔。发布时复制正文和引用的本地附件。
