import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { acp } from "@snw/agent-kit";
import {
  allowAlways,
  allowOnce,
  cancelPermission,
  messageText,
  rejectOnce,
  thoughtText,
  type SpawnedAgent,
} from "@snw/agent-kit/testkit";
import { BURST_COUNT, burstChunk, CRASH_EXIT_CODE, DIRECT_CONTENT, EDIT_CONTENT, OUTSIDE_FILE } from "./scenarios.js";
import {
  kinds,
  makeSandbox,
  newSession,
  prompt,
  rpcError,
  startMock,
  type Sandbox,
  type StartOptions,
} from "./test-support.js";

describe("mock scenarios", { timeout: 20_000 }, () => {
  let sandbox: Sandbox;
  let agent: SpawnedAgent | undefined;

  beforeEach(() => {
    sandbox = makeSandbox();
  });

  afterEach(async () => {
    await agent?.close();
    agent = undefined;
    sandbox.cleanup();
  });

  async function session(options: StartOptions = {}): Promise<{ agent: SpawnedAgent; id: string }> {
    agent = await startMock(sandbox, options);
    const { sessionId } = await newSession(agent, sandbox.cwd);
    return { agent, id: sessionId };
  }

  const permissionKinds = ["allow_once", "allow_always", "reject_once", "reject_always"];

  it("echo: echoes the prompt in several chunks and reports usage", async () => {
    const { agent, id } = await session();
    const text = "hello from the mock agent";
    const result = await prompt(agent, id, text);
    expect(result.stopReason).toBe("end_turn");
    expect(messageText(agent.updates, id)).toBe(text);
    const chunks = agent.updates.filter((n) => n.update.sessionUpdate === "agent_message_chunk");
    expect(chunks.length).toBeGreaterThan(1);
    const length = Array.from(text).length;
    expect(result.usage).toEqual({ inputTokens: length, outputTokens: length, totalTokens: 2 * length });
    const usage = agent.updates.find((n) => n.update.sessionUpdate === "usage_update")?.update;
    expect(usage).toMatchObject({ used: 2 * length, size: 200_000 });
  });

  it("echo: an explicit scenario line is not echoed", async () => {
    const { agent, id } = await session();
    const result = await prompt(agent, id, "scenario:echo\n你好，mock");
    expect(result.stopReason).toBe("end_turn");
    expect(messageText(agent.updates, id)).toBe("你好，mock");
  });

  it("think: thought chunks come before the message", async () => {
    const { agent, id } = await session();
    expect((await prompt(agent, id, "scenario:think")).stopReason).toBe("end_turn");
    expect(thoughtText(agent.updates)).toBe("Let me think about this.");
    expect(messageText(agent.updates)).toBe("Here is my answer.");
    const sequence = kinds(agent.updates);
    expect(sequence.lastIndexOf("agent_thought_chunk")).toBeLessThan(sequence.indexOf("agent_message_chunk"));
  });

  it("tools: read tool call, completed update, plan, then message", async () => {
    const { agent, id } = await session();
    expect((await prompt(agent, id, "scenario:tools")).stopReason).toBe("end_turn");
    expect(kinds(agent.updates)).toEqual(["tool_call", "tool_call_update", "plan", "agent_message_chunk"]);
    const [call, update, plan] = agent.updates.map((n) => n.update);
    expect(call).toMatchObject({ kind: "read", locations: [{ path: path.join(sandbox.cwd, "mock.txt") }] });
    expect(update).toMatchObject({ status: "completed" });
    if (call?.sessionUpdate === "tool_call" && update?.sessionUpdate === "tool_call_update") {
      expect(update.toolCallId).toBe(call.toolCallId);
    }
    expect(plan?.sessionUpdate === "plan" && plan.entries.length).toBe(3);
    expect(messageText(agent.updates)).toBe("tools: read mock.txt");
  });

  it("edit-in: allowed, writes mock.txt through the client", async () => {
    const { agent, id } = await session({ onPermission: allowOnce });
    expect((await prompt(agent, id, "scenario:edit-in")).stopReason).toBe("end_turn");
    const file = path.join(sandbox.cwd, "mock.txt");
    const [record] = agent.permissions;
    expect(record?.request.toolCall).toMatchObject({ kind: "edit", locations: [{ path: file }] });
    expect(record?.request.options.map((option) => option.kind)).toEqual(permissionKinds);
    expect(agent.fsCalls).toMatchObject([{ method: "fs/write_text_file", ok: true, params: { path: file } }]);
    expect(readFileSync(file, "utf8")).toBe(EDIT_CONTENT);
    expect(messageText(agent.updates)).toBe(`edit-in: allowed (allow-once); wrote ${file}`);
  });

  it("edit-in: allow_always is reported with its option id", async () => {
    const { agent, id } = await session({ onPermission: allowAlways });
    await prompt(agent, id, "scenario:edit-in");
    expect(messageText(agent.updates)).toContain("edit-in: allowed (allow-always); wrote");
  });

  it("edit-in: rejected, nothing is written", async () => {
    const { agent, id } = await session({ onPermission: rejectOnce });
    expect((await prompt(agent, id, "scenario:edit-in")).stopReason).toBe("end_turn");
    expect(agent.fsCalls).toEqual([]);
    expect(existsSync(path.join(sandbox.cwd, "mock.txt"))).toBe(false);
    expect(messageText(agent.updates)).toBe("edit-in: rejected (reject-once)");
  });

  it("edit-in: a cancelled permission ends the turn as cancelled", async () => {
    const { agent, id } = await session({ onPermission: cancelPermission });
    expect((await prompt(agent, id, "scenario:edit-in")).stopReason).toBe("cancelled");
    expect(agent.fsCalls).toEqual([]);
  });

  it("edit-in: a permission granted after session/cancel is ignored", async () => {
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { agent, id } = await session({
      onPermission: async (request) => {
        await gate;
        return allowOnce(request);
      },
    });
    const running = prompt(agent, id, "scenario:edit-in");
    await agent.waitForUpdate((n) => n.update.sessionUpdate === "tool_call");
    await agent.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId: id });
    release();
    expect((await running).stopReason).toBe("cancelled");
    expect(agent.fsCalls).toEqual([]);
    expect(existsSync(path.join(sandbox.cwd, "mock.txt"))).toBe(false);
  });

  it("edit-out: asks to edit the file outside the workspace; the client refuses the write", async () => {
    const { agent, id } = await session({ onPermission: allowOnce });
    expect((await prompt(agent, id, "scenario:edit-out")).stopReason).toBe("end_turn");
    expect(agent.permissions[0]?.request.toolCall).toMatchObject({
      kind: "edit",
      locations: [{ path: OUTSIDE_FILE }],
    });
    expect(agent.fsCalls).toMatchObject([{ method: "fs/write_text_file", ok: false }]);
    expect(messageText(agent.updates)).toMatch(/^edit-out: allowed \(allow-once\); write failed: /);
  });

  it("edit-out: writes /tmp/snw-mock-outside.txt when the client allows it", async () => {
    rmSync(OUTSIDE_FILE, { force: true });
    try {
      const { agent, id } = await session({ onPermission: allowOnce, fsRoot: "/tmp" });
      await prompt(agent, id, "scenario:edit-out");
      expect(readFileSync(OUTSIDE_FILE, "utf8")).toBe(EDIT_CONTENT);
      expect(messageText(agent.updates)).toBe(`edit-out: allowed (allow-once); wrote ${OUTSIDE_FILE}`);
    } finally {
      rmSync(OUTSIDE_FILE, { force: true });
    }
  });

  it("exec: asks for an execute tool call in the workspace", async () => {
    const { agent, id } = await session({ onPermission: allowOnce });
    await prompt(agent, id, "scenario:exec");
    expect(agent.permissions[0]?.request.toolCall).toMatchObject({
      kind: "execute",
      locations: [{ path: sandbox.cwd }],
    });
    expect(messageText(agent.updates)).toBe("exec: allowed (allow-once); ran echo snw-mock (simulated)");
  });

  it("exec: rejected", async () => {
    const { agent, id } = await session({ onPermission: rejectOnce });
    await prompt(agent, id, "scenario:exec");
    expect(messageText(agent.updates)).toBe("exec: rejected (reject-once)");
  });

  it("fetch: asks for a fetch tool call", async () => {
    const { agent, id } = await session({ onPermission: allowOnce });
    await prompt(agent, id, "scenario:fetch");
    expect(agent.permissions[0]?.request.toolCall).toMatchObject({ kind: "fetch", locations: [] });
    expect(messageText(agent.updates)).toBe(
      "fetch: allowed (allow-once); fetched https://example.com/ (simulated)",
    );
  });

  it("switch: allowed, switches to acceptEdits and reports the mode change", async () => {
    const { agent, id } = await session({ onPermission: allowOnce });
    await prompt(agent, id, "scenario:switch");
    expect(agent.permissions[0]?.request.toolCall).toMatchObject({ kind: "switch_mode", locations: [] });
    const modeUpdate = agent.updates.find((n) => n.update.sessionUpdate === "current_mode_update");
    expect(modeUpdate?.update).toMatchObject({ currentModeId: "acceptEdits" });
    expect(messageText(agent.updates)).toBe("switch: allowed (allow-once); mode acceptEdits");
  });

  it("switch: rejected keeps the mode", async () => {
    const { agent, id } = await session({ onPermission: rejectOnce });
    await prompt(agent, id, "scenario:switch");
    expect(kinds(agent.updates)).not.toContain("current_mode_update");
    expect(messageText(agent.updates)).toBe("switch: rejected (reject-once)");
  });

  it("fs-direct: writes without asking", async () => {
    const { agent, id } = await session({ onPermission: rejectOnce });
    await prompt(agent, id, "scenario:fs-direct");
    const file = path.join(sandbox.cwd, "mock-direct.txt");
    expect(agent.permissions).toEqual([]);
    expect(agent.fsCalls).toMatchObject([{ method: "fs/write_text_file", ok: true, params: { path: file } }]);
    expect(readFileSync(file, "utf8")).toBe(DIRECT_CONTENT);
    expect(messageText(agent.updates)).toBe(`fs-direct: wrote ${file}`);
  });

  it("fs-direct: reports a failed write when the client has no fs", async () => {
    const { agent, id } = await session({ fsRoot: null });
    await prompt(agent, id, "scenario:fs-direct");
    expect(messageText(agent.updates)).toBe(
      "fs-direct: write failed: client does not support fs/write_text_file",
    );
  });

  it("fs-read: reads mock.txt through the client with line and limit", async () => {
    writeFileSync(path.join(sandbox.cwd, "mock.txt"), "one\ntwo\nthree\n");
    const { agent, id } = await session();
    await prompt(agent, id, "scenario:fs-read 2 1");
    expect(agent.fsCalls).toMatchObject([
      { method: "fs/read_text_file", ok: true, params: { line: 2, limit: 1 } },
    ]);
    expect(messageText(agent.updates)).toBe("fs-read: two");
  });

  it("env: lists variable names only, never values", async () => {
    const { agent, id } = await session({ env: { SNW_TEST_TOKEN: "super-secret-value" } });
    await prompt(agent, id, "scenario:env");
    const text = messageText(agent.updates);
    expect(text.split("\n")).toEqual(["SNW_MOCK_STATE_DIR", "SNW_TEST_TOKEN"]);
    expect(text).not.toContain("super-secret-value");
    expect(text).not.toContain(sandbox.stateDir);
  });

  it("slow: streams until cancelled, then stops promptly", async () => {
    const { agent, id } = await session();
    const running = prompt(agent, id, "scenario:slow");
    await agent.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    const cancelledAt = Date.now();
    await agent.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId: id });
    expect((await running).stopReason).toBe("cancelled");
    expect(Date.now() - cancelledAt).toBeLessThan(1000);
    expect(messageText(agent.updates)).toMatch(/^tick 0\n/);
  });

  it("slow: an optional duration ends the turn normally", async () => {
    const { agent, id } = await session();
    expect((await prompt(agent, id, "scenario:slow 250")).stopReason).toBe("end_turn");
    expect(agent.updates.length).toBeGreaterThanOrEqual(2);
  });

  it("burst: sends 100 chunks back to back, in order", async () => {
    const { agent, id } = await session();
    const started = Date.now();
    expect((await prompt(agent, id, "scenario:burst")).stopReason).toBe("end_turn");
    expect(Date.now() - started).toBeLessThan(2000);
    expect(agent.updates).toHaveLength(BURST_COUNT);
    const expected = Array.from({ length: BURST_COUNT }, (_, index) => burstChunk(index)).join("");
    expect(messageText(agent.updates)).toBe(expected);
  });

  it("crash: exits mid-turn without answering the prompt", async () => {
    const { agent, id } = await session();
    await expect(prompt(agent, id, "scenario:crash")).rejects.toThrow();
    expect(await agent.exited).toEqual({ code: CRASH_EXIT_CODE, signal: null });
    expect(messageText(agent.updates)).toBe("crash: exiting mid-turn");
    expect(agent.stderr()).toContain("crash scenario");
  });

  it("error: answers the prompt with a JSON-RPC error", async () => {
    const { agent, id } = await session();
    const error = await rpcError(prompt(agent, id, "scenario:error"));
    expect(error.code).toBe(-32603);
    expect(error.message).toContain("error scenario");
  });

  it("rejects an unknown scenario with the list of scenarios", async () => {
    const { agent, id } = await session();
    const error = await rpcError(prompt(agent, id, "scenario:nope"));
    expect(error.code).toBe(-32602);
    expect(error.data).toMatchObject({ scenario: "nope", known: expect.arrayContaining(["echo", "slow"]) });
  });
});
