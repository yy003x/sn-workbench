import { describe, expect, it } from "vitest";
import { ApiError, EVENT_TYPES, type Event } from "@snw/api-client";
import { NotRunningError } from "@snw/api-client/node";
import { FakeWorkbench, REJECT_ONCE } from "../testing/fake.js";
import { EDIT_TOOL, editInScript as editScript, slowScript } from "../testing/scripts.js";
import { stripAnsi, testIo, waitFor, type TestIo, type TestIoOptions } from "../testing/streams.js";
import { runMain } from "./index.js";

interface Run {
  code: number;
  io: TestIo;
  fake: FakeWorkbench;
}

function setup(options: TestIoOptions = {}): { fake: FakeWorkbench; io: TestIo } {
  const fake = new FakeWorkbench();
  return { fake, io: testIo(fake, options) };
}

async function run(argv: string[], options: TestIoOptions = {}, prepare?: (fake: FakeWorkbench) => void): Promise<Run> {
  const { fake, io } = setup(options);
  prepare?.(fake);
  const code = await runMain(argv, io);
  return { code, io, fake };
}

function jsonLines(text: string): Event[] {
  return text
    .split("\n")
    .filter((line) => line !== "")
    .map((line) => JSON.parse(line) as Event);
}

describe("run: success and output", () => {
  it("creates a session, streams the answer to stderr and prints the result to stdout (exit 0)", async () => {
    const { code, io, fake } = await run(["--agent", "mock", "--workspace", "proj", "你好，世界！这是一段回显。"]);
    expect(code).toBe(0);
    expect(io.stdout.text).toBe("你好，世界！这是一段回显。\n");
    expect(io.stderr.text).toContain("你好，世界！这是一段回显。");
    expect(io.stderr.text).toMatch(/会话 ses_\S+ · mock · 只读 · \/tmp\/snw-test\/ws\/proj/);
    expect(io.stderr.text).toContain("✓ 完成（end_turn） · 用量 输入 13 · 输出 13 tokens");
    expect(io.stderr.text).not.toContain("\u001b[");
    const session = fake.lastSession();
    expect(fake.callsOf("createSession")).toEqual([
      [{ agent: "mock", workspace: "/tmp/snw-test/ws/proj", prompt: "你好，世界！这是一段回显。", mode: "read-only" }, undefined],
    ]);
    const turnId = fake.callsOf("subscribe")[0]![1] as { turn: string };
    expect(fake.callsOf("subscribe")).toEqual([[session.id, { after: undefined, turn: turnId.turn }]]);
    expect(fake.closed).toBe(1);
    expect(io.signalHandlers).toBe(0);
  });

  it("passes model, effort and mode when creating the session", async () => {
    const { code, fake } = await run(["--agent", "mock", "--model", "mock-large", "--effort", "high", "--mode", "ask", "x"]);
    expect(code).toBe(0);
    expect(fake.callsOf("createSession")[0]![0]).toEqual({
      agent: "mock",
      workspace: "/tmp/snw-test/ws",
      prompt: "x",
      mode: "ask",
      model: "mock-large",
      effort: "high",
    });
  });

  it("writes one Event per stdout line with --json", async () => {
    const { code, io, fake } = await run(["--agent", "mock", "--json", "hello json"]);
    expect(code).toBe(0);
    const events = jsonLines(io.stdout.text);
    expect(events.length).toBeGreaterThan(3);
    const session = fake.lastSession();
    for (const event of events) {
      expect(typeof event.seq).toBe("number");
      expect(event.session_id).toBe(session.id);
      expect(EVENT_TYPES).toContain(event.type);
      expect(typeof event.created_at).toBe("string");
      expect(event).toHaveProperty("data");
    }
    expect(events.map((e) => e.seq)).toEqual([...events.map((e) => e.seq)].sort((a, b) => a - b));
    expect(events.at(-1)!.type).toBe("turn.finished");
    expect((events.at(-1)!.data as { result_text: string }).result_text).toBe("hello json");
    // stdout 只有事件；stderr 上没有过程
    expect(io.stdout.text.split("\n").filter(Boolean).every((line) => line.startsWith("{"))).toBe(true);
    expect(io.stderr.text).toBe("");
  });

  it("shows no progress with --no-stream and still prints the result", async () => {
    const { code, io } = await run(["--agent", "mock", "--no-stream", "quiet please"]);
    expect(code).toBe(0);
    expect(io.stdout.text).toBe("quiet please\n");
    expect(io.stderr.text).not.toContain("quiet please");
    expect(io.stderr.text).not.toContain("完成");
    expect(io.stderr.text).toMatch(/^会话 ses_/);
  });

  it("renders Markdown on stderr when stderr is a terminal, and keeps stdout plain", async () => {
    const answer = "# 标题\n\n这是 **粗体** 和 `代码`。\n\n- 一\n- 二\n";
    const { code, io } = await run(["--agent", "mock", "md"], { stderrTTY: true }, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.echo(answer, 5);
      };
    });
    expect(code).toBe(0);
    expect(io.stderr.text).toContain("\u001b[1m粗体\u001b[22m");
    expect(io.stderr.text).toContain("\u001b[33m代码\u001b[39m");
    expect(io.stderr.text).not.toContain("**粗体**");
    expect(stripAnsi(io.stderr.text)).toContain("* 一\n* 二");
    expect(io.stdout.text).toBe(answer);
  });

  it("writes plain text to stderr when it is not a terminal", async () => {
    const answer = "这是 **粗体** 和 `代码`。";
    const { io } = await run(["--agent", "mock", "md"], { stderrTTY: false }, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.echo(answer, 4);
      };
    });
    expect(io.stderr.text).toContain(answer);
    expect(io.stderr.text).not.toContain("\u001b[");
  });

  it("streams the answer straight to stdout when stdout is a terminal, without repeating it", async () => {
    const answer = "第一段 **重点**\n\n第二段";
    const { code, io } = await run(["--agent", "mock", "md"], { stdoutTTY: true, stderrTTY: true }, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.echo(answer, 3);
      };
    });
    expect(code).toBe(0);
    expect(stripAnsi(io.stdout.text)).toBe("第一段 重点\n\n第二段\n");
    expect(io.stdout.text).toContain("\u001b[1m重点\u001b[22m");
    expect(io.stderr.text).not.toContain("第一段");
    expect(io.stderr.text).toContain("✓ 完成");
  });

  it("shows thoughts, tool calls, the plan and policy decisions as progress", async () => {
    const { code, io } = await run(["--agent", "mock", "tools"], {}, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.thought("Let me ");
        turn.thought("think.");
        turn.tool("read-1", { title: "Read mock.txt", kind: "read", status: "in_progress" }, true);
        turn.tool("read-1", { status: "completed" });
        turn.update({
          sessionUpdate: "plan",
          entries: [
            { content: "Read", priority: "high", status: "completed" },
            { content: "Report", priority: "low", status: "pending" },
          ],
        });
        turn.policyDecision({ ...EDIT_TOOL, toolCallId: "edit-2" }, REJECT_ONCE.optionId);
        turn.text("done");
        turn.finish("succeeded", { stop_reason: "end_turn" });
      };
    });
    expect(code).toBe(0);
    const err = io.stderr.text;
    expect(err).toContain("思考：Let me think.\n");
    expect(err).toContain("→ 读取 Read mock.txt\n✓ Read mock.txt\n");
    expect(err).toContain("计划\n  [x] Read\n  [ ] Report\n");
    expect(err).toContain("审批 编辑 · Edit /tmp/snw-test/ws/mock.txt：已拒绝（策略）");
    expect(io.stdout.text).toBe("done\n");
  });
});

describe("run: failures (exit 1)", () => {
  it("exits 1 when the turn fails, with the error on stderr and nothing on stdout", async () => {
    const { code, io } = await run(["--agent", "mock", "scenario:crash"], {}, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.text("crash: exiting mid-turn");
        turn.finish("failed", { error: { code: "agent_crashed", message: "执行器退出（退出码 3）" } });
      };
    });
    expect(code).toBe(1);
    expect(io.stdout.text).toBe("");
    expect(io.stderr.text).toContain("✗ 失败：agent_crashed：执行器退出（退出码 3）");
  });

  it("exits 1 when the turn was interrupted by a service restart", async () => {
    const { code, io } = await run(["--agent", "mock", "x"], {}, (fake) => {
      fake.script = (turn) => {
        turn.start();
        turn.finish("interrupted");
      };
    });
    expect(code).toBe(1);
    expect(io.stderr.text).toContain("被中断");
  });

  it("exits 1 when the service is not reachable", async () => {
    const { code, io, fake } = await run(["--agent", "mock", "x"], {}, (f) => {
      f.connectError = new NotRunningError("/tmp/snw-test/data");
    });
    expect(code).toBe(1);
    expect(io.stderr.text).toContain("sn-workbench 服务没有运行");
    expect(fake.calls).toEqual([]);

    const network = await run(["--agent", "mock", "x"], {}, (f) => {
      f.failures.set("createSession", new ApiError(0, "network_error", "连不上服务：ECONNREFUSED"));
    });
    expect(network.code).toBe(1);
    expect(network.io.stderr.text).toContain("连不上服务：ECONNREFUSED");
  });

  it("exits 1 when the service rejects the request", async () => {
    const { code, io } = await run(["--agent", "nope", "x"]);
    expect(code).toBe(1);
    expect(io.stderr.text).toContain("创建会话失败：unknown_agent：没有执行器 nope");
  });

  it("falls back to the turn when the event stream fails", async () => {
    const { code, io } = await run(["--agent", "mock", "x"], {}, (fake) => {
      fake.subscribeError = new ApiError(404, "not_found", "gone");
      fake.script = (turn) => {
        turn.start();
        turn.echo("still done");
      };
    });
    expect(code).toBe(0);
    expect(io.stdout.text).toBe("still done\n");

    const broken = await run(["--agent", "mock", "x"], {}, (fake) => {
      fake.subscribeError = new ApiError(404, "not_found", "gone");
      fake.script = (turn) => turn.start();
    });
    expect(broken.code).toBe(1);
    expect(broken.io.stderr.text).toContain("事件流出错：not_found：gone");
  });

  it("cancels the turn and exits 1 when --timeout expires", async () => {
    const { code, io, fake } = await run(["--agent", "mock", "--timeout", "50ms", "scenario:slow"], {}, (f) => {
      f.script = slowScript;
    });
    expect(code).toBe(1);
    expect(io.stderr.text).toContain("超时：50ms 内这一轮没有结束");
    expect(fake.callsOf("cancel")).toHaveLength(1);
    const session = fake.lastSession();
    expect(fake.turnOf(session.id, fake.callsOf("cancel")[0]![1] as string).status).toBe("canceled");
  });
});

describe("run: approvals", () => {
  it("prints the pending approval and exits 3 when stdin is not a terminal", async () => {
    const { code, io, fake } = await run(["--agent", "mock", "--mode", "ask", "scenario:edit-in"], { stdinTTY: false }, (f) => {
      f.script = editScript;
    });
    expect(code).toBe(3);
    const err = io.stderr.text;
    expect(err).toContain("⚠ 需要审批，但标准输入不是终端，无法交互：编辑 · Edit /tmp/snw-test/ws/mock.txt");
    expect(err).toContain("位置：/tmp/snw-test/ws/mock.txt");
    expect(err).toContain("Allow（允许一次） [allow]");
    expect(err).toMatch(/审批 prm_\S+/);
    expect(io.stdout.text).toBe("");
    // 不替用户做决定，也不取消：这一轮继续等审批
    expect(fake.callsOf("decidePermission")).toEqual([]);
    expect(fake.callsOf("cancel")).toEqual([]);
    const session = fake.lastSession();
    expect(fake.permissionsOf(session.id).map((p) => p.status)).toEqual(["pending"]);
  });

  it("exits 3 with --json too, after writing the events so far", async () => {
    const { code, io } = await run(["--agent", "mock", "--mode", "ask", "--json", "scenario:edit-in"], {}, (f) => {
      f.script = editScript;
    });
    expect(code).toBe(3);
    expect(jsonLines(io.stdout.text).map((e) => e.type)).toContain("permission.requested");
    expect(io.stderr.text).toContain("需要审批，但标准输入不是终端");
  });

  it("does not stop for approvals that the policy already decided", async () => {
    const { code, io } = await run(["--agent", "mock", "scenario:edit-in"], { stdinTTY: false }, (f) => {
      f.script = (turn) => {
        turn.start();
        turn.policyDecision(EDIT_TOOL, REJECT_ONCE.optionId);
        turn.text("edit-in: rejected (reject)");
        turn.finish("succeeded", { stop_reason: "end_turn" });
      };
    });
    expect(code).toBe(0);
    expect(io.stdout.text).toBe("edit-in: rejected (reject)\n");
    expect(io.stderr.text).not.toContain("需要审批");
  });

  async function interactive(answers: string[], prepare?: (fake: FakeWorkbench) => void) {
    const { fake, io } = setup({ stdinTTY: true });
    fake.script = editScript;
    prepare?.(fake);
    const pending = runMain(["--agent", "mock", "--mode", "ask", "scenario:edit-in"], io);
    let asked = 0;
    for (const answer of answers) {
      await waitFor(() => io.stderr.text.split("允许吗？[y/n] ").length - 1 > asked, 3000, "审批提问");
      asked++;
      io.stdin.write(`${answer}\n`);
    }
    return { code: await pending, io, fake };
  }

  it("asks y/n on the terminal and allows with allow_once", async () => {
    const { code, io, fake } = await interactive(["y"]);
    expect(code).toBe(0);
    expect(io.stderr.text).toContain("⚠ 需要审批：编辑 · Edit /tmp/snw-test/ws/mock.txt");
    expect(io.stderr.text).toContain("已允许：Allow（允许一次）");
    const session = fake.lastSession();
    expect(fake.callsOf("decidePermission")).toEqual([[session.id, expect.stringMatching(/^prm_/), "allow"]]);
    expect(io.stdout.text).toBe("edit-in: allowed (allow); wrote mock.txt\n");
  });

  it("rejects with reject_once on n, after re-asking on an unclear answer", async () => {
    const { code, io, fake } = await interactive(["maybe", "n"]);
    expect(code).toBe(0);
    expect(io.stderr.text).toContain("请输入 y（允许）或 n（拒绝）");
    expect(fake.callsOf("decidePermission").map((args) => args[2])).toEqual(["reject"]);
    expect(io.stdout.text).toBe("edit-in: rejected (reject)\n");
  });

  it("stops asking when the approval is decided elsewhere", async () => {
    const { fake, io } = setup({ stdinTTY: true });
    fake.script = editScript;
    const pending = runMain(["--agent", "mock", "--mode", "ask", "scenario:edit-in"], io);
    await waitFor(() => io.stderr.text.includes("允许吗？"), 3000, "审批提问");
    const session = fake.lastSession();
    const [permission] = fake.permissionsOf(session.id);
    fake.resolvePermission(session.id, permission!.id, "allow", "user");
    expect(await pending).toBe(0);
    expect(io.stderr.text).toContain("：已允许（用户）");
    expect(fake.callsOf("decidePermission")).toEqual([]);
  });

  it("exits 3 when stdin ends while asking", async () => {
    const { fake, io } = setup({ stdinTTY: true });
    fake.script = editScript;
    const pending = runMain(["--agent", "mock", "--mode", "ask", "scenario:edit-in"], io);
    await waitFor(() => io.stderr.text.includes("允许吗？"), 3000, "审批提问");
    io.stdin.end();
    expect(await pending).toBe(3);
    expect(io.stderr.text).toContain("标准输入已经关闭，无法交互");
  });

  it("reports an approval that is no longer pending", async () => {
    const { code, io } = await interactive(["y"], (fake) => {
      fake.failures.set("decidePermission", new ApiError(409, "permission_not_pending", "审批已经有了结果"));
      fake.script = async (turn) => {
        const decision = turn.ask(EDIT_TOOL);
        turn.start();
        await new Promise((resolve) => setTimeout(resolve, 50));
        if (!turn.finished) {
          void decision;
          turn.finish("succeeded", { result_text: "ok" });
        }
      };
    });
    expect(io.stderr.text).toContain("这个审批已经有了结果");
    expect(code).toBe(0);
  });
});

describe("run: Ctrl-C (exit 130)", () => {
  it("cancels the turn before exiting with 130", async () => {
    const { fake, io } = setup();
    fake.script = slowScript;
    const pending = runMain(["--agent", "mock", "scenario:slow"], io);
    await waitFor(() => io.stderr.text.includes("tick 1"), 3000, "输出");
    io.signal("SIGINT");
    expect(await pending).toBe(130);
    const session = fake.lastSession();
    const [[sessionId, turnId]] = fake.callsOf("cancel") as [[string, string]];
    expect(sessionId).toBe(session.id);
    expect(fake.turnOf(session.id, turnId).status).toBe("canceled");
    expect(io.stderr.text).toContain("正在取消这一轮…（再按一次 Ctrl-C 立即退出）");
    expect(io.stderr.text).toContain("已取消这一轮");
    expect(io.stdout.text).toBe("");
    expect(io.signalHandlers).toBe(0);
  });

  it("exits immediately with 130 on a second Ctrl-C", async () => {
    const { fake, io } = setup();
    fake.script = slowScript;
    fake.client.cancel = () => new Promise(() => {});
    const pending = runMain(["--agent", "mock", "scenario:slow"], io);
    await waitFor(() => io.stderr.text.includes("tick 0"), 3000, "输出");
    io.signal("SIGINT");
    io.signal("SIGINT");
    expect(await pending).toBe(130);
    expect(io.stderr.text).toContain("立即退出");
  });

  it("cancels a turn that is still being created", async () => {
    const { fake, io } = setup();
    fake.script = slowScript;
    const create = fake.client.createSession;
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    fake.client.createSession = async (body, options) => {
      await gate;
      return create(body, options);
    };
    const pending = runMain(["--agent", "mock", "scenario:slow"], io);
    await waitFor(() => fake.calls.length === 0 && io.signalHandlers === 1, 3000, "开始创建");
    io.signal("SIGINT");
    release();
    expect(await pending).toBe(130);
    expect(fake.callsOf("cancel")).toHaveLength(1);
  });

  it("exits 130 while waiting for an approval answer", async () => {
    const { fake, io } = setup({ stdinTTY: true });
    fake.script = editScript;
    const pending = runMain(["--agent", "mock", "--mode", "ask", "scenario:edit-in"], io);
    await waitFor(() => io.stderr.text.includes("允许吗？"), 3000, "审批提问");
    io.signal("SIGINT");
    expect(await pending).toBe(130);
    expect(fake.callsOf("cancel")).toHaveLength(1);
    expect(fake.callsOf("decidePermission")).toEqual([]);
  });

  it("exits 130 when the turn is canceled from elsewhere", async () => {
    const { fake, io } = setup();
    fake.script = slowScript;
    const pending = runMain(["--agent", "mock", "scenario:slow"], io);
    await waitFor(() => io.stderr.text.includes("tick 0"), 3000, "输出");
    const session = fake.lastSession();
    await fake.client.cancel(session.id);
    expect(await pending).toBe(130);
    expect(io.stderr.text).toContain("这一轮已被取消");
  });
});

describe("run: follow-ups and transport", () => {
  it("follows up on an existing session with --session", async () => {
    const { fake, io } = setup();
    const first = await runMain(["--agent", "mock", "first"], io);
    expect(first).toBe(0);
    const session = fake.lastSession();
    const follow = testIo(fake);
    expect(await runMain(["--session", session.id, "second question"], follow)).toBe(0);
    expect(fake.callsOf("createSession")).toHaveLength(1);
    expect(fake.callsOf("createTurn")).toEqual([[session.id, "second question", undefined]]);
    expect(fake.callsOf("updateSession")).toEqual([]);
    expect(follow.stdout.text).toBe("second question\n");
    expect(follow.stderr.text).toContain(`会话 ${session.id}`);
    expect(follow.stderr.text).toContain("第 2 轮");
  });

  it("updates model, effort and mode before following up", async () => {
    const { fake, io } = setup();
    const session = fake.addSession({ status: "ready" });
    expect(await runMain(["--session", session.id, "--mode", "ask", "--model", "mock-large", "again"], io)).toBe(0);
    expect(fake.callsOf("updateSession")).toEqual([[session.id, { model: "mock-large", mode: "ask" }]]);
    expect(fake.sessionOf(session.id).mode).toBe("ask");
  });

  it("exits 1 when the follow-up is rejected", async () => {
    const { fake, io } = setup();
    const session = fake.addSession({ status: "closed" });
    expect(await runMain(["--session", session.id, "again"], io)).toBe(1);
    expect(io.stderr.text).toContain("追问失败：session_closed：会话已关闭");
    fake.failures.set("updateSession", new ApiError(409, "session_busy", "有轮次在运行"));
    const busy = testIo(fake);
    expect(await runMain(["--session", session.id, "--mode", "ask", "again"], busy)).toBe(1);
    expect(busy.stderr.text).toContain("修改会话失败：session_busy：有轮次在运行");
  });

  it("connects over TCP with --tcp and over the Unix socket by default", async () => {
    const tcp = await run(["--agent", "mock", "--tcp", "x"]);
    expect(tcp.code).toBe(0);
    expect(tcp.fake.connects).toEqual([{ tcp: true }]);
    const unix = await run(["--agent", "mock", "x"]);
    expect(unix.fake.connects).toEqual([{ tcp: false }]);
  });

  it("reads the prompt from stdin when it is piped", async () => {
    const { fake, io } = setup({ stdinTTY: false });
    io.stdin.end("来自管道的指令\n第二行");
    expect(await runMain(["--agent", "mock"], io)).toBe(0);
    expect((fake.callsOf("createSession")[0]![0] as { prompt: string }).prompt).toBe("来自管道的指令\n第二行");
  });

  it("exits 2 on usage errors and when there is no prompt at all", async () => {
    const usage = await run(["--mode", "ask", "x"]);
    expect(usage.code).toBe(2);
    expect(usage.io.stderr.text).toContain("缺少 --agent");
    expect(usage.fake.connects).toEqual([]);
    const missing = await run(["--agent", "mock"], { stdinTTY: true });
    expect(missing.code).toBe(2);
    expect(missing.io.stderr.text).toContain("缺少指令");
  });
});
