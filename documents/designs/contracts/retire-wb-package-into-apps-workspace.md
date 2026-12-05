---
design_id: retire-wb-package-into-apps-workspace
design_type: workflow-contract
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-15
---

# 退役 wb/ 顶级 Python 包：平台底座整体迁入 apps/workspace

## 结论

`wb/` 包 25 个 `.py` 中 22 个实现模块用 `git mv` 整体迁入 `apps/workspace/`（18 个底座模块平铺，4 个治理 CLI 收进 `apps/workspace/cli/`，3 个仅 docstring/re-export 的 `__init__.py` 不迁移），全仓消费面一次性改写 import；依赖方向门禁以显式 `PLATFORM_BASE` 清单取代 wb zone，同时放行 apps zone 与 skills zone；全部活配置登记（含 app.json、managers.yaml 的 python_owner 值域）与文档同批同步；不设兼容 shim，命令 id 与行为面不变。

## 目标与非目标

- 目标：
  - 删除根级 `wb/` 包：22 个实现模块迁入 `apps/workspace/`；`wb/workspace/__init__.py` docstring 并入 `apps/workspace/__init__.py`，其余两个 `__init__.py` 随目录消亡。
  - 全仓约 130 个消费文件 import 从 `wb.workspace.*` / `wb.cli.*` 改写为 `apps.workspace.*` / `apps.workspace.cli.*`。
  - 消除 `wb/__init__.py` 反向 re-export：`apps/api/workbench.py:15` 与 `apps/api/tests/test_project_context.py:7` 改 `from apps.agent.context_project_summary import build_project_summary_prompt`；`apps/api/tests/test_workbench_agent_api.py:945,1006` 的 `patch.object(workbench, ...)` 打在模块命名空间，不受影响。
  - 依赖方向门禁重述（见核心机制）。
  - 治理登记全量同步：workspace.yaml、app.json、managers.yaml（python_owner 值域 wb/<owner>→apps/<id> 与 entrypoint/readback 命令）、agent-commands.yaml、validation-selection.yaml、`.bin/agent_python` 自检、validate.sh、task-bindings.json、runjournal.go、validation_selector.py:706、rules（含 runs-write-mandatory.yaml writer）。
  - 文档同步：根 CLAUDE.md 与 AGENTS.md、memory/summary.md:7（"共享实现放 wb/" 断言改为 apps/workspace 底座表述）、README 系列（根/configs/apps 各域）、项目 AGENTS.md、skill 文档（含 shuheng 9 个 SKILL.md、skills/guanlan/stock/SKILL.md:239 的 `py_compile wb/guanlan/worker.py` 活命令修正为 apps/guanlan/worker.py、wb-design SKILL.md 过时 `wb/agent/design_manager.py` 引用）、`apps/lark_knowledge/__init__.py` docstring 过时叙述、既有 contract 文档的命令与路径登记。
- 非目标：
  - 不改变模块功能语义、数据格式、CLI 行为面；命令 id `fact-owner`、`workspace-path`、`config-doctor` 不变。
  - 不按功能域拆散底座；不引入清单外新的 app/skill 互引。
  - 不做 wb/ 兼容 shim 或过渡 re-export（用户长期偏好：不允许透传 wrapper 形式化满足契约）。
  - 不改写 Git 历史与 history/tasks、runs/ 的历史记录字符串；不涉及远端写入与 push。
  - 不修既有悬空的 learning 与 skill 资产登记（见当前事实与取舍，归各自 owner）。
  - 契约文档语义改写交 align 阶段。

## 当前事实

- `wb/workspace` 18 模块只互引、零依赖 apps.*；`wb/cli` 不依赖 apps；三个 `__init__.py` 中两个仅 docstring、一个是 re-export。
- 消费面约 130 文件（evidence §2），skills zone 一个：`skills/shuheng/content-generate/scripts/build_campaign_article_docx.py:23`。
- `validate_entry_surface.py` L334-351：skills zone 无条件禁 apps.*（`skill-no-apps-import`）、禁 `wb.cli`（`skill-no-wb-cli-import`）；apps zone 禁跨 app import，豁免仅 `ALLOWED_APP_AGGREGATIONS` 与 `ALLOWED_APP_FUSIONS`（evidence §3）；wb zone 有 no-upward-import（禁一切 apps.*、projects、skills）。
- `build_project_summary_prompt` owner 在 apps.agent：`apps/agent/__main__.py:84` 以 CLI 消费；`from wb import` 直接消费者仅 `apps/api/workbench.py:15` 与 `apps/api/tests/test_project_context.py:7`（一个生产文件加一个测试文件）。
- 全仓无 wb 目标动态 import、无 launchd/plist/shell 面引用；runs/ 历史 JSON 无 producer 硬匹配（evidence §6）。
- 活配置登记（本轮必须同步）：`apps/workspace/app.json` source_roots 含 `"wb/workspace"`、cmd `"fact_owner": "wb.workspace.fact_owner:main"`；`apps/workspace/conf/managers.yaml` 12 处 `python_owner: wb/{knowledge,agent,workspace,task,schedule,api}` 与 entrypoint/readback 的 `-m wb.workspace.{lifecycle,write_policy}`；`apps/agent/conf/validation-selection.yaml` 与 `apps/agent/validation_selector.py:706` 的 `-m wb.cli.validate_root_layout`；evidence §4 其余命令面登记。
- `\bwb/` 全仓摸底（本轮实测，排除 .git/__pycache__/runs/history/wb/根与项目 designs）：除上述活配置与已知文档外，命中三类——(a) 既有悬空登记：`rules/learning-asset-matrix.json`（`wb/agent/*.py`，路径今已不存在，learning 域资产）、`workbench/wb-chat/references/routing-regression-cases.json:170`（`wb/agent/skill_router.py` 键，同为悬空，skill 资产）；(b) 过时路径叙述：各 app/项目 README 与 `apps/lark_knowledge/__init__.py` docstring 中的 `wb/schedule`、`wb/api`、`wb/knowledge` 等已不存在的目录、`memory/summary.md:7` 落位断言、`skills/guanlan/stock/SKILL.md:12,239`；© 行为分支：`apps/agent/learning_promotion.py:649`（code target_ref 许可校验允许 `wb/` 或 `apps/` 前缀）、`apps/agent/skill_projection.py:328`（SKILL.md 引用 `apps/` 或 `wb/` 的警示启发式）及对应测试 fixture（`apps/workspace/tests/test_lifecycle.py:31-39` 的 `python_owner: wb/demo` 等、`apps/agent/tests/test_skill_projection.py`）。
- 18 个模块名与 apps/workspace 现有文件零冲突（evidence §5）；`apps/workspace/tests/test_entry_surface.py` 含 wb zone fixture 与断言需语义改写。

## 设计

### owner 与落位

`apps/workspace` 升格为"平台底座 + workspace 域"双重 owner：顶层 18 个底座模块、`cli/` 治理面、既有 `task/` 业务、`conf/` 机器数据。根目录不再有 Python 包；"wb/<owner>/ 默认一层模块"旧规则删除。`apps.agent` 继续持有 `context_project_summary`。

### 核心机制：PLATFORM_BASE 依赖方向规则

- 新增显式清单 `PLATFORM_BASE_MODULES` = 18 个 `apps.workspace.<module>` 全名集合（paths、project_scope、run_journal、runs_layout、config_layers、config_store、configuration、fact_owner、write_policy、skill_access、workspace_paths、jsonio、yaml_lite、sn_cli、route_envelope、execution_grant、workflow_state、lifecycle）。
- apps zone：任何 app import 清单内模块合法；清单外 `apps.workspace.*`（`task/`、`cli/`、tests）仍按普通跨 app 规则禁止。
- skills zone：`skill-no-apps-import` 收窄为"禁止清单外 apps.*"；清单内放行（对齐现行 skills 可引 wb.workspace 边界）；`skill-no-wb-cli-import` 退役，替换为禁止 `apps.workspace.cli`（治理命令面只经 `-m` 子进程调用）。
- 底座封闭性（与原 wb zone 严格对等）：清单内模块禁止 import 一切 `apps.*`（含 `apps.workspace` 自身的 `task/`、`cli/`、tests 即清单外部分）、projects、skills；相应断言列入 `test_entry_surface.py` 语义改写。
- 删除 `_zone()` 的 wb 分支；`validate_root_layout` 删除 `wb_python_owners`/`wb_nested_packages` 消费。
- 新增聚合豁免：api → `apps.agent.context_project_summary`（纯函数复用，与既有 api→agent 路由豁免同性质）。

### 注册语义决策

- `app.json`：source_roots 删 `"wb/workspace"`；cmd 改 `"fact_owner": "apps.workspace.fact_owner:main"`。
- `managers.yaml`：`python_owner` 值域整体迁移 `wb/<owner>` → 实际实现目录（`wb/agent`→`apps/agent`、`wb/workspace`→`apps/workspace`、`wb/knowledge`→`apps/knowledge`、`wb/schedule`→`apps/schedule`、`wb/api`→`apps/api`、`wb/task`→`apps/workspace`，task service 位于 apps/workspace/task/）；entrypoint/readback 中 `-m wb.workspace.*` 同步改写。
- `learning_promotion.py:649`：许可校验收窄为仅 `apps/` 前缀——wb/ 退役后该分支成为永久死路径，保留会暗示 wb/ 仍是合法落位，与根规则改写矛盾；同步其测试。
- `skill_projection.py:328`：保留 `"wb/" in text` 警示分支——它是检测性启发式而非许可校验，残留旧文档中的 wb/ 引用必然失效，报警方向仍然正确；对应测试 fixture 不动。
- 测试 fixture 字符串（`test_lifecycle.py` 等内嵌的 `python_owner: wb/*`、entrypoint）：随值域同步为 apps/* 形态。

### 核心流程（四阶段，每阶段结束仓库可验证）

1. 规则预放行：`validate_entry_surface` 增 `PLATFORM_BASE_MODULES` 与双 zone 放行，暂保留 wb zone；workspace.yaml lint 的 unlimited/limited/direct-create 清单双列新旧路径。
2. 代码迁移（单一 commit 闭合）：`git mv` 22 个实现模块（显式排除 3 个 `__init__.py`），docstring 并入；改写包内互引与约 130 消费文件 import；api 侧两文件直连 apps.agent 并加豁免；同步 agent-commands.yaml、app.json、managers.yaml、`.bin/agent_python`、validate.sh、task-bindings.json、runjournal.go、validation-selection.yaml、validation_selector.py:706、`test_entry_surface.py` 语义改写、learning_promotion.py:649 收窄及关联测试；清 `wb/__pycache__`。
3. 退役登记：删 `wb/` 残留；workspace.yaml 删 wb 相关条目；validator 删 wb zone 与死规则；根 CLAUDE.md/AGENTS.md 改写落位条目；memory/summary.md、README 系列、项目 AGENTS.md、skill 文档（shuheng 9 个、guanlan stock、wb-* 系列）、`apps/lark_knowledge/__init__.py` docstring、既有 contracts 的命令与路径登记同批更新。
4. 验证收口（见验证节）。

### 数据或配置边界

不改任何数据格式与存储落点；配置分层、project scope、runs journal 行为面不变。命令 registry 只改 argv 模块路径，id 与 kind 不变。

### 关键取舍

- 平铺而非 `platform/` 子包：模块名零冲突、import 路径最短、与原一层结构对等。
- 显式 18 模块清单：保持 deny-by-default；底座扩张契约可见。
- skills zone 同一清单放行：与现行能力边界严格对等。
- 一条新豁免而非迁移函数：函数语义属 agent 域。
- 不设过渡 shim：Phase 2 单 commit 完成全部改写。
- 契约文档分两步：Phase 3 只改会被照着执行的命令/路径登记，语义改写交 align。
- 既有悬空的 learning/skill 资产登记（learning-asset-matrix.json、routing-regression-cases.json）显式声明为本轮外既有问题：learning 资产归 learning owner、skill 回归资产归 skill owner（仓库规则：manager 管理的领域资产走对应 owner），不在本迁移授权域内顺带改写；残留扫描模式按 `wb/workspace`/`wb/cli` 路径形态收窄，二者不命中。
- 事实追溯说明：controller 的 evidence 增补机制（`add-evidence`）仅接受 clarify 阶段产生的 reserved request，本 run 已过该阶段；round-1/2 要求回填的事实已全部以 file:line 形式内嵌本设计"当前事实"节（每条均本轮 rg/sed 实测），作为权威记载。

## 实现交接

- 实现步骤：按核心流程四阶段；每阶段独立 commit（中文 Conventional Commits：`refactor(workspace): ...`）。
- task-owned 文件：
  - 迁移 22 + 删除 3 个 `__init__.py`（`wb/` 全部 25 个 `.py`）。
  - import 改写：evidence §2 约 130 个消费文件。
  - 治理：`apps/workspace/conf/workspace.yaml`、`apps/workspace/conf/agent-commands.yaml`、`apps/workspace/conf/managers.yaml`、`apps/workspace/app.json`、`apps/agent/conf/validation-selection.yaml`、`apps/agent/validation_selector.py`、`apps/agent/learning_promotion.py`、`apps/schedule/conf/task-bindings.json`、`apps/guanlan/internal/runjournal/runjournal.go`、`scripts/validate.sh`、`.bin/agent_python`、`apps/workspace/tests/test_entry_surface.py`、`apps/workspace/tests/test_lifecycle.py`、`apps/agent/tests/test_finalize.py`、`apps/agent/tests/test_validation_selector.py` 等受影响测试 fixture。
  - 文档：`CLAUDE.md`、`AGENTS.md`、`baigong|guanlan|shuheng/AGENTS.md`、`README.md`、`configs/README.md`、`memory/summary.md`、各 app/项目 README（api/workspace/schedule/knowledge/lark_knowledge/guanlan、baigong、shuheng、knowledge/tests）、`apps/lark_knowledge/__init__.py`、`rules/{core-routing,core-safety,runs-write}.md`、`rules/runs-write-mandatory.yaml`、skill 文档（shuheng 9 个、guanlan/stock、wb-* 系列、wb-create-skill references）、`documents/designs/contracts/` 10 个契约文档与 `INDEX.md`（登记类更新）。
- 验证：
  - 每阶段：`-m apps.agent.validation_selector --repo . run --file <task-owned 文件>` 最小必要验证。
  - Phase 2 后：`-m apps.workspace.cli.validate_entry_surface --strict-entry --strict-dependencies --strict-projects`；受影响 app pytest（api/agent/lark/knowledge/schedule/workspace，重点 `test_entry_surface.py`、`test_lifecycle.py`、learning_promotion 与 skill_projection 关联测试）。
  - Phase 4：`scripts/validate.sh --quick`；`wb-design doctor --json`、`-m apps.agent.skill_index`、`-m apps.agent.skill_doctor lint`、`skill_execution resolve`（wb-design 各 stage）；命令 id 冒烟 `fact-owner`/`workspace-path`/`config-doctor` 返回正常 doctor JSON；机器面残留扫描 `rg -n 'wb\.workspace|wb\.cli|-m wb\.|from wb import|\bimport wb\b|wb/workspace|wb/cli' --glob '!.git/**' --glob '!**/__pycache__/**' --glob '!history/**' --glob '!runs/**' --glob '!documents/designs/**' --glob '!*/documents/designs/**'` 为 0（模式按 wb/workspace、wb/cli 路径形态收窄，既有悬空的 `wb/agent` 等轮外登记不命中）；INDEX 核对：表中每个 contract 文件存在、`design_state=done`、无指向已删 wb 路径的可执行命令登记。
  - align 后最终验收扫描：同一模式与排除集再跑一次确认仍为 0；本 pending 设计晋升 `contracts/` 后其描述性 wb 引用属合法契约内容（wb-design 存储契约不允许另存归档副本），"零命中"验收口径定义为机器与 agent 消费面（代码、配置、脚本、规则、skills、README、AGENTS/CLAUDE、memory/），设计/契约文档（根与项目两级 documents/designs/）仅要求不含会被照着执行的失效命令登记。
  - 契约语义收敛起 `wb-design align`：接收 wb-work diff/tests，更新 skeleton、unified-entry 等契约语义与 INDEX 后 `apply-align` 晋升 `design_state=done`。
- 停止条件：
  - 发现本设计事实清单之外的 wb 消费面导致 Phase 2 无法单 commit 闭合。
  - `PLATFORM_BASE` 规则与现有豁免/zone 机制冲突且无法同 commit 闭合。
  - 全仓验证出现无法归因于本轮的失败（区分既有问题后暂停上报）。
  - 发现模块行为面依赖 `wb.` 字符串自身且改写会改变行为（skill_projection 警示分支与 learning_promotion 收窄已作显式决策的除外）。

