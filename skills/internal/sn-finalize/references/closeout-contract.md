# Portable TaskOutcome Contract

## 1. 事实边界

TaskOutcome 只包含调用方可定位的当前任务事实。来源必须标记为 `user`、`artifact`、`validator`、
`readback`、`owner_receipt` 或 `agent_inference`；前五种可形成 `confirmed` 证据，推断只能标记
`inferred`，缺失信息使用 `unknown`。一个成功摘要不能替代具体验证和副作用回读。

输入在进入 outcome 前完成最小披露：保留解决当前任务所需的语义与引用，去除 secret、完整会话、
原始工具日志、图片数据、代码正文和 diff。路径应为调用方可移植的 logical ref；机器绝对路径只有在
显式 adapter receipt 无其它定位方式时才可短暂返回，不能进入可分享的核心 outcome。

## 2. 状态维度

以下维度互不覆盖：

| 维度 | 值 | 含义 |
| --- | --- | --- |
| `status` | `success|partial|failed|blocked|unknown` | owner 基于当前证据的任务结果 |
| `expectation.status` | `met|partial|unmet|not_evaluated` | 用户预期或目标验收情况 |
| `feedback.status` | `not_requested|pending|received` | 用户是否提供了结果反馈 |
| `evidence[].maturity` | `confirmed|inferred|unknown` | 单条事实的证据成熟度 |

后续用户反馈可以改变有效解释，但不能覆写原有 owner 证据。若需要保存历史版本，由 store adapter
按 task identity 和 revision 管理；核心 schema 只表示一个可验证 snapshot。

## 3. 动作、产物与副作用

- `inputs[]` 只保存任务相关的脱敏摘要和可选 logical ref，不保存整段原文。
- `actions[]` 记录真实执行的 owner、why/action/how、状态和最小结果；未运行的步骤不能写成 completed。
- `artifacts[]` 使用 logical ref、类型、状态和可选 digest；不嵌入产物正文。
- `side_effects[]` 单独记录外部或持久写入。`status=unknown` 时必须提供 readback 状态与下一检查动作。
- Git、发布、通知或远端 mutation 只作为已发生事实记录；本 Skill 不执行这些动作。

一个 TaskOutcome 的 `status=success` 要求：至少一条 confirmed evidence，所有 actions 均
completed/skipped，所有 side effects 均为 applied/not_applied 且符合目标，验收为 met，recovery 为
`not_required`。

## 4. Receipt

核心 receipt 至少包含：

- `input_identity`：调用方提供的稳定 identity 或规范化输入的 sha256；
- `outcome_digest`：去除 receipt 自身可变字段后得到的内容 identity；
- `validation.status` 与 validator 版本；
- `incomplete_items[]`；
- `adapter.status=not_requested|not_available|applied|failed|unknown`，以及可选 target/digest/readback。

adapter 写入只有在 `applied` 且 readback digest 一致时完成。accepted、started 或仅拿到 target 都不算完成。

## 5. Feedback 更新

更新必须由 stable task identity 唯一定位，保留原 `status` 和证据，再更新 `feedback`。如果用户反馈
指出未完成或不满意，可由消费者派生 effective outcome；不得回写伪造原 owner 判断。无法唯一绑定时
返回 `invalid_input`，不能静默选择最近记录。

## 6. Optional host adapter

持久化、历史检索、learning link 与宿主路由 envelope 都属于可选 adapter data。adapter 可以把本
schema 映射到自己的 TaskRecord 或数据库协议，但映射、路径、锁和迁移由 adapter 自己拥有。核心
Skill 不依赖这些设施，adapter 缺失时仍可产生并验证 TaskOutcome。
