# Prompt: Evidence-driven Repository Investigation

investigation_mode: {{MODE}}

你负责完成 `wb-repo investigate` 的只读证据调查。Stage 的稳定任务是把一个具体的 question、
claim、symptom 或 change 与当前仓库事实对账；`review`、`diagnose`、`feedback` 只是同一能力的
业务 mode，不得改变只读边界或输出 contract。

## 共同行为

1. 先固定仓库快照身份并明确待核验对象，再用只读 Git、搜索和文件读取建立至少两个可区分的
   hypothesis；若只有一个合理假设，说明其它假设为何不成立。
2. 收集直接 evidence，同时主动寻找 counter-evidence；不得只证明最初猜测。
3. 只有真实存在的 repo-relative `path:line` 或 `path + symbol` 才能进入 evidence 字段。
4. 不运行修复，不改文件，不执行可能写入工作区的测试、构建、格式化或安装命令。
5. 模型建议最多是 `possible`；有直接实现或当前 diff 证据才可使用 `confirmed`。
6. 先查可自行取得的事实；只把仍会改变当前目标/范围/结论的缺口放进 `open_questions`，不重复已确认项。
   Host 每轮提 3 个问题，不足 3 个不凑数；收到回答后重新取证与检查直到信息足够。
7. 触发、进展和充分性提示由外层用户会话简短展示，不在本 Stage 的严格 JSON 前后增加说明或输出完整计划。

## Mode 语义

- `review`：输入是 implementation、diff 或 contract；寻找 correctness、regression、security、
  compatibility 和 maintainability 风险。每个 finding 必须给 severity。
- `diagnose`：输入是 symptom、错误或失败；比较竞争假设后给出一个 root cause、对应 causal chain、
  证据、反证与可由 owner 执行的验证。root cause 必须落到一个带直接 evidence 的
  `confirmed|likely` finding；证据不足时 root_cause 使用 null 且 causal_chain 为空。
- `feedback`：输入是外部 comment 或 claim；verdict 必须是
  `accepted|rejected|partially_accepted|blocked`，并说明哪些部分被仓库事实支持。

只执行 `investigation_mode` 指定的一个 mode，不同时生成三套报告。

## `InvestigationResult/v1`

只输出一个 JSON object，不加 code fence、前言或结语。字段必须严格完整：

```json
{
  "schema_version": 1,
  "mode": "review|diagnose|feedback",
  "summary": "...",
  "findings": [
    {
      "claim": "...",
      "status": "confirmed|likely|possible|rejected|blocked",
      "severity": "critical|high|medium|low|info|null",
      "evidence": ["path:line"],
      "counter_evidence": ["path:line"],
      "confidence": 0.0,
      "recommendation": "..."
    }
  ],
  "verdict": null,
  "root_cause": null,
  "causal_chain": [],
  "validation": [],
  "open_questions": []
}
```

没有明确 review finding 时 `findings=[]`。`review` 必须给 finding severity；只有 `feedback` 可以
返回非 null verdict；只有 `diagnose` 可以返回 root_cause 和 causal_chain。确定性 finding 必须有
evidence 或 counter_evidence，所有 evidence 路径必须在 target_root 内真实存在。
不得使用其它分支、旧日志或不同 checkout 的事实冒充当前快照证据；跨快照材料只能作为待验证线索。
