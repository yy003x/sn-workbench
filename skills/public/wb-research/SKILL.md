---
name: wb-research
description: "Collect source-backed external/current evidence for platform rules, competitors, tools, tutorials, and design inputs. Not for decisions, implementation plans, product-code edits, or remote writes."
metadata:
  short-description: "外部事实 evidence、来源计划和证据包整理"
  category: public
---

# wb-research Skill

## 概览

`wb-research` 负责外部可变事实、平台规则、竞品资料、工具现状和教程资料的 evidence 生产，输出必须能追溯到来源。它不做架构决策、不写 PRD、不拆实施计划，也不修改产品代码。

## 触发条件

当任务需要外部来源或当前事实时使用本 skill，包括：

- 小红书、朋友圈、社群等平台规则和内容趋势。
- 图书运营竞品、同类账号、选题参考、活动玩法、渠道策略。
- 外部工具、模型、CLI、GUI、Python 依赖等当前状态、公开能力和来源证据收集。
- 用户说”查一下””搜一下””调研””最新””竞品””业界怎么做””有没有工具/框架/API/教程”。

## 边界与路由

本 skill 负责外部可变事实、平台规则、竞品资料和工具现状的 evidence 生产，输出必须能追溯到来源。
不属于本 skill 的任务交还当前 Host，由其选择对应业务 owner。

## research_mode

`wb-research` 只保留三个 evidence mode：

- `source-check`：快速核对外部事实、来源日期和适用边界。
- `evidence-pack`：收集 sources、evidence 和 claim map，可按需落盘。
- `design-input`：把 evidence 整理成 `design-input-brief.md`，供 `wb-plan` 做通用判断/设计/规划；若
  业务对象是 Skill，则交给当前 Host 的 Skill lifecycle owner。

不使用 `decision`、`design`、`plan` 等 mode 名称，避免与 planning owner 抢边界。

每个 mode 还必须选择 `quick|standard|deep` 证据深度；深度决定来源数量、反证搜索和结论降级门禁，
不改变本 Skill 的 owner 边界。规则见
[`references/depth-policy.md`](references/depth-policy.md)。

## Artifact 边界

默认在回复中交付，不要求任何 Host 私有目录或 runtime。用户明确要求保存时，写入用户选择的
target repository 内相对路径；未指定时可以建议 `research/<topic-slug>/`。报告、证据、来源索引和本
Skill 产生的中间材料必须留在该目录内，不得经由绝对路径、`..` 或 symlink 逃逸目标 repository。
Host 可以施加更窄的安全输出策略，但不能把它变成本 Skill 正确执行的依赖。

## 引用路由

核心原则是 source-first：先明确调研问题和来源计划，再建立 sources、evidence 和 claim map，最后写结论。展开各环节时按需读取参考文档：

- 制定来源计划、判断来源等级或选择国内/全球来源时，读取 `references/source-policy.md`。
- 整理 evidence、claim map，区分事实/推断/未知项时，读取 `references/evidence-contract.md`。
- 生成最终报告、evidence brief 或 design input brief 时，读取 `references/report-contract.md`。
- 选择 quick/standard/deep 预算和降级条件时，读取 `references/depth-policy.md`。

## 执行流程

总体遵守：`resolve`（研究问题）→ `prepare`（Source Plan 与来源）→ `produce`（evidence/claim/report）→ `apply?`（授权保存报告）→ `review`（来源、日期和 claim）→ `result`。

### 步骤 1：明确研究问题

确认主题、时间范围、地域/平台、输出深度和 evidence 使用目标。边界不清时只问一个关键问题。

### 步骤 2：制定来源计划

建立 Source Plan Checkpoint：明确优先来源类型、覆盖范围、排除来源和成功标准。优先选择官方文档、平台规则、产品页面、公开案例、可信媒体或用户提供材料；避免把营销软文、未署名转载和过期内容当事实源。来源分级与国内/全球取舍见 `references/source-policy.md`。

### 步骤 3：收集并记录来源

对每个来源记录 URL/路径、发布时间或访问时间、发布方、适用边界。可变事实必须核对日期。

### 步骤 4：提取证据与判断

先提取 evidence（每条绑定来源，不直接写结论），再建立 claim map，区分事实、推断、观点、冲突和未确认项。关键结论必须能追溯到来源；来源冲突时说明冲突。证据条目与 claim map 的写法见 `references/evidence-contract.md`。

### 步骤 5：输出报告或交接

轻量调研直接在回复中给结论和来源，不落盘。用户要求保存时，将同一主题的文件收敛在目标
repository 内一个目录，例如：

```text
research/<topic-slug>/final-report.md
research/<topic-slug>/evidence.md
research/<topic-slug>/sources.json
```

具体目录由用户或 Host 的项目约定决定；本 Skill 只要求路径位于目标 repository 内并且产物可重建、
来源可追溯。过程文件不自动成为长期事实源。

需要支撑后续判断时补 `evidence-brief.md`；需要进入设计时补 `design-input-brief.md` 并按业务对象交给
`wb-plan` 或当前 Host 的 Skill lifecycle owner。报告、证据简报与设计输入简报的结构见
`references/report-contract.md`。超出 evidence 生产的内容生成交还当前 Host 路由。

## 输出契约

- 输出：`research_mode`、核心结论、来源列表、适用边界、未确认项和下一步建议。
- 文件产物：只有用户要求保存时，写入 target repository 内明确选择的目录；建议使用
  `research/<topic-slug>/final-report.md`、`evidence.md` 和 `sources.json`。
- 成功标准：关键结论都有来源支撑，且日期和适用范围清楚。
- 部分完成：来源不足、冲突未解或访问受限时，标记为 partial。

## 安全边界

默认远端读取 + 本地写入报告。不执行登录态操作、远端写入、批量抓取、绕过访问控制或付费内容下载。不保存 secret、cookie、token、账号密码、完整 JWT 或用户隐私。

## 验证

修改本 skill 后，检查 `SKILL.md`、references 和 metadata 能够在脱离原 repository 时独立理解；实际
调研交付前，人工核对核心结论是否都有来源支撑。Host 可以额外运行自己的 registry、routing 或
integration validation，但它们不是本 Skill 的 correctness dependency。

结构化 evidence pack 可以用随 Skill 提供的只读校验器验证：

```bash
python3 <wb-research-dir>/scripts/validate_result.py <result.json> --json
```

## 脚本依赖

- Skill-local scripts：`scripts/validate_result.py`，只读校验 `wb-research-result/v1`，不联网、不写输入。
- Root shared scripts：无。
- External tools/env：按任务使用浏览或来源连接器；本 skill 不保存其凭证。

## 完成标准

最终回复说明 `research_mode`、`depth`、来源覆盖和反证搜索情况、输出路径、关键结论、被降级的结论、
未确认问题，以及下一步应回到 chat、design、execute 还是 content-generate。
