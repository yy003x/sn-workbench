/** 时间线（api-client 的共享逻辑整理好的轮次和条目）在终端里的显示。 */
import { memo } from "react";
import { Box, Text } from "ink";
import { Spinner } from "@inkjs/ui";
import type { Timeline, TimelineItem, TimelineTurn } from "@snw/api-client";
import { errorInfoText, usageSummary } from "../lib/format.js";
import { TOOL_STATUS_LABEL, toolKindLabel, turnStatusLabel } from "../lib/labels.js";
import { renderMarkdown } from "../lib/markdown.js";
import { permissionTitle, resolutionText } from "../lib/permissions.js";

const PLAN_MARK: Record<string, string> = { completed: "[x]", in_progress: "[~]" };

/** 思考默认只显示最后几行。 */
const THOUGHT_LINES = 3;
const STDERR_LINES = 3;

const markdownCache = new Map<string, string>();

/** 渲染消息的 Markdown；同样的文本只渲染一次（流式输出时只有最后一条消息在变）。 */
function markdown(text: string, color: boolean, width: number): string {
  const key = `${color ? 1 : 0}:${width}:${text}`;
  let out = markdownCache.get(key);
  if (out === undefined) {
    out = renderMarkdown(text, { color, width }).replace(/\n+$/, "");
    if (markdownCache.size > 500) markdownCache.clear();
    markdownCache.set(key, out);
  }
  return out;
}

export interface TimelineViewProps {
  timeline: Timeline;
  color: boolean;
  width: number;
}

export function TimelineView({ timeline, color, width }: TimelineViewProps) {
  const turns = timeline.turns.filter((turn) => turn.id !== "" || turn.items.length > 0);
  if (turns.length === 0) return <Text dimColor>还没有轮次。按 / 发送指令。</Text>;
  return (
    <Box flexDirection="column">
      {turns.map((turn) => (
        <TurnView key={turn.id || "session"} turn={turn} color={color} width={width} />
      ))}
    </Box>
  );
}

const TurnView = memo(function TurnView({ turn, color, width }: { turn: TimelineTurn; color: boolean; width: number }) {
  return (
    <Box flexDirection="column" marginBottom={1}>
      {turn.id !== "" && (
        <Text color="cyan" bold>
          {`#${turn.index ?? "?"} › `}
          <Text color="white">{turn.prompt ?? ""}</Text>
        </Text>
      )}
      {turn.items.map((item) => (
        <ItemView key={item.key} item={item} color={color} width={width} />
      ))}
      {turn.id !== "" && <TurnStatus turn={turn} />}
    </Box>
  );
});

function TurnStatus({ turn }: { turn: TimelineTurn }) {
  const label = turnStatusLabel(turn.status);
  switch (turn.status) {
    case "succeeded": {
      const usage = usageSummary(turn.usage);
      return (
        <Text color="green">
          {`✓ ${label}`}
          <Text dimColor>{`${turn.stopReason ? `（${turn.stopReason}）` : ""}${usage ? ` · ${usage}` : ""}`}</Text>
        </Text>
      );
    }
    case "failed":
    case "interrupted": {
      const error = errorInfoText(turn.error);
      return <Text color="red">{`✗ ${label}${error ? `：${error}` : ""}`}</Text>;
    }
    case "canceled":
      return <Text color="yellow">{label}</Text>;
    case "awaiting_approval":
      return <Text color="yellow">{`⚠ ${label}`}</Text>;
    case "running":
      return <Spinner label={label} />;
    case "queued":
      return <Text dimColor>{label}</Text>;
    default:
      return turn.status ? <Text dimColor>{label}</Text> : null;
  }
}

function lastLines(text: string, count: number): { text: string; hidden: number } {
  const lines = text.replace(/\n+$/, "").split("\n");
  if (lines.length <= count) return { text: lines.join("\n"), hidden: 0 };
  return { text: lines.slice(-count).join("\n"), hidden: lines.length - count };
}

const ItemView = memo(function ItemView({ item, color, width }: { item: TimelineItem; color: boolean; width: number }) {
  switch (item.kind) {
    case "message":
      return <Text>{markdown(item.text, color, width)}</Text>;
    case "thought": {
      const { text, hidden } = lastLines(item.text, THOUGHT_LINES);
      return (
        <Text dimColor italic>
          {`思考：${hidden > 0 ? `（前面还有 ${hidden} 行）…\n` : ""}${text}`}
        </Text>
      );
    }
    case "user":
      return <Text dimColor>{`用户：${item.text}`}</Text>;
    case "tool": {
      const { tool } = item;
      const statusColor = tool.status === "completed" ? "green" : tool.status === "failed" ? "red" : "yellow";
      const paths = tool.locations.map((location) => location.path).filter(Boolean);
      return (
        <Box flexDirection="column">
          <Text>
            <Text color="cyan">{"→ "}</Text>
            <Text dimColor>{`${toolKindLabel(tool.kind)} `}</Text>
            <Text>{tool.title || tool.toolCallId}</Text>
            <Text color={statusColor}>{`  ${TOOL_STATUS_LABEL[tool.status] ?? tool.status}`}</Text>
          </Text>
          {paths.length > 0 && tool.title.indexOf(paths[0]!) === -1 && <Text dimColor>{`  ${paths.join("、")}`}</Text>}
        </Box>
      );
    }
    case "plan":
      return (
        <Box flexDirection="column">
          <Text color="cyan">计划</Text>
          {item.entries.map((entry, i) => (
            <Text key={i} dimColor={entry.status === "completed"}>
              {`  ${PLAN_MARK[entry.status] ?? "[ ]"} ${entry.content}`}
            </Text>
          ))}
        </Box>
      );
    case "mode":
      return <Text dimColor>{`执行器切换到模式 ${item.modeId}`}</Text>;
    case "permission": {
      const text = resolutionText(item.permission);
      const allowed = text.startsWith("已允许");
      return (
        <Text>
          <Text color="yellow">{"审批 "}</Text>
          <Text>{permissionTitle(item.permission)}</Text>
          <Text color={allowed ? "green" : "red"}>{`：${text}`}</Text>
        </Text>
      );
    }
    case "stderr": {
      const { text, hidden } = lastLines(item.lines.join("\n"), STDERR_LINES);
      return <Text dimColor>{`stderr：${hidden > 0 ? "…\n" : ""}${text}`}</Text>;
    }
    case "error":
      return <Text color="red">{`错误：${item.code ? `${item.code}：` : ""}${item.message}`}</Text>;
    default:
      return null;
  }
});
