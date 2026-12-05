---
design_id: baigong-lark-apps
design_type: workflow-contract
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-15
notes: 2026-08-17 lark skill 域拆分——lark-workflow 退役,拆为 lark-docs/lark-meeting/lark-im/lark-data/lark-report-flow(场景组合),lark 为 manager 域 internal 注册;正文已同步当前事实,残余 lark-workflow 字样仅为历史落点(outputs/runs 零迁移)或沿革审计引用。
---

# baigong lark 域垂直迁移至项目 apps 并两期分层

## 目标与非目标

目标（依据 clarify-1 与用户两轮决策；round-2 按 review-1 findings 0/2/6 修订）：

1. 通用落位规则化：**跨项目共享域归 `apps/<id>/`，单项目域归 `<project>/apps/<domain>/`**。经 evidence-initial-1 E2 消费方核查，lark（含 lark_knowledge）仅被 baigong 的两个 skill、3 个 baigong scheduler 任务与 launchd 助手消费，shuheng/guanlan/平台 api 零消费，属 baigong 单项目域，整体迁入 `baigong/apps/`。
2. 独立性按口径 (a) 机械化：代码归属清晰 + **平台 apps 对 `baigong.*` 反向 import 为零**（新增 lint 规则）；`apps.workspace` 平台底座与 `.bin/agent_python` 仍是运行前提。
3. 调用面影响收敛为「**零语义改动**」：命令 id（lark-runtime/lark-knowledge/lark-remote-assistant）与调用形态全部不变（49 处命令 id 形态调用保持）；skill 文档文本 diff 限定为两类机械改写——`-m` 直调行模块路径更新（11 处）与 `apps/lark`/`apps.lark` 路径指针替换（约 40 行，逐文件计数见 E2c）。本口径取代 clarify 验收「skill 文档零改动」的字面表述：路径指针指向被迁移文件，零文本改动不可达成，且用户既有决策禁止以 wrapper 形态保留旧路径（review-2 finding 1）。
4. 两期实施：Phase A 搬家（git mv 保历史、行为等价、不做内部分层）；Phase B 分层（`lark_cli` 原子 API 层、`lark_runtime` 组合层、`lark_assistant` 交互层，包名用下划线形态保证可 import）。
5. lark-knowledge 索引构建通过 wb-knowledge 的命令/stage 边界调用，无 wb-* 时降级兜底（markdown 同步包 + manifest，doctor/journal 标记 degraded）。
6. schedule 触发器留平台 scheduler（apps/schedule 不动、不 fork）；lark 任务语义随域归属 baigong：**Phase A 即把 3 个 lark 任务的 `owner_app` 更新为 `baigong`**（与 guanlan 任务的项目级 owner 语义一致），不封装进 skill、不新建 lark-schedule app。

非目标：

- 不要求 baigong 脱离平台仓库自含运行（口径 a：调度、agent_python、平台底座均为前提）。
- Phase A 不做 lark-cli 分层重构、不改模块内部结构、不迁移数据与 knowledge/outputs/runs 历史。
- 不改变 lark 业务语义、报告产物、远程助手行为、grant/run journal/写门禁语义（skill 身份在 runtime 层履行的契约不变）。
- 不动 guanlan/shuheng 现有落位；通用规则本轮只在 lark 域落地。
- `lark-runtime schedule` 类 CLI 动词不列入既定范围：仅当出现真实手动触发需求时另行小设计（review-1 finding 6，最小性）。

## 当前事实

见 evidence-initial-1：E1 布局与规模（apps/lark 87 py + conf 资产 + tests；apps/lark_knowledge 14 py；无外部 lark-cli 二进制；两 skill 目录零脚本）；E2 消费方矩阵（跨域 import：lark→apps.agent 5 处、lark_knowledge→apps.knowledge 2 处；反向：knowledge 测试消费 lark_knowledge；命令注册表/managers/scheduler bindings/skill 调用面统计）；E3 落位机制（project_code_packages schema 限 2 段路径、python_owner 值域、entry_surface zone 与聚合豁免、PLATFORM_BASE 18 模块、无反向依赖 lint）；E4 契约与历史（boundary contract 三原则与资产表、skeleton Owner 表、统一入口契约边界决定 1、baigong/lark 曾为 project code package 后迁入 apps/ 的反转背景）；E5 运行面（launchd、scheduler scope、测试落位）。

E2b（round-3 复核修正，review-2 finding 1）——`-m` 模块直调入口全量清单，共 **11 处**：

- `skills/baigong/lark-workflow/SKILL.md:113-115、156-158`：6 处 `.bin/agent_python -m apps.lark.remote_remote_command_listener|remote_operation_approval_listener|remote_screen_lock_mode_daemon`。
- `skills/baigong/lark-workflow/references/operations-map.md:47、48、50、51、52`：5 处 `python3 -m apps.lark.remote_*` 直调形态（第 49 行为 start 的续行参数，非独立入口；顺带统一为 `.bin/agent_python -m` 入口契约形态）。
- 命令 id 形态共 49 处（lark-runtime 33、lark-knowledge 12、lark-remote-assistant 4）零改动。

E2c（round-3 复核补充，review-2 finding 1）——skills 面 `apps[./]lark` 路径引用全量：**16 个文件、51 行**（含 E2b 的 11 处 `-m` 行，其余 40 行为机器资产指针与实现归属叙述）。逐文件计数（rg -c `apps[./]lark`）：skills/index.json 1、lark-knowledge/SKILL.md 3、lark-workflow/SKILL.md 13、references/okr-cycle-refresh.md 8、operations-map.md 5、report-capability-map.md 3、daily-report-rule.md 3、report-targets.md 3、doc-path-policy.md 2、access-policy.md 2、report-data-sources.md 2、context-workflow-map.md 2、report-runtime-and-storage.md、feishu-assistant-manual.md、remote-policy.md、report-feishu-write-gate.md 各 1。实施以机器门禁 3 的锚定扫描清零为验收，行数清单作 diff 预期参考、不作硬编码断言。

E6（round-3 修正，review-2 finding 2）——task-bindings 校验双约束：`apps/schedule/registry.py:499-505` 对 owner_app 做非空 + `JOB_ID_RE` 格式校验；`registry.py:641-663` `_validate_action` 要求 `action.target ∈ {owner_app, skill_id}`。3 个 lark 任务当前 `owner_app: lark` 且 `action.target: lark`（task-bindings.json:7,34,69 域），故 owner_app 改值必须与 action.target 同步，否则任务不可装载。

## 目标架构与 owner

### 1. 通用落位规则（契约改写）

「共享实现唯一 owner」（boundary contract 原则 2）从「共享实现落 `apps/<id>/`」改写为「**owner 是域**：跨项目共享域的平台 app `apps/<id>/`，单项目域的项目包 `<project>/apps/<domain>/`」。判定依据是消费方矩阵（如 E2），不是目录直觉。项目独立性的机器定义从「project 零 .py」改为「**project 数据面零代码 + 项目代码包登记制 + 平台反向依赖零**」。

### 2. Phase A 目标布局（搬家）

```text
baigong/
  apps/                  # namespace（无 __init__.py，PEP 420）
    lark/                # git mv 自 apps/lark（保留 __init__.py、app.json、conf/、tests/、README）
    lark_knowledge/      # git mv 自 apps/lark_knowledge
```

- import 路径全量改写：`apps.lark.*` → `baigong.apps.lark.*`、`apps.lark_knowledge.*` → `baigong.apps.lark_knowledge.*`（repo root 在 PYTHONPATH，namespace 链可直接 import）。
- `project_code_packages` schema 扩展：接受 `<project>/apps/<domain>`（恰 3 段、中段为 `apps`），每域一条登记（`path` + `meaning`），保留 2 段通用形态；域粒度登记为 Phase B 分层 import 门禁打基础。
- `skills/baigong/lark-workflow`、`lark-knowledge` 目录结构零改动；其内 `-m` 直调行按 E2b 清单同步改写。

### 3. Phase B 分层架构

```text
baigong/apps/
  lark_cli/         # 原子层（9 模块，已实施）：lark-cli 绑定（command/runner 入口在 runtime）、环境/机器配置/路径基础；零业务、零同项目上游
  lark_runtime/     # 组合层（41 模块，已实施）：workflow_*、报告管线、context_*、doc_publish、runner 沙箱入口；只向下 import lark_cli + 平台底座
  lark_assistant/   # 交互层（28 模块，已实施）：remote_* 全套（/agent 监听、mentions、审批）；向下 import lark_cli，不实现 API 底层
  lark_knowledge/   # 独立包（lark-knowledge skill 的 data 边界，延续统一入口契约边界决定 1）；向下 import lark_cli
```

包名一律下划线形态（Python 可 import；review-1 finding 3）；连字符 `lark-cli` 等只出现在命令 id、目录别名叙述与文档。分层由机器门禁固化（见机器门禁 2）。

**Phase B 实施决议（2026-08-15，commit d4d9be7）**：

- 分层规则按依赖图 DAG 化：`lark_cli` 零同项目上游；`lark_runtime`/`lark_assistant`/`lark_knowledge` 各自只向下依赖 `lark_cli`（`PROJECT_APP_LAYERING` 显式表 + `project-app-layer-violation` 门禁；集成测试豁免与 apps zone 同语义）。原稿「lark_assistant 只 import lark_runtime」按实测 import 图修订——13 个 remote 模块直接使用 command/env 绑定，强制经 runtime 只能产生透传 theater（用户既有决策禁止）；「不实现底层」的机器化是 lark-cli 调用与 API 构造唯一存在于 lark_cli。
- 机器 conf 分发：runtime.yaml/schema.json 归 `lark_cli/conf`，prompts/report 规则归 `lark_runtime/conf`，launchd 模板归 `lark_assistant/conf`；数据面路径跨包读取不受 import 分层约束。
- `lark-runtime remote` 子命令改为命令 id 子进程委派（消除 runtime→assistant 的 in-process 上行）。
- 待决事项 1（apps.agent 纯函数）决议：**保持显式聚合豁免**，键细化到 `lark_runtime`（agent_task）与 `lark_assistant`（agent_task+chat_router）。理由：热路径纯逻辑子进程形态不可行（apps.api 聚合同批先例）；`render_agent_task` 依赖 `apps.agent.skill_execution` 的 model-dispatch 机制，提升平台底座会拖入 agent 域实现。
- 待决事项 2（task-bindings 位置）决议：**保持平台侧集中登记**。口径 (a) 无拆走需求；scheduler 单一发现点与 WB_SCHEDULE_SCOPE 已含项目归属（owner_app=baigong），迁项目侧只服务口径 b。
- `apps.knowledge.atomic_fs`/`mirror_content` 已提升平台底座（`apps.workspace`，PLATFORM_BASE 18→20）：两模块均为 stdlib-only 纯函数，atomic_fs 是通用原子写（与 jsonio 同性质），mirror_content 是知识镜像内容契约（knowledge 与 lark_knowledge 共享的数据域契约）；(baigong,lark_knowledge) 聚合豁免随之消除。原「mirror_content 改 kb-runtime 边界」选项否决：逐文档子进程评估属形式化边界（透传 theater 同类），与热路径纯逻辑豁免的既有否决理由一致。
- 索引 stage（已实施）：lark-knowledge SKILL.md 晋升 stage 显式化——`kb-runtime doctor --json` 能力探测，可用才转 `wb-knowledge mode=sync`；不可用降级为 outputs 源数据包完成并标注 `index-stage: degraded`，不 try/except import。
- workflow stage 细化控制已核验闭合：域内仅有的 2 个模型任务（`lark-workflow.daily_workflow`/`weekly_workflow`）均已登记 skill-execution profile 并经 `wb-model` 命令 id 派发（SKILL.md 报告模型 Stage 节为契约）；其余 workflow 阶段（context collect、preview、doc 创建、notify）是确定性代码，不构成模型 stage。按实际粒度闭合，不虚构登记项。

### 4. 登记与文档同步（Phase A 全量清单）

- `apps/workspace/conf/workspace.yaml`：domain_apps 摘除 lark/lark_knowledge；project_code_packages 增 2 条；scan_roots、direct_create 文件清单同步迁移。**与 git mv 同一 commit 提交**（见核心流程 Phase 1 原子性）。
- `apps/workspace/conf/agent-commands.yaml`：3 个命令 id 的 argv 改 `-m baigong.apps.lark.cli` / `baigong.apps.lark.remote_cli` / `baigong.apps.lark_knowledge`（id 不变）。
- `apps/workspace/conf/managers.yaml`：lark/lark-knowledge 的 python_owner 改 `baigong/apps/lark`、`baigong/apps/lark_knowledge`（project_code_package 值域已支持）。
- `apps/schedule/conf/task-bindings.json`：3 个 lark 任务的 `owner_app: lark → baigong` 与 `action.target: lark → baigong` **同一 commit 同步改**（E6：`_validate_action` 要求 target ∈ {owner_app, skill_id}，单改 owner_app 将产生 validation error；command 数组不变）；bindings 文件位置保持平台侧，是否迁项目侧声明留待 Phase B 评估（未决问题 2）。
- `scripts/validate.sh`：370 行 env_config 导入路径、459 行 skill 入口 lint rg 模式更新（顺带清除其中的旧 `wb.lark` 残留模式）。
- skill 文档（零语义改动，diff 预期见 E2b/E2c）：11 处 `-m` 直调行改写为新模块路径（references 中 `python3 -m` 形态顺带统一为 `.bin/agent_python -m`）+ 约 40 行 `apps[./]lark` 路径指针机械替换（`apps/lark` → `baigong/apps/lark`、`apps.lark` → `baigong.apps.lark`，含 skills/index.json 生成产物再生成）；命令 id、调用形态与其余语义内容不变。
- 测试随 owner：`apps/knowledge/tests/test_mirror_sync.py` 迁 `baigong/apps/lark_knowledge/tests/`；apps/lark/tests 随包迁移。
- launchd：`baigong/apps/lark/conf/launchd.plist.template` 以新入口重注册（只改命令路径，不改任务身份/时间表/数据边界）。
- 文档：boundary contract（原则 2 改写 + 资产表 lark 行）、skeleton contract Owner 表、AGENTS.md 落位条目、README 家族、configs/README、workbench/wb-create-skill/references/script-ownership.md 等含 apps/lark 引用处。
- 机器资产随迁：`apps/lark/conf/*` 全部随包 git mv；`configs/lark-report.yaml`、`configs/skills.yaml#skills.*.data` 为数据声明，核对无代码路径引用则不动。

## 核心流程（实施阶段，依赖排序）

- **Phase 0 规则扩展（向后兼容，独立 commit 可绿）**：validate_root_layout 支持 3 段 `<project>/apps/<domain>` 路径；entry_surface 新增 `project-app` zone 规则与 `app-no-project-import` 反向规则。对零登记现状这两类规则均无实际判定对象，单 commit 提交后 validate.sh --quick 保持绿色（review-1 finding 5 的原子性修正：登记切换不在此 Phase）。
- **Phase 1 布局切换（原子 commit）**：workspace.yaml 登记切换（domain_apps 摘除 + project_code_packages 登记 + scan_roots/direct_create）与 git mv 两包、全量 import 改写、E2b 的 12 处 `-m` 直调改写、skill 文档路径指针替换、agent-commands/managers/task-bindings（owner_app + action.target）更新同一 commit 落地——任一拆开都会使 validator 与实际布局失配。域测试 + 3 个命令 id 冒烟 + skill 调用面扫描。
- **Phase 2 收口**：validate.sh lark 节路径更新；launchd 重注册 + doctor 回读；scheduler 重装载回读 owner_app == baigong；文档与契约登记类更新；残留扫描清零。
- **Phase 3（独立二期）分层**：抽 lark_cli 原子层 → 重组 lark_runtime/lark_assistant → 跨域依赖收敛（apps.agent/apps.knowledge 处置）→ 索引 stage 与降级 → 分层门禁激活。Phase 3 另行确认后实施，本设计只锁方向与边界。

每 Phase 独立提交边界，仓库保持绿色；绿色定义 = validate.sh --quick + lark 域测试全量 + 本 Phase 涉及命令 id `--help`/doctor 冒烟 + SKILL.md/references 失效入口扫描。

## 配置与存储契约

- 布局唯一事实源仍是 `apps/workspace/conf/workspace.yaml` + validate_root_layout；命令注册唯一源 agent-commands.yaml。
- 数据落点不变：baigong knowledge/outputs/runs 目录、`runs/<scope>/...` journal 落点、configs/skills.yaml data 声明。
- secret 不动（.env、configs/local）；launchd 模板随包迁移后重注册。

## 机器门禁（独立性固化）

1. validate_root_layout：`<project>/apps/<domain>` 3 段 schema + 未登记子树零 .py。
2. entry_surface：`project-app` zone 依赖方向——允许：平台底座（PLATFORM_BASE）、本域内、**同项目其它已登记 project code package**（项目内部互引合法，跨项目禁止；review-1 finding 4）、显式聚合豁免表（沿用现 ALLOWED_APP_AGGREGATIONS 的 lark→apps.agent、lark_knowledge→apps.knowledge 条目语义迁移）；禁止：其它 apps、跨项目、skills。`app-no-project-import`（平台 apps import `<project>.*` 为 error）——口径 (a) 的机械化。Phase 3 追加 per-package 分层细则（lark_cli 零业务上游、lark_assistant 不 import lark_cli），落点即 project-app zone 的包粒度规则。
3. 残留扫描（可判定定义，review-1 finding 1；round-3 确认 skills 面全量 51 行均在改写范围）：`rg -P '(?<!baigong[./])apps[./]lark'`（负向后顾排除新布局合法路径 `baigong.apps.lark` / `baigong/apps/lark`），scope 为机器/agent 消费面（代码、配置、脚本、规则、skills、README、AGENTS/CLAUDE、memory），排除 `documents/designs/**`；预期 0 命中。新登记文件（agent-commands、managers、workspace.yaml、task-bindings、SKILL.md/operations-map 的 `-m` 行）因 lookbehind 天然不命中，无需白名单。
4. 既有门禁延续：validate.sh、config-doctor、skill_doctor、scheduler doctor、managers doctor。

## 失败与恢复

- 每 Phase 失败回滚该 Phase commit，不跨 Phase；Phase 1 是原子 commit，回滚即整体恢复 apps/ 原状。
- 命令 id 冒烟失败即阻断（调用面唯一耦合线不能断）。
- launchd 重注册失败：doctor 阻断并给手动加载命令。
- owner_app 更新后 scheduler 装载失败：bindings 与代码同 commit 回滚即恢复。

## 安全边界与授权

- 不改 execution grant、run journal、写门禁语义；迁移不触碰 secret 载体与远端凭据。
- 本设计只产出 pending；实施（Phase 0-2 与二期的 Phase 3）由 confirm gate 用户显式授权后交给 wb-work；不 push、不改写历史。
- launchd 重注册只改命令路径，不改任务身份、时间表与数据边界。

## 验证

- 门禁：validate_root_layout（新 schema）、entry_surface（新 zone + 反向规则）、validate.sh --quick、scheduler/managers/config-doctor 全绿。
- 功能：lark 域测试全量（含随迁 test_mirror_sync）、3 个命令 id 冒烟（--help、workflow list --json、status --json）、launchd doctor。
- 验收扫描与回读：机器门禁 3 的锚定扫描 0 命中（skills 面含 E2c 的 16 文件）；task-bindings 回读 3 个 lark 任务 owner_app == `baigong`、action.target == `baigong` 且任务可装载（scheduler 装载校验通过）；managers/skills-index/launchd 回读一致；skill 文档 git diff 限于 E2b 的 11 处 `-m` 行与 E2c 的机械路径替换行，命令 id 与调用形态无变化。

## 关键取舍

- 3 段路径扩展 vs 登记 2 段根：选 3 段域粒度（Phase 3 分层门禁需要 per-domain 规则）。
- 聚合豁免 Phase A 保留 vs 立即收敛：选保留（行为等价优先），Phase 3 收敛。
- owner_app Phase A 改为 `baigong` vs 保留 `lark`：选 Phase A 改（目标 6 的括号项由 Phase A 承接，验收可回读）；action.target 随 owner_app 同 commit 联动改（E6 双约束）。
- 命令 id 稳定 vs 随迁改名：选稳定（49 处零改动）；`-m` 直调 12 处必须改（模块路径即入口，无法保留）。
- Phase B 包名下划线 vs 连字符：选下划线（import 合法性）；连字符留给命令 id。
- lark_knowledge 独立 vs 并入 runtime：选独立（data 边界，既有边界决定）。
- baigong/ 加 `__init__.py` vs namespace 链：选 namespace（project 根保持无代码形态，domain 根保留 `__init__.py` 与旧 project code package 形态一致）。
- Phase 0 与 Phase 1 拆分口径：规则扩展先行（向后兼容可独立绿），布局切换原子化（登记+迁移+改写同 commit）。

## Phase 3 待决事项（已于 Phase B 实施决议收敛，见「Phase B 实施决议」节）
