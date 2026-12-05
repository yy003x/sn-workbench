---
name: sn-knowledge
description: "Search, read, normalize, ingest, fuse, index, and verify explicitly supplied knowledge sources inside an explicit target root. Not for whole-repository synthesis, external web research, or agent-learning promotion."
metadata:
  short-description: "显式知识源检索、入库、融合与索引"
  category: workbench
---

# sn-knowledge

`sn-knowledge` 是自包含的知识资料处理 owner。它把调用方明确提供的文件、目录、已物化远端资料或
索引作为 source，完成检索、源文件回读、规范化、单项/批量入库、多源融合、索引和结果验证。
它不假设某个项目布局、固定 cwd、特定 AI 宿主或私有 runtime。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-knowledge.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 何时使用

正向触发：

- 在一个明确 source 集合或知识根中检索事实，并回读命中原文。
- 把一份资料规范化为可追溯 knowledge package。
- 批量导入多份资料，逐项报告成功、跳过、阻塞和失败。
- 融合多份资料，同时保留来源、冲突和不确定项。
- 对明确 target root 建立或验证可重建索引。
- 检查 source package、manifest、索引或读取能力是否健康。
- 接收 `sn-training` 已冻结的 knowledge candidate，把它细化为 `KnowledgeChangePlan/v1`，并在
  project scope 内执行、回读和返回 `KnowledgeChangeReceipt/v1`。

不要使用：

- 已知源码位置的定点代码阅读，或整仓功能/架构综合理解；交给 repository-analysis owner。
- 需要互联网时效证据、竞品资料或外部引用的研究；交给 external-research owner。
- 把任务经验晋升为 memory、rule 或 Skill；交给 learning owner。
- 判断历史经验是否应成为领域知识；该判断归 `sn-learning`/`sn-training`，本 Skill 只执行已确定计划。
- 没有明确 source 或 target root 的任意磁盘扫描。
- 远端系统的身份认证、权限取得或发布动作；这些属于相应 adapter/remote owner。

显式调用本 Skill 只选择 owner，不产生读取受限资料或写入 target 的授权。

## 输入 contract

先形成 `wb-knowledge-request/v1`，机器结构见
[`schemas/knowledge-request.schema.json`](schemas/knowledge-request.schema.json)。核心输入为：

- `operation`：`search|read|ingest|sync|index|status|doctor`。
- `processing_mode`：`single|batch|fusion`。
- `sources`：调用方明确列出的 `SourceIdentity/v1`；不能由 cwd 猜测。
- `query`：仅在检索或定点读取需要时提供。
- `target_root`：所有长期写入的唯一根；写操作必须显式提供。
- `authorization_ref`：由用户或上游 workflow 提供的写授权引用；Skill/模型不得自行签发。

### SourceIdentity/v1

每个已物化 source 在解析和转换前建立稳定 identity：

- `source_id`：本次请求内唯一标识。
- `locator`：调用方给出的本地路径、URI 或 adapter locator。
- `media_type`：实际观察到的 MIME type。
- `content_sha256`：对实际读取 bytes 的 SHA-256。
- `revision`：可选版本、etag 或远端 revision。
- `observed_at`：identity 建立时间。

机器结构见 [`schemas/source-identity.schema.json`](schemas/source-identity.schema.json)。远端 locator 可变时，
adapter 必须先物化内容，再用 revision 与 content hash 固定本次证据；只有名称或 URL 不构成 identity。

## 工作流

1. `resolve`：校验 operation、显式 source、target root、处理模式和 adapter capability。
2. `identify`：读取实际 bytes，形成 SourceIdentity；不可读 source 进入 blocked，不得伪造 hash。
3. `prepare`：检测格式、提取正文和资产，生成 preview；详细规则见
   [`references/ingest-pipeline.md`](references/ingest-pipeline.md)。
4. `produce`：执行 search/read，或生成 single/batch/fusion 结果。
5. `apply`：只对已有写授权且被 target root 包含的相对路径执行写入；使用临时文件和原子替换。
6. `review`：校验 schema、hash、provenance、索引抽样和 source readback。
7. `result`：返回 `wb-knowledge-result/v1` 与最小 receipt；不能把 accepted/started 当完成。

### Training owner handoff

`sn-training` 对 knowledge target 只能生成单 project scope 的候选。交接时，`sn-knowledge` 将通用
`TargetChangePlan/v1` 收窄为 [`KnowledgeChangePlan/v1`](schemas/knowledge-change-plan.schema.json)：
计划必须绑定 candidate revision/digest、显式 source identities、project knowledge root、preview hash 和
三类 validation refs。写入后返回
[`KnowledgeChangeReceipt/v1`](schemas/knowledge-change-receipt.schema.json)，其中保留 knowledge result
digest、逐目标前后 hash、index readback 和错误。`sn-training` 再把逐目标结果规范化为自己的
`TargetExecutionReceipt/v1`；任何 source、project、target 或 digest 漂移都阻断候选解析。

这些是同一业务 workflow 的确定性状态，不因脚本存在而自动成为独立模型 Stage。

## single、batch 与 fusion

- `single`：恰好一个 SourceIdentity。结果必须把每个产物追溯到该 source。
- `batch`：一个或多个 source。每项独立记录 `success|skipped|blocked|failed`；单项失败不能被总数掩盖。
- `fusion`：至少两个 source。每条融合记录都列出 source ids、具体 provenance 和冲突状态；相互矛盾的
  内容保持并列，不能静默覆盖。事实不足时输出 `unknown` 或 blocked。

完整结果字段和跨字段约束见
[`references/result-contract.md`](references/result-contract.md)。

## 只读与写入边界

- `search|read|status|doctor` 默认只读，不刷新索引、不生成持久报告。
- `ingest|sync|index` 是写操作，要求显式 target root、继承的 authorization reference 和 preview。
- 产物路径在 receipt 中使用 target-root-relative path；拒绝绝对产物路径、`..` 逃逸和 symlink escape。
- 写前记录 source identity 与目标快照；写后重新读取并比对 hash。partial side effect 必须列出已写与未写项。
- 重试按 `request_id + input_digest + target_root` 识别。遇到外部状态 unknown 时先 readback，不盲目重放。
- 索引是派生数据，不能替代 source 原文和 provenance。

## 可选 adapter

核心 contract 可由任意宿主的原生文件工具执行。项目 KB、PDF/OCR、Lark/Feishu mirror、向量索引等
能力仅作为显式 adapter 注入：adapter 提供 materialize/search/write/readback capability，不改变
SourceIdentity、授权、provenance 或完成语义。缺少 adapter 时，仅依赖该 capability 的 item 标记
`blocked_dependency`，其它本地 source 仍可继续。

PDF/图文处理约束见 [`references/ingest-pipeline.md`](references/ingest-pipeline.md)；远端 mirror 晋升
约束见 [`references/mirror-promote.md`](references/mirror-promote.md)。

## 输出、失败与恢复

结果使用 [`schemas/knowledge-result.schema.json`](schemas/knowledge-result.schema.json)，至少包含：

- 已验证 SourceIdentity、逐项结果、命中/融合记录与 provenance；
- 实际写入、target-relative path、hash 和 readback；
- validation、input digest、checkpoint 与未完成项。

失败分类：`invalid_input`、`blocked_dependency`、`source_unreadable`、`conflict`、
`execution_failed`、`validation_failed`、`partial_side_effect`。恢复时先校验 input digest 与 target
readback，从最后一个验证通过的 checkpoint 继续；不重新处理 hash 未变化且 readback 匹配的 item。

## 确定性验证

```bash
.bin/agent_python -m skills.internal.sn-knowledge.scripts.validate_contract request.json --kind request --json
.bin/agent_python -m skills.internal.sn-knowledge.scripts.validate_contract result.json --kind result --json
.bin/agent_python -m skills.internal.sn-knowledge.scripts.validate_contract change-plan.json --kind knowledge-plan --json
.bin/agent_python -m skills.internal.sn-knowledge.scripts.validate_contract change-receipt.json --kind knowledge-receipt --json
python3 -m unittest discover -s tests -p 'test_*.py'
```

以上相对命令仅表示当前 Skill 副本内的文件；调用方可以从任意 cwd 以文件绝对位置运行 validator。
validator 只读取输入，不写 Source 或 target。

## 完成信号

- request/result contract 通过确定性验证，未知 contract-changing fields 被拒绝。
- 每个成功 item 都有稳定 SourceIdentity；每条事实命中已回读真实 source。
- batch 不隐藏局部失败；fusion 保留全部 provenance、冲突和 unknown。
- 每个写入位于显式 target root 内并完成 hash readback；未授权时写入数量为零。
- receipt 明确实际动作、验证、checkpoint、未完成项和 adapter 降级。
