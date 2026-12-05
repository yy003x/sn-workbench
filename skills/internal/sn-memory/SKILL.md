---
name: sn-memory
description: "Manage compact promoted memory and session-digest indexes under one explicit root with provenance, preview hashes, atomic writes, search, and readback. Not for raw transcripts or learning decisions."
metadata:
  short-description: "晋升记忆与会话摘要索引管理"
  category: workbench
---

# sn-memory

`sn-memory` 是紧凑长期记忆和会话重点摘要索引的 filesystem manager。`sn-learning` 只产生候选，
`sn-training` 冻结候选并决定是否执行；本 Skill 只对一个显式 memory root 做验证、preview、原子写入、检索和 readback。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-memory.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 职责与边界

- `upsert_memory`：按稳定 entry id 合并已由 `sn-training` 冻结的偏好、方法或约束到 `preferences.md`。
- `sync_session_index`：校验完整 `SessionDigestIndex/v1`，再把脱敏 `SessionDigest` 元数据合并到
  `index/session-history.json`；存在 source/archive error 时 fail closed。
- `status/search`：只读检查当前记忆和摘要索引。
- 不读取或保存原始 transcript、完整 messages、工具日志、secret、代码副本或未晋升候选。
- 不生成 candidate、不批准 promotion，也不替 `sn-lifecycle` 移动或删除原始 Session 文件。

## 写入协议

请求符合 [`schemas/memory-request.schema.json`](schemas/memory-request.schema.json)。写入必须先运行 preview，
得到绑定 request 和目标写前状态的 `preview_sha256`；apply 必须提供同一 hash 和外部写授权。
Workbench adapter 会验证上游 intent，并为具体 request、目标和写前状态生成一次性 bound grant；
缺少 intent 时，`--allow-write` 本身不能代替授权。Session index 的 `errors` 和每条 archive receipt
都必须成功；不能仅凭空 `errors` 忽略 `readback=false`。

```bash
.bin/agent_python -m skills.internal.sn-memory.scripts.memory --root /explicit/memory status --json
.bin/agent_python -m skills.internal.sn-memory.scripts.memory --root /explicit/memory preview --request request.json --json
.bin/agent_python -m skills.internal.sn-memory.scripts.memory --root /explicit/memory apply --request request.json \
  --allow-write --expected-preview-sha256 <sha256> --json
.bin/agent_python -m skills.internal.sn-memory.scripts.memory --root /explicit/memory search --query scheduler --json
```

写入使用同目录临时文件、`fsync`、原子替换和 SHA-256 readback。失败不会把 preview、started 或文件存在
误报为完成。

## 完成信号

- 目标只可能是显式 root 下的 `preferences.md` 或 `index/session-history.json`；
- request、写前 hash、preview hash 和写后 hash 一致；
- session index 每项保留 TaskRecord/source digest/archive ref 等 provenance，不保存原始对话；
- 重复 apply 为 no-op，冲突或目标变化 fail closed；
- receipt 与最终文件 readback 一致。

## 验证

```bash
python3 -m py_compile scripts/memory.py
PYTHONPATH='' python3 -m unittest discover -s tests -p 'test_*.py'
```
