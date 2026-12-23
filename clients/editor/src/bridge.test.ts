import * as acp from "@agentclientprotocol/sdk";
import { afterEach, describe, expect, it } from "vitest";
import {
  chunk,
  FakeService,
  parseJsonRpcLines,
  PERMISSION_OPTIONS,
  select,
  sleep,
  startEditor,
  type EditorHarness,
  type TurnScript,
} from "./test-support.js";
import type { BridgeOptions } from "./bridge.js";
import { wireProblems } from "./wire-check.js";

let harnesses: EditorHarness[] = [];

function editor(fake: FakeService, options?: Partial<BridgeOptions>): EditorHarness {
  const h = startEditor(fake, options);
  harnesses.push(h);
  return h;
}

afterEach(async () => {
  await Promise.all(harnesses.map((h) => h.close()));
  harnesses = [];
});

/** 新建假服务和编辑器，完成 initialize 和 session/new。 */
async function opened(script?: TurnScript, options?: Partial<BridgeOptions>) {
  const fake = new FakeService();
  if (script) fake.script = script;
  const h = editor(fake, options);
  await h.initialize();
  const { sessionId } = await h.newSession();
  return { fake, h, sessionId };
}

function messageText(h: EditorHarness): string {
  return h.updates
    .map(({ update }) =>
      update.sessionUpdate === "agent_message_chunk" && update.content.type === "text" ? update.content.text : "",
    )
    .join("");
}

async function waitFor(check: () => boolean, timeoutMs = 2000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  while (!check()) {
    if (Date.now() > deadline) throw new Error(`${timeoutMs} 毫秒内条件没有满足`);
    await sleep(2);
  }
}

const TOOL_CALL = {
  toolCallId: "edit-1",
  title: "Edit mock.txt",
  kind: "edit",
  status: "pending",
  locations: [{ path: "/ws/a/mock.txt" }],
  rawInput: { path: "/ws/a/mock.txt", content: "hi\n" },
};

/** 申请一次需要用户决定的审批，把结果写进消息。 */
const askScript: TurnScript = async (t) => {
  t.update({ sessionUpdate: "tool_call", ...TOOL_CALL });
  const optionId = await t.ask(TOOL_CALL);
  if (optionId === null) {
    t.finish("canceled", { stop_reason: "cancelled" });
    return;
  }
  t.update(chunk(`decision: ${optionId}`));
  t.finish("succeeded", { stop_reason: "end_turn" });
};

/** 输出一段，然后一直等到被取消。 */
const slowScript: TurnScript = async (t) => {
  t.update(chunk("working"));
  await t.canceled;
  t.finish("canceled", { stop_reason: "cancelled" });
};

describe("initialize", () => {
  it("declares loadSession, session/list and text-only prompts without touching the service", async () => {
    const fake = new FakeService();
    const h = editor(fake);
    expect(await h.initialize()).toEqual({
      protocolVersion: acp.PROTOCOL_VERSION,
      agentCapabilities: {
        loadSession: true,
        promptCapabilities: { image: false, audio: false, embeddedContext: true },
        mcpCapabilities: { http: false, sse: false },
        sessionCapabilities: { list: {} },
      },
      authMethods: [],
      agentInfo: { name: "sn-workbench", title: "sn-workbench（mock）", version: "0.1.0" },
    });
    expect(fake.calls).toEqual([]);
    expect(h.stderr()).toContain("test-editor 1.0.0 已连接");
  });

  it("reports the given version", async () => {
    const h = editor(new FakeService(), { version: "v9" });
    expect((await h.initialize()).agentInfo?.version).toBe("v9");
  });
});

describe("session/new", () => {
  it("creates a session from --agent, cwd and --mode, waits until it has started, and ignores mcpServers", async () => {
    const fake = new FakeService();
    fake.startPolls = 3;
    const h = editor(fake);
    await h.initialize();
    const response = await h.newSession("/ws/a", [
      { name: "github", command: "/usr/local/bin/github-mcp", args: [], env: [] },
      { type: "http", name: "docs", url: "https://example.invalid/mcp", headers: [] },
    ]);

    expect(response.sessionId).toMatch(/^ses_/);
    expect(fake.callsOf("createSession")).toEqual([[{ agent: "mock", workspace: "/ws/a", mode: "ask" }]]);
    expect(fake.callsOf("getSession")).toHaveLength(3);
    expect(fake.sessions.get(response.sessionId)?.session.status).toBe("ready");
    expect(h.stderr()).toContain("忽略编辑器传来的 2 个 MCP 服务器（github、docs）");

    expect(response.modes).toEqual({
      currentModeId: "ask",
      availableModes: [
        { id: "read-only", name: "只读", description: expect.stringContaining("只能读取") },
        { id: "workspace-write", name: "工作区可写", description: expect.stringContaining("工作区内") },
        { id: "ask", name: "逐项审批", description: expect.stringContaining("先问你") },
      ],
    });
    expect(response.configOptions).toEqual([
      {
        type: "select",
        id: "model",
        name: "Model",
        category: "model",
        currentValue: "mock-small",
        options: [
          { value: "mock-small", name: "Mock Small", description: null },
          { value: "mock-large", name: "Mock Large", description: "大一点" },
        ],
      },
      {
        type: "select",
        id: "thought_level",
        name: "Thought level",
        category: "thought_level",
        currentValue: "medium",
        options: [
          { value: "low", name: "Low", description: null },
          { value: "medium", name: "Medium", description: null },
          { value: "high", name: "High", description: null },
        ],
      },
    ]);
  });

  it("uses --mode for new sessions", async () => {
    const fake = new FakeService();
    const h = editor(fake, { mode: "read-only" });
    await h.initialize();
    const response = await h.newSession("/ws/a");
    expect(fake.callsOf("createSession")).toEqual([[{ agent: "mock", workspace: "/ws/a", mode: "read-only" }]]);
    expect(response.modes?.currentModeId).toBe("read-only");
  });

  it("waits for the background probe when the agent has not been probed yet", async () => {
    const fake = new FakeService();
    fake.agents[0]!.probed_at = null;
    const h = editor(fake);
    await h.initialize();
    const response = await h.newSession();
    expect(fake.methods()).toContain("probeAgent");
    expect(response.configOptions?.map((option) => option.id)).toEqual(["model", "thought_level"]);
  });

  it("still opens the session without config options when the agent list cannot be read", async () => {
    const fake = new FakeService();
    fake.api.listAgents = async () => {
      throw new Error("boom");
    };
    const h = editor(fake);
    await h.initialize();
    const response = await h.newSession();
    expect(response.configOptions).toEqual([]);
    expect(response.modes?.availableModes.map((mode) => mode.id)).toEqual(["ask"]);
    expect(h.stderr()).toContain("读取执行器 mock 的信息失败");
  });

  it("reports a startup failure with the service's reason", async () => {
    const fake = new FakeService();
    fake.startStatus = "failed";
    const h = editor(fake);
    await h.initialize();
    await expect(h.newSession()).rejects.toMatchObject({
      code: -32603,
      message: "执行器启动失败：执行器 mock 需要先登录",
      data: { code: "agent_auth_required" },
    });
  });

  it("passes the service's validation errors through as -32602 with its message", async () => {
    const h = editor(new FakeService(), { agent: "nope" });
    await h.initialize();
    await expect(h.newSession()).rejects.toMatchObject({
      code: -32602,
      message: expect.stringContaining("未知的执行器 nope"),
      data: { code: "unknown_agent", status: 400 },
    });
  });
});

describe("session/prompt", () => {
  it("streams agent.update as session/update unchanged, except native mode and config updates", async () => {
    const thought = { sessionUpdate: "agent_thought_chunk", content: { type: "text", text: "想一想" } };
    const toolCall = {
      sessionUpdate: "tool_call",
      toolCallId: "t1",
      title: "Read a.txt",
      kind: "read",
      status: "completed",
      locations: [{ path: "/ws/a/a.txt" }],
    };
    const plan = { sessionUpdate: "plan", entries: [{ content: "读文件", priority: "high", status: "completed" }] };
    const usage = { sessionUpdate: "usage_update", used: 10, size: 1000 };
    const { fake, h, sessionId } = await opened((t) => {
      t.update(thought);
      t.update(chunk("你好，"));
      t.update({ sessionUpdate: "current_mode_update", currentModeId: "plan" });
      t.update(toolCall);
      t.update({ sessionUpdate: "config_option_update", configOptions: [] });
      t.update(plan);
      t.update(chunk("编辑器"));
      t.update(usage);
      t.finish("succeeded", { stop_reason: "max_tokens" });
    });

    expect(await h.prompt(sessionId, "hi")).toEqual({ stopReason: "max_tokens" });
    expect(h.updates.every((n) => n.sessionId === sessionId)).toBe(true);
    expect(h.updates.map((n) => n.update)).toEqual([thought, chunk("你好，"), toolCall, plan, chunk("编辑器"), usage]);

    const [turn] = fake.sessions.get(sessionId)!.turns;
    expect(fake.callsOf("createTurn")).toEqual([[sessionId, "hi"]]);
    expect(fake.callsOf("subscribe")).toEqual([[sessionId, { turn: turn!.id, after: undefined }]]);
    expect(h.stderr()).toContain("不转发的 update：current_mode_update");
  });

  it("sets the session title from the first prompt only", async () => {
    const { fake, h, sessionId } = await opened();
    await h.prompt(sessionId, "\n  修复登录页的样式  \n第二行");
    await h.prompt(sessionId, "再来一次");
    expect(fake.callsOf("updateSession")).toEqual([[sessionId, { title: "修复登录页的样式" }]]);
    expect(fake.methods().indexOf("updateSession")).toBeLessThan(fake.methods().indexOf("createTurn"));
  });

  it("turns resource links and embedded resources into the text prompt and skips images", async () => {
    const { fake, h, sessionId } = await opened();
    await h.connection.agent.request(acp.methods.agent.session.prompt, {
      sessionId,
      prompt: [
        { type: "text", text: "看看 " },
        { type: "resource_link", uri: "file:///ws/a/a.ts", name: "a.ts" },
        { type: "text", text: " 和选中的代码：" },
        { type: "resource", resource: { uri: "file:///ws/a/b.ts#L1-2", text: "const b = 1;" } },
        { type: "image", data: "AAAA", mimeType: "image/png" },
      ],
    });
    expect(fake.callsOf("createTurn")[0]?.[1]).toBe(
      '看看 [a.ts](file:///ws/a/a.ts) 和选中的代码：\n<context ref="file:///ws/a/b.ts#L1-2">\nconst b = 1;\n</context>\n',
    );
    expect(h.stderr()).toContain("忽略不支持的内容块：image");
  });

  it("rejects an empty prompt", async () => {
    const { fake, h, sessionId } = await opened();
    await expect(h.prompt(sessionId, "  ")).rejects.toMatchObject({ code: -32602, message: "指令为空" });
    expect(fake.callsOf("createTurn")).toEqual([]);
  });

  it("rejects a prompt for a session that was not opened on this connection", async () => {
    const fake = new FakeService();
    const other = fake.seedSession();
    const h = editor(fake);
    await h.initialize();
    await expect(h.prompt(other.id, "hi")).rejects.toMatchObject({ code: -32002, data: { sessionId: other.id } });
  });

  it("turns a failed turn into a JSON-RPC error with the service's message", async () => {
    const { h, sessionId } = await opened((t) => {
      t.update(chunk("部分输出"));
      t.finish("failed", { error: { code: "agent_crashed", message: "执行器进程在轮次中途退出（退出码 3）" } });
    });
    await expect(h.prompt(sessionId, "scenario:crash")).rejects.toMatchObject({
      code: -32603,
      message: "执行器进程在轮次中途退出（退出码 3）",
      data: { code: "agent_crashed", status: "failed" },
    });
    expect(messageText(h)).toBe("部分输出");
    expect(h.stderr()).toContain("session/prompt 失败：执行器进程在轮次中途退出");
  });

  it("returns refusal when the executor refused", async () => {
    const { h, sessionId } = await opened((t) =>
      t.finish("failed", { stop_reason: "refusal", error: { code: "refusal", message: "执行器拒绝了这个请求" } }),
    );
    expect(await h.prompt(sessionId, "x")).toEqual({ stopReason: "refusal" });
  });

  it("reads the turn directly when the event stream ends without an end event", async () => {
    const fake = new FakeService();
    // 事件流一建立就断开，也不再重连
    const h = editor(fake, {
      subscribe: (id, options) => {
        const subscription = fake.subscribe(id, options);
        subscription.close();
        return subscription;
      },
    });
    await h.initialize();
    const { sessionId } = await h.newSession();
    const getTurn = fake.api.getTurn;
    fake.api.getTurn = async (id, turnId) => {
      await waitFor(() => fake.sessions.get(id)!.turns.find((t) => t.id === turnId)!.status === "succeeded");
      return getTurn(id, turnId);
    };
    expect(await h.prompt(sessionId, "hi")).toEqual({ stopReason: "end_turn" });
    expect(fake.methods()).toContain("getTurn");
  });

  it("fails the prompt when the stream ends and the turn is still running", async () => {
    const fake = new FakeService();
    fake.script = slowScript;
    const h = editor(fake, {
      subscribe: (id, options) => {
        const subscription = fake.subscribe(id, options);
        subscription.close();
        return subscription;
      },
    });
    await h.initialize();
    const { sessionId } = await h.newSession();
    await expect(h.prompt(sessionId, "x")).rejects.toMatchObject({
      code: -32603,
      message: expect.stringContaining("与服务的事件流中断"),
    });
  });

  it("gives up after too many consecutive stream failures", async () => {
    const fake = new FakeService();
    fake.script = slowScript;
    const h = editor(fake, {
      maxStreamFailures: 3,
      subscribe: (id, options) => {
        const subscription = fake.subscribe(id, { ...options, onEvent: () => {} });
        // 模拟一直连不上：连续报告可恢复的错误
        setImmediate(() => {
          for (let i = 0; i < 3; i++) options.onError?.({ fatal: false, error: new Error("ECONNREFUSED") });
        });
        return subscription;
      },
    });
    await h.initialize();
    const { sessionId } = await h.newSession();
    await expect(h.prompt(sessionId, "x")).rejects.toMatchObject({ code: -32603 });
    expect(h.stderr()).toContain("事件流断开，正在重连（第 3 次）：ECONNREFUSED");
  });
});

describe("approvals", () => {
  it("forwards a permission that needs the user and posts the editor's choice: allow", async () => {
    const { fake, h, sessionId } = await opened(askScript);
    h.onPermission = select("allow-once");
    expect(await h.prompt(sessionId, "scenario:edit-in")).toEqual({ stopReason: "end_turn" });

    const [permission] = [...fake.permissions.values()];
    expect(h.permissionRequests.map((r) => r.request)).toEqual([
      { sessionId, toolCall: TOOL_CALL, options: PERMISSION_OPTIONS },
    ]);
    expect(fake.callsOf("decidePermission")).toEqual([[sessionId, permission!.id, "allow-once"]]);
    expect(messageText(h)).toBe("decision: allow-once");

    // 审批请求排在它的 tool_call 之后
    const methods = parseJsonRpcLines(h.stdout()).flatMap((m) => ("method" in m ? [m.method] : []));
    expect(methods.indexOf("session/request_permission")).toBeGreaterThan(methods.indexOf("session/update"));
  });

  it("forwards a permission that needs the user and posts the editor's choice: reject", async () => {
    const { fake, h, sessionId } = await opened(askScript);
    h.onPermission = select("reject-once");
    expect(await h.prompt(sessionId, "scenario:edit-in")).toEqual({ stopReason: "end_turn" });
    expect(fake.callsOf("decidePermission").map((args) => args[2])).toEqual(["reject-once"]);
    expect(messageText(h)).toBe("decision: reject-once");
  });

  it("does not ask the editor about permissions decided by policy", async () => {
    const { fake, h, sessionId } = await opened((t) => {
      t.policy({ toolCallId: "r1", title: "Read", kind: "read" }, "allow-once");
      t.update(chunk("done"));
      t.finish("succeeded", { stop_reason: "end_turn" });
    });
    expect(await h.prompt(sessionId, "x")).toEqual({ stopReason: "end_turn" });
    expect(h.permissionRequests).toEqual([]);
    expect(fake.callsOf("decidePermission")).toEqual([]);
  });

  it("withdraws the request when the permission is decided elsewhere and ignores the late answer", async () => {
    const { fake, h, sessionId } = await opened(askScript);
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    h.onPermission = async () => {
      await gate;
      return { outcome: { outcome: "selected", optionId: "allow-once" } };
    };
    const running = h.prompt(sessionId, "scenario:edit-in");
    await h.waitForPermissionRequests(1);
    fake.decideElsewhere(fake.pendingPermissions()[0]!.id, "reject-once");
    await waitFor(() => h.permissionRequests[0]!.signal.aborted);
    expect(await running).toEqual({ stopReason: "end_turn" });
    release();
    await sleep(20);
    expect(fake.callsOf("decidePermission")).toEqual([]);
    expect(messageText(h)).toBe("decision: reject-once");
  });

  it("ignores an answer that loses the race with another decision (409 permission_not_pending)", async () => {
    const { fake, h, sessionId } = await opened(askScript);
    const decide = fake.api.decidePermission;
    // 编辑器回答的同时，网页先做了决定：服务层回复 409
    fake.api.decidePermission = async (id, permissionId, optionId) => {
      fake.decideElsewhere(permissionId, "reject-once");
      return decide(id, permissionId, optionId);
    };
    h.onPermission = select("allow-once");
    expect(await h.prompt(sessionId, "scenario:edit-in")).toEqual({ stopReason: "end_turn" });
    expect(messageText(h)).toBe("decision: reject-once");
    expect(h.stderr()).toContain("已在别处有了结果，忽略编辑器的回答");
  });

  it("leaves the permission pending when the editor answers cancelled", async () => {
    const { fake, h, sessionId } = await opened(askScript);
    h.onPermission = () => ({ outcome: { outcome: "cancelled" } });
    const running = h.prompt(sessionId, "scenario:edit-in");
    await h.waitForPermissionRequests(1);
    await waitFor(() => h.stderr().includes("回答了 cancelled"));
    expect(fake.pendingPermissions()).toHaveLength(1);
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await running).toEqual({ stopReason: "cancelled" });
    expect(fake.callsOf("decidePermission")).toEqual([]);
  });
});

describe("session/cancel", () => {
  it("cancels the running turn; the prompt returns cancelled", async () => {
    const { fake, h, sessionId } = await opened(slowScript);
    const running = h.prompt(sessionId, "scenario:slow");
    await h.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await running).toEqual({ stopReason: "cancelled" });
    const [turn] = fake.sessions.get(sessionId)!.turns;
    expect(fake.callsOf("cancel")).toEqual([[sessionId, turn!.id]]);
  });

  it("cancels a turn whose creation was still in flight", async () => {
    const { fake, h, sessionId } = await opened(slowScript);
    fake.createTurnDelayMs = 50;
    const running = h.prompt(sessionId, "scenario:slow");
    await waitFor(() => fake.methods().includes("createTurn"));
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await running).toEqual({ stopReason: "cancelled" });
    expect(fake.callsOf("cancel")).toHaveLength(1);
  });

  it("returns cancelled when the turn fails after the editor asked to cancel", async () => {
    const { h, sessionId } = await opened(async (t) => {
      t.update(chunk("working"));
      await t.canceled;
      t.finish("failed", { error: { code: "agent_error", message: "执行器在取消时报错" } });
    });
    const running = h.prompt(sessionId, "x");
    await h.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await running).toEqual({ stopReason: "cancelled" });
  });

  it("treats $/cancel_request on the prompt like session/cancel", async () => {
    const { fake, h, sessionId } = await opened(slowScript);
    const controller = new AbortController();
    const running = h.connection.agent.request(
      acp.methods.agent.session.prompt,
      { sessionId, prompt: [{ type: "text", text: "scenario:slow" }] },
      { cancellationSignal: controller.signal },
    );
    await h.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    controller.abort();
    expect(await running).toEqual({ stopReason: "cancelled" });
    expect(fake.callsOf("cancel")).toHaveLength(1);
  });

  it("does nothing when no prompt from this editor is running", async () => {
    const { fake, h, sessionId } = await opened();
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId: "ses_unknown" });
    await sleep(10);
    expect(fake.callsOf("cancel")).toEqual([]);
  });
});

describe("session/set_config_option and session/set_mode", () => {
  const setConfig = (h: EditorHarness, sessionId: string, configId: string, value: string) =>
    h.connection.agent.request(acp.methods.agent.session.setConfigOption, { sessionId, configId, value });

  it("maps the model and thought_level options to PATCH model and effort", async () => {
    const { fake, h, sessionId } = await opened();
    const first = await setConfig(h, sessionId, "model", "mock-large");
    expect(first.configOptions.map((o) => [o.id, o.currentValue])).toEqual([
      ["model", "mock-large"],
      ["thought_level", "medium"],
    ]);
    const second = await setConfig(h, sessionId, "thought_level", "high");
    expect(second.configOptions.map((o) => [o.id, o.currentValue])).toEqual([
      ["model", "mock-large"],
      ["thought_level", "high"],
    ]);
    expect(fake.callsOf("updateSession")).toEqual([
      [sessionId, { model: "mock-large" }],
      [sessionId, { effort: "high" }],
    ]);
  });

  it("rejects other config ids with -32602 without calling the service", async () => {
    const { fake, h, sessionId } = await opened();
    await expect(setConfig(h, sessionId, "verbosity", "normal")).rejects.toMatchObject({
      code: -32602,
      data: { configId: "verbosity", allowed: ["model", "thought_level"] },
    });
    await expect(setConfig(h, sessionId, "mode", "plan")).rejects.toMatchObject({ code: -32602 });
    await expect(
      h.connection.agent.request(acp.methods.agent.session.setConfigOption, {
        sessionId,
        configId: "model",
        type: "boolean",
        value: true,
      }),
    ).rejects.toMatchObject({ code: -32602 });
    expect(fake.callsOf("updateSession")).toEqual([]);
  });

  it("passes the service's rejection of a value through as -32602", async () => {
    const { h, sessionId } = await opened();
    await expect(setConfig(h, sessionId, "model", "mock-huge")).rejects.toMatchObject({
      code: -32602,
      message: expect.stringContaining("无效"),
      data: { code: "invalid_option_value" },
    });
  });

  it("reports a busy session with the service's message", async () => {
    const { h, sessionId } = await opened(slowScript);
    const running = h.prompt(sessionId, "scenario:slow");
    await h.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    await expect(setConfig(h, sessionId, "model", "mock-large")).rejects.toMatchObject({
      code: -32603,
      message: "会话有轮次在运行，稍后再改",
      data: { code: "session_busy", status: 409 },
    });
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    await running;
  });

  it("switches the permission tier with PATCH mode", async () => {
    const { fake, h, sessionId } = await opened();
    const setMode = (modeId: string) =>
      h.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId });
    expect(await setMode("read-only")).toEqual({});
    expect(fake.sessions.get(sessionId)?.session.mode).toBe("read-only");
    await expect(setMode("plan")).rejects.toMatchObject({
      code: -32602,
      message: "未知的权限档 plan；可用的权限档：read-only、workspace-write、ask",
    });
    await expect(setMode("full-access")).rejects.toMatchObject({
      code: -32602,
      data: { code: "mode_not_supported" },
    });
    expect(fake.callsOf("updateSession")).toEqual([
      [sessionId, { mode: "read-only" }],
      [sessionId, { mode: "full-access" }],
    ]);
  });

  it("requires the session to be open on this connection", async () => {
    const fake = new FakeService();
    const other = fake.seedSession();
    const h = editor(fake);
    await h.initialize();
    await expect(setConfig(h, other.id, "model", "mock-large")).rejects.toMatchObject({ code: -32002 });
  });
});

describe("session/load", () => {
  it("replays agent.update events in seq order with the prompts, page by page, before replying", async () => {
    const fake = new FakeService();
    fake.eventPageSize = 2;
    const session = fake.seedSession({ workspace: "/ws/b", title: "旧会话", turn_count: 1, model: "mock-large" });
    const toolCall = { sessionUpdate: "tool_call", toolCallId: "t1", title: "Read", kind: "read", status: "completed" };
    const commands = { sessionUpdate: "available_commands_update", availableCommands: [] };
    fake.publish(session.id, null, "session.created", session);
    fake.publish(session.id, "trn_1", "turn.queued", { id: "trn_1", prompt: "第一问" });
    fake.publish(session.id, "trn_1", "turn.started", { id: "trn_1" });
    fake.publish(session.id, "trn_1", "agent.update", chunk("答"));
    fake.publish(session.id, "trn_1", "agent.update", { sessionUpdate: "current_mode_update", currentModeId: "plan" });
    fake.publish(session.id, "trn_1", "permission.requested", { id: "prm_1" });
    fake.publish(session.id, "trn_1", "agent.update", toolCall);
    fake.publish(session.id, "trn_1", "agent.update", chunk("案"));
    fake.publish(session.id, "trn_1", "turn.finished", { id: "trn_1", status: "succeeded" });
    fake.publish(session.id, null, "agent.update", commands);

    const h = editor(fake);
    await h.initialize();
    const response = await h.connection.agent.request(acp.methods.agent.session.load, {
      sessionId: session.id,
      cwd: "/ws/b",
      mcpServers: [{ name: "github", command: "gh-mcp", args: [], env: [] }],
    });

    expect(h.updates.map((n) => n.update)).toEqual([
      { sessionUpdate: "user_message_chunk", content: { type: "text", text: "第一问" } },
      chunk("答"),
      toolCall,
      chunk("案"),
      commands,
    ]);
    expect(h.updates.every((n) => n.sessionId === session.id)).toBe(true);
    expect(fake.callsOf("listEvents").map((args) => (args[1] as { after: number }).after)).toEqual([
      0, 2, 4, 6, 8, 10,
    ]);
    expect(response.modes?.currentModeId).toBe("ask");
    expect(response.configOptions?.find((o) => o.id === "model")?.currentValue).toBe("mock-large");
    expect(h.stderr()).toContain("忽略编辑器传来的 1 个 MCP 服务器");
    expect(h.stderr()).toContain(`已加载会话 ${session.id}，回放了 5 条 update`);

    // 回放的 update 都在 load 的回复之前写出
    const lines = parseJsonRpcLines(h.stdout());
    const reply = lines.findIndex((m) => "result" in m && (m.result as { modes?: unknown } | null)?.modes);
    expect(lines.slice(0, reply).filter((m) => "method" in m && m.method === "session/update")).toHaveLength(5);

    // 加载后可以接着对话
    expect(await h.prompt(session.id, "继续")).toEqual({ stopReason: "end_turn" });
  });

  it("returns -32002 for an unknown session", async () => {
    const h = editor(new FakeService());
    await h.initialize();
    await expect(
      h.connection.agent.request(acp.methods.agent.session.load, {
        sessionId: "ses_missing",
        cwd: "/ws/a",
        mcpServers: [],
      }),
    ).rejects.toMatchObject({ code: -32002, data: { sessionId: "ses_missing", code: "not_found" } });
  });
});

describe("session/list", () => {
  it("lists this agent's sessions, filtered by cwd when given, with paging", async () => {
    const fake = new FakeService();
    fake.sessionPageSize = 2;
    const a = fake.seedSession({ workspace: "/ws/a", title: "A" });
    const b = fake.seedSession({ workspace: "/ws/b", title: "B" });
    fake.seedSession({ agent: "claude", workspace: "/ws/a", title: "别的执行器" });
    const c = fake.seedSession({ workspace: "/ws/a" });
    const h = editor(fake);
    await h.initialize();
    const list = (params: acp.ListSessionsRequest) => h.connection.agent.request(acp.methods.agent.session.list, params);
    const info = (s: typeof a) => ({ sessionId: s.id, cwd: s.workspace, title: s.title, updatedAt: s.updated_at });

    const first = await list({});
    expect(first).toEqual({ sessions: [info(c), info(b)], nextCursor: "2" });
    expect(await list({ cursor: "2" })).toEqual({ sessions: [info(a)], nextCursor: null });
    expect(await list({ cwd: "/ws/a" })).toEqual({ sessions: [info(c), info(a)], nextCursor: null });
    expect(fake.callsOf("listSessions")).toEqual([
      [{ agent: "mock", workspace: undefined, cursor: undefined }],
      [{ agent: "mock", workspace: undefined, cursor: "2" }],
      [{ agent: "mock", workspace: "/ws/a", cursor: undefined }],
    ]);
  });
});

/** 各种常见的 update，形状按 ACP 的类型写。 */
const RICH_UPDATES: acp.SessionUpdate[] = [
  { sessionUpdate: "agent_thought_chunk", content: { type: "text", text: "想一想" } },
  {
    sessionUpdate: "tool_call",
    toolCallId: "t1",
    title: "Read a.txt",
    kind: "read",
    status: "pending",
    locations: [{ path: "/ws/a/a.txt", line: 1 }],
    rawInput: { path: "/ws/a/a.txt" },
  },
  {
    sessionUpdate: "tool_call_update",
    toolCallId: "t1",
    status: "completed",
    content: [{ type: "content", content: { type: "text", text: "a" } }],
  },
  { sessionUpdate: "plan", entries: [{ content: "读文件", priority: "high", status: "completed" }] },
  { sessionUpdate: "available_commands_update", availableCommands: [{ name: "init", description: "初始化" }] },
  { sessionUpdate: "usage_update", used: 10, size: 1000 },
  { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "完成" } },
];

describe("stdout", () => {
  it("carries only JSON-RPC messages; logs go to stderr", async () => {
    const { h, sessionId } = await opened(askScript);
    h.onPermission = select("allow-once");
    await h.newSession("/ws/b", [{ name: "github", command: "gh-mcp", args: [], env: [] }]);
    await h.prompt(sessionId, "scenario:edit-in");
    await h.connection.agent.request(acp.methods.agent.session.list, {});
    await expect(h.prompt("ses_unknown", "x")).rejects.toMatchObject({ code: -32002 });

    const messages = parseJsonRpcLines(h.stdout());
    const methods = messages.flatMap((m) => ("method" in m ? [m.method] : []));
    expect(methods).toEqual(expect.arrayContaining(["session/update", "session/request_permission"]));
    expect(messages.filter((m) => "result" in m || "error" in m).length).toBeGreaterThanOrEqual(6);
    expect(h.stderr()).toContain("MCP 服务器");
    expect(h.stdout()).not.toContain("sn-workbench acp：");
  });

  it("matches the ACP schema strictly for every method the bridge answers or sends", async () => {
    const fake = new FakeService();
    const history = fake.seedSession({ workspace: "/ws/old", title: "旧会话", turn_count: 1 });
    fake.publish(history.id, "trn_old", "turn.queued", { id: "trn_old", prompt: "旧问题" });
    for (const update of RICH_UPDATES) fake.publish(history.id, "trn_old", "agent.update", update);
    fake.publish(history.id, "trn_old", "turn.finished", { id: "trn_old", status: "succeeded" });

    const h = editor(fake);
    await h.initialize();
    const { sessionId } = await h.newSession("/ws/a", [
      { name: "github", command: "gh-mcp", args: ["--stdio"], env: [{ name: "TOKEN", value: "x" }] },
    ]);

    // 各种 update，包括不转发的
    fake.script = (t) => {
      t.update({ sessionUpdate: "current_mode_update", currentModeId: "plan" });
      for (const update of RICH_UPDATES) t.update(update);
      t.finish("succeeded", { stop_reason: "end_turn" });
    };
    expect(await h.prompt(sessionId, "第一问")).toEqual({ stopReason: "end_turn" });

    // 审批：允许；在别处决定后撤回编辑器的请求（$/cancel_request）
    fake.script = askScript;
    h.onPermission = select("allow-once");
    await h.prompt(sessionId, "scenario:edit-in");
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    h.onPermission = async () => {
      await gate;
      return { outcome: { outcome: "selected", optionId: "allow-once" } };
    };
    const withdrawn = h.prompt(sessionId, "scenario:edit-in");
    await h.waitForPermissionRequests(2);
    fake.decideElsewhere(fake.pendingPermissions()[0]!.id, "reject-once");
    await waitFor(() => h.permissionRequests[1]!.signal.aborted);
    await withdrawn;
    release();

    // 失败的轮次、取消、拒绝
    fake.script = (t) => t.finish("failed", { error: { code: "agent_error", message: "执行器报错" } });
    await expect(h.prompt(sessionId, "x")).rejects.toMatchObject({ code: -32603 });
    fake.script = (t) => t.finish("failed", { error: { code: "refusal", message: "拒绝" } });
    expect(await h.prompt(sessionId, "x")).toEqual({ stopReason: "refusal" });
    fake.script = slowScript;
    const slow = h.prompt(sessionId, "scenario:slow");
    await h.waitForUpdate(
      ({ update }) =>
        update.sessionUpdate === "agent_message_chunk" && update.content.type === "text" && update.content.text === "working",
    );
    await h.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await slow).toEqual({ stopReason: "cancelled" });

    // 配置、权限档、列表、加载和各种错误
    await h.connection.agent.request(acp.methods.agent.session.setConfigOption, {
      sessionId,
      configId: "model",
      value: "mock-large",
    });
    await expect(
      h.connection.agent.request(acp.methods.agent.session.setConfigOption, { sessionId, configId: "x", value: "y" }),
    ).rejects.toMatchObject({ code: -32602 });
    await h.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId: "read-only" });
    await expect(
      h.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId: "plan" }),
    ).rejects.toMatchObject({ code: -32602 });
    await h.connection.agent.request(acp.methods.agent.session.list, {});
    await h.connection.agent.request(acp.methods.agent.session.list, { cwd: "/ws/none" });
    await h.connection.agent.request(acp.methods.agent.session.load, {
      sessionId: history.id,
      cwd: "/ws/old",
      mcpServers: [],
    });
    await expect(
      h.connection.agent.request(acp.methods.agent.session.load, { sessionId: "ses_x", cwd: "/", mcpServers: [] }),
    ).rejects.toMatchObject({ code: -32002 });
    await expect(h.prompt("ses_unknown", "x")).rejects.toMatchObject({ code: -32002 });

    const methods = new Set(parseJsonRpcLines(h.stdout()).flatMap((m) => ("method" in m ? [m.method] : [])));
    expect([...methods].sort()).toEqual(["$/cancel_request", "session/request_permission", "session/update"]);
    expect(await wireProblems(h.stdin(), h.stdout())).toEqual([]);
  });

  it("the schema check reports fields the protocol does not have and invalid values", async () => {
    const line = (message: unknown) => `${JSON.stringify(message)}\n`;
    const fromClient =
      line({ jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: 1 } }) +
      line({ jsonrpc: "2.0", id: 2, method: "session/new", params: { cwd: "/", mcpServers: [] } }) +
      line({ jsonrpc: "2.0", id: 3, method: "session/prompt", params: { sessionId: "s", prompt: [] } });
    const fromAgent =
      line({ jsonrpc: "2.0", id: 1, result: { protocolVersion: 1, agentCapabilities: { loadSession: "yes" } } }) +
      line({
        jsonrpc: "2.0",
        id: 2,
        result: {
          sessionId: "s",
          configOptions: [{ type: "select", id: "m", name: "M", currentValue: "a", options: [{ value: "a" }] }],
        },
      }) +
      line({
        jsonrpc: "2.0",
        method: "session/update",
        params: { sessionId: "s", update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "x" }, extra: 1 } },
      }) +
      line({ jsonrpc: "2.0", id: 3, result: { stopReason: "done" } }) +
      line({ jsonrpc: "2.0", id: 9, result: {} });
    const problems = await wireProblems(fromClient, fromAgent);
    expect(problems).toEqual([
      expect.stringMatching(/第 1 条.*agentCapabilities.loadSession/),
      expect.stringMatching(/第 2 条.*configOptions.*丢弃/),
      expect.stringMatching(/第 3 条.*update.extra/),
      expect.stringMatching(/第 4 条.*stopReason/),
      expect.stringMatching(/第 5 条.*不存在的请求 9/),
    ]);
  });
});
