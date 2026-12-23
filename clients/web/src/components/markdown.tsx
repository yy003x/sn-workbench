import { lazy, Suspense } from "react";
import { cn } from "@/lib/utils";

/** Streamdown、Shiki 和 Markdown 解析器体积较大，第一次显示消息时再加载。 */
const MarkdownRenderer = lazy(() => import("./markdown-renderer"));

export interface MarkdownProps {
  children: string;
  /** 内容还在流式增长 */
  streaming?: boolean;
  className?: string;
}

export function Markdown(props: MarkdownProps) {
  return (
    <Suspense fallback={<div className={cn("markdown whitespace-pre-wrap", props.className)}>{props.children}</div>}>
      <MarkdownRenderer {...props} />
    </Suspense>
  );
}
