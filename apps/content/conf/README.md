Content Runtime 默认通过 project scope 工作：显式 `--project`、cwd/input path、producer/context（如进程 `WB_PROJECT`）、根 `.env` 的 `WB_PROJECT`。

- `image-quality.json`：成品图片的等比适配、放大门禁、受保护素材角色和编码参数。
- `templates/moments-square-v1.json`：朋友圈 / 家长群方形卡，`2160x2160` master、`1080x1080` 成品。
- `templates/xiaohongshu-portrait-v1.json`：小红书竖版卡，`2160x2880` master、`1080x1440` 成品。
- 默认任何放大都会告警；普通素材超过 `1.25x`、书封/二维码/Logo/文字海报等受保护素材超过 `1.1x` 时阻断。
- `pad` 用留白保持完整画面，`fit` 用居中裁切铺满画布；二者都不拉伸原图。
- 文字、二维码和卡片默认使用 PNG；只有显式标为 `photo` / `background` 的素材默认使用高质量 JPEG。
- 模板色板、字体区域和素材安全区均可配置；当前为中性默认视觉，不包含品牌 Logo、品牌字体或虚构二维码。
- `content-artifact-v1.schema.json`：内容命令的共享 JSON 产物结构契约，固定来源定位、skill/kind/state、时间戳和客户版本规则；运行时由 `apps.content.shared.artifact` 使用同一映射，并额外执行 ready、pending、重复版本和凭证外链门禁。Schema 不表达文件是否存在、来源是否变化等运行时事实。
