---
design_id: agent-python-unified-entry-and-app-owned-runtimes
design_type: workflow-contract
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-15
---

# 统一入口与应用实体化重构（agent-python unified entry and app-owned runtimes）

## 目标与非目标

目标（对应五条指令与三项已确认决策 answer-4fc220e2）：

1. `.bin/agent_python` 成为仓库唯一执行入口：单一可执行文件，内置命令 id 路由与 `-m <module>` 双形态，收敛 venv 定位、PYTHONPATH 与依赖检查；`scripts/agent-run` 在全部调用面迁移完成后退役。
2. 全仓消灭直调 `.py` 与透传 wrapper（`.bin/` 薄 wrapper 除外）：227 处 `scripts/agent-run python`、README/契约/rules 中 `python3 <path>.py` 直调、各 app `cmd/` 壳全部迁移（evidence-initial-1）。
3. apps 实体化：`wb.agent→apps/agent`、`wb.api→apps/api`、`wb.knowledge→apps/knowledge`、`wb.schedule→apps/schedule`、`wb.task→apps/workspace/task`、`wb.guanlan→apps/guanlan`（Python 侧归并）；`shuheng/content→apps/content`、`baigong/lark→apps/lark`、`baigong/lark_knowledge→apps/lark_knowledge`。app 持有代码 + conf 机器资产 + tests。
4. project 独立：`shuheng/`、`baigong/`、`guanlan/` 收缩为数据 + knowledge + rules + skills 资产，零 `.py`、零 `import apps.*`；仅可依赖 apps.workspace 平台底座与 wb-* 功能调用面。当前反向依赖 `shuheng/content/shared/card_renderer.py:21 → apps/content/conf/templates` 在迁移后消除。
5. skill 独立：skill 目录自含 SKILL.md + references + agents（scripts 仅允许实质实现，禁止透传）；不依赖其它 project skill；底层调用统一经 `.bin/agent_python <command-id>` 或 repo `scripts/`。
6. 独立性由机器门禁固化，不依赖文档约定。
7. 同步改写契约与规则资产，不留双事实。

非目标：

- 不改变 skill 业务语义、产物契约与 outputs/runs 数据落点。
- 不迁移或重命名项目数据、knowledge、outputs、runs 历史。
- 不提供退役入口（`scripts/agent-run` 与 `python` 透传 id）的长期兼容层；过渡薄委托已于 Phase 5 随调用计数清零删除，未保留任何兼容 shim。
- 不引入新业务功能；guanlan 遗留三项（定时任务直连、wb/guanlan 落位、stock 命名）由迁移本身消解或随 Phase 4 处理。
- 不改变 guanlan Go 实现的语言与技术栈（go.mod/internal/pkg 不动，仅迁移其 Python 侧与入口形态）。

## 当前事实

（本节为设计时基线快照；其中 `wb/` 路径属迁移前事实，wb/ 顶级包已随 retire-wb-package 设计整体迁入 `apps/workspace/`。）

- 入口面：`scripts/agent-run python` 227 处；命令 id 形态 lark-runtime 56、guanlan-runtime 56、wb-learning 55、wb-finalize 23、content-runtime 23、wb-design 16、lark-knowledge 16、wb-rules 15、config-doctor 7、wb-repo 2、kb-runtime 2（evidence-initial-1；本轮复核 config-doctor 实测 12 处，含 validate.sh 与 managers entrypoint，差异以复核为准）。
- `cmd/` 下共 25 个文件（本轮复核；evidence-initial-1 记 24，差 1 为 Go 源漏列）：16 个脚本壳 + 9 个 Go 文件。脚本壳分布——apps/agent 6：agent、wb-design、wb-finalize、wb-learning、wb-repo、wb-rules；apps/content 1：content-runtime；apps/knowledge 1：kb-runtime；apps/schedule 1：scheduler.py；apps/workspace 3：config-doctor、fact-owner、workspace-path；apps/guanlan 1：smoke.sh；baigong/lark 2：lark-runtime、lark-remote-assistant；baigong/lark_knowledge 1：lark-knowledge。Go 文件——apps/guanlan/cmd/guanlan-api/main.go；apps/guanlan/cmd/guanlan-runtime/ 的 main.go、close_workflow_command.go、data_command.go、domain_commands.go 4 个源文件 + 4 个 _test.go。guanlan app 是 Go 实现，agent-run 以 `go -C apps/guanlan run ./cmd/<name>` 路由其命令 id（agent-run:236-243），证明命令 id 路由已是任意 argv 模板。
- agent-run 的可执行路径回退分支（agent-run:250-258，`$cmd`/`$WB_ROOT/$cmd` 可执行即 exec）现存唯一机器调用方是 task-bindings `shuheng-media-ingest`（command 为 `apps/knowledge/cmd/kb-runtime` 全路径）；其余命中均为注释、历史产物或已注册命令 id。
- task-bindings 9 条：lark×3 已直连命令 id；`wb-lifecycle` 为 `-m` 形态；`shuheng-media-ingest` 直连 `apps/knowledge/cmd/kb-runtime` 路径；guanlan×3、wb-governance-review 为命令 id 形态。
- 布局：`wb/{agent,api,cli,guanlan,knowledge,schedule,task,workspace}`；project 代码包 3 个（`shuheng/content`、`baigong/lark`、`baigong/lark_knowledge`，均自 wb 迁入）；project→app 反向依赖 2 处。`wb/guanlan` 仅 providers.py、worker.py 两个 Python 模块。
- 环境管理现状（代码核验 `wb/workspace/paths.py:176-238`）：`wb_python()` 定位 `.venv/bin/python`，缺失时回退当前解释器；`ensure_wb_python()` 在非 agent-run 上下文先 execv 到 `scripts/agent-run`，否则 re-exec 目标 python 并注入 PYTHONPATH。**两者均不创建 venv、不安装依赖**；仓库有 `requirements.txt`，`.venv` 已存在（3.14.6），但依赖安装目前无自动机制；`scripts/validate.sh:16-19` 仅在 `.venv` 存在时前置 PATH。`ensure_wb_python` 现存调用方：14 个 cmd 壳（16 壳中 smoke.sh 与 config-doctor 不含）+ 2 个 skill 实质脚本（`workbench/wb-create-skill/scripts/scaffold_skill.py`、`skills/shuheng/campaign-assets/scripts/build_qr_posters.py`）。`wb_python`/`wb_python_cmd` 另有 12 处内部代码调用方（本轮全量复核）：`wb/agent/{knowledge_client,skill_doctor}`、`wb/cli/{workbench_service,workbench_smoke}`、`wb/schedule/registry`、`wb/task/content_delivery`、`baigong/lark/{doc_publish_common,env,runner}`、`baigong/lark_knowledge/{sync_auto,sync_cli}`、`apps/knowledge/cmd/kb-runtime`（自派生），用途均为构造子进程解释器命令。
- 契约基线：boundary contract 已按 no-wrapper 规则改写（机器触发以契约履行为准）；shuheng 9 skill 已验证契约履行独立性；baigong lark 已删 22 个透传 wrapper。
- 门禁：`scripts/validate.sh --quick`、`apps.workspace.cli.validate_root_layout`、`apps.agent.skill_doctor lint`、`validation_selector`；AGENTS 要求落位语义变化先改 `workspace.yaml` 与 validator。

## 目标架构与 owner

### 1. 执行入口层：`.bin/agent_python`

怎么做：单一可执行文件（bash + 内嵌逻辑），职责收敛为四项，全部自含、不依赖任何 Python 包：

(a) **venv 定位与引导**：优先 `.venv/bin/python`；不存在时首跑自动执行 `python3 -m venv .venv`（在 `.venv.tmp.$$` 创建后原子 rename，并发首跑安全；venv 创建无网络副作用故允许隐式执行）。定位失败显式报错退出，**不静默回退系统 python**（修复现状 `wb_python()` 的静默回退缺口）。
(b) **依赖检查**：以 `requirements.txt` 的 sha256 对比 `.venv/.requirements-hash`；不一致或缺依赖导致 import 失败时 fail fast，并提示唯一安装入口 `.bin/agent_python doctor --fix`。**不自动 pip install**（网络副作用不进隐式路径）。
(c) **PYTHONPATH 注入**：repo 根，幂等 prepend。
(d) **命令 id 路由**：查 `apps/workspace/conf/agent-commands.yaml`（`<command-id> → argv 模板`，workspace owner 机器数据；支持 `python -m <module>`、`go -C apps/guanlan run ./cmd/<name>`、`bash <script>` 三类，现 agent-run 路由表整体迁入并删除代码内映射）。`-m` 直达形态始终可用；`--print-root/--print-python` 自省形态保留。

**过渡期 argv 契约（Phase 1-4 专用，Phase 5 退场）**：227 处 `scripts/agent-run python …` 调用面无法一次迁移，故 agent-commands.yaml 在过渡期登记 `python` 前缀透传命令 id——`python` → venv python，余下 argv 原样透传（含 `-m`、脚本路径与 stdin heredoc 形态）。`scripts/agent-run` 因此可降级为**零转换**薄委托（`exec .bin/agent_python "$@"`，行为等价的关键即此前提）。agent-run 的可执行路径回退分支（agent-run:250-258）**不迁入** agent_python：其唯一机器调用方 `shuheng-media-ingest` binding 在 Phase 1 与其它 bindings 一并切换为 `kb-runtime` 命令 id，路径回退分支随 agent-run 本体在 Phase 5 删除。`python` 命令 id 与路径回退均为过渡形态，登记为 Phase 5 入口 lint 的禁止/清零对象（见机器门禁 3）。

**裸脚本启动契约（常驻）**：agent_python 四类形态均不接受 `.py` 路径（指令 3“入口不要 .py”）。2 个 skill 实质脚本（`workbench/wb-create-skill/scripts/scaffold_skill.py`、`skills/shuheng/campaign-assets/scripts/build_qr_posters.py`）以常驻命令 id 启动：agent-commands.yaml 登记 `scaffold-skill`、`campaign-assets-qr`，argv 模板指向脚本绝对/相对路径并注入 PYTHONPATH；脚本内 `ensure_wb_python` 自 re-exec 逻辑删除。

`doctor` 子命令：只读检查（venv 存在、requirements hash 一致、命令 id 表可解析、入口 lint 抽查），供 validate.sh 与 CI；`--fix` 在 `.venv/.lock` flock 下执行 `pip install -r requirements.txt` 并写 hash，是全仓唯一依赖安装入口。

为什么：入口唯一化才能“方便管理”；bootstrap 自含使入口无循环依赖；venv 创建幂等原子、依赖安装显式化，填补现状“依赖安装无自动机制”的缺口（代码核验见当前事实）；路由表是机器数据而非代码，agent_python 保持零业务知识；argv 模板复用 agent-run 已验证的 go/bash 路由形态，guanlan Go 命令无需改造。过渡期 argv 契约显式化后，Phase 1 的薄委托是可判定的行为等价（全部现存形态——命令 id、`python` 前缀、自省 flag——都由 agent_python 原样接受），不依赖隐式兼容。

### 2. apps 功能域实体层

怎么做：`apps/` 成为 PEP 420 namespace package，每个 app 为 Python 包（`apps/<id>/__init__.py`）：实现模块 + `conf/`（机器资产，含从 project 迁入的 templates/schema）+ `tests/`（测试随实现走）+ `app.json` + README。现有 16 个 Python/脚本 `cmd/` 壳删除，命令 id 由 agent_python 经 argv 模板直达（Go 命令目录 `apps/guanlan/cmd/` 保留，为 Go 惯例布局而非 wrapper）。迁移映射：`wb.agent→apps.agent`、`wb.api→apps.api`、`wb.knowledge→apps.knowledge`、`wb.schedule→apps.schedule`、`wb.task→apps.workspace.task`、`wb.guanlan→apps.guanlan`（Python 侧并入后删除 `wb/guanlan`）、`shuheng/content→apps.content`、`baigong/lark→apps.lark`、`baigong/lark_knowledge→apps.lark_knowledge`。全部 `git mv` 保历史。

为什么：满足指令 1“apps 承担更多、不只做壳”；app=功能域可执行实体，project=数据边界，职责正交；`apps/content/conf/templates` 与实现同包后，card_renderer 的 project→app 反向依赖自然消除。

### 3. 平台底座与 wb-* 功能对齐

两个用户确认口径的显式 reconciliation：q1-3 所述“wb/ 仅留 wb-* 共享实现与根 validator”中的“wb-* 共享实现”，指 **wb-* 功能的调用面**（经 `.bin/agent_python wb-design ...` 等命令 id 暴露），其物理实现（design_controller、skill_doctor、validation_selector 等，原居 `wb/agent/`）随 `wb.agent→apps.agent` 迁移——与 clarify-2 目标 3/4 及“apps 实体化”一致，不构成冲突。

落位收敛（retire-wb-package 设计之后）：`wb/` 顶级包整体退役，平台底座是 `apps/workspace/` 顶层模块——paths 纯路径工具、write_policy、run_journal、project_scope、fact_owner、lifecycle 等以显式 `PLATFORM_BASE` 清单管理（deny-by-default，底座扩张必须进清单）；根级 validate/doctor 治理面在 `apps/workspace/cli/`。`apps.workspace.paths` 不持有 `ensure_wb_python`/`wb_python`/`wb_python_cmd`（re-exec 语义唯一归 `.bin/agent_python`，消除双事实；保留 `WB_ROOT`、`wb_venv_python` 纯函数供 doctor 类工具读取）。**内部子进程派生语义**：子进程解释器一律 `sys.executable`——父进程已由 agent_python 引导在 venv 内运行，继承同一解释器即正确语义。治理面 validator 的调用方向均为**命令 id**（validate.sh、CI、schedule 经 `.bin/agent_python config-doctor` 等调用），不经 Python import 跨界。

“wb-* 功能”豁免与依赖 lint 允许清单（可机械裁决；**project 零 .py 规则（机器门禁 1，收窄为未登记子树零代码）优先于本清单**，未登记 project 子树因此无 import 形态、不设允许项）：

1. skill 目录实质脚本与 `apps.<id>` 允许 import `apps.workspace` 底座清单内模块（含聚合形态）；允许经 `.bin/agent_python <command-id>` 或 repo `scripts/` 调用任何 app。
2. skill 目录禁止 import 清单外 `apps.*`、`apps.workspace.cli`、project 包与其它 project skill。
3. `apps.<id>` 禁止 import 其它 `apps.<j>` 内部模块与一切 project 包（app-no-project-import）；跨 app 走 `apps.workspace` 底座或命令 id。
4. 平台底座模块禁止 import 清单外 `apps.*`、project、skill（platform-base-no-upward-import，依赖方向不变）。
5. 登记的 project 代码包 `<project>/apps/<domain>`（baigong-lark-apps 契约）允许 import 平台底座、本域、同项目其它登记包；对平台 app 的跨域引用须在 `PROJECT_APP_AGGREGATIONS` 显式豁免；禁止跨项目与 skill（project-app zone 各规则）。

为什么：把指令 4 的三个豁免动词（统一写目录、runs 状态、wb-* 功能）落到具体包与调用面，依赖 lint 才有封闭的判定规则；允许清单仅保留可达项（skill 实质脚本与 apps 下层），无死规则；task 服务与 workspace owner 同包（`apps.workspace.task`），消除跨 owner 引用。

### 4. project 数据层

怎么做：三个 project 目录删除全部 `.py` 与代码包登记（workspace.yaml `project_code_packages` 摘除），保留 knowledge/、outputs/、runs/、rules/、documents/ 与 CLAUDE/AGENTS 规则文件；rules 中 `python3 <path>.py` 示例改 `.bin/agent_python` 形态。

为什么：project 零代码即零依赖，指令 4 的验证从“约定不引用”变为“结构上无引用”。

### 5. skill 层

怎么做：skill 目录只含 SKILL.md + references + agents（+ 实质 scripts，禁止透传 wrapper）；全部调用面改为 `.bin/agent_python <command-id> [args]`。2 个含 `ensure_wb_python` 的 skill 实质脚本经常驻命令 id 启动（`scaffold-skill`、`campaign-assets-qr`，见入口层裸脚本启动契约；脚本内删除自 re-exec 逻辑）。`configs/skills.yaml`、`skill-routing.yaml`、`skills/index.json` 同步再生成。

为什么：skill 独立性来自资产、调用面与契约履行（journal/grant/写门禁/产物契约），实现共享归 app 实体，不向 skill 目录复制代码；调用面统一到 agent_python 后，skill 与 app 之间只剩命令 id 一条耦合线，由路由表管理。

## 核心流程（实施阶段，依赖排序）

- Phase 0 门禁先行：workspace.yaml 登记新布局（apps 包、project 零代码、`.bin/agent_python`、agent-commands.yaml）；`validate_root_layout` 新规则（本阶段标记过渡入口 deprecated 但不拒绝）；新增依赖/入口 lint（允许清单见上）；agent-commands.yaml 由现 agent-run 路由表生成（含过渡期 `python` 前缀透传 id）。
- Phase 1 入口落地：`.bin/agent_python` 实现 + doctor + 单测；`scripts/agent-run` 降级为零转换薄委托（`exec .bin/agent_python "$@"`）；agent-commands.yaml 登记过渡期 `python` 透传 id 与常驻 `scaffold-skill`、`campaign-assets-qr`；task-bindings 全量切换（含 `shuheng-media-ingest` 由路径形态改 `kb-runtime` 命令 id、`wb-lifecycle` 由 `-m` 形态改命令 id）；validate.sh、Makefile、`scripts/` 内部 runner 切换到 agent_python；scheduler 重装载并 doctor 回读。
- Phase 2 wb→apps：按映射 `git mv` 六个包，import 与命令 id 映射全量更新，测试随迁；每包迁移后跑域测试 + 该 Phase 涉及命令 id `--help` 冒烟。
- Phase 3 project→apps：三个代码包迁入对应 app，`project_code_packages` 摘除，project 收缩；apps/content 吸收 conf/templates 同包化；shuheng 域测试全量回归。
- Phase 4 skill 调用面：所有 SKILL.md/references 切 `.bin/agent_python`；skill 目录残留脚本清理；skills.yaml/skill-routing/index 再生成；stock 命名遗留随本阶段处理。
- Phase 5 收口与退役：boundary contract 按新落位重写（三原则语义保留）；AGENTS 落位节经 wb-rules 更新；script-ownership、README 家族、rules 直调示例改写；launchd plist 以新入口重注册；agent-commands.yaml 删除 `python` 过渡 id；**以 `rg 'scripts/agent-run'` 计数=0 为前置门禁删除 agent-run（路径回退分支随之消亡）**；全仓残留扫描验收。

每 Phase 结束为独立提交边界，仓库保持绿色；绿色定义 = `validate.sh --quick` + 受影响域测试 + **本 Phase 变更涉及的命令 id 逐一 `--help` 冒烟 + SKILL.md/references 无失效入口路径扫描**（skill 调用面纳入门禁，修复旧定义盲区）。

## 配置与存储契约

- `apps/workspace/conf/agent-commands.yaml`：命令 id → argv 模板映射，唯一注册源；新增命令只改此文件。
- outputs/runs 落点解析（`apps.workspace.project_scope`、`configs/skills.yaml#skills.<id>.data`）不变；run journal、write_policy 行为不变。
- task-bindings command 数组统一为 `[".bin/agent_python", "<command-id>", ...]`（相对 repo 根）。
- `skills/index.json` 由 skill_index（迁 apps.agent 后为新模块路径）再生，不手工维护。
- 依赖契约：`requirements.txt` 是 .venv 依赖唯一清单；安装只经 `.bin/agent_python doctor --fix`；hash 记录在 `.venv/.requirements-hash`（Git 忽略）。

## 机器门禁（独立性固化）

1. project 零代码：`shuheng|baigong|guanlan` 下不得存在 `.py`（白名单：无）。本规则优先级高于依赖 lint 允许清单。
2. 依赖 lint（允许清单见“平台底座”节 4 条规则）。
3. 入口 lint：全仓禁止 `python3? .*\.py` 与 `scripts/agent-run python` 直调形态（例外清单：`.bin/`、`.venv`、测试 fixture 内嵌数据、第三方目录）。**分级激活**：Phase 0-4 期间旧形态命中为 deprecation warning（doctor 记数、`validate.sh --quick` 不阻断），Phase 5 转为 error——过渡期 SKILL.md/references/README 仍含旧形态，硬禁会打断每 Phase 绿色定义。Phase 5 追加：`python` 前缀透传命令 id 的登记与调用均为禁止形态（随 agent-run 删除一并清零）。project 零 .py（规则 1）与依赖方向（规则 2）自对应 Phase 落地即 error，不分级。
4. 既有门禁延续：validate_root_layout、config-doctor、skill_doctor、validation_selector、scheduler doctor；validate.sh 前置 `agent_python doctor` 只读检查。

## 失败与恢复

- venv/bootstrap 失败：agent_python 显式报错退出（含修复命令提示），不静默回退系统 python。
- 依赖漂移：requirements hash 不一致时 doctor 报错并给出 `--fix` 命令；fail fast 不降级。
- agent-run 过渡：Phase 1-4 期间以零转换薄委托保持行为等价，Phase 5 计数归零后删除；期间任何调用面断裂被每 Phase 的命令 id 冒烟与入口路径扫描捕获。
- 迁移按 Phase 提交，任一 Phase 验证失败回滚该 Phase 提交，不跨 Phase 回滚。
- scheduler 切换窗口：先停任务 → 改 bindings → 重装载 → doctor 回读新命令与下次触发时间；失败即回滚 bindings。
- launchd 重注册失败：plist 落盘但未加载时 doctor 阻断并给出手动加载命令。

## 安全边界与授权

- 本设计改变的是入口、代码落位与门禁，不改变各 skill 的 execution grant、写门禁、run journal 与产物契约语义；迁移不触碰 secret 载体（`.env`、`configs/local/`）与远端凭据。
- 本设计仅产出 pending 设计。是否进入实施由 confirm gate 的用户显式授权（`--confirm-design --implementation`）决定，controller 与用户裁决；本设计不记载、不推断任何会话内持续授权，也不预置实施时序。
- 本机签名 key、registry 与 Python runtime 的安全边界（同 UID 一致性/防重放，非对抗恶意代码）不变。
- launchd 重注册只改命令路径与参数，不改变任务身份、时间表与数据边界。

## 验证

- 门禁：validate_root_layout（新规则）、依赖/入口 lint、`agent_python doctor`、config-doctor、skill_doctor、scheduler doctor 全绿。
- 功能：各 app 域测试全量（apps/content、apps/lark、apps/lark_knowledge、apps/knowledge、apps/schedule、apps/workspace、apps/agent、apps/api、apps/guanlan Go tests）+ shuheng e2e + wb-* skill 冒烟（wb-design doctor、wb-rules dry-run 等）+ go test ./...（guanlan）。
- 验收扫描：`rg 'scripts/agent-run'` 计数 0；`rg 'python3? [-/A-Za-z].*\.py'` 命中仅例外清单；project 目录 `.py` 计数 0；`.bin/agent_python --help`、`<command-id>`、`-m`、doctor 四形态实测。
- 回读：task-bindings 与 launchd 回读一致；skills/index.json 与 skills.yaml 投影一致；`ensure_wb_python`/`wb_python`/`wb_python_cmd` 调用方清单为空（re-exec 唯一归 agent_python，子进程派生唯一归 `sys.executable`）；`scaffold-skill`、`campaign-assets-qr` 命令 id 实测可启动。

## 关键取舍

- 硬切 vs 双入口：过渡期一个版本的零转换薄委托 + 计数归零门禁后硬切。长期兼容 shim 会形成两套事实，违背“方便管理”初衷。
- apps namespace package vs src 布局：选 apps namespace，迁移面最小且 `-m apps.<id>.<mod>` 可读。
- 命令 id conf 注册 vs agent_python 内置：选 conf。入口零业务知识，注册成为可审查机器数据；argv 模板沿用 agent-run 已验证形态（含 go run）。
- venv 自动创建 vs 依赖自动安装：创建自动（幂等原子、无网络），安装显式（doctor --fix 唯一入口）。网络副作用不进隐式路径。
- 测试随 app：延续“测试跟底座”，project 不再持有测试。
- `scripts/` 保留：repo 内部维护脚本与 runner 仍有价值（指令 5 豁免），只切换其解释器调用形态。

## 边界决定（原未决问题的收敛结果）

1. `apps/lark_knowledge` 保持独立 app，不并入 `apps/lark`：对应 lark-knowledge skill 的独立 data 边界；如需物理合并须另行设计（boundary contract 已登记 lark/lark_knowledge 域融合豁免）。
2. `ui/` 不纳入本次 apps 实体化范围：仅登记依赖入口，前端代码不迁移。
3. guanlan Go 命令保留 `go run` 形态：预编译二进制入 `.bin/` 属性能优化，量级需要时另行处理。
