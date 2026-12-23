import { PassThrough } from "node:stream";
import { describe, expect, it } from "vitest";
import {
  ACP_PROTOCOL_VERSION,
  acp,
  DEFAULT_PERMISSION_OPTIONS,
  nodeToWebReadable,
  nodeToWebWritable,
  promptText,
  requestPermission,
  runStdioAgent,
  sendPlan,
  sendText,
  sendThought,
  startToolCall,
  updateToolCall,
  type PermissionDecision,
} from "./index.js";

describe("agent-kit", () => {
  it("targets ACP protocol version 1", () => {
    expect(ACP_PROTOCOL_VERSION).toBe(1);
    expect(acp.PROTOCOL_VERSION).toBe(ACP_PROTOCOL_VERSION);
  });

  it("offers one default permission option of each kind", () => {
    expect(DEFAULT_PERMISSION_OPTIONS.map((option) => option.kind)).toEqual([
      "allow_once",
      "allow_always",
      "reject_once",
      "reject_always",
    ]);
  });

  it("promptText joins text blocks and skips the rest", () => {
    expect(
      promptText([
        { type: "text", text: "scenario:echo" },
        { type: "resource_link", uri: "file:///x", name: "x" },
        { type: "text", text: "hello" },
      ]),
    ).toBe("scenario:echo\nhello");
    expect(promptText([])).toBe("");
  });
});

/**
 * 在进程内用两条 PassThrough 模拟 stdio：agent 由 runStdioAgent 运行，客户端直接用 SDK。
 */
function harness(
  app: acp.AgentApp,
  answer: (request: acp.RequestPermissionRequest) => acp.RequestPermissionResponse,
) {
  const toAgent = new PassThrough();
  const fromAgent = new PassThrough();
  const incoming: acp.AnyMessage[] = [];
  const outgoing: acp.AnyMessage[] = [];
  const done = runStdioAgent(() => app, {
    input: toAgent,
    output: fromAgent,
    onIncoming: (message) => incoming.push(message),
    onOutgoing: (message) => outgoing.push(message),
  });
  const updates: acp.SessionUpdate[] = [];
  const permissions: acp.RequestPermissionRequest[] = [];
  const connection = acp
    .client()
    .onNotification(acp.methods.client.session.update, ({ params }) => {
      updates.push(params.update);
    })
    .onRequest(acp.methods.client.session.requestPermission, ({ params }) => {
      permissions.push(params);
      return answer(params);
    })
    .connect(acp.ndJsonStream(nodeToWebWritable(toAgent), nodeToWebReadable(fromAgent)));
  return { connection, done, incoming, outgoing, updates, permissions, input: toAgent };
}

/** 一个用 kit 辅助函数输出全部类型 update、并申请一次审批的 agent。 */
function helperAgent(decisions: PermissionDecision[]): acp.AgentApp {
  return acp
    .agent({ name: "helper-agent" })
    .onRequest(acp.methods.agent.initialize, () => ({
      protocolVersion: acp.PROTOCOL_VERSION,
      agentCapabilities: {},
    }))
    .onRequest(acp.methods.agent.session.new, () => ({ sessionId: "s1" }))
    .onRequest(acp.methods.agent.session.prompt, async ({ params, client }) => {
      const id = params.sessionId;
      await sendThought(client, id, "thinking");
      await sendText(client, id, promptText(params.prompt));
      await startToolCall(client, id, {
        toolCallId: "t1",
        title: "Edit a.txt",
        kind: "edit",
        status: "pending",
        locations: [{ path: "/w/a.txt" }],
      });
      const decision = await requestPermission(client, id, {
        toolCallId: "t1",
        kind: "edit",
        locations: [{ path: "/w/a.txt" }],
      });
      decisions.push(decision);
      await updateToolCall(client, id, {
        toolCallId: "t1",
        status: decision.allowed ? "completed" : "failed",
      });
      await sendPlan(client, id, [{ content: "step", priority: "high", status: "completed" }]);
      return { stopReason: "end_turn" };
    });
}

async function runTurn(answer: (request: acp.RequestPermissionRequest) => acp.RequestPermissionResponse) {
  const decisions: PermissionDecision[] = [];
  const h = harness(helperAgent(decisions), answer);
  await h.connection.agent.request(acp.methods.agent.initialize, { protocolVersion: 1 });
  const { sessionId } = await h.connection.agent.request(acp.methods.agent.session.new, {
    cwd: "/w",
    mcpServers: [],
  });
  const response = await h.connection.agent.request(acp.methods.agent.session.prompt, {
    sessionId,
    prompt: [{ type: "text", text: "hi" }],
  });
  h.input.end();
  await h.done;
  h.connection.close();
  return { ...h, decisions, response };
}

const select = (optionId: string) => (): acp.RequestPermissionResponse => ({
  outcome: { outcome: "selected", optionId },
});

describe("runStdioAgent and helpers", () => {
  it("serves an agent over stdio streams and sends every kind of update", async () => {
    const turn = await runTurn(select("allow-always"));
    expect(turn.response.stopReason).toBe("end_turn");
    expect(turn.updates.map((update) => update.sessionUpdate)).toEqual([
      "agent_thought_chunk",
      "agent_message_chunk",
      "tool_call",
      "tool_call_update",
      "plan",
    ]);
    expect(turn.updates[1]).toEqual({
      sessionUpdate: "agent_message_chunk",
      content: { type: "text", text: "hi" },
    });
    expect(turn.updates[3]).toMatchObject({ toolCallId: "t1", status: "completed" });
    expect(turn.permissions[0]?.options).toEqual(DEFAULT_PERMISSION_OPTIONS);
    expect(turn.permissions[0]?.toolCall).toMatchObject({ kind: "edit", locations: [{ path: "/w/a.txt" }] });
    expect(turn.decisions).toEqual([
      { outcome: "selected", optionId: "allow-always", kind: "allow_always", allowed: true },
    ]);
  });

  it("returns once the client closes stdin, and taps both directions", async () => {
    const turn = await runTurn(select("allow-once"));
    const methods = turn.incoming.flatMap((message) => ("method" in message ? [message.method] : []));
    expect(methods).toEqual(["initialize", "session/new", "session/prompt"]);
    const sent = turn.outgoing.flatMap((message) => ("method" in message ? [message.method] : []));
    expect(sent).toContain("session/update");
    expect(sent).toContain("session/request_permission");
    expect(turn.outgoing.filter((message) => "result" in message)).toHaveLength(3);
  });

  it("maps rejections, unknown options and cancellation to allowed=false", async () => {
    expect((await runTurn(select("reject-once"))).decisions).toEqual([
      { outcome: "selected", optionId: "reject-once", kind: "reject_once", allowed: false },
    ]);
    expect((await runTurn(select("bogus"))).decisions).toEqual([
      { outcome: "selected", optionId: "bogus", kind: undefined, allowed: false },
    ]);
    const cancelled = await runTurn(() => ({ outcome: { outcome: "cancelled" } }));
    expect(cancelled.decisions).toEqual([{ outcome: "cancelled", allowed: false }]);
    expect(cancelled.updates[3]).toMatchObject({ status: "failed" });
  });
});
