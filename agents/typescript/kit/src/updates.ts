import * as acp from "@agentclientprotocol/sdk";

/**
 * 发一条 `session/update` 通知，返回发出的 update，方便调用方记录历史。
 * `client` 是处理函数上下文里的 `ctx.client`。
 */
export async function sendUpdate(
  client: acp.AgentContext,
  sessionId: string,
  update: acp.SessionUpdate,
): Promise<acp.SessionUpdate> {
  await client.notify(acp.methods.client.session.update, { sessionId, update });
  return update;
}

/** 发一段消息文本（`agent_message_chunk`）。 */
export function sendText(
  client: acp.AgentContext,
  sessionId: string,
  text: string,
): Promise<acp.SessionUpdate> {
  return sendUpdate(client, sessionId, {
    sessionUpdate: "agent_message_chunk",
    content: { type: "text", text },
  });
}

/** 发一段思考文本（`agent_thought_chunk`）。 */
export function sendThought(
  client: acp.AgentContext,
  sessionId: string,
  text: string,
): Promise<acp.SessionUpdate> {
  return sendUpdate(client, sessionId, {
    sessionUpdate: "agent_thought_chunk",
    content: { type: "text", text },
  });
}

/** 开始一个工具调用（`tool_call`）。 */
export function startToolCall(
  client: acp.AgentContext,
  sessionId: string,
  toolCall: acp.ToolCall,
): Promise<acp.SessionUpdate> {
  return sendUpdate(client, sessionId, { sessionUpdate: "tool_call", ...toolCall });
}

/** 更新一个工具调用（`tool_call_update`），只需带变化的字段。 */
export function updateToolCall(
  client: acp.AgentContext,
  sessionId: string,
  update: acp.ToolCallUpdate,
): Promise<acp.SessionUpdate> {
  return sendUpdate(client, sessionId, { sessionUpdate: "tool_call_update", ...update });
}

/** 发送完整的计划（`plan`），客户端会整体替换旧计划。 */
export function sendPlan(
  client: acp.AgentContext,
  sessionId: string,
  entries: acp.PlanEntry[],
): Promise<acp.SessionUpdate> {
  return sendUpdate(client, sessionId, { sessionUpdate: "plan", entries });
}

/** 默认的四个审批选项，四种 kind 各一个。 */
export const DEFAULT_PERMISSION_OPTIONS: readonly acp.PermissionOption[] = [
  { optionId: "allow-once", name: "Allow once", kind: "allow_once" },
  { optionId: "allow-always", name: "Always allow", kind: "allow_always" },
  { optionId: "reject-once", name: "Reject", kind: "reject_once" },
  { optionId: "reject-always", name: "Always reject", kind: "reject_always" },
];

/** 审批结果。`allowed` 只在选中 allow_once 或 allow_always 的选项时为 true。 */
export type PermissionDecision =
  | { outcome: "cancelled"; allowed: false }
  | {
      outcome: "selected";
      optionId: string;
      kind: acp.PermissionOptionKind | undefined;
      allowed: boolean;
    };

/**
 * 发 `session/request_permission` 并等待客户端决定。
 * `toolCall` 应带上 `kind` 和 `locations`（绝对路径），服务层据此做权限判断。
 */
export async function requestPermission(
  client: acp.AgentContext,
  sessionId: string,
  toolCall: acp.ToolCallUpdate,
  options: readonly acp.PermissionOption[] = DEFAULT_PERMISSION_OPTIONS,
  requestOptions?: acp.SendRequestOptions,
): Promise<PermissionDecision> {
  const response = await client.request(
    acp.methods.client.session.requestPermission,
    { sessionId, toolCall, options: [...options] },
    requestOptions,
  );
  const outcome = response?.outcome;
  if (!outcome || outcome.outcome !== "selected") {
    return { outcome: "cancelled", allowed: false };
  }
  const kind = options.find((option) => option.optionId === outcome.optionId)?.kind;
  return {
    outcome: "selected",
    optionId: outcome.optionId,
    kind,
    allowed: kind === "allow_once" || kind === "allow_always",
  };
}

/** 取出指令里所有文本块，按换行拼接；其他类型的内容块忽略。 */
export function promptText(prompt: readonly acp.ContentBlock[]): string {
  return prompt
    .flatMap((block) => (block.type === "text" ? [block.text] : []))
    .join("\n");
}
