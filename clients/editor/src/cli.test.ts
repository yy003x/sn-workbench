import { PassThrough } from "node:stream";
import * as acp from "@agentclientprotocol/sdk";
import { describe, expect, it } from "vitest";
import { main, parseCliArgs, UsageError, USAGE, type CliIo, type ServiceConnection } from "./cli.js";
import { nodeToWebReadable, nodeToWebWritable } from "./stdio.js";
import { FakeService, parseJsonRpcLines } from "./test-support.js";

describe("parseCliArgs", () => {
  it("reads --agent and defaults --mode to ask", () => {
    expect(parseCliArgs(["--agent", "claude"])).toEqual({ agent: "claude", mode: "ask", verbose: false, help: false });
    expect(parseCliArgs(["--agent=codex", "--mode", "read-only", "--verbose"])).toEqual({
      agent: "codex",
      mode: "read-only",
      verbose: true,
      help: false,
    });
  });

  it("rejects missing agents, unknown tiers, unknown flags and positionals", () => {
    expect(() => parseCliArgs([])).toThrow(UsageError);
    expect(() => parseCliArgs(["--agent", " "])).toThrow("缺少 --agent");
    expect(() => parseCliArgs(["--agent", "x", "--mode", "plan"])).toThrow("未知的权限档 plan");
    expect(() => parseCliArgs(["--agent", "x", "--nope"])).toThrow("参数无效");
    expect(() => parseCliArgs(["--agent", "x", "extra"])).toThrow("参数无效");
  });

  it("allows --help without --agent", () => {
    expect(parseCliArgs(["-h"]).help).toBe(true);
  });
});

interface RunResult {
  code: number;
  stdout: string;
  stderr: string;
}

function io(overrides: Omit<Partial<CliIo>, "stdin"> = {}) {
  const stdin = new PassThrough();
  const stdout = new PassThrough();
  let out = "";
  stdout.on("data", (data: Buffer) => {
    out += data.toString("utf8");
  });
  let err = "";
  const value: CliIo = {
    stdin,
    stdout,
    stderr: {
      write: (text: string) => {
        err += text;
      },
    },
    env: {},
    connect: async () => {
      throw new Error("测试里没有服务");
    },
    ...overrides,
  };
  return { io: value, stdin, stdout, out: () => out, err: () => err };
}

async function run(argv: string[], overrides: Omit<Partial<CliIo>, "stdin"> = {}): Promise<RunResult> {
  const t = io(overrides);
  t.stdin.end();
  const code = await main(argv, t.io);
  return { code, stdout: t.out(), stderr: t.err() };
}

describe("main", () => {
  it("prints usage to stderr for --help and leaves stdout empty", async () => {
    const result = await run(["--help"]);
    expect(result).toEqual({ code: 0, stdout: "", stderr: USAGE });
  });

  it("exits 2 on bad arguments, with the reason and usage on stderr", async () => {
    const result = await run(["--mode", "ask"]);
    expect(result.code).toBe(2);
    expect(result.stdout).toBe("");
    expect(result.stderr).toContain("缺少 --agent");
    expect(result.stderr).toContain("用法：sn-workbench acp");
  });

  it("exits 1 when the service is not running", async () => {
    const result = await run(["--agent", "mock"], {
      connect: async () => {
        throw new Error("sn-workbench 服务没有运行（/tmp/x/endpoint.json 不存在）：先运行 sn-workbench start");
      },
    });
    expect(result).toEqual({
      code: 1,
      stdout: "",
      stderr: expect.stringContaining("连不上 sn-workbench 服务：sn-workbench 服务没有运行"),
    });
  });

  it("exits 1 when the service does not answer", async () => {
    let closed = false;
    const fake = new FakeService();
    const result = await run(["--agent", "mock"], {
      connect: async () => ({
        client: {
          ...fake.api,
          health: async () => {
            throw new Error("connect ECONNREFUSED");
          },
        },
        subscribe: fake.subscribe,
        close: async () => {
          closed = true;
        },
      }),
    });
    expect(result.code).toBe(1);
    expect(result.stdout).toBe("");
    expect(result.stderr).toContain("sn-workbench 服务没有响应：connect ECONNREFUSED");
    expect(closed).toBe(true);
  });

  it("serves ACP on stdio until the editor closes stdin, writing only JSON-RPC to stdout", async () => {
    const fake = new FakeService();
    let closed = false;
    let connectOptions: unknown;
    const service: ServiceConnection = {
      client: { ...fake.api, health: async () => ({ ok: true, version: "v1.2.3", uptime_s: 1 }) },
      subscribe: fake.subscribe,
      close: async () => {
        closed = true;
      },
    };
    const t = io({
      env: { SN_WORKBENCH_HOME: "/tmp/snw-data" },
      connect: async (options) => {
        connectOptions = options;
        return service;
      },
    });
    const exited = main(["--agent", "mock", "--mode", "workspace-write", "--verbose"], t.io);

    const updates: acp.SessionNotification[] = [];
    const client = acp
      .client({ name: "cli-test" })
      .onNotification(acp.methods.client.session.update, ({ params }) => {
        updates.push(params);
      })
      .connect(acp.ndJsonStream(nodeToWebWritable(t.stdin), nodeToWebReadable(t.stdout)));
    const init = await client.agent.request(acp.methods.agent.initialize, { protocolVersion: 1 });
    expect(init.agentInfo).toEqual({ name: "sn-workbench", title: "sn-workbench（mock）", version: "v1.2.3" });
    const { sessionId } = await client.agent.request(acp.methods.agent.session.new, {
      cwd: "/ws/cli",
      mcpServers: [{ name: "github", command: "gh-mcp", args: [], env: [] }],
    });
    expect(fake.callsOf("createSession")).toEqual([[{ agent: "mock", workspace: "/ws/cli", mode: "workspace-write" }]]);
    const response = await client.agent.request(acp.methods.agent.session.prompt, {
      sessionId,
      prompt: [{ type: "text", text: "你好" }],
    });
    expect(response).toEqual({ stopReason: "end_turn" });
    expect(updates.length).toBe(2);

    t.stdin.end();
    expect(await exited).toBe(0);
    client.close();
    expect(closed).toBe(true);
    expect(connectOptions).toEqual({ env: { SN_WORKBENCH_HOME: "/tmp/snw-data" } });

    const messages = parseJsonRpcLines(t.out());
    expect(messages.length).toBeGreaterThanOrEqual(5);
    expect(t.err()).toContain("忽略编辑器传来的 1 个 MCP 服务器（github）");
    expect(t.err()).toContain("调试：");
    expect(t.out()).not.toContain("sn-workbench acp：");
  });
});
