# Documents

`documents/` 只保存 wb 平台本体的当前架构契约；项目专属的指南、设计、研究、洞察、学习和培训写 `<project>/documents/`（默认 baigong），不集中到根目录。

| 目录 | Owner | 用途 |
| --- | --- | --- |
| `documents/designs/` | historical evidence (`wb-repo` read-only) | 保留既有平台 contract/pending 历史事实；不恢复旧 workflow，不批改 metadata。普通 design/Plan 过程产物由 `wb-plan` 写入声明 output root，Skill source/设计归 `wb-create-skill` |

本目录不保存 raw、manifest、下载缓存、执行日志、上传结果、任务记录、旧版本、迁移说明或历史归档。一次性产物写 `outputs/`，活动运行态写 `runs/` 并在任务结束后清理，过往版本只通过 Git 追溯。

标准化数据 producer 的 owner、适用项目和写入路径以 `configs/skills.yaml` 为准；manager 固定入口位于 `apps/workspace/conf/managers.yaml`。新增一级目录前先补当前契约和验证。
