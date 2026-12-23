/**
 * 服务层对象和 ACP 对象之间的转换，全部是纯函数。
 *
 * - 编辑器看到的「模式」是服务层的权限档（Agent.modes），不是执行器的原生模式；
 * - 配置项只暴露执行器探测到的第一个 model 类和第一个 thought_level 类配置项，
 *   分别对应会话的 model 和 effort（与服务层 FindCategory 的取法一致）。
 */
import * as acp from "@agentclientprotocol/sdk";
import {
  errorMessage,
  isApiError,
  type Agent,
  type ConfigOption,
  type Event,
  type Permission,
  type Session,
  type Turn,
} from "@snw/api-client";

/** 四个权限档的名称和说明，与网页的说明一致（执行计划 §9 的决策表）。 */
export const TIER_INFO: Readonly<Record<string, { name: string; description: string }>> = {
  "read-only": {
    name: "只读",
    description: "只能读取和搜索，修改文件、执行命令、联网都会被拒绝。",
  },
  "workspace-write": {
    name: "工作区可写",
    description: "可以修改工作区内的文件；执行命令、联网和工作区外的修改会被拒绝。",
  },
  ask: {
    name: "逐项审批",
    description: "修改工作区内的文件、执行命令、联网前先问你；工作区外的修改一律拒绝。",
  },
  "full-access": {
    name: "完全访问",
    description: "不做任何限制：执行器可以修改任何文件、执行任何命令、访问网络。",
  },
};

const TIER_ORDER = Object.keys(TIER_INFO);

/** 编辑器的模式列表：执行器开放的权限档，按从严到宽排列；当前档位不在列表里时也加上。 */
export function sessionModes(agent: Agent | undefined, current: string): acp.SessionModeState {
  const ids = [...new Set([...(agent?.modes ?? []), current])];
  const rank = (id: string) => {
    const index = TIER_ORDER.indexOf(id);
    return index < 0 ? TIER_ORDER.length : index;
  };
  ids.sort((a, b) => rank(a) - rank(b));
  return {
    currentModeId: current,
    availableModes: ids.map((id) => ({
      id,
      name: TIER_INFO[id]?.name ?? id,
      description: TIER_INFO[id]?.description ?? null,
    })),
  };
}

/** 会话里可以经由配置项修改的字段。 */
export type ConfigField = "model" | "effort";

/** 暴露给编辑器的配置项，以及它对应的会话字段。 */
export interface ExposedOption {
  option: ConfigOption;
  field: ConfigField;
}

const EXPOSED_CATEGORIES: readonly (readonly [string, ConfigField])[] = [
  ["model", "model"],
  ["thought_level", "effort"],
];

/** 执行器的配置项里，第一个 model 类和第一个 thought_level 类的单选项。 */
export function exposedOptions(agent: Agent | undefined): ExposedOption[] {
  const out: ExposedOption[] = [];
  for (const [category, field] of EXPOSED_CATEGORIES) {
    const option = agent?.config_options?.find((candidate) => candidate.category === category);
    if (option && option.type === "select" && option.options.length > 0) out.push({ option, field });
  }
  return out;
}

/** ACP 的配置项列表；当前值取会话的 model、effort，没有设置时取探测到的默认值。 */
export function configOptions(agent: Agent | undefined, session: Session): acp.SessionConfigOption[] {
  return exposedOptions(agent).map(({ option, field }) => {
    const current = session[field] ?? option.current_value ?? option.options[0]?.value ?? "";
    return {
      type: "select",
      id: option.id,
      name: option.name,
      category: option.category ?? null,
      currentValue: current,
      options: option.options.map((value) => ({
        value: value.value,
        name: value.name,
        description: value.description ?? null,
      })),
    };
  });
}

/**
 * 不转发给编辑器的 update：执行器原生模式和原生配置项的变化。
 * 编辑器看到的模式是权限档、配置项是 model 和 effort，与执行器的原生值不是一回事。
 */
export const FILTERED_UPDATES: ReadonlySet<string> = new Set(["current_mode_update", "config_option_update"]);

/** `agent.update` 的 data 是要转发的 update 时原样返回，否则返回 undefined。 */
export function forwardable(data: unknown): acp.SessionUpdate | undefined {
  if (!data || typeof data !== "object" || Array.isArray(data)) return undefined;
  const kind = (data as { sessionUpdate?: unknown }).sessionUpdate;
  if (typeof kind !== "string" || FILTERED_UPDATES.has(kind)) return undefined;
  return data as acp.SessionUpdate;
}

/**
 * session/load 回放的一条事件：`agent.update` 原样回放（过滤同上）；
 * `turn.queued` 回放为这一轮指令的 `user_message_chunk`，因为执行器的 update 里没有用户的指令。
 */
export function replayUpdate(event: Event): acp.SessionUpdate | undefined {
  if (event.type === "agent.update") return forwardable(event.data);
  if (event.type === "turn.queued") {
    const prompt = (event.data as { prompt?: unknown } | null)?.prompt;
    if (typeof prompt === "string" && prompt) {
      return { sessionUpdate: "user_message_chunk", content: { type: "text", text: prompt } };
    }
  }
  return undefined;
}

/** 审批里的工具调用；服务层已经补齐 kind、title 等字段，缺 toolCallId 时用审批 id 代替。 */
export function toolCallOf(permission: Permission): acp.ToolCallUpdate {
  const raw = permission.tool_call;
  const toolCall: Record<string, unknown> =
    raw && typeof raw === "object" && !Array.isArray(raw) ? { ...(raw as Record<string, unknown>) } : {};
  if (typeof toolCall.toolCallId !== "string" || !toolCall.toolCallId) toolCall.toolCallId = permission.id;
  return toolCall as acp.ToolCallUpdate;
}

/** 审批的选项，原样交给编辑器。 */
export function permissionOptions(permission: Permission): acp.PermissionOption[] {
  return permission.options.map((option) => ({
    optionId: option.optionId,
    name: option.name,
    kind: option.kind as acp.PermissionOptionKind,
  }));
}

/** 编辑器 session/list 里的一项。 */
export function sessionInfo(session: Session): acp.SessionInfo {
  return {
    sessionId: session.id,
    cwd: session.workspace,
    title: session.title ?? null,
    updatedAt: session.updated_at ?? null,
  };
}

/**
 * 把 ACP 的指令内容块转成服务层的文本指令。
 *
 * 文本原样拼接（编辑器把 @ 引用前后的文字拆成多个文本块，所以不加分隔符）；
 * 资源链接写成 Markdown 链接；内嵌资源写成 `<context>` 块。图片和音频没有声明支持，遇到时跳过。
 */
export function promptText(blocks: readonly acp.ContentBlock[]): { text: string; skipped: string[] } {
  const parts: string[] = [];
  const skipped: string[] = [];
  for (const block of blocks) {
    switch (block.type) {
      case "text":
        parts.push(block.text);
        break;
      case "resource_link":
        parts.push(link(block.title ?? block.name, block.uri));
        break;
      case "resource": {
        const resource = block.resource;
        if ("text" in resource && typeof resource.text === "string") {
          parts.push(`\n<context ref="${resource.uri}">\n${resource.text}\n</context>\n`);
        } else {
          parts.push(link(undefined, resource.uri));
        }
        break;
      }
      default:
        skipped.push(block.type);
    }
  }
  return { text: parts.join(""), skipped };
}

function link(label: string | null | undefined, uri: string): string {
  return label ? `[${label}](${uri})` : `<${uri}>`;
}

export const TITLE_MAX_CHARS = 80;

/** 与服务层相同的标题规则：指令的第一个非空行，最多 80 个字符。 */
export function titleFrom(prompt: string): string {
  for (const raw of prompt.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const chars = [...line];
    return chars.length > TITLE_MAX_CHARS ? `${chars.slice(0, TITLE_MAX_CHARS).join("")}…` : line;
  }
  return "";
}

const PLAIN_STOP_REASONS: ReadonlySet<string> = new Set(["end_turn", "max_tokens", "max_turn_requests"]);

/**
 * 轮次的最终状态 → session/prompt 的结果：
 * succeeded 返回执行器的结束原因；canceled 返回 cancelled；
 * failed 和 interrupted 变为 JSON-RPC 错误，消息是服务层的错误说明。
 * 两个例外：执行器以 refusal 结束（服务层记为 failed）时返回 refusal；
 * 编辑器已经要求取消时，失败也按 cancelled 返回（ACP 要求取消后返回 cancelled）。
 */
export function turnOutcome(turn: Turn, cancelRequested: boolean): acp.StopReason | acp.RequestError {
  const data = { turnId: turn.id, status: turn.status, code: turn.error?.code ?? null };
  switch (turn.status) {
    case "succeeded": {
      const reason = turn.stop_reason ?? "";
      return PLAIN_STOP_REASONS.has(reason) ? (reason as acp.StopReason) : "end_turn";
    }
    case "canceled":
      return "cancelled";
    case "failed":
      if (cancelRequested) return "cancelled";
      if (turn.error?.code === "refusal") return "refusal";
      return new acp.RequestError(-32603, turn.error?.message || "轮次失败", data);
    case "interrupted":
      if (cancelRequested) return "cancelled";
      return new acp.RequestError(-32603, turn.error?.message || "轮次被中断：服务重启了", data);
    default:
      return new acp.RequestError(-32603, `轮次还没有结束（${turn.status}）`, data);
  }
}

/**
 * 把错误转成编辑器能看懂的 JSON-RPC 错误，消息用服务层的说明：
 * 400、422 → -32602；404 → -32002；其他（包括连不上服务）→ -32603。
 */
export function toRequestError(error: unknown, extra: Record<string, unknown> = {}): acp.RequestError {
  if (error instanceof acp.RequestError) return error;
  if (isApiError(error)) {
    const data = { ...extra, code: error.code, status: error.status };
    const message = errorMessage(error);
    if (error.status === 404) return new acp.RequestError(-32002, message, data);
    if (error.status === 400 || error.status === 422) return new acp.RequestError(-32602, message, data);
    return new acp.RequestError(-32603, message, data);
  }
  return new acp.RequestError(-32603, errorMessage(error), Object.keys(extra).length > 0 ? extra : undefined);
}
