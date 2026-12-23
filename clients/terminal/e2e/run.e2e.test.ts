/**
 * run 的端到端测试（执行计划 §12「终端」）：通过 bin/sn-workbench 运行，服务和 mock 执行器都是真的。
 * 需要先 make build。
 */
import { readFile } from "node:fs/promises";
import path from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { EVENT_TYPES, FINISHED_TURN_STATUSES, type Event } from "@snw/api-client";
import { connect, type Connection } from "@snw/api-client/node";
import type { TestServer } from "@snw/api-client/testing";
import { describeRun, runCli, sessionIdOf, startServer } from "./helpers.js";

let server: TestServer;
let connection: Connection;

beforeAll(async () => {
  server = await startServer({ tcp: true });
  connection = await connect({ dataDir: server.dataDir });
});

afterAll(async () => {
  await connection?.close();
  await server?.stop();
});

describe("sn-workbench run", () => {
  it("echo: prints the answer to stdout and exits 0", async () => {
    const ws = await server.makeWorkspace();
    const result = await runCli(server, ["--agent", "mock", "--workspace", ws, "scenario:echo\n你好，端到端测试 hello e2e"]);
    expect(result.code, describeRun(result)).toBe(0);
    expect(result.stdout).toBe("你好，端到端测试 hello e2e\n");
    expect(result.stderr).toContain(`会话 `);
    expect(result.stderr).toContain(`· mock · 只读 · ${ws}`);
    expect(result.stderr).toContain("✓ 完成（end_turn）");
  });

  it("crash: the executor exits mid-turn and run exits 1", async () => {
    const ws = await server.makeWorkspace();
    const result = await runCli(server, ["--agent", "mock", "--workspace", ws, "scenario:crash"]);
    expect(result.code, describeRun(result)).toBe(1);
    expect(result.stdout).toBe("");
    expect(result.stderr).toContain("✗ 失败：agent_crashed");
  });

  it("ask + edit-in with stdin that is not a terminal: prints the approval and exits 3", async () => {
    const ws = await server.makeWorkspace();
    const result = await runCli(server, ["--agent", "mock", "--workspace", ws, "--mode", "ask", "scenario:edit-in"]);
    expect(result.code, describeRun(result)).toBe(3);
    expect(result.stdout).toBe("");
    expect(result.stderr).toContain("⚠ 需要审批，但标准输入不是终端，无法交互");
    expect(result.stderr).toContain(path.join(ws, "mock.txt"));
    const permissionId = /审批 (\S+)\n/.exec(result.stderr)?.[1];
    expect(permissionId, result.stderr).toBeTruthy();

    // run 没有替用户做决定：这一轮仍在等审批，文件没有写
    const sessionId = sessionIdOf(result.stderr);
    const detail = await connection.client.getSession(sessionId);
    expect(detail.pending_permissions.map((p) => p.id)).toEqual([permissionId]);
    await expect(readFile(path.join(ws, "mock.txt"), "utf8")).rejects.toThrow();
    await connection.client.cancel(sessionId);
  });

  it("slow + SIGINT: cancels the turn, then exits 130", async () => {
    const ws = await server.makeWorkspace();
    const result = await runCli(server, ["--agent", "mock", "--workspace", ws, "scenario:slow 30000"], {
      signal: { when: "tick 2", name: "SIGINT" },
    });
    expect(result.code, describeRun(result)).toBe(130);
    expect(result.stdout).toBe("");
    expect(result.stderr).toContain("正在取消这一轮");
    expect(result.stderr).toContain("已取消这一轮");
    const detail = await connection.client.getSession(sessionIdOf(result.stderr));
    expect(detail.turns.map((turn) => turn.status)).toEqual(["canceled"]);
  });

  it("--json: every stdout line is a valid Event", async () => {
    const ws = await server.makeWorkspace();
    const result = await runCli(server, ["--agent", "mock", "--workspace", ws, "--json", "scenario:tools"]);
    expect(result.code, describeRun(result)).toBe(0);
    const lines = result.stdout.split("\n");
    expect(lines.pop()).toBe("");
    expect(lines.length).toBeGreaterThan(2);
    const events = lines.map((line) => JSON.parse(line) as Event);
    const sessionId = events[0]!.session_id;
    let lastSeq = 0;
    for (const event of events) {
      expect(Object.keys(event).sort()).toEqual(["created_at", "data", "seq", "session_id", "turn_id", "type"]);
      expect(Number.isInteger(event.seq) && event.seq > lastSeq).toBe(true);
      lastSeq = event.seq;
      expect(event.session_id).toBe(sessionId);
      expect(typeof event.turn_id).toBe("string");
      expect(EVENT_TYPES).toContain(event.type);
      expect(Number.isNaN(Date.parse(event.created_at))).toBe(false);
    }
    const finished = events.at(-1)!;
    expect(finished.type).toBe("turn.finished");
    expect(FINISHED_TURN_STATUSES.has((finished.data as { status: string }).status)).toBe(true);
    expect(events.some((event) => event.type === "agent.update")).toBe(true);
    // 和服务里记录的这一轮的事件一一对应（按 seq 和类型比较，不比较 data 的细节）
    const page = await connection.client.listEvents(sessionId, { after: 0, limit: 1000, turn: finished.turn_id! });
    const brief = (list: readonly Event[]) => list.map((event) => `${event.seq}:${event.type}:${event.turn_id}`);
    expect(brief(events)).toEqual(brief(page.events));
  });

  it("--session follows up on the same session, and --tcp connects over TCP", async () => {
    const ws = await server.makeWorkspace();
    const first = await runCli(server, ["--agent", "mock", "--workspace", ws, "scenario:echo\n第一轮"]);
    expect(first.code, describeRun(first)).toBe(0);
    const sessionId = sessionIdOf(first.stderr);
    const second = await runCli(server, ["--session", sessionId, "--tcp", "scenario:echo\n第二轮"]);
    expect(second.code, describeRun(second)).toBe(0);
    expect(second.stdout).toBe("第二轮\n");
    expect(second.stderr).toContain(`会话 ${sessionId}`);
    expect(second.stderr).toContain("第 2 轮");
    const detail = await connection.client.getSession(sessionId);
    expect(detail.turns.map((turn) => turn.status)).toEqual(["succeeded", "succeeded"]);
  });

  it("reads the prompt from stdin and stops at --timeout", async () => {
    const ws = await server.makeWorkspace();
    const piped = await runCli(server, ["--agent", "mock", "--workspace", ws], { input: "scenario:echo\n来自管道" });
    expect(piped.code, describeRun(piped)).toBe(0);
    expect(piped.stdout).toBe("来自管道\n");

    const slow = await runCli(server, ["--agent", "mock", "--workspace", ws, "--timeout", "1s", "scenario:slow 30000"]);
    expect(slow.code, describeRun(slow)).toBe(1);
    expect(slow.stderr).toContain("超时：1s 内这一轮没有结束");
    const detail = await connection.client.getSession(sessionIdOf(slow.stderr));
    expect(detail.turns.at(-1)!.status).toBe("canceled");
  });

  it("usage errors exit 2 without touching the service", async () => {
    const result = await runCli(server, ["--mode", "bogus", "x"]);
    expect(result.code, describeRun(result)).toBe(2);
    expect(result.stderr).toContain("sn-workbench run：");
  });
});
