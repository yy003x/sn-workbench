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

顶部选择项目，对话页选择专家及编排或问题解决角色。编排会话可编辑、保存和发布流程草稿。在「流程」可以直接使用「资料整理」或导出已发布版本。在「任务」查看本项目的专家任务和 Runtime 执行记录，进入详情查看阶段、交付和可用操作。浏览器确认卡绑定操作目标和 Run，同一张卡再次提交会返回原回执。

「资产」展示所选项目的知识、文档、Skill、已有输出及专家 Task 交付物。可预览文本、下载文件，或将完整的短文本带入「资料整理」的输入框，核对后提交。项目优先读取本仓的 `configs/projects/*.yaml`，也可直接读取同级 `ai-workbench` 登记的业务项目。可通过 `SN_WORKBENCH_PROJECT_SOURCE` 指定该资料仓；项目知识、文档和 Skill 在原目录维护。其定时计划仅展示资料仓声明的启用状态。

有项目的 Web 请求使用 `/api/p/<project>/…`，原 `/api/…` 专家接口仍指向全局工作区。会话、流程、确认卡和任务按项目存储。对话模型连接由同一台工作台共享。Shell 可用 `SN_EXPERT_PROJECT=shuheng scripts/expert.sh services` 查看书衡项目的专家。导入 Workspace 时传 `--project shuheng` 可指定归属。

编排助手可检索已登记 Workspace 和设置中允许的读取目录。目录搜索支持文本和正则表达式，逐个文件检查权限。读取大文件时可用返回的 `nextOffset` 接续 UTF-8 内容。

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

默认私有数据目录为 `runs/global/api/state/current/experts/`，可用 `SN_EXPERT_DATA_DIR` 独立配置。全局历史沿用该目录，业务项目数据位于其 `projects/<project>/` 子目录。各项目的 SQLite 保存专家定义、会话、修订、Task、Attempt 和交付字节，`tasks/` 保存各宿主的运行目录。项目的 `catalog/<名称>.md` 可以补充设计器 Skill。显式发布本机文件可通过 `SN_EXPERT_PUBLISH_ROOTS` 设置允许的根目录，多个目录按系统路径分隔符分隔。发布时复制正文和引用的本地附件。
