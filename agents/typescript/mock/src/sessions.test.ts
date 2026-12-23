import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { acp } from "@snw/agent-kit";
import { messageText, type SpawnedAgent } from "@snw/agent-kit/testkit";
import { CRASH_EXIT_CODE } from "./scenarios.js";
import {
  kinds,
  makeSandbox,
  newSession,
  prompt,
  readCalls,
  rpcError,
  startMock,
  type Sandbox,
  type StartOptions,
} from "./test-support.js";

describe("mock sessions", { timeout: 20_000 }, () => {
  let sandbox: Sandbox;
  const agents: SpawnedAgent[] = [];

  beforeEach(() => {
    sandbox = makeSandbox();
  });

  afterEach(async () => {
    await Promise.all(agents.splice(0).map((agent) => agent.close()));
    sandbox.cleanup();
  });

  async function start(options: StartOptions = {}): Promise<SpawnedAgent> {
    const agent = await startMock(sandbox, options);
    agents.push(agent);
    return agent;
  }

  const resume = (agent: SpawnedAgent, sessionId: string, cwd = sandbox.cwd) =>
    agent.connection.agent.request(acp.methods.agent.session.resume, { sessionId, cwd, mcpServers: [] });
  const load = (agent: SpawnedAgent, sessionId: string, cwd = sandbox.cwd) =>
    agent.connection.agent.request(acp.methods.agent.session.load, { sessionId, cwd, mcpServers: [] });
  const setConfig = (agent: SpawnedAgent, sessionId: string, configId: string, value: string) =>
    agent.connection.agent.request(acp.methods.agent.session.setConfigOption, { sessionId, configId, value });
  const setMode = (agent: SpawnedAgent, sessionId: string, modeId: string) =>
    agent.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId });
  const current = (options: acp.SessionConfigOption[] | null | undefined, id: string) =>
    options?.find((option) => option.id === id)?.currentValue;

  it("advertises load, resume and close", async () => {
    const agent = await start();
    const init = await agent.initialize();
    expect(init.protocolVersion).toBe(1);
    expect(init.agentInfo?.name).toBe("snw-mock-agent");
    expect(init.agentCapabilities?.loadSession).toBe(true);
    expect(init.agentCapabilities?.sessionCapabilities).toMatchObject({ resume: {}, close: {} });
  });

  it("SNW_MOCK_NO_LOAD=1 turns session/load off", async () => {
    const agent = await start({ env: { SNW_MOCK_NO_LOAD: "1" } });
    expect((await agent.initialize()).agentCapabilities?.loadSession).toBe(false);
    const { sessionId } = await newSession(agent, sandbox.cwd);
    expect((await rpcError(load(agent, sessionId))).code).toBe(-32601);
  });

  it("SNW_MOCK_NO_RESUME=1 turns session/resume off", async () => {
    const agent = await start({ env: { SNW_MOCK_NO_RESUME: "1" } });
    const init = await agent.initialize();
    expect(init.agentCapabilities?.sessionCapabilities?.resume).toBeUndefined();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    expect((await rpcError(resume(agent, sessionId))).code).toBe(-32601);
  });

  it("session/new returns the native modes and the two config options", async () => {
    const agent = await start();
    const created = await newSession(agent, sandbox.cwd);
    expect(created.sessionId).toMatch(/^mock-/);
    expect(created.modes?.currentModeId).toBe("default");
    expect(created.modes?.availableModes.map((mode) => mode.id)).toEqual(["default", "plan", "acceptEdits"]);
    expect(created.configOptions?.map(({ id, category }) => ({ id, category }))).toEqual([
      { id: "model", category: "model" },
      { id: "thought_level", category: "thought_level" },
    ]);
    expect(current(created.configOptions, "model")).toBe("mock-small");
    expect(current(created.configOptions, "thought_level")).toBe("medium");
  });

  it("records every session/new with its raw params, including mcpServers", async () => {
    const agent = await start();
    const server: acp.McpServer = { name: "probe", command: "/bin/echo", args: ["x"], env: [] };
    const first = await newSession(agent, sandbox.cwd);
    const second = await newSession(agent, sandbox.cwd, [server]);
    const records = readCalls(sandbox.stateDir).filter((record) => record.method === "session/new");
    expect(records).toHaveLength(2);
    expect(records[0]).toMatchObject({
      params: { cwd: sandbox.cwd, mcpServers: [] },
      result: { sessionId: first.sessionId },
    });
    expect(records[1]).toMatchObject({
      params: { mcpServers: [server] },
      result: { sessionId: second.sessionId },
    });
    expect(typeof records[0]?.pid).toBe("number");
  });

  it("records requests with their results and notifications as they arrive", async () => {
    const agent = await start();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    await agent.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    await prompt(agent, sessionId, "hi");
    const methods = readCalls(sandbox.stateDir).map((record) => record.method);
    expect(methods).toEqual(["initialize", "session/new", "session/cancel", "session/prompt"]);
    const promptRecord = readCalls(sandbox.stateDir).at(-1);
    expect(promptRecord?.result).toMatchObject({ stopReason: "end_turn" });
  });

  it("session/set_config_option accepts listed values and rejects others", async () => {
    const agent = await start();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    const changed = await setConfig(agent, sessionId, "model", "mock-large");
    expect(current(changed.configOptions, "model")).toBe("mock-large");
    const effort = await setConfig(agent, sessionId, "thought_level", "high");
    expect(current(effort.configOptions, "thought_level")).toBe("high");

    const invalid = await rpcError(setConfig(agent, sessionId, "model", "gpt-9"));
    expect(invalid.code).toBe(-32602);
    expect(invalid.data).toMatchObject({ allowed: ["mock-small", "mock-large"] });
    expect((await rpcError(setConfig(agent, sessionId, "speed", "fast"))).code).toBe(-32602);
  });

  it("session/set_mode accepts the native modes and rejects others", async () => {
    const agent = await start();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    await expect(setMode(agent, sessionId, "plan")).resolves.toBeDefined();
    const invalid = await rpcError(setMode(agent, sessionId, "bypassPermissions"));
    expect(invalid.code).toBe(-32602);
    expect(invalid.data).toMatchObject({ allowed: ["default", "plan", "acceptEdits"] });
  });

  it("resume in a new process keeps mode and config and replays nothing", async () => {
    const first = await start();
    const { sessionId } = await newSession(first, sandbox.cwd);
    await setMode(first, sessionId, "plan");
    await setConfig(first, sessionId, "model", "mock-large");
    await prompt(first, sessionId, "before restart");
    await first.close();

    const second = await start();
    const resumed = await resume(second, sessionId);
    expect(resumed.modes?.currentModeId).toBe("plan");
    expect(current(resumed.configOptions, "model")).toBe("mock-large");
    expect(second.updates).toEqual([]);
    expect((await prompt(second, sessionId, "after restart")).stopReason).toBe("end_turn");
    expect(messageText(second.updates)).toBe("after restart");
  });

  it("load in a new process replays the history before answering", async () => {
    const first = await start();
    const { sessionId } = await newSession(first, sandbox.cwd);
    await prompt(first, sessionId, "first turn");
    await prompt(first, sessionId, "scenario:think");
    await first.close();

    const second = await start();
    let replayedBeforeResponse = -1;
    const loaded = await load(second, sessionId).then((response) => {
      replayedBeforeResponse = second.updates.length;
      return response;
    });
    expect(loaded.modes?.currentModeId).toBe("default");
    // 第一轮：指令 + 两个片段（"first tu"、"rn"）；第二轮：指令 + 两段思考 + 两个片段。
    expect(replayedBeforeResponse).toBe(8);
    expect(second.updates).toHaveLength(8);
    expect(kinds(second.updates)).not.toContain("usage_update");
    const users = second.updates.flatMap(({ update }) =>
      update.sessionUpdate === "user_message_chunk" && update.content.type === "text" ? [update.content.text] : [],
    );
    expect(users).toEqual(["first turn", "scenario:think"]);
    expect(messageText(second.updates)).toBe("first turnHere is my answer.");
    expect((await prompt(second, sessionId, "after load")).stopReason).toBe("end_turn");
  });

  it("a crashed session can be resumed, and load replays what was sent before the crash", async () => {
    const first = await start();
    const { sessionId } = await newSession(first, sandbox.cwd);
    await expect(prompt(first, sessionId, "scenario:crash")).rejects.toThrow();
    expect((await first.exited).code).toBe(CRASH_EXIT_CODE);

    const second = await start();
    await resume(second, sessionId);
    expect((await prompt(second, sessionId, "still here")).stopReason).toBe("end_turn");
    await second.close();

    const third = await start();
    await load(third, sessionId);
    expect(messageText(third.updates)).toBe("crash: exiting mid-turnstill here");
  });

  it("a new process does not know a session until it is resumed or loaded", async () => {
    const first = await start();
    const { sessionId } = await newSession(first, sandbox.cwd);
    const second = await start();
    expect((await rpcError(prompt(second, sessionId, "hi"))).code).toBe(-32002);
    expect((await rpcError(resume(second, "mock-missing"))).code).toBe(-32002);
    expect((await rpcError(resume(second, sessionId, "/somewhere/else"))).code).toBe(-32602);
  });

  it("session/close ends the session on this connection", async () => {
    const agent = await start();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    await agent.connection.agent.request(acp.methods.agent.session.close, { sessionId });
    expect((await rpcError(prompt(agent, sessionId, "hi"))).code).toBe(-32002);
  });

  it("runs one prompt at a time per session", async () => {
    const agent = await start();
    const { sessionId } = await newSession(agent, sandbox.cwd);
    const slow = prompt(agent, sessionId, "scenario:slow");
    await agent.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    expect((await rpcError(prompt(agent, sessionId, "hi"))).code).toBe(-32600);
    await agent.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect((await slow).stopReason).toBe("cancelled");
  });

  it("rejects a relative cwd", async () => {
    const agent = await start();
    expect((await rpcError(newSession(agent, "relative/dir"))).code).toBe(-32602);
  });
});
