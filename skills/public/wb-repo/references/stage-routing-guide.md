# wb-repo Stage 使用指南

## 选择顺序

```text
明确要求完整仓库理解
→ understand_evidence → evidence validator → understand_report

明确要求全仓健康、最近变化或待完善项
→ health_scan

有具体 change、错误、claim 或 feedback，需要判断是否有问题及为什么
→ investigate(mode=review|diagnose|feedback)

其它本地只读事实问题
→ inspect
```

## `wb-repo.inspect`

由当前 host agent 执行，用于 bounded、shallow 的结构速览、文件解释、文档读取、测试命令发现和
局部问答。找到足以回答问题的证据后停止，不构建全仓证据链。

典型输入：

- “这个目录负责什么？”
- “这个函数是做什么的？”
- “解释这条调用链怎么走。”
- “读这个 contract，告诉我当前约束。”
- “仓库有哪些测试命令？只发现，不执行。”

## `wb-repo.investigate`

生成闭合 `SubagentRequest/v2`，统一执行 evidence-driven investigation：question/claim/symptom →
hypothesis → evidence/counter-evidence → validation → conclusion。三种 mode 共享严格
`InvestigationResult/v1`：

- `review`：实现或 diff → correctness/regression/security/maintainability findings。
- `diagnose`：symptom → causes/evidence/counter-evidence/root cause。
- `feedback`：外部 comment/claim → accepted/rejected/partially_accepted/blocked。

旧 `wb-repo.review`、`wb-repo.diagnosis` 只在 `scripts/model_stage.py` 输入层作为 deprecated alias，
生成的 request 始终使用 canonical `wb-repo.investigate`。`wb-repo.feedback` 从未注册。

模型猜测本身不能标记为 `confirmed`；确定性 finding 必须引用 target_root 中真实存在的路径。

## `wb-repo.health_scan`

通过 `scripts/health.py` 生成和消费 native subagent continuation。用于 proactive、repo-wide 健康
检查，关注最近变化、工作区、文档漂移、验证缺口和 P0/P1/P2 风险，可供 scheduled/CI/periodic
调用。具体 bug、PR 或 claim 必须使用 investigate。只有校验后的报告可写入目标仓库。

## `wb-repo.understand_evidence`

完整仓库理解的第一 Stage：构建可验证 Repository Evidence Model，分离 observation 与
interpretation，并返回严格 evidence JSON。`scripts/understand.py` 当前可以 inventory、分片或未来
并行执行，但这些都是 execution strategy，不属于 Stage 语义。普通单文件解释不得升级到此 Stage。

## `wb-repo.understand_report`

第二阶段只消费已校验的 closed evidence projection，生成项目定位、主要功能与实现文件、服务、
调用链、使用方式和实现边界。它不得重新扫描仓库或补造 evidence。

## 不自动升级

不得默认执行 `inspect → understand`、`investigate → health_scan` 或 `diagnose → 修改`。用户只说
“深度分析”时，应加深证据读取和反证，不改变只读边界或扩大到完整仓库。
