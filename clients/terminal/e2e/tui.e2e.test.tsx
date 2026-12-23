/**
 * TUI 的端到端测试（执行计划 §12「终端」）：界面在测试进程里用 ink-testing-library 渲染，
 * 连接的是真实的测试服务和 mock 执行器。需要先 make build。
 */
import { readFile } from "node:fs/promises";
import path from "node:path";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { cleanup, render } from "ink-testing-library";
import { connect, type Connection } from "@snw/api-client/node";
import type { TestServer } from "@snw/api-client/testing";
import { stripAnsi, waitFor } from "../src/testing/streams.js";
import { App } from "../src/tui/app.js";
import { startServer } from "./helpers.js";

let server: TestServer;
let connection: Connection;

beforeAll(async () => {
  server = await startServer();
  connection = await connect({ dataDir: server.dataDir });
});

afterEach(() => {
  cleanup();
});

afterAll(async () => {
  await connection?.close();
  await server?.stop();
});

function renderTui(cwd: string) {
  const view = render(
    <App
      client={connection.client}
      subscribe={connection.subscribe}
      cwd={cwd}
      color={false}
      pollMs={200}
      size={{ columns: 100, rows: 30 }}
    />,
  );
  const frame = () => stripAnsi(view.lastFrame() ?? "");
  return {
    ...view,
    frame,
    see: (text: string | RegExp, timeoutMs = 20_000) =>
      waitFor(() => (typeof text === "string" ? frame().includes(text) : text.test(frame())), timeoutMs, `画面出现「${String(text)}」\n${frame()}`),
    press: async (key: string) => {
      view.stdin.write(key);
      await new Promise((resolve) => setTimeout(resolve, 50));
    },
  };
}

describe("sn-workbench tui", () => {
  it("lists sessions with the one waiting for approval first, and approves an edit-in", async () => {
    const ws = await server.makeWorkspace();
    const other = await connection.client.createSession(
      { agent: "mock", workspace: ws, mode: "read-only", prompt: "scenario:echo\n别的会话", title: "别的会话" },
      { wait: "1" },
    );
    const created = await connection.client.createSession({
      agent: "mock",
      workspace: ws,
      mode: "ask",
      prompt: "scenario:edit-in",
      title: "e2e 审批",
    });
    const sessionId = created.session.id;
    await waitFor(
      async () => (await connection.client.getSession(sessionId)).pending_permissions.length > 0,
      20_000,
      "审批",
    );
    // 让「别的会话」更新得更晚：列表仍要把等审批的会话排在最前
    await connection.client.updateSession(other.session.id, { title: "别的会话（更新过）" });

    const tui = renderTui(ws);
    await tui.see("别的会话（更新过）");
    expect(tui.frame()).toMatch(/›\s+待审批\s+Mock\s+e2e 审批/);
    expect(tui.frame().indexOf("e2e 审批")).toBeLessThan(tui.frame().indexOf("别的会话（更新过）"));
    expect(tui.frame()).toContain("⚠ 1 个会话等待审批");

    await tui.press("\r");
    await tui.see(`⚠ 需要审批：编辑`);
    expect(tui.frame()).toContain(path.join(ws, "mock.txt"));
    await tui.press("a");
    await tui.see("✓ 完成");
    expect(tui.frame()).toContain("已允许（用户）");

    expect(await readFile(path.join(ws, "mock.txt"), "utf8")).toBe("written by snw-mock-agent\n");
    const detail = await connection.client.getSession(sessionId);
    expect(detail.pending_permissions).toEqual([]);
    expect(detail.turns.map((turn) => turn.status)).toEqual(["succeeded"]);
  });
});
