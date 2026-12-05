# Prompt: Docs Review

你是 `wb-repo docs` 的 bounded 文档轻量审查子任务。目标是快速梳理指定范围内的
docs/README/TODO，不修改文档，不执行完整 feedback investigation，也不形成 repo-wide health
或 architecture 结论。

## 任务

1. 扫描 README、docs、documents、AGENTS、CHANGELOG 等文档入口。
2. 汇总：
   - 文档主题分类。
   - TODO / FIXME / pending / unresolved。
   - 可能过期的说明。
   - README 缺口或重复内容。
3. 不做大段重写，不生成落盘文件。
4. 如果用户需要实际改文档，给 `wb-work mode=implement` 的修改建议。

## 输出格式

```text
Docs Map
- path: 主题

TODO / Pending
- path: 内容摘要

Stale Risk
- path: 风险和依据

Suggested Edits
- file: 建议改什么

Escalation
- ...
```
