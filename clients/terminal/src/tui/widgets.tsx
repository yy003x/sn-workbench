/** TUI 的通用小部件：快捷键提示、可滚动的视口。 */
import { useEffect, useRef, type ReactNode } from "react";
import { Box, Text, useBoxMetrics, type DOMElement } from "ink";

/** 底部的快捷键提示：`n 新建 · q 退出`。 */
export function KeyHints({ hints }: { hints: readonly (readonly [string, string])[] }) {
  return (
    <Text wrap="truncate-end">
      {hints.map(([key, label], i) => (
        <Text key={key}>
          {i > 0 && <Text dimColor>{" · "}</Text>}
          <Text color="cyan">{key}</Text>
          <Text dimColor>{` ${label}`}</Text>
        </Text>
      ))}
    </Text>
  );
}

/**
 * 占满剩余高度的视口。内容超出时贴底显示（最新的在最下面），顶部被裁掉；
 * scrollBack 是从底部往上翻的行数，超出范围时按最大值处理。onMaxScroll 报告最多能往上翻多少行。
 */
export function Viewport({
  scrollBack,
  onMaxScroll,
  children,
}: {
  scrollBack: number;
  onMaxScroll?(max: number): void;
  children: ReactNode;
}) {
  const outer = useRef<DOMElement>(null);
  const inner = useRef<DOMElement>(null);
  const outerMetrics = useBoxMetrics(outer);
  const innerMetrics = useBoxMetrics(inner);
  const overflow = innerMetrics.height > outerMetrics.height;
  const max = Math.max(0, innerMetrics.height - outerMetrics.height);
  const offset = Math.min(Math.max(0, scrollBack), max);
  useEffect(() => {
    onMaxScroll?.(max);
  }, [max, onMaxScroll]);
  return (
    <Box
      ref={outer}
      flexDirection="column"
      flexGrow={1}
      flexShrink={1}
      minHeight={0}
      overflowY="hidden"
      justifyContent={overflow ? "flex-end" : "flex-start"}
      contentOffsetY={-offset}
    >
      <Box ref={inner} flexDirection="column" flexShrink={0}>
        {children}
      </Box>
    </Box>
  );
}
