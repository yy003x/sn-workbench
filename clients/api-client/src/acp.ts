/**
 * `agent.update` 事件的 data：执行器 `session/update` 里的 update 对象，服务层原样保存。
 *
 * 这里只按 ACP v1 的结构写出时间线用到的字段，不依赖 ACP SDK。未知的 `sessionUpdate`
 * 类型和多出来的字段都保留下来，由时间线容忍处理。
 */

export type ToolKind =
  | "read"
  | "edit"
  | "delete"
  | "move"
  | "search"
  | "execute"
  | "think"
  | "fetch"
  | "switch_mode"
  | "other";

export type ToolCallStatus = "pending" | "in_progress" | "completed" | "failed";

/** 内容块（文本、图片、音频、资源链接、内嵌资源）。 */
export interface ContentBlock {
  type: string;
  text?: string;
  mimeType?: string;
  data?: string;
  uri?: string;
  name?: string;
  title?: string | null;
  resource?: { uri?: string; mimeType?: string | null; text?: string; blob?: string };
  [key: string]: unknown;
}

/** 工具调用产生的内容：普通内容、diff、终端或子会话引用。 */
export type ToolCallContent =
  | { type: "content"; content: ContentBlock }
  | { type: "diff"; path: string; oldText?: string | null; newText: string }
  | { type: "terminal"; terminalId: string }
  | { type: string; [key: string]: unknown };

export interface ToolCallLocation {
  path: string;
  line?: number | null;
}

export interface PlanEntry {
  content: string;
  /** high | medium | low */
  priority: string;
  /** pending | in_progress | completed */
  status: string;
}

export interface UsageInfo {
  /** 上下文里已用的 token 数 */
  used: number;
  /** 上下文窗口大小 */
  size: number;
  cost?: { amount: number; currency: string } | null;
}

export interface AcpUpdate {
  sessionUpdate: string;
  [key: string]: unknown;
}

/** 合并了全部后续更新之后的工具调用。 */
export interface ToolCallState {
  toolCallId: string;
  title: string;
  name: string | null;
  kind: string;
  status: string;
  content: ToolCallContent[];
  locations: ToolCallLocation[];
  rawInput: unknown;
  rawOutput: unknown;
}

/** 内容块转成可显示的文本：文本原样返回，其他类型给出简短的 Markdown 表示。 */
export function contentText(block: ContentBlock | undefined | null): string {
  if (!block || typeof block !== "object") return "";
  switch (block.type) {
    case "text":
      return typeof block.text === "string" ? block.text : "";
    case "resource_link": {
      const label = block.title || block.name || block.uri || "资源";
      return block.uri ? `[${label}](${block.uri})` : String(label);
    }
    case "resource": {
      const res = block.resource;
      if (res && typeof res.text === "string") return res.text;
      return res?.uri ? `[${res.uri}](${res.uri})` : "[资源]";
    }
    case "image":
      return `[图片${block.mimeType ? ` ${block.mimeType}` : ""}]`;
    case "audio":
      return `[音频${block.mimeType ? ` ${block.mimeType}` : ""}]`;
    default:
      return "";
  }
}
