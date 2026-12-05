---
design_id: wb-core-skill-refinement
design_type: skill-refinement
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# wb-chat / wb-rules / wb-knowledge 三项技能改造

## 结论

三项互相独立的 wb-* 技能改造，合为一份 pending：**wb-chat** 收敛 host 中性化 drift（2 处文本）；**wb-rules** 补 internal skill 资产并统一 owner 引用口径（方向 b2，与 `wb-model` 同构）；**wb-knowledge** 把 `mode=sync` 实现细则从 SKILL.md 拆到 `references/`。三者互不阻塞、可分阶段实施；wb-rules 与 wb-chat 在 `workbench-skill-map.md` 的改动可合并。

## 目标与非目标

- 目标：
  - 消除 wb-chat 发现面与正文之间的 host 硬编码 drift。
  - 给 wb-rules（internal manager）补 skill 级契约，纳入 `skill_doctor` / `skill_index` 体检，统一各处 owner / manager 引用口径，补齐 routing 信号缺口。
  - 把 wb-knowledge `mode=sync` 的实现细则拆到 `references/`，让 SKILL.md 回归发现面 + 边界 + 命令骨架。
- 非目标：
  - 不改变 wb-rules manager 的实现能力面（命令、双门禁、安全校验均不变）。
  - 不改变 wb-knowledge 的 `kb-runtime` 命令面。
  - 不把 wb-rules 升级为可路由用户 skill（方向 a 已排除，理由见设计二）。
  - 不在本设计内修改 3 份 design contract 里的 wb-rules 表述（列为后续 follow-up，避免范围扩大）。

## 当前事实

- wb-chat host drift：frontmatter `description` 写 `main-Codex semantic judgment`；`references/semantic-routing-contract.md:9` 写“由当前主 Codex 在同一线程执行”。正文 SKILL.md 已统一为“当前 host agent（Codex 或 Claude）”；`prompts/semantic-routing.md` 为中性，无需改。源：`workbench/wb-chat/`。
- wb-rules 真实身份是规则文件安全 CRUD manager：只读 `status/check/doctor/list/show/resolve`，写入 `apply/remove`（双门禁 `--allow-write --confirm APPLY|REMOVE` + secret 模式扫描 + 路径防逃逸 + 2MB 上限 + 原子 `os.replace` + `run_journal` 记账），scope 仅 `repo/project`。它不持有规则语义、不参与路由判定。源：`wb/agent/rules_manager.py`。
- wb-rules manager 三件套齐全但无 skill 资产：`apps/workspace/conf/managers.yaml:63`、`.bin/agent_python`（原 agent-run 路由表，Phase 5 已退役）、`apps/agent/conf/learning-targets.json`（`owner_kind=manager`）；不在 `configs/skills.yaml`、`skills/index.json`、`rules/routing-policy.md` 信号表。
- wb-rules 被当 owner 引用：`workbench/wb-work/SKILL.md:43`、`workbench/wb-learning/SKILL.md:28,129`、`workbench/wb-learning/references/result-contract.md:83`。
- `wb-model` 是 internal skill 先例（`load:internal`，有 skill 资产但永不投影），wb-rules 与之同构——均为被其它 skill 调用的内部 manager 底座。源：`workbench/wb-model/`、`configs/skills.yaml#wb-model`。
- wb-knowledge SKILL.md 178 行，第 39 行自述“本 skill 当前没有额外 reference 文件”；`mode=sync` 的 OCR 档位、飞书 mirror 两步晋升、`prepare-pdf` 幂等、模型档位选择、落点表全堆在 SKILL.md。对比 `wb-research` / `wb-design` / `wb-git` 均已拆 `references/`。源：`workbench/wb-knowledge/SKILL.md`。
- `skill_doctor lint` 当前全绿（0 error / 0 warn）。源：`wb.agent.skill_doctor`。

## 设计

### 一、wb-chat：host 中性化收敛

**诊断**：发现面（`description`、routing contract）仍硬编码 `Codex`，正文已 host 中性。`description` 是路由发现与 `wb-chat.semantic_routing` 的关键文本，Claude 作 host 时会误导。全仓仅此 skill 的 description 硬编码 host（已全量核实）。

**改动**：

| 文件 | 位置 | 旧 → 新 |
|---|---|---|
| `workbench/wb-chat/SKILL.md` | frontmatter `description` | `main-Codex semantic judgment` → `host-agent semantic judgment` |
| `workbench/wb-chat/references/semantic-routing-contract.md` | 第 9 行 | “由当前主 Codex 在同一线程执行” → “由当前 host agent 在同一线程执行” |

**验证**：`skill_doctor lint`；`skills route --check`；`skills routing-regression`（语义未变，跑一次确认 description 进 index 后无回归）。
**风险**：极低，纯文本收敛；不改路由语义，评测集无需重标注。

### 二、wb-rules：internal skill 补齐与 owner 收敛（方向 b2）

**诊断**：wb-rules 是文件级安全 CRUD manager，不是规则语义 owner、不是用户业务路由终点。用户“改某条规则内容”的链路应是：内容讨论 → `wb-design`；内容落盘 → `wb-work` 改文件 + `wb-rules` manager 安全写入。现状缺口：① 无 skill 级触发/边界/安全定义；② routing 信号表无“规则写入”信号；③ 各处 owner/manager 口径不一；④ `skill_doctor` 无法体检其契约。

**排除方向 a（升级可路由用户 skill）**：wb-rules 只会文件 CRUD，让用户直达它会模糊“内容 owner”与“落盘 manager”，且 `learning-targets.json` 的 `owner_kind=manager` 已表明其定位。

**方案（b2）**：仿 `wb-model` 给 wb-rules 补 internal skill 资产。internal 永不投影，不污染用户路由面，但纳入 `skill_doctor` / `skill_index` 体检，并让 wb-work / wb-learning 的 owner 引用有正式定义。

**改动**：

| 文件 | 动作 | 内容要点 |
|---|---|---|
| `workbench/wb-rules/SKILL.md` | 新建 | 定义“规则文件安全 CRUD manager”身份；列只读/写入命令与双门禁；scope `repo/project`；安全边界（路径防逃逸、secret 扫描、2MB、原子替换、run_journal）；明确“不持有规则语义、不参与用户业务路由、由 wb-work/wb-learning 调用落盘”；`metadata: { category: public, tags: [develop] }` |
| `workbench/wb-rules/agents/openai.yaml` | 新建 | 仿 `workbench/wb-model/agents/openai.yaml` 同构 |
| `configs/skills.yaml` | 加条目 | `wb-rules` 使用 Workbench 结构 Scope，并由既有 routing/invocation metadata 标记为 internal（与 `wb-model` 同构，无 `data`） |
| `skills/index.json` | 自动刷新 | 由 `wb.agent.skill_index` 生成，不手改 |
| `workbench/wb-chat/references/workbench-skill-map.md` | 补行 | wb-rules（internal manager 底座，规则文件安全落盘） |
| `workbench/wb-work/SKILL.md` | 第 43 行微调 | “`wb-rules` 写规则” → “规则文件安全写入走 `wb-rules` manager（internal skill + manager）”，与 design 同口径 |
| `workbench/wb-learning/SKILL.md` | 第 28、129 行微调 | 同上口径收敛 |
| `workbench/wb-learning/references/result-contract.md` | 第 83 行微调 | 同上口径收敛 |
| `rules/routing-policy.md` | 信号表补条 | “规则文件内容写入 → `wb-work` 改实现 + `wb-rules` manager 安全落盘；规则语义讨论 → `wb-design`” |

**验证**：`skill_index`（刷新 + 校验）；`skill_doctor lint`（应仍全绿且现在覆盖 wb-rules）；`wb-rules status` / `wb-rules doctor` 功能回归；`wb-learning doctor`（确认 rule target 仍经 `learning-targets.json` 的 `owner_kind=manager` 解析）；`skills route --check` + `skills routing-regression`；对新建 skill 文件跑 `validation_selector`。
**风险**：新建 skill 资产需走 `wb-create-skill` 流程；`agents/openai.yaml` 的最小内容以 `wb-model` 为准（实施时核对）。`learning-targets.json` 不改（`owner_kind=manager` 对 internal skill 仍正确）。

### 三、wb-knowledge：mode=sync 实现细则拆分到 references

**诊断**：SKILL.md 既当发现面又当完整操作手册，改 OCR 档位 / 落点要动核心契约文件，易漂移。

**改动**：

| 文件 | 动作 | 内容大纲 |
|---|---|---|
| `workbench/wb-knowledge/references/ingest-pipeline.md` | 新建 | PDF 入库全流程（`prepare-pdf`：文本抽取 / 图片本地化 / 渲染 fallback / OCR / 规则标签 / manifest）；模型档位表（`medium`=RapidOCR+PP-OCRv6 small / `high`=PP-OCRv6 medium）+ 档位选择优先级（`--model-profile` > `WB_KNOWLEDGE_MODEL_PROFILE` > 根 `.env` > YAML `profile` > `medium`）；`configs/knowledge-models.yaml` 结构（`consumer`/`enabled`/`profile`）；`source_sha256` 幂等与跨源拒绝；落点表（`inbox/assets/manifest`、`processed/manifests`） |
| `workbench/wb-knowledge/references/mirror-promote.md` | 新建 | 飞书 raw sync → clean mirror 两步（`lark-kb-sync` 写 raw → `kb-runtime mirror promote`）；`docx` → 具名 Markdown 规则（JSON / `sync-summary.md` / 固定名 `content.md` 不入 mirror）；manifest 落点 + 已存在索引刷新 |
| `workbench/wb-knowledge/SKILL.md` | 瘦身 | `mode=sync` 章节保留命令骨架（`ingest` / `mirror promote` / `prepare-pdf` / `index`）与关键安全门禁（`--allow-write`、project scope）；细则改链接到两个 reference；删除第 39 行“无 reference 文件”一句，改为引用路由列表；保留 `mode=search`、数据落位、安全边界、验证、完成标准 |

**验证**：`skill_doctor lint`；`skill_index --check`；文档链接抽查（SKILL.md 引用的 reference 路径存在）；确认 `kb-runtime` 命令面零改动。
**风险**：低，纯文档重组；需保证 SKILL.md 命令示例拆分后仍自洽（用户不读 reference 也能跑基础命令）。

## 实现交接

三者独立，建议顺序 **wb-chat（最小）→ wb-knowledge（文档重组）→ wb-rules（架构项）**。

**task-owned 文件清单**

- wb-chat：`workbench/wb-chat/SKILL.md`、`workbench/wb-chat/references/semantic-routing-contract.md`
- wb-rules：`workbench/wb-rules/SKILL.md`（新）、`workbench/wb-rules/agents/openai.yaml`（新）、`configs/skills.yaml`、`skills/index.json`（生成）、`workbench/wb-chat/references/workbench-skill-map.md`、`workbench/wb-work/SKILL.md`、`workbench/wb-learning/SKILL.md`、`workbench/wb-learning/references/result-contract.md`、`rules/routing-policy.md`
- wb-knowledge：`workbench/wb-knowledge/references/ingest-pipeline.md`（新）、`workbench/wb-knowledge/references/mirror-promote.md`（新）、`workbench/wb-knowledge/SKILL.md`

**验证**

- 分项：见各设计章节的“验证”。
- 整体收口：`skill_index --check`、`skill_doctor lint`、`skills route --check` + `routing-regression`；仓库级验收仅在用户明确要求时跑 `bash scripts/validate.sh --quick`。
- 每阶段完成后通过 `wb.agent.validation_selector` 对当轮 task-owned 文件跑最小必要验证。

**停止条件**

- 任一目标文件存在未提交脏改且与本设计改动无法共存 → 停下同步。
- `skill_doctor lint` 或 `skill_index` 校验失败 → 修复或回退，不强行推进。
- wb-rules internal skill 创建后发现与 `wb-model` 模式有未预期冲突（如 `agents/openai.yaml` 必需字段缺失）→ 停下同步。

## 后续

- 3 份 design contract（`workbench-skill-role-contract.md`、`learning-control-plane-data-config.md`、`workbench-learning-profile-loop-design.md`）里的 wb-rules 表述统一为独立 follow-up，不在本设计范围。
- wb-rules `agents/openai.yaml` 已按 `wb-model` 现状同构创建。
