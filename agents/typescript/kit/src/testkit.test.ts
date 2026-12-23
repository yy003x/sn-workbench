import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { acp } from "./index.js";
import {
  allowOnce,
  cancelPermission,
  messageText,
  rejectOnce,
  resolveInside,
  selectOption,
  sliceLines,
  spawnAgent,
  thoughtText,
  type SpawnAgentOptions,
  type SpawnedAgent,
} from "./testkit.js";

// testkit 的端到端测试驱动构建好的 mock。
const MOCK_MAIN = fileURLToPath(new URL("../../mock/dist/main.js", import.meta.url));

describe("testkit.spawnAgent", { timeout: 20_000 }, () => {
  let root: string;
  let cwd: string;
  let agent: SpawnedAgent | undefined;

  beforeEach(() => {
    root = realpathSync(mkdtempSync(path.join(tmpdir(), "snw-kit-test-")));
    cwd = path.join(root, "workspace");
    mkdirSync(cwd);
  });

  afterEach(async () => {
    await agent?.close();
    agent = undefined;
    rmSync(root, { recursive: true, force: true });
  });

  async function start(options: Partial<SpawnAgentOptions> = {}): Promise<SpawnedAgent> {
    if (!existsSync(MOCK_MAIN)) {
      throw new Error(`${MOCK_MAIN} 不存在：先运行 make setup 和 make build-agents`);
    }
    agent = await spawnAgent({
      command: process.execPath,
      args: [MOCK_MAIN],
      cwd,
      env: { SNW_MOCK_STATE_DIR: path.join(root, "state") },
      fsRoot: cwd,
      ...options,
    });
    return agent;
  }

  async function run(spawned: SpawnedAgent, text: string): Promise<acp.PromptResponse> {
    await spawned.initialize();
    const { sessionId } = await spawned.connection.agent.request(acp.methods.agent.session.new, {
      cwd,
      mcpServers: [],
    });
    return spawned.connection.agent.request(acp.methods.agent.session.prompt, {
      sessionId,
      prompt: [{ type: "text", text }],
    });
  }

  it("records updates in arrival order", async () => {
    const spawned = await start();
    expect(spawned.child.pid).toBeGreaterThan(0);
    expect((await run(spawned, "scenario:think")).stopReason).toBe("end_turn");
    expect(spawned.updates.map((n) => n.update.sessionUpdate)).toEqual([
      "agent_thought_chunk",
      "agent_thought_chunk",
      "agent_message_chunk",
      "agent_message_chunk",
    ]);
    const sessionId = spawned.updates[0]?.sessionId;
    expect(thoughtText(spawned.updates, sessionId)).toBe("Let me think about this.");
    expect(messageText(spawned.updates, sessionId)).toBe("Here is my answer.");
    expect(messageText(spawned.updates, "other-session")).toBe("");
  });

  it("initialize declares fs only when fsRoot is given", async () => {
    const spawned = await start({ fsRoot: undefined });
    await run(spawned, "scenario:fs-direct");
    expect(messageText(spawned.updates)).toContain("client does not support fs/write_text_file");
    expect(spawned.fsCalls).toEqual([]);
  });

  it("answers permissions with onPermission and records them", async () => {
    const spawned = await start({ onPermission: allowOnce });
    await run(spawned, "scenario:edit-in");
    expect(spawned.permissions).toHaveLength(1);
    expect(spawned.permissions[0]?.response).toEqual({
      outcome: { outcome: "selected", optionId: "allow-once" },
    });
    const file = path.join(cwd, "mock.txt");
    expect(spawned.fsCalls).toEqual([
      {
        method: "fs/write_text_file",
        params: expect.objectContaining({ path: file }),
        ok: true,
      },
    ]);
    expect(readFileSync(file, "utf8")).toBe("written by snw-mock-agent\n");
  });

  it("rejects permissions by default", async () => {
    const spawned = await start();
    await run(spawned, "scenario:exec");
    expect(spawned.permissions[0]?.response).toEqual({
      outcome: { outcome: "selected", optionId: "reject-once" },
    });
    expect(messageText(spawned.updates)).toBe("exec: rejected (reject-once)");
  });

  it("serves fs reads inside fsRoot with line and limit", async () => {
    writeFileSync(path.join(cwd, "mock.txt"), "a\nb\nc\nd\n");
    const spawned = await start();
    await run(spawned, "scenario:fs-read 2 2");
    expect(messageText(spawned.updates)).toBe("fs-read: b\nc");
    expect(spawned.fsCalls[0]).toMatchObject({ method: "fs/read_text_file", ok: true });
  });

  it("refuses fs writes outside fsRoot", async () => {
    const spawned = await start({ onPermission: allowOnce });
    await run(spawned, "scenario:edit-out");
    expect(spawned.fsCalls).toMatchObject([{ method: "fs/write_text_file", ok: false }]);
    expect(spawned.fsCalls[0]?.error).toContain("outside the fs root");
    expect(messageText(spawned.updates)).toContain("write failed: Invalid params: path is outside the fs root");
  });

  it("reports a missing file as resource not found", async () => {
    const spawned = await start();
    await run(spawned, "scenario:fs-read");
    expect(spawned.fsCalls[0]).toMatchObject({ method: "fs/read_text_file", ok: false });
    expect(messageText(spawned.updates)).toMatch(/^fs-read: read failed: Resource not found/);
  });

  it("waitForUpdate resolves on a matching update and times out otherwise", async () => {
    const spawned = await start();
    await spawned.initialize();
    const { sessionId } = await spawned.connection.agent.request(acp.methods.agent.session.new, {
      cwd,
      mcpServers: [],
    });
    const running = spawned.connection.agent.request(acp.methods.agent.session.prompt, {
      sessionId,
      prompt: [{ type: "text", text: "scenario:slow" }],
    });
    const first = await spawned.waitForUpdate((n) => n.update.sessionUpdate === "agent_message_chunk");
    expect(first.sessionId).toBe(sessionId);
    await expect(
      spawned.waitForUpdate((n) => n.update.sessionUpdate === "plan", { timeoutMs: 50 }),
    ).rejects.toThrow(/50 ms/);
    await spawned.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect((await running).stopReason).toBe("cancelled");
  });

  it("close() ends stdin and the agent exits cleanly; calling it twice is fine", async () => {
    const spawned = await start();
    await spawned.initialize();
    expect(await spawned.close()).toEqual({ code: 0, signal: null });
    expect(await spawned.close()).toEqual({ code: 0, signal: null });
    expect(spawned.connection.signal.aborted).toBe(true);
  });

  it("exposes exit status and stderr when the agent crashes", async () => {
    const spawned = await start();
    await expect(run(spawned, "scenario:crash")).rejects.toThrow();
    expect(await spawned.exited).toEqual({ code: 3, signal: null });
    expect(spawned.stderr()).toContain("snw-mock-agent: crash scenario");
    expect(await spawned.close()).toEqual({ code: 3, signal: null });
  });

  it("fails to spawn a missing command", async () => {
    await expect(spawnAgent({ command: path.join(root, "no-such-agent") })).rejects.toThrow(/ENOENT/);
  });
});

describe("permission handlers", () => {
  const request: acp.RequestPermissionRequest = {
    sessionId: "s",
    toolCall: { toolCallId: "t" },
    options: [
      { optionId: "yes", name: "Yes", kind: "allow_once" },
      { optionId: "no", name: "No", kind: "reject_once" },
    ],
  };

  it("selects the first option of the preferred kind, else cancels", async () => {
    expect(await allowOnce(request)).toEqual({ outcome: { outcome: "selected", optionId: "yes" } });
    expect(await rejectOnce(request)).toEqual({ outcome: { outcome: "selected", optionId: "no" } });
    expect(await selectOption("allow_always", "reject_once")(request)).toEqual({
      outcome: { outcome: "selected", optionId: "no" },
    });
    expect(await selectOption("reject_always")(request)).toEqual({ outcome: { outcome: "cancelled" } });
    expect(await cancelPermission(request)).toEqual({ outcome: { outcome: "cancelled" } });
  });
});

describe("resolveInside", () => {
  let root: string;
  let fsRoot: string;

  beforeEach(() => {
    root = realpathSync(mkdtempSync(path.join(tmpdir(), "snw-kit-paths-")));
    fsRoot = path.join(root, "root");
    mkdirSync(path.join(fsRoot, "sub"), { recursive: true });
    mkdirSync(path.join(root, "outside"));
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  it("accepts existing and not-yet-existing paths inside the root", async () => {
    expect(await resolveInside(fsRoot, path.join(fsRoot, "sub"))).toBe(path.join(fsRoot, "sub"));
    expect(await resolveInside(fsRoot, path.join(fsRoot, "new", "deep", "file.txt"))).toBe(
      path.join(fsRoot, "new", "deep", "file.txt"),
    );
    expect(await resolveInside(fsRoot, fsRoot)).toBe(fsRoot);
  });

  it("rejects relative paths, parents and siblings with a shared prefix", async () => {
    await expect(resolveInside(fsRoot, "sub/file.txt")).rejects.toThrow(/absolute/);
    await expect(resolveInside(fsRoot, path.join(fsRoot, "..", "outside", "x"))).rejects.toThrow(/outside/);
    await expect(resolveInside(fsRoot, `${fsRoot}-sibling/x`)).rejects.toThrow(/outside/);
  });

  it("follows symlinks before deciding", async () => {
    symlinkSync(path.join(root, "outside"), path.join(fsRoot, "escape"));
    symlinkSync(path.join(fsRoot, "sub"), path.join(root, "outside", "back"));
    await expect(resolveInside(fsRoot, path.join(fsRoot, "escape", "x.txt"))).rejects.toThrow(/outside/);
    expect(await resolveInside(path.join(root, "outside", "back"), path.join(fsRoot, "sub", "y"))).toBe(
      path.join(fsRoot, "sub", "y"),
    );
  });

  it("rejects dangling symlinks", async () => {
    symlinkSync(path.join(root, "outside", "missing.txt"), path.join(fsRoot, "dangling"));
    await expect(resolveInside(fsRoot, path.join(fsRoot, "dangling"))).rejects.toThrow(/dangling/);
  });
});

describe("sliceLines", () => {
  it("applies 1-based line and limit", () => {
    const text = "a\nb\nc\n";
    expect(sliceLines(text)).toBe(text);
    expect(sliceLines(text, 2)).toBe("b\nc\n");
    expect(sliceLines(text, 2, 1)).toBe("b");
    expect(sliceLines(text, null, 2)).toBe("a\nb");
    expect(sliceLines(text, 10, 1)).toBe("");
  });
});
