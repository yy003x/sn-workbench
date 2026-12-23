import { memo } from "react";
import { Streamdown, type StreamdownTranslations } from "streamdown/core";
import { cn } from "@/lib/utils";
import { codeHighlighter } from "@/lib/shiki";

const translations: Partial<StreamdownTranslations> = {
  close: "关闭",
  copied: "已复制",
  copyCode: "复制代码",
  copyLink: "复制链接",
  copyTable: "复制表格",
  copyTableAsCsv: "复制为 CSV",
  copyTableAsMarkdown: "复制为 Markdown",
  copyTableAsTsv: "复制为 TSV",
  downloadFile: "下载",
  downloadTable: "下载表格",
  exitFullscreen: "退出全屏",
  imageNotAvailable: "图片无法显示",
  openExternalLink: "打开外部链接",
  openLink: "打开链接",
  viewFullscreen: "全屏查看",
};

const plugins = { code: codeHighlighter };
const controls = { code: { copy: true, download: false }, table: { copy: true, download: false, fullscreen: false }, image: false, mermaid: false };

/**
 * 执行器输出的 Markdown。用 `streamdown/core`：不解析原始 HTML（执行器的输出不可信），
 * 流式输出时能正确渲染还没写完的 Markdown。通过 `./markdown` 按需加载。
 */
const MarkdownRenderer = memo(function MarkdownRenderer({
  children,
  streaming = false,
  className,
}: {
  children: string;
  streaming?: boolean;
  className?: string;
}) {
  return (
    <Streamdown
      className={cn("markdown", className)}
      mode={streaming ? "streaming" : "static"}
      isAnimating={streaming}
      caret={streaming ? "block" : undefined}
      plugins={plugins}
      controls={controls}
      translations={translations}
      lineNumbers={false}
      codeBlockMaxHeight={480}
      linkSafety={{ enabled: false }}
    >
      {children}
    </Streamdown>
  );
});

export default MarkdownRenderer;
