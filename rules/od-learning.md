# Agent 学习规则

用于约束 `sn-learning` 从 `sn-finalize` TaskRecord、当前用户明确反馈、真实文件、validator 和 Git 事实中形成当前候选并晋升长期能力。

## 原则

- `sn-learning` 是 Agent 自我学习与提升的唯一 owner、统一用户入口和控制面，不是所有长期资产的超级 writer。
- 同时识别重复摩擦与经验证的成功模式；单次 failure/success、Agent 自评、缺失反馈和 historical-only evidence 都不能自动晋升。
- 候选是 current state：只保留 pending 文件，promoted、rejected 或失效后删除。
- 长期行为变化必须有用户明确的学习 / 优化 execution grant、精确 scope、目标 owner、影响范围和验证方式。用户只要求复盘时保持 candidate；明确要求“优化你自己 / 调整规则 / 让你更懂我并落地”等完整 workflow 时，该请求可覆盖 scope 内的 candidate approve、owner apply、validation/readback 和 resolution，不逐项询问。
- 路由命中、模型或 scheduler 不能产生学习授权；初始 execution grant 不得扩展到新 target、scope 或权限边界。
- 只迁移通用机制，不迁移业务身份、私有配置、secret、远端目标、完整会话或一次性产物。
- TaskRecord 是 Git tracked 的脱敏 evidence，不是 learning 资产；candidate 只引用 task id、fingerprint 和提炼结论。
- Agent assessment、expectation、用户 completion、satisfaction 和 routing quality 分开解释。

## 闭环

```text
TaskRecord/current fact
  -> deterministic evidence gate
  -> schema-constrained synthesis
  -> exact-topic candidate upsert
  -> execution grant / candidate approve machine gate
  -> target owner apply
  -> validation/readback
  -> sn-finalize resolution
  -> delete candidate
```

- Review 先从全量 `history/tasks/**` 派生 resolved fingerprint set，再裁剪 review window；不得用窗口内扫描替代。
- Scheduled review 可以 upsert pending candidate，但不能自行批准。只有用户已批准精确 scope 且 `auto_apply=true` 的 direct `memory`/`insight` target，才可在 dirty、sensitive、validation/readback 全部通过后自动晋升；其它 target 只生成 owner handoff。
- 同 `topic_key + scope + target` 只做确定性合并；scope/target 冲突时停止。
- 自动 candidate 必须有 canonical TaskRecord anchor；无 anchor 时 promotion 停止。
- Multi-project target 每个 child 独立 `pending|applied|validated`；全部 validated 前保留 candidate。

## 数据与配置

| 数据 | 路径 / owner |
| --- | --- |
| 当前 candidate/reference | `documents/learning/`（global） / `sn-learning` |
| repo/project insight | `documents/insights/`、`<project>/documents/insights/` / `sn-learning` |
| repo/project 稳定偏好 | `memory/preferences.md`、`<project>/memory/preferences.md` / `sn-learning` |
| TaskRecord evidence/resolution | `history/tasks/**` / `sn-finalize` |
| 活动事务与锁 | `runs/global/wb-learning/` / Git ignored |

统一 effective view 由 `sn-learning config show --effective` 输出。可调 repo 学习源、review window、信号阈值和候选上限写 `configs/learning.yaml`；目录、owner、review Stage business contract、可选 headless execution policy、schedule 与 schema 分别由 `configs/skills.yaml`、target/manager/skill registry、`skills/internal/sn-learning/stages.yaml`、`skills/internal/sn-model/config/`、schedule 配置和 `learning-*.schema.json` 持有。执行授权与安全门禁不得变成可关闭配置。

## 晋升 owner

| 内容 | Target / owner |
| --- | --- |
| 稳定用户偏好 | `memory` / `sn-learning` 受限 writer |
| 当前判断框架 | `insight` / `sn-learning` 受限 writer |
| 跨任务执行规则 | `rule` / `sn-rules` |
| 可复用流程或模板 | `skill|template` / `sn-create-skill` |
| 确定性实现 | `script|code|config` / `wb-work` |
| 项目知识 | `knowledge` / knowledge manager |

禁止晋升没有 execution grant 的偏好、单次失败或不满意、未复现判断、不能验证的规则、扩大权限边界的能力和项目专属临时约束。Owner apply/readback、TaskRecord resolution 或安全检查任一失败时保留 candidate，不写成功状态。

影响 core 规则、验证脚本或共享入口时按 validation selector 结果运行必要验证；只有 selector 或发布门禁要求时才升级为 `bash scripts/validate.sh --quick`。
