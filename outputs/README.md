# Outputs

`outputs/` 按 scope 段组织机器产物，与 `runs/` 同构：`outputs/<scope>/<owner>`，`scope` 为 `global` 或 `<project>`。

- `outputs/global/<owner>`：跨项目或平台级一次性草稿、迁移审计、全局快照。
- `outputs/<project>/<owner>`：归属单一项目的交付物。

可复用内容需要晋升到 `documents/`、`<project>/documents/`、`<project>/knowledge/`、`memory/`、`rules/` 或 `skills/` 后才成为长期事实源。

本目录及子目录不再保留额外 `README.md`；历史 README 内容如需保留，改名为 `legacy-*-readme.md`。
