/**
 * 编辑器桥的端到端测试（执行计划 §12、T10）：startTestServer 启动临时服务，
 * 再用 SDK 的客户端启动 `bin/sn-workbench --data-dir <临时目录> acp --agent mock`。
 * 需要先 make build（可执行文件、编辑器桥和 mock 执行器）。
 */
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync, readFileSync, realpathSync } from "node:fs";
import path from "node:path";
import { PassThrough } from "node:stream";
import { fileURLToPath } from "node:url";
import * as acp from "@agentclientprotocol/sdk";
import { connect, type Connection } from "@snw/api-client/node";
import { findRepoRoot, startTestServer, type TestServer } from "@snw/api-client/testing";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { nodeToWebReadable, nodeToWebWritable } from "../src/stdio.js";
import { parseJsonRpcLines } from "../src/test-support.js";
import { wireProblems } from "../src/wire-check.js";

const root = findRepoRoot(path.dirname(fileURLToPath(import.meta.url)));
const BRIDGE_MAIN = path.join(root, "clients", "editor", "dist", "main.js");
/** mock 的 edit-in 场景写入的内容。 */
const EDIT_CONTENT = "written by snw-mock-agent\n";

type PermissionAnswer = (request: acp.RequestPermissionRequest) => acp.RequestPermissionResponse;

/** 选第一个属于给定 kind 的选项。 */
const choose =
  (kind: acp.PermissionOptionKind): PermissionAnswer =>
  (request) => {
    const option = request.options.find((candidate) => candidate.kind === kind);
    if (!option) throw new Error(`审批请求里没有 ${kind} 选项`);
    return { outcome: { outcome: "selected", optionId: option.optionId } };
  };

interface Editor {
  child: ChildProcessWithoutNullStreams;
  connection: acp.ClientConnection;
  updates: acp.SessionNotification[];
  permissionRequests: acp.RequestPermissionRequest[];
  onPermission: PermissionAnswer;
  /** 桥写到 stdout 的原始字节。 */
  stdout(): Buffer;
  /** 编辑器写给桥的内容。 */
  stdin(): string;
  stderr(): string;
  initialize(): Promise<acp.InitializeResponse>;
  prompt(sessionId: string, text: string): Promise<acp.PromptResponse>;
  waitForUpdate(predicate: (n: acp.SessionNotification, index: number) => boolean, timeoutMs?: number): Promise<void>;
  /** 关闭 stdin，等进程退出；5 秒后 SIGTERM。返回退出码。 */
  close(): Promise<number | null>;
}

let server: TestServer;
let api: Connection;
const editors: Editor[] = [];
const sessionIds = new Set<string>();

/** 用可执行文件启动编辑器桥，环境里去掉 SN_WORKBENCH_*，HOME 指向测试服务的临时 HOME。 */
function startEditor(args: string[] = []): Editor {
  const env: NodeJS.ProcessEnv = {};
  for (const [name, value] of Object.entries(process.env)) {
    if (!name.startsWith("SN_WORKBENCH_")) env[name] = value;
  }
  env.HOME = server.home;
  const child = spawn(server.binary, ["--data-dir", server.dataDir, "acp", "--agent", "mock", ...args], {
    cwd: server.base,
    env,
    stdio: ["pipe", "pipe", "pipe"],
  });
  child.on("error", () => {});
  child.stdin.on("error", () => {});
  // 编辑器写给桥的内容经过 toChild，顺便记下来，用来核对每个回复对应的方法
  const toChild = new PassThrough();
  toChild.pipe(child.stdin);
  let input = "";
  toChild.on("data", (data: Buffer) => {
    input += data.toString("utf8");
  });
  const out: Buffer[] = [];
  child.stdout.on("data", (data: Buffer) => out.push(data));
  let err = "";
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (text: string) => {
    err += text;
  });
  const exited = new Promise<number | null>((resolve) => child.once("exit", (code) => resolve(code)));
  const listeners = new Set<() => void>();

  const editor: Editor = {
    child,
    connection: undefined as unknown as acp.ClientConnection,
    updates: [],
    permissionRequests: [],
    onPermission: () => ({ outcome: { outcome: "cancelled" } }),
    stdout: () => Buffer.concat(out),
    stdin: () => input,
    stderr: () => err,
    initialize: () =>
      editor.connection.agent.request(acp.methods.agent.initialize, {
        protocolVersion: acp.PROTOCOL_VERSION,
        clientCapabilities: { fs: { readTextFile: false, writeTextFile: false }, terminal: false },
        clientInfo: { name: "snw-editor-e2e", version: "0.1.0" },
      }),
    prompt: (sessionId, text) =>
      editor.connection.agent.request(acp.methods.agent.session.prompt, {
        sessionId,
        prompt: [{ type: "text", text }],
      }),
    waitForUpdate: (predicate, timeoutMs = 20_000) =>
      new Promise<void>((resolve, reject) => {
        const check = () => {
          if (editor.updates.some(predicate)) {
            cleanup();
            resolve();
          }
        };
        const timer = setTimeout(() => {
          cleanup();
          reject(new Error(`${timeoutMs} 毫秒内没有等到符合条件的 update；stderr：\n${err}`));
        }, timeoutMs);
        const cleanup = () => {
          clearTimeout(timer);
          listeners.delete(check);
        };
        listeners.add(check);
        check();
      }),
    close: async () => {
      if (child.exitCode === null && child.signalCode === null) {
        toChild.end();
        let timer: ReturnType<typeof setTimeout> | undefined;
        const timeout = new Promise<"timeout">((resolve) => {
          timer = setTimeout(() => resolve("timeout"), 5000);
        });
        const result = await Promise.race([exited, timeout]);
        clearTimeout(timer);
        if (result === "timeout") {
          child.kill("SIGTERM");
          await exited;
        }
      }
      editor.connection.close();
      return child.exitCode;
    },
  };
  editor.connection = acp
    .client({ name: "snw-editor-e2e" })
    .onNotification(acp.methods.client.session.update, ({ params }) => {
      editor.updates.push(params);
      for (const listener of listeners) listener();
    })
    .onRequest(acp.methods.client.session.requestPermission, ({ params }) => {
      editor.permissionRequests.push(params);
      return editor.onPermission(params);
    })
    .connect(acp.ndJsonStream(nodeToWebWritable(toChild), nodeToWebReadable(child.stdout)));
  editors.push(editor);
  return editor;
}

function newSession(editor: Editor, cwd: string, mcpServers: acp.McpServer[] = []): Promise<acp.NewSessionResponse> {
  return editor.connection.agent.request(acp.methods.agent.session.new, { cwd, mcpServers }).then((response) => {
    sessionIds.add(response.sessionId);
    return response;
  });
}

/** 从 from 开始、这个会话的 agent_message_chunk 文本。 */
function messageText(editor: Editor, sessionId: string, from = 0): string {
  return editor.updates
    .slice(from)
    .filter((n) => n.sessionId === sessionId)
    .map(({ update }) =>
      update.sessionUpdate === "agent_message_chunk" && update.content.type === "text" ? update.content.text : "",
    )
    .join("");
}

beforeAll(async () => {
  if (!existsSync(BRIDGE_MAIN)) throw new Error(`${BRIDGE_MAIN} 不存在：先运行 make build`);
  server = await startTestServer({ root });
  api = await connect({ dataDir: server.dataDir });
});

afterAll(async () => {
  await Promise.all(editors.map((editor) => editor.close()));
  await api?.close();
  await server?.stop();
});

describe("sn-workbench acp --agent mock", () => {
  let editor: Editor;
  /** 编辑器给的 cwd（可能经过符号链接，比如 macOS 的 /var）。 */
  let workspace: string;
  /** 服务层记录的工作区：解析过符号链接的真实路径。 */
  let resolved: string;
  let sessionId: string;

  beforeAll(async () => {
    workspace = await server.makeWorkspace("acp");
    resolved = realpathSync(workspace);
    editor = startEditor();
  });

  it("initialize declares loadSession and session/list", async () => {
    const response = await editor.initialize();
    expect(response.protocolVersion).toBe(acp.PROTOCOL_VERSION);
    expect(response.agentCapabilities?.loadSession).toBe(true);
    expect(response.agentCapabilities?.sessionCapabilities?.list).toEqual({});
    expect(response.agentInfo?.name).toBe("sn-workbench");
  });

  it("session/new creates a service session in the ask tier and ignores mcpServers", async () => {
    const response = await newSession(editor, workspace, [
      { name: "github", command: "/nonexistent/github-mcp", args: [], env: [] },
    ]);
    sessionId = response.sessionId;
    expect(sessionId).toMatch(/^ses_/);
    expect(response.modes?.currentModeId).toBe("ask");
    expect(response.modes?.availableModes.map((mode) => mode.id)).toEqual(["read-only", "workspace-write", "ask"]);
    expect(response.configOptions?.map((option) => [option.id, option.currentValue])).toEqual([
      ["model", "mock-small"],
      ["thought_level", "medium"],
    ]);
    expect(editor.stderr()).toContain("忽略编辑器传来的 1 个 MCP 服务器（github）");
    const { session } = await api.client.getSession(sessionId);
    expect(session).toMatchObject({ agent: "mock", workspace: resolved, mode: "ask" });
  });

  it("session/prompt forwards the executor's updates and returns end_turn", async () => {
    const from = editor.updates.length;
    const body = "这是一段用来检查回显的、超过八个字的文字";
    expect(await editor.prompt(sessionId, `scenario:echo\n${body}`)).toEqual({ stopReason: "end_turn" });
    // 服务层把 50 毫秒内连续到达的消息片段合并成一条，所以这里只比较拼起来的文本
    expect(messageText(editor, sessionId, from)).toBe(body);
    const kinds = editor.updates.slice(from).map(({ update }) => update.sessionUpdate);
    expect(kinds).toContain("usage_update");
  });

  it("session/prompt streams updates while the turn is running", async () => {
    // slow 每 100 毫秒发一个片段（超过合并窗口），编辑器在轮次结束前就逐条收到
    const from = editor.updates.length;
    let finished = false;
    const running = editor.prompt(sessionId, "scenario:slow 450").then((response) => {
      finished = true;
      return response;
    });
    await editor.waitForUpdate(
      (n, index) => index >= from && n.sessionId === sessionId && n.update.sessionUpdate === "agent_message_chunk",
    );
    expect(finished).toBe(false);
    expect(await running).toEqual({ stopReason: "end_turn" });
    const chunks = editor.updates
      .slice(from)
      .filter((n) => n.sessionId === sessionId && n.update.sessionUpdate === "agent_message_chunk");
    expect(chunks.length, JSON.stringify(chunks)).toBeGreaterThan(1);
    expect(messageText(editor, sessionId, from)).toMatch(/^tick 0\ntick 1\n(tick \d+\n)*$/);
  });

  it("asks the editor in the ask tier and applies an allow", async () => {
    editor.onPermission = choose("allow_once");
    const from = editor.updates.length;
    expect(await editor.prompt(sessionId, "scenario:edit-in")).toEqual({ stopReason: "end_turn" });
    const file = path.join(resolved, "mock.txt");
    expect(editor.permissionRequests).toHaveLength(1);
    expect(editor.permissionRequests[0]).toMatchObject({
      sessionId,
      toolCall: { kind: "edit", locations: [{ path: file }] },
    });
    expect(readFileSync(file, "utf8")).toBe(EDIT_CONTENT);
    expect(messageText(editor, sessionId, from)).toContain("edit-in: allowed (allow-once)");
  });

  it("asks the editor in the ask tier and applies a reject", async () => {
    const other = await server.makeWorkspace("acp-reject");
    const { sessionId: rejectSession } = await newSession(editor, other);
    editor.onPermission = choose("reject_once");
    const from = editor.updates.length;
    expect(await editor.prompt(rejectSession, "scenario:edit-in")).toEqual({ stopReason: "end_turn" });
    expect(editor.permissionRequests).toHaveLength(2);
    expect(existsSync(path.join(other, "mock.txt"))).toBe(false);
    expect(messageText(editor, rejectSession, from)).toBe("edit-in: rejected (reject-once)");
  });

  it("session/cancel cancels a running turn", async () => {
    const from = editor.updates.length;
    const running = editor.prompt(sessionId, "scenario:slow");
    await editor.waitForUpdate((n, index) => index >= from && n.sessionId === sessionId);
    await editor.connection.agent.notify(acp.methods.agent.session.cancel, { sessionId });
    expect(await running).toEqual({ stopReason: "cancelled" });
    const { turns } = await api.client.getSession(sessionId);
    expect(turns.at(-1)).toMatchObject({ prompt: "scenario:slow", status: "canceled" });
  });

  it("session/set_config_option changes the model through the service", async () => {
    const response = await editor.connection.agent.request(acp.methods.agent.session.setConfigOption, {
      sessionId,
      configId: "model",
      value: "mock-large",
    });
    expect(response.configOptions.find((option) => option.id === "model")?.currentValue).toBe("mock-large");
    expect((await api.client.getSession(sessionId)).session.model).toBe("mock-large");
    await expect(
      editor.connection.agent.request(acp.methods.agent.session.setConfigOption, {
        sessionId,
        configId: "nope",
        value: "x",
      }),
    ).rejects.toMatchObject({ code: -32602 });
  });

  it("session/set_mode switches the permission tier", async () => {
    await editor.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId: "read-only" });
    expect((await api.client.getSession(sessionId)).session.mode).toBe("read-only");
    await editor.connection.agent.request(acp.methods.agent.session.setMode, { sessionId, modeId: "ask" });
    expect((await api.client.getSession(sessionId)).session.mode).toBe("ask");
  });

  it("session/load replays the history in a new editor process, then continues", async () => {
    const second = startEditor();
    await second.initialize();
    const response = await second.connection.agent.request(acp.methods.agent.session.load, {
      sessionId,
      cwd: workspace,
      mcpServers: [],
    });
    const prompts = second.updates.flatMap(({ update }) =>
      update.sessionUpdate === "user_message_chunk" && update.content.type === "text" ? [update.content.text] : [],
    );
    expect(prompts).toEqual([
      "scenario:echo\n这是一段用来检查回显的、超过八个字的文字",
      "scenario:slow 450",
      "scenario:edit-in",
      "scenario:slow",
    ]);
    const replayed = messageText(second, sessionId);
    expect(replayed).toContain("这是一段用来检查回显的、超过八个字的文字");
    expect(replayed).toContain("tick 1\n");
    expect(replayed).toContain("edit-in: allowed (allow-once)");
    expect(second.updates.some(({ update }) => update.sessionUpdate === "tool_call")).toBe(true);
    expect(second.updates.some(({ update }) => update.sessionUpdate === "current_mode_update")).toBe(false);
    expect(response.modes?.currentModeId).toBe("ask");
    expect(response.configOptions?.find((option) => option.id === "model")?.currentValue).toBe("mock-large");

    const from = second.updates.length;
    expect(await second.prompt(sessionId, "scenario:echo\n加载后继续")).toEqual({ stopReason: "end_turn" });
    expect(messageText(second, sessionId, from)).toBe("加载后继续");
  });

  it("session/list lists the sessions, filtered by cwd", async () => {
    const list = (params: acp.ListSessionsRequest) =>
      editor.connection.agent.request(acp.methods.agent.session.list, params);
    const all = await list({});
    expect(all.sessions.map((s) => s.sessionId)).toEqual(expect.arrayContaining([...sessionIds]));
    const filtered = await list({ cwd: workspace });
    expect(filtered.sessions.map((s) => s.sessionId)).toEqual([sessionId]);
    expect(filtered.sessions[0]).toMatchObject({ cwd: resolved, title: "scenario:echo" });
  });

  it("wrote nothing but JSON-RPC to stdout, and the sessions exist in the service", async () => {
    const codes = await Promise.all(editors.map((e) => e.close()));
    expect(codes).toEqual(editors.map(() => 0));
    for (const e of editors) {
      const raw = e.stdout();
      expect(raw.length).toBeGreaterThan(0);
      const text = raw.toString("utf8");
      expect(Buffer.from(text, "utf8").equals(raw)).toBe(true);
      const messages = parseJsonRpcLines(text);
      expect(messages.every((m) => m.jsonrpc === "2.0")).toBe(true);
      // 每条消息都严格符合 ACP 的定义（别的客户端，比如 Go SDK，解码时没有 TS SDK 宽松）
      expect(await wireProblems(e.stdin(), text)).toEqual([]);
    }
    expect(sessionIds.size).toBe(2);
    for (const id of sessionIds) {
      const { session } = await api.client.getSession(id);
      expect(session).toMatchObject({ id, agent: "mock" });
    }
    const { sessions } = await api.client.listSessions({ agent: "mock" });
    expect(sessions.map((s) => s.id)).toEqual(expect.arrayContaining([...sessionIds]));
  });
});
