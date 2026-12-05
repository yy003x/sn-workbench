# Portable Ingest Pipeline

本文件定义 `sn-knowledge` 对本地文件及 adapter 已物化内容的通用处理流水线。它不选择项目目录，
也不绑定某个解析器、OCR 模型或索引实现。

## 处理顺序

1. **Materialize**：把 source 固定为本次可重复读取的 bytes；远端内容同时保存 revision/etag。
2. **Identify**：计算 `content_sha256`，记录 MIME type、观察时间和 locator。
3. **Extract**：提取正文、结构和内嵌资产；原始 bytes 保持只读。
4. **Normalize**：统一编码、稳定标题、段落/页码锚点和相对资产引用。
5. **Enrich**：OCR、caption、标签或 embedding 均是可选派生步骤，必须记录 adapter 与版本。
6. **Package**：生成 source manifest、正文、资产和 lineage；所有路径相对 target root。
7. **Validate**：比对源 hash、资产 hash、引用完整性和结果 schema。
8. **Index**：仅在显式写授权下生成派生索引，并用至少一个 query 做 source readback。

## 格式与降级

- 文本/Markdown：保留标题结构、原始 locator 和可定位行/段锚点。
- PDF：优先文本层；只有页面文本不足时才对对应页做渲染/OCR。页码与图片必须可回溯。
- 图片：OCR 与 caption 分开记录；caption 不是原文，也不能提升为 confirmed fact。
- 结构化数据：保留字段类型和 record identity；不要仅输出不可回溯的自然语言摘要。
- 不支持格式：输出 `blocked_dependency`，列出所需 capability；不得写空正文伪装成功。

## 幂等与冲突

- `content_sha256` 相同且 target readback 匹配时返回 `skipped`。
- locator 相同但 hash 改变时创建新 revision，除非调用方明确选择更新策略。
- target 中同一 identity 出现不一致内容时标记 conflict，禁止靠换名称绕过去重。
- batch 内相同 hash 可以复用派生结果，但每个 source identity 仍保留自己的 lineage。

## 证据强度

提取文本、OCR、caption、模型标签和融合结论必须分别标注。索引 snippet 只用于召回；最终事实要回读
source package 中对应原文或资产。无法定位到 source 的摘要只能作为 inferred，不得作为 confirmed。
