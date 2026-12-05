# 报告契约

本契约用于调研报告和证据简报的输出。

## 保存边界

默认在回复中交付。用户明确要求保存时，将报告和 evidence 写入用户选择的 target repository 内相对
目录；未指定时可以建议 `research/<topic-slug>/`。一次性草稿、缓存和中间包不自动成为长期事实源，
也不得逃逸目标 repository。Host 可以施加更窄的输出策略。

## final-report.md

建议结构：

```text
# <topic>

## 结论
## 背景和问题
## 关键发现
## 证据
## 冲突和不确定项
## 建议
## 后续动作
## 来源清单
```

报告正文中，关键事实和建议应能追溯到 evidence ID 或来源路径。

## evidence-brief.md

当用户需要 evidence 支撑后续判断时，补充：

- evidence 使用目标。
- 可选方向（如有）。
- 评价维度。
- 证据支持。
- 风险和不确定项。
- evidence 结论。
- 需要交给 `wb-plan`（普通任务）或当前 Host 的 Skill lifecycle owner（Skill 对象）再做决策的问题。

## design-input-brief.md

当调研结果要进入 planning/design owner 时，补充：

- 设计目标：
- 已验证事实：
- 关键推断：
- 冲突和未知项：
- 对设计的约束：
- 可供设计评估的方向：
- 不建议纳入设计的内容：
- evidence-backed 建议：
- 需要在 `Proposed Plan` 中再次确认的动作：

`design-input-brief.md` 不是正式设计，不写目录结构、实施计划或实现阶段；普通任务交给 `wb-plan`，
Skill 对象交给当前 Host 的 Skill lifecycle owner。

## 长期整理版

长期整理版将证据与报告收敛在用户选择的同一主题目录。未指定时建议：

```text
research/<topic-slug>/final-report.md
research/<topic-slug>/evidence.md
research/<topic-slug>/sources.json
```

`final-report.md` 建议结构：

```text
# <topic>

## 结论
## 可复用观点
## 适用边界
## 来源索引
## 后续使用方式
```

`final-report.md` 不复制完整 raw、缓存、manifest 或全部证据流水；证据细节见同目录 `evidence.md` /
`sources.json`。

## sources.json

来源清单建议字段：

```json
{
  "id": "S01",
  "title": "...",
  "url_or_path": "...",
  "source_level": "L1",
  "published_at": "...",
  "accessed_at": "...",
  "owner": "...",
  "notes": "..."
}
```

## 完成状态

- `success`：关键结论都有 evidence 支撑，未知项已标明。
- `partial`：完成了来源收集或初稿，但关键证据不足、冲突未解或范围未覆盖。
- `failed`：无法获取必要来源，或调研问题无法在当前边界内处理。

最终回复必须说明状态、输出路径、长期整理版路径（如已生成）、source plan 覆盖状态、核心发现、evidence-backed 建议、未确认事项和下一步路由。
