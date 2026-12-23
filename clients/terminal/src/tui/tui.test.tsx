import { Console } from "node:console";
import { EventEmitter } from "node:events";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "ink-testing-library";
import { ApiError } from "@snw/api-client";
import type { InputStream } from "../lib/io.js";
import { FakeWorkbench } from "../testing/fake.js";
import { editInScript, slowScript } from "../testing/scripts.js";
import { CaptureStream, stripAnsi, testIo, waitFor } from "../testing/streams.js";
import { App, type AppProps } from "./app.js";
import { tuiMain } from "./index.js";
import { resolveWorkspace } from "./new-session.js";
import { isWaiting, orderSessions, SessionList } from "./session-list.js";

const ENTER = "\r";
const ESC = "\u001b";
const UP = "\u001b[A";
const DOWN = "\u001b[B";
const RIGHT = "\u001b[C";
const LEFT = "\u001b[D";
const TAB = "\t";
const SHIFT_TAB = "\u001b[Z";
const WS = "/tmp/snw-test/ws";

afterEach(() => {
  cleanup();
});

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function renderTui(fake: FakeWorkbench, props: Partial<AppProps> = {}) {
  const view = render(
    <App
      client={fake.client}
      subscribe={fake.subscribe}
      cwd={WS}
      color={false}
      pollMs={40}
      size={{ columns: 100, rows: 30 }}
      {...props}
    />,
  );
  const frame = () => stripAnsi(view.lastFrame() ?? "");
  return {
    ...view,
    frame,
    /** 等画面出现某段文字。 */
    see: (text: string | RegExp) =>
      waitFor(() => (typeof text === "string" ? frame().includes(text) : text.test(frame())), 3000, `画面出现「${String(text)}」\n${frame()}`),
    /** 等画面上某段文字消失。 */
    gone: (text: string) => waitFor(() => !frame().includes(text), 3000, `画面上「${text}」消失\n${frame()}`),
    /** 逐个按键，每个键之后等界面处理完（单独的 Esc 要等 Ink 确认后面没有转义序列）。 */
    press: async (...keys: string[]) => {
      for (const key of keys) {
        view.stdin.write(key);
        await sleep(key === ESC ? 80 : 30);
      }
    },
  };
}

/** 新建一个 ask 档的 edit-in 会话，等它停在审批上。 */
async function sessionAwaitingApproval(fake: FakeWorkbench, title = "改 mock.txt"): Promise<string> {
  fake.script = editInScript;
  const created = await fake.client.createSession({ agent: "mock", workspace: WS, mode: "ask", prompt: "scenario:edit-in", title });
  await waitFor(() => fake.permissionsOf(created.session.id).some((p) => p.status === "pending"), 3000, "审批");
  return created.session.id;
}

describe("session list", () => {
  it("puts sessions that wait for approval first", async () => {
    const fake = new FakeWorkbench();
    fake.addSession({ title: "旧的待审批会话", status: "busy", pending_permissions: 1 });
    fake.addSession({ title: "普通会话一", status: "ready" });
    fake.addSession({ title: "关闭的会话", status: "closed" });
    fake.addSession({ title: "两个审批的会话", status: "busy", pending_permissions: 2 });
    fake.addSession({ title: "普通会话二", status: "ready" });
    const tui = renderTui(fake);
    await tui.see("普通会话二");
    const frame = tui.frame();
    expect(frame).toContain("sn-workbench · 会话（5）");
    expect(frame).toContain("⚠ 2 个会话等待审批");
    const order = ["两个审批的会话", "旧的待审批会话", "普通会话二", "关闭的会话", "普通会话一"].map((title) => frame.indexOf(title));
    expect(order.every((position) => position > 0)).toBe(true);
    expect(order).toEqual([...order].sort((a, b) => a - b));
    expect(frame).toMatch(/›\s+待审批×2\s+Mock\s+两个审批的会话/);
    expect(frame).toMatch(/\s待审批\s+Mock\s+旧的待审批会话/);
  });

  it("orders sessions and ignores closed ones when counting approvals", () => {
    const fake = new FakeWorkbench();
    const a = fake.addSession({ status: "ready" });
    const b = fake.addSession({ status: "busy", pending_permissions: 1 });
    const c = fake.addSession({ status: "closed", pending_permissions: 1 });
    expect(isWaiting(b)).toBe(true);
    expect(isWaiting(c)).toBe(false);
    expect(orderSessions([a, b, c]).map((s) => s.id)).toEqual([b.id, a.id, c.id]);
  });

  it("filters by status with s and by agent with a", async () => {
    const fake = new FakeWorkbench();
    fake.addSession({ title: "就绪的 mock", status: "ready" });
    fake.addSession({ title: "失败的 mock", status: "failed" });
    fake.addSession({ title: "就绪的 pi", status: "ready", agent: "pi" });
    const tui = renderTui(fake);
    await tui.see("就绪的 pi");
    expect(tui.frame()).toContain("状态：全部  ·  执行器：全部");

    await tui.press("s");
    await tui.see("状态：启动中");
    await tui.see("没有符合筛选条件的会话");
    await tui.press("s");
    await tui.see("状态：就绪");
    await tui.see("就绪的 mock");
    await tui.gone("失败的 mock");
    expect(tui.frame()).toContain("就绪的 pi");

    await tui.press("a");
    await tui.see("执行器：Mock");
    await tui.gone("就绪的 pi");
    expect(tui.frame()).toContain("就绪的 mock");
    expect(fake.callsOf("listSessions")).toContainEqual([{ status: "ready", agent: "mock", limit: 200 }]);

    await tui.press("a");
    await tui.see("执行器：Pi");
    await tui.see("就绪的 pi");
    await tui.gone("就绪的 mock");
  });

  it("moves with the arrow keys, opens with Enter and goes back with q", async () => {
    const fake = new FakeWorkbench();
    const older = fake.addSession({ title: "第一个会话", status: "ready" });
    fake.addSession({ title: "第二个会话", status: "ready" });
    const tui = renderTui(fake);
    await tui.see("第一个会话");
    expect(tui.frame()).toMatch(/›\s+就绪\s+Mock\s+第二个会话/);
    await tui.press(DOWN);
    await tui.see(/›\s+就绪\s+Mock\s+第一个会话/);
    await tui.press(ENTER);
    await tui.see(older.id);
    await tui.see("还没有轮次。按 / 发送指令。");
    await tui.press("q");
    await tui.see("sn-workbench · 会话");
    await tui.press(UP, ESC);
  });

  it("calls back for n, Enter and q", async () => {
    const fake = new FakeWorkbench();
    const session = fake.addSession({ title: "唯一的会话" });
    const onOpen = vi.fn();
    const onNew = vi.fn();
    const onQuit = vi.fn();
    const view = render(<SessionList client={fake.client} pollMs={40} rows={20} columns={80} onOpen={onOpen} onNew={onNew} onQuit={onQuit} />);
    await waitFor(() => stripAnsi(view.lastFrame() ?? "").includes("唯一的会话"));
    view.stdin.write("n");
    view.stdin.write(ENTER);
    view.stdin.write("q");
    await waitFor(() => onQuit.mock.calls.length === 1);
    expect(onNew).toHaveBeenCalledTimes(1);
    expect(onOpen).toHaveBeenCalledWith(session.id);
  });

  it("shows errors while listing", async () => {
    const fake = new FakeWorkbench();
    fake.failures.set("listSessions", new ApiError(0, "network_error", "连不上服务：ECONNREFUSED"));
    const tui = renderTui(fake);
    await tui.see("读取会话失败：连不上服务：ECONNREFUSED");
    fake.failures.delete("listSessions");
    await tui.see("还没有会话。按 n 新建。");
    await tui.gone("读取会话失败");
  });
});

describe("session detail and approvals", () => {
  it("opens a session waiting for approval and allows it with a", async () => {
    const fake = new FakeWorkbench();
    fake.addSession({ title: "别的会话", status: "ready" });
    const id = await sessionAwaitingApproval(fake);
    const tui = renderTui(fake);
    await tui.see(/›\s+待审批\s+Mock\s+改 mock\.txt/);
    await tui.press(ENTER);
    await tui.see("⚠ 需要审批：编辑 · Edit /tmp/snw-test/ws/mock.txt");
    const frame = tui.frame();
    expect(frame).toContain("位置：/tmp/snw-test/ws/mock.txt");
    expect(frame).toContain("1 Allow（允许一次）");
    expect(frame).toContain("2 Always allow（总是允许）");
    expect(frame).toContain("3 Reject（拒绝）");
    expect(frame).toContain("#1 › scenario:edit-in");
    expect(frame).toContain("⚠ 等待审批");
    expect(frame).toMatch(/剩余 \d+:\d\d/);

    await tui.press("a");
    await tui.see("edit-in: allowed (allow); wrote mock.txt");
    await tui.see("✓ 完成（end_turn）");
    await tui.gone("需要审批");
    expect(tui.frame()).toContain("审批 编辑 · Edit /tmp/snw-test/ws/mock.txt：已允许（用户）");
    expect(fake.callsOf("decidePermission")).toEqual([[id, expect.stringMatching(/^prm_/), "allow"]]);
  });

  it("rejects with d", async () => {
    const fake = new FakeWorkbench();
    const id = await sessionAwaitingApproval(fake);
    const tui = renderTui(fake, { initial: { name: "detail", id } });
    await tui.see("需要审批");
    await tui.press("d");
    await tui.see("edit-in: rejected (reject)");
    expect(fake.callsOf("decidePermission").map((args) => args[2])).toEqual(["reject"]);
  });

  it("picks an option with the number keys", async () => {
    const fake = new FakeWorkbench();
    const id = await sessionAwaitingApproval(fake);
    const tui = renderTui(fake, { initial: { name: "detail", id } });
    await tui.see("需要审批");
    await tui.press("9");
    expect(fake.callsOf("decidePermission")).toEqual([]);
    await tui.press("2");
    await tui.see("edit-in: allowed (allow-always)");
    expect(fake.callsOf("decidePermission").map((args) => args[2])).toEqual(["allow-always"]);
  });

  it("says so when the approval was already decided elsewhere", async () => {
    const fake = new FakeWorkbench();
    const id = await sessionAwaitingApproval(fake);
    fake.failures.set("decidePermission", new ApiError(409, "permission_not_pending", "审批已经有了结果"));
    const tui = renderTui(fake, { initial: { name: "detail", id } });
    await tui.see("需要审批");
    await tui.press("a");
    await tui.see("这个审批已经有了结果");
    await tui.gone("需要审批");
  });

  it("cancels the running turn with c", async () => {
    const fake = new FakeWorkbench();
    fake.script = slowScript;
    const created = await fake.client.createSession({ agent: "mock", workspace: WS, mode: "read-only", prompt: "scenario:slow" });
    const tui = renderTui(fake, { initial: { name: "detail", id: created.session.id } });
    await tui.see("tick 2");
    expect(tui.frame()).toContain("运行中");
    await tui.press("c");
    await tui.see("已取消 1 轮");
    const turnId = "turn" in created ? created.turn.id : "";
    expect(fake.callsOf("cancel")).toEqual([[created.session.id, undefined]]);
    expect(fake.turnOf(created.session.id, turnId).status).toBe("canceled");
    await tui.see(/tick \d+\n已取消\n/);
    await tui.press("c");
    await tui.see("没有运行中或排队中的轮次");
  });

  it("sends a follow-up with / and Enter", async () => {
    const fake = new FakeWorkbench();
    const created = await fake.client.createSession({ agent: "mock", workspace: WS, mode: "read-only", prompt: "第一个问题" });
    const tui = renderTui(fake, { initial: { name: "detail", id: created.session.id } });
    await tui.see("✓ 完成");
    await tui.press("/");
    await tui.see("追问：");
    await tui.press("第二个问题");
    await tui.see("追问：第二个问题");
    await tui.press(ENTER);
    await tui.see("#2 › 第二个问题");
    await tui.see(/#2 › 第二个问题\n第二个问题\n✓ 完成/);
    await tui.gone("追问：");
    expect(fake.callsOf("createTurn")).toEqual([[created.session.id, "第二个问题", undefined]]);
  });

  it("ignores approval keys while typing a follow-up, and Esc leaves the input", async () => {
    const fake = new FakeWorkbench();
    const id = await sessionAwaitingApproval(fake);
    const tui = renderTui(fake, { initial: { name: "detail", id } });
    await tui.see("需要审批");
    await tui.press("/", "a", "d", "1");
    await tui.see("追问：ad1");
    await tui.see("正在输入追问：按 Esc 结束输入后再审批");
    expect(fake.callsOf("decidePermission")).toEqual([]);
    await tui.press(ESC);
    await tui.gone("追问：");
    expect(fake.callsOf("createTurn")).toEqual([]);
    await tui.press("a");
    await tui.see("edit-in: allowed (allow)");
  });

  it("scrolls back through a long timeline", async () => {
    const fake = new FakeWorkbench();
    fake.script = (turn) => {
      turn.start();
      turn.echo(Array.from({ length: 60 }, (_, i) => `第 ${i} 行`).join("\n\n"), 400);
    };
    const created = await fake.client.createSession({ agent: "mock", workspace: WS, mode: "read-only", prompt: "长输出" });
    const tui = renderTui(fake, { initial: { name: "detail", id: created.session.id } });
    await tui.see("✓ 完成");
    expect(tui.frame()).toContain("第 59 行");
    expect(tui.frame()).not.toContain("#1 › 长输出");
    await tui.press("g");
    await tui.see("#1 › 长输出");
    expect(tui.frame()).not.toContain("第 59 行");
    expect(tui.frame()).toMatch(/已向上翻 \d+ 行，按 G 回到底部/);
    await tui.press("G");
    await tui.see("第 59 行");
    await tui.press(UP, UP);
    await tui.see("已向上翻 2 行");
  });
});

describe("new session form", () => {
  it("opens with n, creates a session from the prompt and shows it", async () => {
    const fake = new FakeWorkbench();
    const tui = renderTui(fake);
    await tui.see("还没有会话");
    await tui.press("n");
    await tui.see("新建会话");
    await tui.see("Mock（mock）");
    const frame = tui.frame();
    expect(frame).toContain(WS);
    expect(frame).toContain("只读");
    expect(frame).toMatch(/模型\s+默认/);
    expect(frame).toMatch(/›\s+指令/);
    await tui.press("你好，表单");
    await tui.press(ENTER);
    await tui.see("#1 › 你好，表单");
    await tui.see("✓ 完成");
    expect(fake.callsOf("createSession")).toEqual([[{ agent: "mock", workspace: WS, mode: "read-only", prompt: "你好，表单" }, undefined]]);
  });

  it("cycles the choices, keeps the tier across agents and warns about full access", async () => {
    const fake = new FakeWorkbench();
    const tui = renderTui(fake, { initial: { name: "new" } });
    await tui.see("Mock（mock）");
    // 指令 → 标题 → 权限档
    await tui.press(UP, SHIFT_TAB);
    await tui.press(RIGHT);
    await tui.see("工作区可写");
    await tui.press(LEFT, LEFT);
    await tui.see("⚠ 不做任何限制");
    await tui.press(" ", RIGHT);
    await tui.see("工作区可写");
    // 推理强度、模型
    await tui.press(UP, RIGHT, RIGHT);
    await tui.see("High");
    await tui.press(UP, RIGHT);
    await tui.see("Mock Small");
    // 执行器：换到不可用的 Pi
    await tui.press(UP, RIGHT);
    await tui.see("Pi（pi）");
    await tui.see("不可用：找不到命令 pi（安装：npm install -g pi）");
    await tui.see("还需要：选择一个可用的执行器");
    // 换回 Mock：模型和推理强度回到默认，权限档保留
    await tui.press(LEFT);
    await tui.see("Mock（mock）");
    await tui.gone("Mock Small");
    expect(tui.frame()).toContain("工作区可写");
    // 回到「指令」并提交
    await tui.press(TAB, DOWN, DOWN, DOWN, DOWN);
    await tui.press("x", ENTER);
    await waitFor(() => fake.callsOf("createSession").length === 1);
    expect(fake.callsOf("createSession")[0]![0]).toEqual({ agent: "mock", workspace: WS, mode: "workspace-write", prompt: "x" });
  });

  it("creates a session without a prompt, with a title and a relative workspace", async () => {
    const fake = new FakeWorkbench();
    const tui = renderTui(fake, { initial: { name: "new" } });
    await tui.see("Mock（mock）");
    await tui.press(UP, "只建会话", DOWN);
    await tui.see("在「指令」上按回车创建会话");
    // 工作区：回到第一行，追加子目录
    for (let i = 0; i < 6; i++) await tui.press(UP);
    await tui.press("/sub");
    await tui.see(`${WS}/sub`);
    for (let i = 0; i < 6; i++) await tui.press(DOWN);
    await tui.press(ENTER);
    await waitFor(() => fake.callsOf("createSession").length === 1);
    expect(fake.callsOf("createSession")[0]![0]).toEqual({ agent: "mock", workspace: `${WS}/sub`, mode: "read-only", title: "只建会话" });
    await tui.see("还没有轮次。按 / 发送指令。");
  });

  it("shows creation errors and goes back with Esc", async () => {
    const fake = new FakeWorkbench();
    fake.failures.set("createSession", new ApiError(400, "invalid_workspace", "工作区不存在"));
    const tui = renderTui(fake, { initial: { name: "new" } });
    await tui.see("Mock（mock）");
    await tui.press("x", ENTER);
    await tui.see("创建失败：invalid_workspace：工作区不存在");
    await tui.press(ESC);
    await tui.see("sn-workbench · 会话");
  });

  it("resolves workspaces relative to the start directory", () => {
    expect(resolveWorkspace("sub/dir", "/a/b")).toBe("/a/b/sub/dir");
    expect(resolveWorkspace(" /abs ", "/a/b")).toBe("/abs");
    expect(resolveWorkspace("..", "/a/b")).toBe("/a");
    expect(resolveWorkspace("~/x", "/a")).toMatch(/\/x$/);
  });
});

describe("tuiMain", () => {
  /** 和 ink-testing-library 一样的假终端输入。 */
  class TtyInput extends EventEmitter {
    isTTY = true;
    private data: string | null = null;
    write(data: string) {
      this.data = data;
      this.emit("readable");
      this.emit("data", data);
    }
    read() {
      const data = this.data;
      this.data = null;
      return data;
    }
    setEncoding() {}
    setRawMode() {}
    resume() {}
    pause() {}
    ref() {}
    unref() {}
  }

  it("renders on the alternate screen, and q exits with 0", async () => {
    const fake = new FakeWorkbench();
    fake.addSession({ title: "终端里的会话" });
    const io = testIo(fake);
    const stdin = new TtyInput();
    const stdout = Object.assign(new CaptureStream(true, true, 100), { rows: 24, on() {}, off() {}, once() {}, removeListener() {} });
    // Ink 会接管 console（界面外的输出写到界面上方），vitest 替换过的 console 没有 Console 构造函数
    const vitestConsole = console as { Console?: unknown };
    const original = vitestConsole.Console;
    vitestConsole.Console = Console;
    let code: number;
    try {
      const main = tuiMain(["--tcp"], { ...io, stdin: stdin as unknown as InputStream, stdout });
      await waitFor(() => stripAnsi(stdout.text).includes("终端里的会话"), 3000, "列表");
      expect(stdout.text).toContain("\u001b[?1049h");
      stdin.write("q");
      code = await main;
    } finally {
      vitestConsole.Console = original;
    }
    expect(code).toBe(0);
    expect(stdout.text).toContain("\u001b[?1049l");
    expect(fake.connects).toEqual([{ tcp: true }]);
    expect(fake.callsOf("health")).toHaveLength(1);
    expect(fake.closed).toBe(1);
  });
});
