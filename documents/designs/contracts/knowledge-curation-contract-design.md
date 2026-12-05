---
design_id: knowledge-curation-contract-design
design_type: contract-design
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---


# Knowledge 领域知识建设 · Curation 契约设计

## 结论

现在的 `wb/knowledge/` 是一套**文档检索系统**（把原文/OCR 切块、索引、召回），不是**知识建设系统**（归纳、结构化、可信、有溯源）。"领域知识建设"缺的不是某个命令，而是从 raw 素材到 curated 领域知识的**一层契约**。

核心判断：**领域知识的正文内容是通用能力，任何模型都能生成；系统真正该提供的是"契约"，不是"生成器"。** 因此本设计定义 curated doc 的 schema、溯源要求、质量门禁和索引接线，并把"正文由谁生成"留给上层（任意模型 / agent / 人工），`wb/knowledge/` 只负责校验产物是否合契约并接线到索引。

设计深度：standard

设计路径：`documents/designs/pending/knowledge-curation-contract-design.md`

## 设计原则

1. **契约优先，不内嵌生成器**：`wb/knowledge/` 不调用 LLM 生成正文。它定义输入、输出 schema、门禁和索引接线；正文由上层 skill / agent / 人工产出后回灌校验。换任何模型都不影响契约。
2. **证据与知识解耦但强绑定**：source package（`inbox/<batch>/`）是**证据**，永久保留、不改写；curated doc（`domains/<domain>/<slug>.md`）是**整理后的知识**，通过 frontmatter 回指 source。两者是两份东西，不是同一份的搬移——这从根上绕开 P0-1 里 `promote` 拆散 bundle 的坑。
3. **溯源可校验**：curated doc 声明的 `source` / `provenance.asset` 路径必须真实存在，门禁在写入前校验，杜绝"幻觉溯源"。
4. **写入即接线**：curated doc 落 `domains/` 后自动触发该 domain 的索引更新，不依赖人工记得跑 rebuild。
5. **最小增量**：复用现有 `process` / `ingest` / `index` / `search`；不新建独立 KB，不复制链路。

## 名词与边界

| 概念 | 落位 | 角色 | 可变性 |
| --- | --- | --- | --- |
| source package | `<project>/knowledge/inbox/<batch>/` | 证据源（OCR 原文、图片、manifest） | 只读留存，不改写 |
| curated doc | `<project>/knowledge/domains/<domain>/<slug>.md` | 整理后的领域知识 | 可迭代、可归档 |
| 派生索引 | `<project>/knowledge/index/{fts,vector,graph,catalog}` | 检索加速 | 可重建，非事实源 |
| 运行态 | `runs/<project>/knowledge/{processed,manifests}` | 处理中间产物 | 不进 Git |

`promote`（现有）仅适用于**非 bundle 的独立 inbox md** 的简单晋升，不承担 curation；对 source package 一律走 curation 流程。

## Curated Doc Schema

### Frontmatter（门禁必校验）

```yaml
---
title: <string>                 # 必填
domain: <string>                # 必填，须等于所在 domains/<domain>/ 目录名
slug: <kebab-case>              # 必填，domain 内唯一
status: active                  # 必填，枚举：active | needs-review | archived
confidence: verified            # 必填，枚举：verified | observed | unverified
modality: doc                   # 必填
tags: [<string>, ...]           # 可选
source:                         # 必填，非空；每项必须是真实存在的 inbox package / mirror 路径
  - <project>/knowledge/inbox/<batch>/
provenance:                     # 建议；正文关键事实回指到具体资产/页码
  - claim: <string>
    asset: <path>               # 若声明，必须真实存在
    page: <int>
related: [<slug>, ...]          # 可选
created: YYYY-MM-DD
review_after: YYYY-MM-DD        # 可选
---
```

字段尽量与现有 domains frontmatter（`lifecycle.py` / `indexing.build_entry`）兼容，只新增 `provenance` 与对 `source` 非空的强约束。

### 正文骨架（AI 读取优化，非严格复刻原文）

固定段落，缺失段落写"（无 / 待确认）"，不留空：

- 背景与目标 / 适用场景 / 时间线 / 渠道分工 / 用户路径 / 产品·价格·奖品表 / 执行动作清单 / 数据监测指标 / 风险与待确认项 / 引用来源与图片资产

正文只写能从 `source` 核对到的事实；核对不了的进"风险与待确认项"，不得在正文编造。

## 生成与门禁流程

```text
inbox/<batch>/ (证据)
   │  ① 系统生成骨架：frontmatter + 段落标题（不含正文）
   ▼
curated doc 草稿
   │  ② 正文由任意模型 / agent / 人工填充（系统不参与）
   ▼
curated doc 待校验
   │  ③ 门禁校验：schema + 枚举 + 溯源存在性
   ▼  （通过）
   │  ④ 写入 domains/<domain>/<slug>.md
   ▼  ⑤ 自动触发该 domain 增量索引
domains/ (知识) → search 可召回
```

- ①③④⑤ 是系统职责（契约、门禁、接线）；② 是通用能力，系统不绑定模型。
- 门禁不通过则拒绝写入，返回逐条错误（缺字段 / 枚举非法 / source 路径不存在 / provenance.asset 不存在）。

## 命令契约（拟新增，本设计只定契约，实现待后续执行）

拟为 `kb-runtime`（或 `wb-knowledge` 增 mode）新增 `curate`，三个子动作：

| 子动作 | 输入 | 行为 | 写入 |
| --- | --- | --- | --- |
| `curate scaffold` | `--project --from <batch\|slug> --domain --slug` | 生成 frontmatter + 段落骨架（正文留占位注释） | 草稿路径（`runs/` 或指定 out），不进 domains |
| `curate validate` | `--project --path <curated.md>` | 只读校验 schema + 枚举 + 溯源存在性 | 无 |
| `curate commit` | `--project --path <curated.md> --allow-write` | 校验通过 → 写入 `domains/` → 触发增量索引 | `domains/` + `index/` |

- 系统不内嵌 LLM。若要 agent 生成正文，由上层 skill 调模型，产物回灌 `curate validate` / `curate commit`。
- `commit` 后接线索引：优先增量，当前只能全量 `index --rebuild fts`（增量索引列入 P2）。

## 与现有能力的关系

- **复用**：`process` / `ingest`（已有）负责把 source 变成可检索证据；`index` / `search`（已有）负责索引与召回；`curate` 只补"提炼 + 门禁 + 接线"。
- **不替换 `promote`**：`promote` 保留给非 bundle 的简单 inbox→domains 晋升；对 source package 禁用 promote（见 P0-1）。
- **doctor 扩展**：把 curated doc 的 schema / 枚举 / 溯源校验接进 `doctor`，作为持续质量门禁。

## Open Questions（需决策后进入实现）

1. **归档内容是否仍可检索**：`archive` 后的 doc 是保留低质可召回，还是从索引剔除？决定 P0-3 里 `rebuild_index` 是否加 `status` 过滤。倾向：默认剔除，保留 `--include-archived` 显式查询。
2. **去重与增量**：curated doc 与 source 之间、多次 curate 之间如何幂等？倾向：以 `slug` + `content_hash` 判重，`commit` 拒绝重复。
3. **provenance 强度**：`provenance` 逐条回指是"建议"还是"必填"？倾向：`source` 必填非空 + 存在性校验为 P1 硬门禁；逐条 `provenance` 为 P1 建议、P2 升为高价值 doc 的硬门禁。
4. **正文生成是否入库标准工具**：是否提供一个官方 agent prompt 模板？倾向：模板作为 skill 资产（`workbench/wb-knowledge/`），不进 `wb/` 代码，保持"系统不绑模型"。

## 分阶段

- **P1a**：定 schema + 门禁（`curate validate` + doctor 扩展），不写 domains。纯校验，零数据风险。
- **P1b**：`curate scaffold` + `curate commit`，跑通"金样 → 校验 → 写 domains → 重建索引 → 抽检"一条真实链路（首个 consumer：`shuheng` 的两个 inbox package）。
- **P1c（可选）**：把上层"agent 生成正文"沉淀成 skill 流程；接增量索引。

## 验证

- P1a：对一份手写 curated doc 跑 `curate validate`，构造缺字段 / 枚举非法 / source 不存在 / asset 不存在四类样例，断言逐条拦截。
- P1b：对 `shuheng` 一个 inbox package 跑 `scaffold → 填正文 → validate → commit`，再 `search` 抽检（如"7.9 活动完整节奏""秒杀用户路径""抽奖奖品配置""学前线与小学线差异""发布前待确认项"）。
- repo 门禁：`python3 -m apps.workspace.cli.validate_root_layout`、`bash scripts/validate.sh --quick`。

## 不做事项 / 回滚

- 不内嵌模型推理；不复制独立 KB；不把 curated 生成放进 `apps/`；不改 project 数据契约的目录定义。
- 回滚：`curate` 为新增命令，删除对应实现与 CLI/config/doc 改动即可；已生成的 curated doc 可按 `slug` 删除并重建索引。

## 落位与门禁说明

- 本文档写入 `documents/designs/`（owner `wb-design`）。规范流程应经 `wb-design` manager 创建；本轮按用户指令直接落盘，需用 `python3 apps/agent/cmd/wb-design doctor --json` 与 `python3 apps/workspace/cmd/fact-owner resolve --path documents/designs --json` 校验归属。
- 关联设计：[`knowledge-engine-p0-fixups.md`](knowledge-engine-p0-fixups.md)（前置工程修复）、[`knowledge-pdf-ingest.md`](knowledge-pdf-ingest.md)（source package 生成）、[`workbench-project-data-contract-design.md`](workbench-project-data-contract-design.md)（knowledge 目录总契约）。
