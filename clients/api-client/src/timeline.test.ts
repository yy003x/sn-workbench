import { describe, expect, it } from "vitest";
import {
  activeTurn,
  applyEvent,
  applyEvents,
  buildTimeline,
  emptyTimeline,
  MAX_STDERR_LINES,
  permissionToolCall,
  seedTimeline,
  turnMessageText,
  type Timeline,
  type TimelineItem,
} from "./timeline.js";
import type { Event, Permission, Session, Turn } from "./types.js";

const SESSION = "ses_test";
const TURN = "trn_1";

function factory() {
  let seq = 0;
  const ev = (type: string, data: unknown, turnId: string | null = TURN): Event => ({
    seq: ++seq,
    session_id: SESSION,
    turn_id: turnId,
    type,
    data,
    created_at: `2026-12-23T00:00:${String(seq % 60).padStart(2, "0")}.000Z`,
  });
  const update = (data: Record<string, unknown>, turnId: string | null = TURN) => ev("agent.update", data, turnId);
  const text = (sessionUpdate: string, value: string, extra: Record<string, unknown> = {}) =>
    update({ sessionUpdate, content: { type: "text", text: value }, ...extra });
  return { ev, update, text };
}

function permission(id: string, overrides: Partial<Permission> = {}): Permission {
  return {
    id,
    session_id: SESSION,
    turn_id: TURN,
    tool_call: { toolCallId: "edit-1", title: "Edit /ws/mock.txt", kind: "edit", locations: [{ path: "/ws/mock.txt" }] },
    options: [
      { optionId: "allow-once", name: "Allow once", kind: "allow_once" },
      { optionId: "reject-once", name: "Reject", kind: "reject_once" },
    ],
    status: "pending",
    decision_option_id: null,
    decided_by: null,
    created_at: "2026-12-23T00:00:00.000Z",
    expires_at: "2026-12-23T00:10:00.000Z",
    decided_at: null,
    ...overrides,
  };
}

function items(timeline: Timeline, turnId = TURN): TimelineItem[] {
  return timeline.turns.find((t) => t.id === turnId)?.items ?? [];
}

describe("timeline: agent.update", () => {
  it("concatenates consecutive message chunks of a turn", () => {
    const { ev, text } = factory();
    const t = buildTimeline([
      ev("turn.queued", { id: TURN, index: 1, prompt: "hello", status: "queued" }),
      ev("turn.started", {}),
      text("agent_message_chunk", "Hello, "),
      text("agent_message_chunk", "world"),
      text("agent_message_chunk", "!"),
    ]);
    expect(t.turns).toHaveLength(1);
    expect(t.turns[0]).toMatchObject({ id: TURN, index: 1, prompt: "hello", status: "running" });
    expect(items(t)).toEqual([{ kind: "message", key: "message-3", text: "Hello, world!", messageId: null }]);
    expect(turnMessageText(t.turns[0]!)).toBe("Hello, world!");
  });

  it("keeps thoughts, user chunks and messages as separate items in order", () => {
    const { text } = factory();
    const t = buildTimeline([
      text("user_message_chunk", "the prompt"),
      text("agent_thought_chunk", "Let me think "),
      text("agent_thought_chunk", "about this."),
      text("agent_message_chunk", "Here is "),
      text("agent_message_chunk", "my answer."),
      text("agent_thought_chunk", "More thinking"),
    ]);
    expect(items(t).map((i) => [i.kind, "text" in i ? i.text : null])).toEqual([
      ["user", "the prompt"],
      ["thought", "Let me think about this."],
      ["message", "Here is my answer."],
      ["thought", "More thinking"],
    ]);
  });

  it("starts a new message when messageId changes", () => {
    const { text } = factory();
    const t = buildTimeline([
      text("agent_message_chunk", "a", { messageId: "m1" }),
      text("agent_message_chunk", "b", { messageId: "m1" }),
      text("agent_message_chunk", "c", { messageId: "m2" }),
    ]);
    expect(items(t).map((i) => ("text" in i ? i.text : ""))).toEqual(["ab", "c"]);
  });

  it("does not merge chunks across turns", () => {
    const { ev, text } = factory();
    const t = buildTimeline([
      ev("turn.queued", { index: 1, prompt: "one" }, "trn_a"),
      ev("agent.update", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "A" } }, "trn_a"),
      ev("turn.finished", { status: "succeeded", stop_reason: "end_turn" }, "trn_a"),
      ev("turn.queued", { index: 2, prompt: "two" }, "trn_b"),
      ev("agent.update", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "B" } }, "trn_b"),
    ]);
    expect(t.turns.map((turn) => [turn.id, turn.items.map((i) => ("text" in i ? i.text : ""))])).toEqual([
      ["trn_a", ["A"]],
      ["trn_b", ["B"]],
    ]);
    void text;
  });

  it("renders non-text content blocks as short markdown", () => {
    const { update } = factory();
    const t = buildTimeline([
      update({ sessionUpdate: "agent_message_chunk", content: { type: "resource_link", uri: "file:///a.ts", name: "a.ts" } }),
      update({ sessionUpdate: "agent_message_chunk", content: { type: "image", mimeType: "image/png", data: "AAA" } }),
    ]);
    expect(items(t)).toEqual([
      { kind: "message", key: "message-1", text: "[a.ts](file:///a.ts)[图片 image/png]", messageId: null },
    ]);
  });

  it("merges tool_call_update into the tool call by toolCallId", () => {
    const { update, text } = factory();
    const t = buildTimeline([
      update({
        sessionUpdate: "tool_call",
        toolCallId: "tools-1",
        title: "Read mock.txt",
        kind: "read",
        status: "in_progress",
        locations: [{ path: "/ws/mock.txt" }],
        rawInput: { path: "/ws/mock.txt" },
      }),
      text("agent_message_chunk", "reading"),
      update({
        sessionUpdate: "tool_call_update",
        toolCallId: "tools-1",
        status: "completed",
        content: [{ type: "content", content: { type: "text", text: "mock file contents" } }],
        title: null,
      }),
    ]);
    const list = items(t);
    expect(list.map((i) => i.kind)).toEqual(["tool", "message"]);
    const tool = list[0]!;
    expect(tool.kind === "tool" && tool.tool).toEqual({
      toolCallId: "tools-1",
      title: "Read mock.txt",
      name: null,
      kind: "read",
      status: "completed",
      content: [{ type: "content", content: { type: "text", text: "mock file contents" } }],
      locations: [{ path: "/ws/mock.txt" }],
      rawInput: { path: "/ws/mock.txt" },
      rawOutput: undefined,
    });
  });

  it("creates a tool call from an update whose start was not seen", () => {
    const { update } = factory();
    const t = buildTimeline([update({ sessionUpdate: "tool_call_update", toolCallId: "x-1", status: "failed" })]);
    const tool = items(t)[0];
    expect(tool).toMatchObject({ kind: "tool", key: "tool-x-1", tool: { toolCallId: "x-1", title: "x-1", status: "failed" } });
  });

  it("keeps diff content of tool calls", () => {
    const { update } = factory();
    const diff = { type: "diff", path: "/ws/mock.txt", oldText: null, newText: "written\n" };
    const t = buildTimeline([
      update({ sessionUpdate: "tool_call", toolCallId: "e-1", title: "Edit", kind: "edit", status: "pending" }),
      update({ sessionUpdate: "tool_call_update", toolCallId: "e-1", status: "completed", content: [diff] }),
    ]);
    expect(items(t)[0]).toMatchObject({ tool: { status: "completed", content: [diff] } });
  });

  it("replaces the plan with the latest one, in place", () => {
    const { update, text } = factory();
    const t = buildTimeline([
      update({ sessionUpdate: "plan", entries: [{ content: "a", priority: "high", status: "in_progress" }] }),
      text("agent_message_chunk", "working"),
      update({
        sessionUpdate: "plan",
        entries: [
          { content: "a", priority: "high", status: "completed" },
          { content: "b", priority: "low", status: "pending" },
        ],
      }),
    ]);
    expect(items(t).map((i) => i.kind)).toEqual(["plan", "message"]);
    expect(items(t)[0]).toMatchObject({ kind: "plan", key: "plan-1", entries: [{ status: "completed" }, { content: "b" }] });
    expect(t.plan).toHaveLength(2);
  });

  it("tracks current_mode_update, usage_update, config options, commands and session info", () => {
    const { update } = factory();
    const t = buildTimeline([
      update({ sessionUpdate: "current_mode_update", currentModeId: "acceptEdits" }),
      update({ sessionUpdate: "usage_update", used: 1200, size: 200000, cost: { amount: 0.01, currency: "USD" } }),
      update({ sessionUpdate: "config_option_update", configOptions: [{ id: "model" }] }),
      update({ sessionUpdate: "available_commands_update", availableCommands: [{ name: "init" }] }),
      update({ sessionUpdate: "session_info_update", title: "New title" }),
    ]);
    expect(t.currentModeId).toBe("acceptEdits");
    expect(t.usage).toEqual({ used: 1200, size: 200000, cost: { amount: 0.01, currency: "USD" } });
    expect(t.configOptions).toEqual([{ id: "model" }]);
    expect(t.availableCommands).toEqual([{ name: "init" }]);
    expect(t.title).toBe("New title");
    expect(items(t)).toEqual([{ kind: "mode", key: "mode-1", modeId: "acceptEdits" }]);
  });

  it("tolerates unknown update types and malformed data", () => {
    const { ev, update } = factory();
    const t = buildTimeline([
      update({ sessionUpdate: "compaction_update", status: "started" }),
      ev("agent.update", "not an object"),
      ev("agent.update", { nothing: true }),
      ev("agent.update", { update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "wrapped" } } }),
      ev("something.new", { x: 1 }),
      update({ sessionUpdate: "tool_call_update" }),
    ]);
    expect(items(t).map((i) => i.kind)).toEqual(["update", "message"]);
    expect(items(t)[0]).toMatchObject({ updateType: "compaction_update", update: { status: "started" } });
    expect(t.lastSeq).toBe(6);
  });
});

describe("timeline: turns, permissions and service events", () => {
  it("follows the turn lifecycle", () => {
    const { ev } = factory();
    let t = buildTimeline([ev("turn.queued", { id: TURN, index: 1, prompt: "hi" })]);
    expect(t.turns[0]!.status).toBe("queued");
    expect(activeTurn(t)?.id).toBe(TURN);
    t = applyEvents(t, [
      ev("turn.started", { started_at: "2026-12-23T00:00:02.000Z" }),
      ev("turn.finished", {
        status: "failed",
        stop_reason: null,
        usage: { inputTokens: 3 },
        error: { code: "agent_crashed", message: "boom" },
      }),
    ]);
    expect(t.turns[0]).toMatchObject({
      status: "failed",
      startedAt: "2026-12-23T00:00:02.000Z",
      usage: { inputTokens: 3 },
      error: { code: "agent_crashed", message: "boom" },
    });
    expect(activeTurn(t)).toBeUndefined();
  });

  it("orders turns by index even when events arrive for a later turn first", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("turn.queued", { index: 2, prompt: "second" }, "trn_b"),
      ev("turn.queued", { index: 1, prompt: "first" }, "trn_a"),
    ]);
    expect(t.turns.map((turn) => turn.id)).toEqual(["trn_a", "trn_b"]);
  });

  it("shows a pending permission on permission.requested and removes it on permission.resolved", () => {
    const { ev } = factory();
    let t = buildTimeline([ev("turn.queued", { index: 1, prompt: "edit" }), ev("turn.started", {})]);
    t = applyEvent(t, ev("permission.requested", permission("prm_1")));
    expect(t.pending.map((p) => p.id)).toEqual(["prm_1"]);
    expect(t.turns[0]!.status).toBe("awaiting_approval");

    t = applyEvent(
      t,
      ev("permission.resolved", permission("prm_1", { status: "resolved", decision_option_id: "allow-once", decided_by: "user" })),
    );
    expect(t.pending).toEqual([]);
    expect(t.turns[0]!.status).toBe("running");
    expect(items(t)).toEqual([
      expect.objectContaining({ kind: "permission", key: "permission-prm_1", permission: expect.objectContaining({ decided_by: "user" }) }),
    ]);
  });

  it("accepts permission data wrapped in {permission}", () => {
    const { ev } = factory();
    const t = buildTimeline([ev("permission.requested", { permission: permission("prm_2") })]);
    expect(t.pending.map((p) => p.id)).toEqual(["prm_2"]);
  });

  it("records policy decisions that were never pending", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("permission.resolved", permission("prm_3", { status: "resolved", decision_option_id: "reject-once", decided_by: "policy" })),
    ]);
    expect(t.pending).toEqual([]);
    expect(items(t).map((i) => i.key)).toEqual(["permission-prm_3"]);
  });

  it("drops pending permissions of a turn that finished", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("turn.started", {}),
      ev("permission.requested", permission("prm_4")),
      ev("turn.finished", { status: "canceled", stop_reason: "cancelled" }),
    ]);
    expect(t.pending).toEqual([]);
    expect(t.turns[0]!.status).toBe("canceled");
  });

  it("collects stderr lines and error events", () => {
    const { ev } = factory();
    const many = Array.from({ length: MAX_STDERR_LINES + 5 }, (_, i) => `line ${i}`).join("\n");
    const t = buildTimeline([
      ev("agent.stderr", { line: "first" }),
      ev("agent.stderr", { text: "second\nthird\n" }),
      ev("agent.stderr", { line: many }),
      ev("error", { code: "agent_error", message: "something failed" }),
    ]);
    const limited = buildTimeline([ev("agent.stderr", { line: "after gap", dropped: 3 })]);
    expect(items(limited)[0]).toMatchObject({ lines: ["…（限速略去 3 行）", "after gap"] });
    const list = items(t);
    expect(list.map((i) => i.kind)).toEqual(["stderr", "error"]);
    const stderr = list[0]!;
    expect(stderr.kind === "stderr" && stderr.lines.length).toBe(MAX_STDERR_LINES);
    expect(stderr.kind === "stderr" && stderr.lines.at(-1)).toBe(`line ${MAX_STDERR_LINES + 4}`);
    expect(list[1]).toEqual({ kind: "error", key: "error-4", code: "agent_error", message: "something failed" });
  });

  it("puts events without a turn into the latest turn, or a session turn when there is none", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("agent.stderr", { line: "starting" }, null),
      ev("turn.queued", { index: 1, prompt: "p" }),
      ev("error", { code: "x", message: "late" }, null),
    ]);
    expect(t.turns.map((turn) => [turn.id, turn.items.map((i) => i.kind)])).toEqual([
      ["", ["stderr"]],
      [TURN, ["error"]],
    ]);
  });

  it("tracks session status and errors", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("session.created", { id: SESSION, status: "starting", title: "demo" }, null),
      ev("session.status", { status: "failed", last_error: { code: "config_rejected", message: "bad model" } }, null),
    ]);
    expect(t).toMatchObject({
      sessionStatus: "failed",
      lastError: { code: "config_rejected", message: "bad model" },
      title: "demo",
    });
    const recovered = applyEvent(t, ev("session.status", { status: "ready", last_error: null }, null));
    expect(recovered.lastError).toBeNull();
  });
});

describe("timeline: replay and immutability", () => {
  it("ignores events that were already applied", () => {
    const { text } = factory();
    const events = [text("agent_message_chunk", "a"), text("agent_message_chunk", "b")];
    const once = buildTimeline(events);
    const twice = applyEvents(once, events);
    expect(twice).toBe(once);
    expect(turnMessageText(twice.turns[0]!)).toBe("ab");
  });

  it("does not mutate the previous timeline and keeps untouched turns by reference", () => {
    const { ev, text } = factory();
    const before = buildTimeline([
      ev("turn.queued", { index: 1, prompt: "one" }, "trn_a"),
      ev("turn.queued", { index: 2, prompt: "two" }, "trn_b"),
      ev("agent.update", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "x" } }, "trn_b"),
    ]);
    const snapshot = JSON.stringify(before);
    const after = applyEvent(before, ev("agent.update", { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "y" } }, "trn_b"));
    expect(JSON.stringify(before)).toBe(snapshot);
    expect(after.turns[0]).toBe(before.turns[0]);
    expect(after.turns[1]).not.toBe(before.turns[1]);
    expect(turnMessageText(after.turns[1]!)).toBe("xy");
    void text;
  });

  it("seeds turns from the session detail and never moves a finished turn backwards", () => {
    const turn: Turn = {
      id: TURN,
      session_id: SESSION,
      index: 1,
      prompt: "seeded prompt",
      status: "interrupted",
      stop_reason: null,
      result_text: "partial",
      error: null,
      usage: null,
      created_at: "2026-12-23T00:00:00.000Z",
      started_at: "2026-12-23T00:00:01.000Z",
      finished_at: null,
    };
    const seed = seedTimeline({ turns: [turn], pending_permissions: [] });
    expect(seed.turns[0]).toMatchObject({ prompt: "seeded prompt", status: "interrupted", resultText: "partial" });
    const { ev, text } = factory();
    const t = applyEvents(seed, [
      ev("turn.queued", { index: 1 }),
      ev("turn.started", {}),
      text("agent_message_chunk", "partial"),
      ev("permission.requested", permission("prm_9")),
    ]);
    expect(t.turns[0]).toMatchObject({ prompt: "seeded prompt", status: "interrupted" });
    expect(t.pending).toEqual([]);
  });

  it("starts empty", () => {
    expect(emptyTimeline()).toMatchObject({ lastSeq: 0, turns: [], pending: [], plan: null });
  });

  it("normalizes the tool call of a permission", () => {
    expect(permissionToolCall(permission("prm_5"))).toMatchObject({
      toolCallId: "edit-1",
      title: "Edit /ws/mock.txt",
      kind: "edit",
      locations: [{ path: "/ws/mock.txt" }],
    });
  });
});

describe("timeline: the service's event data shapes", () => {
  function session(overrides: Partial<Session> = {}): Session {
    return {
      id: SESSION,
      agent: "mock",
      workspace: "/ws",
      mode: "ask",
      model: null,
      effort: null,
      title: "edit it",
      status: "busy",
      acp_session_id: "acp-1",
      last_error: null,
      created_at: "2026-12-23T00:00:00.000Z",
      updated_at: "2026-12-23T00:00:00.000Z",
      closed_at: null,
      turn_count: 1,
      pending_permissions: 0,
      ...overrides,
    };
  }
  function turn(overrides: Partial<Turn> = {}): Turn {
    return {
      id: TURN,
      session_id: SESSION,
      index: 1,
      prompt: "scenario:edit-in",
      status: "queued",
      stop_reason: null,
      result_text: null,
      error: null,
      usage: null,
      created_at: "2026-12-23T00:00:00.000Z",
      started_at: null,
      finished_at: null,
      ...overrides,
    };
  }

  it("follows a turn whose events carry bare Session, Turn and Permission objects", () => {
    const { ev, text } = factory();
    const policy = permission("prm_p", { expires_at: null });
    const t = buildTimeline([
      ev("session.created", session({ status: "starting" }), null),
      ev("turn.queued", turn()),
      ev("session.status", session({ status: "busy" }), null),
      ev("turn.started", turn({ status: "running", started_at: "2026-12-23T00:00:01.000Z" })),
      // 策略直接决定的审批：先发 requested（pending），紧接着发 resolved
      ev("permission.requested", policy),
      ev("permission.resolved", { ...policy, status: "resolved", decided_by: "policy", decision_option_id: "allow-once" }),
      text("agent_message_chunk", "edit-in: allowed"),
      ev(
        "turn.finished",
        turn({
          status: "succeeded",
          stop_reason: "end_turn",
          result_text: "edit-in: allowed",
          started_at: "2026-12-23T00:00:01.000Z",
          finished_at: "2026-12-23T00:00:02.000Z",
        }),
      ),
      ev("session.status", session({ status: "ready" }), null),
    ]);
    expect(t.pending).toEqual([]);
    expect(t.sessionStatus).toBe("ready");
    expect(t.title).toBe("edit it");
    expect(t.turns).toHaveLength(1);
    expect(t.turns[0]).toMatchObject({
      id: TURN,
      index: 1,
      prompt: "scenario:edit-in",
      status: "succeeded",
      stopReason: "end_turn",
      resultText: "edit-in: allowed",
      startedAt: "2026-12-23T00:00:01.000Z",
      finishedAt: "2026-12-23T00:00:02.000Z",
      error: null,
    });
    expect(items(t).map((i) => i.kind)).toEqual(["permission", "message"]);
    const record = items(t)[0]!;
    expect(record.kind === "permission" && record.permission.decided_by).toBe("policy");
  });

  it("still accepts data wrapped in {session} and {turn}", () => {
    const { ev } = factory();
    const t = buildTimeline([
      ev("turn.queued", { turn: turn() }),
      ev("turn.finished", { turn: turn({ status: "failed", error: { code: "agent_crashed", message: "exit 3" } }) }),
      ev("session.status", { session: session({ status: "failed", last_error: { code: "agent_crashed", message: "exit 3" } }) }, null),
    ]);
    expect(t.turns[0]).toMatchObject({ status: "failed", error: { code: "agent_crashed", message: "exit 3" } });
    expect(t).toMatchObject({ sessionStatus: "failed", lastError: { code: "agent_crashed", message: "exit 3" } });
  });
});
