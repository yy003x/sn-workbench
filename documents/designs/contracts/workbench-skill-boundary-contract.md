---
design_id: workbench-skill-boundary-contract
design_type: skill-boundary-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-17
notes: 2026-08-17 lark skill 域拆分——lark-workflow 退役,拆为 lark-docs/lark-meeting/lark-im/lark-data/lark-report-flow(场景组合),lark 为 manager 域 internal 注册;正文已同步当前事实,残余 lark-workflow 字样仅为历史落点(outputs/runs 零迁移)或沿革审计引用。
---

# Workbench Skill 边界与划分契约

## 结论

Skill Source 的 Scope 以
`documents/designs/contracts/workbench-skill-scope-projection-contract.md` 为准；本契约保留既有项目
Skill 分类规则，不再拥有 Source/Projection 目录语义：

- Public skill：`public/<skill>/`，是自包含、可独立发布的最大 Scope。
- Workbench skill：`workbench/<skill>/`，由平台拥有、服务 Workbench 与所有项目。
- 项目 skill：`skills/<project>/<skill>/`，按"调用面聚合、共享实现唯一 owner、冲突机械裁决"三原则划分，目标是每个项目 skill 独立可拆。

默认依赖方向不变式：`skill -> 底层` 允许，`底层 -> skill` 禁止；`project -> platform` 只允许正向引用。仓库统一集成入口是 `.bin/agent_python`（命令 id 路由 + `-m <module>` 直达；`scripts/agent-run` 与 `python` 透传 id 已于 Phase 5 退役）。显式可移植 skill 例外必须在本契约登记，并同时具备目录内实现、目录外零实现依赖和复制隔离测试。

## 平台 skill 与项目 skill

| 层 | 位置 | owner | 参与项目划分 |
| --- | --- | --- | --- |
| Public skill | `public/<skill>/` | 各 Skill owner | 否 |
| Workbench skill | `workbench/<skill>/` | 平台（`wb-*` 各 manager） | 否 |
| 项目 skill | `skills/<project>/<skill>/` | 项目域 | 是 |

- 项目对 `wb-*` 的使用只标注，不重构、不内聚、不复制其实现。
- 项目域引用平台 skill 必须保持 `project -> platform` 正向，允许两类形态：
  - agent 面指示：项目 skill 文档声明流程交接（如 lark-knowledge 声明由 `wb-knowledge mode=sync` 晋升入库）；
  - 路径级基础设施引用：代码直接调用平台入口，仅限平台基础设施，当前登记 `wb-model` 派发（`.bin/agent_python wb-model`，实现位于 `apps/agent/model_dispatch.py`）与统一入口 `.bin/agent_python` 自身。
  - 外部运行时 skill 解析：`baigong/apps/lark_assistant/remote_remote_command_listener.py` 的 `SERVICE_GRAPH_QUERY_SKILL_DIR` 指向外部 `CODEX_HOME`（默认 `~/.codex-aip/skills/service-graph-query`），属于跨工具委托集成点，不是本仓库 `skills/` 资产的依赖。
- 新增路径级基础设施引用必须在本节登记；未登记的视为违反不变式。

## 划分三原则

### 原则 1：调用面聚合

项目 skill 是调用面与授权面锚点：同类功能的调用面统一收入一个 skill。粒度判据是一次典型任务所需知识能否在该 skill 内闭合（SKILL.md + references，必要时含实质 scripts），不是功能名称的相似度。

定时任务等机器触发入口的合规性以契约履行为准：skill 身份必须贯穿 execution grant、run journal、写门禁与产物契约。透传 wrapper（仅转发参数与退出码）不构成调用面聚合的履行，不得用于让配置在字面上指向 skill scripts。scheduler 的 task command 直连 app 命令 id（如 `.bin/agent_python lark-runtime workflow run <name>`）时，契约由底层以对应 skill 身份履行；该直连形态须在本契约实例锚定中登记。

### 原则 2：共享实现唯一 owner

被多个 skill、app 或定时任务共享的实现的 **owner 是域**：跨项目共享域落平台 app `apps/<id>/`，单项目域落项目包 `<project>/apps/<domain>/`（`project_code_packages` 登记制，消费方矩阵判定归属）；skill 只声明依赖，不持有共享实现副本。使用同一底层的 skill 不因此必须合并。平台 apps 对项目包反向 import 为零（entry-surface `app-no-project-import`）。

### 原则 3：冲突机械裁决

前两条冲突时按可机械执行的规则裁决，不依赖主观"最合理"判断：

1. 依赖单向：默认 skill -> 底层允许，底层 -> skill 禁止。底层调用功能入口走 `.bin/agent_python` 命令 id，不走 skill wrapper；已登记可移植 skill 的命令 id 可以直接指向其 canonical skill-local CLI，但底层模块不得 import 它。
2. 资产按消费者归位：机器读取的数据资产（定时任务、底层 workflow 读取的 prompt、规则、数据参考）归 app `conf/`；agent 消费的资产归 skill `references/`。触发入口不是数据资产，按原则 1 的调用面规则归位。
3. 可拆判据：数据面互不依赖——删项目 skill 目录后 app 命令、机器资产（`conf/`）与底层测试不受影响；底座不带 skill 仍可被复用。定时任务与人工调用共用同一调用面，属于 skill 的绑定关系（随 skill 迁移），不是底层依赖。
4. 测试跟 owner：底座契约测试落 app `tests/`；已登记可移植 skill 的测试随 skill 目录，并必须包含复制隔离验证。

## 实例锚定（可移植平台 skill）

| 对象 | 划分结果 | 依据 |
| --- | --- | --- |
| `public/wb-repo/` | Public 发布单元；instruction、prompt、reference、config、Python/Bash runtime 与 tests 全部目录内闭合 | 用户要求独立分发；复制隔离测试 |
| `apps/agent/wb_repo_adapter.py`、`apps/workspace/conf/agent-commands.yaml#wb-repo*` | 可选 Workbench adapter，只从任意 cwd 定位并启动 skill-local CLI；skill 不读取 adapter 或注册表 | 集成面只依赖 canonical owner |
| `apps/workspace/conf/managers.yaml#wb-repo` | `python_owner=public/wb-repo/scripts`；保留 manager/readback 发现能力 | owner 回读，不产生 skill 反向依赖 |

## 划分输入

skill 边界划分与调整必须把以下两维作为显式输入，scripts 归属只是其投影：

- data 声明：`configs/skills.yaml#skills.<id>.data` 的写入落点与 data contract；
- 授权面：execution grant 的目标、副作用与 skill 边界能否一一对应。

## 演进默认

聚合优先；拆分需要路由面、授权面或知识闭合度的证据，拆细后再合并的重组成本通常高于聚合。

## 实例锚定（baigong lark）

| 对象 | 划分结果 | 依据 |
| --- | --- | --- |
| `skills/baigong/lark-{docs,meeting,im,data}/` | 数据域统一调用面，调用形如 `.bin/agent_python lark-runtime workflow run <name> -- <args>` 与 `lark-runtime remote`；SKILL.md + references 闭合，不持有脚本 | 原则 1 |
| `skills/baigong/lark-report-flow/` | `-flow` 场景组合类（日报、周报、周计划、context 整合），组合各数据域基础能力，只做整合不重复基建，不声明独立数据源 | 原则 1 + data 边界 |
| `skills/baigong/lark-knowledge/` | 独立调用面（`.bin/agent_python lark-knowledge <subcmd>`，无 skill-local 脚本）；data 落点为 outputs 同步包与 `wb-knowledge` 晋升链 | 原则 1 + data 边界 |
| `baigong/apps/lark_cli`、`baigong/apps/lark_runtime`、`baigong/apps/lark_assistant` | 共享底座三包分层（cli 原子层：lark-cli 绑定、环境/配置/路径；runtime 组合层：workflow/report/context/doc 发布；assistant 交互层：remote_* 全套），run journal、grant、写门禁按 `WORKFLOW_METADATA` owner 反查，以对应数据域 / `-flow` 场景组合 skill 身份在分层内履行，契约测试随 owner 包 | 原则 2、3.4 |
| `baigong/apps/lark_runtime/conf/{prompts,report}/` | 定时任务消费的 workflow prompt、周报规则与 OKR 参考 | 原则 3.2 |
| `apps/schedule/conf/task-bindings.json`（lark 任务） | 定时任务 command 直连 `.bin/agent_python lark-runtime workflow run <name>`；契约由底层以对应 skill（当前 3 个任务均为 `lark-report-flow`）身份履行，无透传 wrapper | 原则 1（机器触发以契约履行为准） |
| `baigong/apps/lark_runtime/report_runtime.py` | 底层引用 `wb-model` 派发的登记例外（`agent_python_cmd("wb-model")`） | 平台层引用 |
