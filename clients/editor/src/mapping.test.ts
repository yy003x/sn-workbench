import * as acp from "@agentclientprotocol/sdk";
import { ApiError, type Event, type Permission, type Session, type Turn } from "@snw/api-client";
import { describe, expect, it } from "vitest";
import {
  configOptions,
  exposedOptions,
  forwardable,
  permissionOptions,
  promptText,
  replayUpdate,
  sessionInfo,
  sessionModes,
  titleFrom,
  toolCallOf,
  toRequestError,
  turnOutcome,
} from "./mapping.js";
import { mockAgent, NOW, PERMISSION_OPTIONS } from "./test-support.js";

function session(overrides: Partial<Session> = {}): Session {
  return {
    id: "ses_1",
    agent: "mock",
    workspace: "/ws/a",
    mode: "ask",
    model: null,
    effort: null,
    title: null,
    status: "ready",
    acp_session_id: null,
    last_error: null,
    created_at: NOW,
    updated_at: NOW,
    closed_at: null,
    turn_count: 0,
    pending_permissions: 0,
    ...overrides,
  };
}

function turn(overrides: Partial<Turn> = {}): Turn {
  return {
    id: "trn_1",
    session_id: "ses_1",
    index: 1,
    prompt: "hi",
    status: "succeeded",
    stop_reason: "end_turn",
    result_text: "",
    error: null,
    usage: null,
    created_at: NOW,
    started_at: NOW,
    finished_at: NOW,
    ...overrides,
  };
}

function event(type: string, data: unknown): Event {
  return { seq: 1, session_id: "ses_1", turn_id: "trn_1", type, data, created_at: NOW };
}

describe("sessionModes", () => {
  it("offers the agent's tiers from strict to permissive with Chinese names", () => {
    const modes = sessionModes(mockAgent({ modes: ["ask", "full-access", "read-only"] }), "ask");
    expect(modes.currentModeId).toBe("ask");
    expect(modes.availableModes.map((m) => [m.id, m.name])).toEqual([
      ["read-only", "只读"],
      ["ask", "逐项审批"],
      ["full-access", "完全访问"],
    ]);
  });

  it("always includes the current tier, even without agent info", () => {
    expect(sessionModes(undefined, "workspace-write").availableModes.map((m) => m.id)).toEqual(["workspace-write"]);
    expect(sessionModes(mockAgent({ modes: ["ask"] }), "custom").availableModes).toEqual([
      { id: "ask", name: "逐项审批", description: expect.any(String) },
      { id: "custom", name: "custom", description: null },
    ]);
  });
});

describe("configOptions", () => {
  it("exposes only the first model and the first thought_level option, like the service", () => {
    const agent = mockAgent();
    agent.config_options.push({ ...agent.config_options[0]!, id: "model2" });
    expect(exposedOptions(agent).map((e) => [e.option.id, e.field])).toEqual([
      ["model", "model"],
      ["thought_level", "effort"],
    ]);
    expect(exposedOptions(undefined)).toEqual([]);
  });

  it("skips a category whose first option is not a select with values", () => {
    const agent = mockAgent();
    agent.config_options.unshift({
      id: "fast",
      name: "Fast",
      category: "model",
      type: "boolean",
      current_value: "false",
      options: [],
    });
    expect(exposedOptions(agent).map((e) => e.option.id)).toEqual(["thought_level"]);
  });

  it("takes the current value from the session, then the probed default", () => {
    const options = configOptions(mockAgent(), session({ effort: "high" }));
    expect(options.map((o) => [o.id, o.currentValue])).toEqual([
      ["model", "mock-small"],
      ["thought_level", "high"],
    ]);
    const noDefault = mockAgent();
    noDefault.config_options[0]!.current_value = null;
    expect(configOptions(noDefault, session())[0]?.currentValue).toBe("mock-small");
  });
});

describe("promptText", () => {
  it("joins text, links resources and embeds resource text", () => {
    const blocks: acp.ContentBlock[] = [
      { type: "text", text: "a " },
      { type: "resource_link", uri: "file:///x.ts", name: "x.ts", title: "X" },
      { type: "resource_link", uri: "file:///y.ts", name: "" },
      { type: "resource", resource: { uri: "file:///z.ts", text: "z" } },
      { type: "resource", resource: { uri: "file:///b.bin", blob: "AA==" } },
      { type: "audio", data: "AA==", mimeType: "audio/wav" },
    ];
    expect(promptText(blocks)).toEqual({
      text: 'a [X](file:///x.ts)<file:///y.ts>\n<context ref="file:///z.ts">\nz\n</context>\n<file:///b.bin>',
      skipped: ["audio"],
    });
    expect(promptText([])).toEqual({ text: "", skipped: [] });
  });
});

describe("titleFrom", () => {
  it("uses the first non-empty line, at most 80 characters", () => {
    expect(titleFrom("\n\n  第一行  \n第二行")).toBe("第一行");
    expect(titleFrom("  \n ")).toBe("");
    const long = "字".repeat(81);
    expect(titleFrom(long)).toBe(`${"字".repeat(80)}…`);
    expect(titleFrom("字".repeat(80))).toBe("字".repeat(80));
  });
});

describe("turnOutcome", () => {
  it("maps final turn states to stop reasons or errors", () => {
    expect(turnOutcome(turn(), false)).toBe("end_turn");
    expect(turnOutcome(turn({ stop_reason: "max_turn_requests" }), false)).toBe("max_turn_requests");
    expect(turnOutcome(turn({ stop_reason: null }), false)).toBe("end_turn");
    expect(turnOutcome(turn({ stop_reason: "something_new" }), false)).toBe("end_turn");
    expect(turnOutcome(turn({ status: "canceled", stop_reason: "cancelled" }), false)).toBe("cancelled");
    expect(turnOutcome(turn({ status: "failed", error: { code: "refusal", message: "拒绝" } }), false)).toBe("refusal");

    const failed = turnOutcome(turn({ status: "failed", error: { code: "agent_error", message: "执行器报错" } }), false);
    expect(failed).toBeInstanceOf(acp.RequestError);
    expect(failed).toMatchObject({ code: -32603, message: "执行器报错", data: { turnId: "trn_1", code: "agent_error" } });
    expect(turnOutcome(turn({ status: "failed" }), false)).toMatchObject({ message: "轮次失败" });
    expect(turnOutcome(turn({ status: "interrupted" }), false)).toMatchObject({ message: "轮次被中断：服务重启了" });
    expect(turnOutcome(turn({ status: "running" }), false)).toMatchObject({ code: -32603 });
  });

  it("returns cancelled for failures after the editor asked to cancel", () => {
    expect(turnOutcome(turn({ status: "failed", error: { code: "agent_error", message: "x" } }), true)).toBe("cancelled");
    expect(turnOutcome(turn({ status: "interrupted" }), true)).toBe("cancelled");
    expect(turnOutcome(turn({ stop_reason: "end_turn" }), true)).toBe("end_turn");
  });
});

describe("toRequestError", () => {
  it("keeps the service's message and maps the status to a JSON-RPC code", () => {
    expect(toRequestError(new ApiError(400, "invalid_option_value", "取值无效"))).toMatchObject({
      code: -32602,
      message: "取值无效",
      data: { code: "invalid_option_value", status: 400 },
    });
    expect(toRequestError(new ApiError(422, "validation_failed", "x"))).toMatchObject({ code: -32602 });
    expect(toRequestError(new ApiError(404, "not_found", "会话不存在"), { sessionId: "ses_9" })).toMatchObject({
      code: -32002,
      data: { sessionId: "ses_9", code: "not_found" },
    });
    expect(toRequestError(new ApiError(409, "session_busy", "忙"))).toMatchObject({ code: -32603, message: "忙" });
    expect(toRequestError(new ApiError(0, "network_error", "连不上服务：ECONNREFUSED"))).toMatchObject({
      code: -32603,
      message: "连不上服务：ECONNREFUSED",
    });
  });

  it("passes RequestErrors through and wraps other errors", () => {
    const original = new acp.RequestError(-32602, "原样");
    expect(toRequestError(original)).toBe(original);
    expect(toRequestError(new Error("意外"))).toMatchObject({ code: -32603, message: "意外", data: undefined });
  });
});

describe("events", () => {
  it("forwards updates except native mode and config changes", () => {
    const update = { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "x" } };
    expect(forwardable(update)).toBe(update);
    expect(forwardable({ sessionUpdate: "current_mode_update", currentModeId: "plan" })).toBeUndefined();
    expect(forwardable({ sessionUpdate: "config_option_update", configOptions: [] })).toBeUndefined();
    expect(forwardable(null)).toBeUndefined();
    expect(forwardable([])).toBeUndefined();
    expect(forwardable({ content: "x" })).toBeUndefined();
  });

  it("replays agent.update events and turns turn.queued into the user's message", () => {
    const update = { sessionUpdate: "plan", entries: [] };
    expect(replayUpdate(event("agent.update", update))).toBe(update);
    expect(replayUpdate(event("turn.queued", { prompt: "问题" }))).toEqual({
      sessionUpdate: "user_message_chunk",
      content: { type: "text", text: "问题" },
    });
    expect(replayUpdate(event("turn.queued", { prompt: "" }))).toBeUndefined();
    expect(replayUpdate(event("turn.started", { prompt: "问题" }))).toBeUndefined();
    expect(replayUpdate(event("permission.requested", {}))).toBeUndefined();
  });

  it("builds the permission request from the service's permission", () => {
    const permission: Permission = {
      id: "prm_1",
      session_id: "ses_1",
      turn_id: "trn_1",
      tool_call: { toolCallId: "t1", kind: "edit" },
      options: PERMISSION_OPTIONS,
      status: "pending",
      decision_option_id: null,
      decided_by: null,
      created_at: NOW,
      expires_at: NOW,
      decided_at: null,
    };
    expect(toolCallOf(permission)).toEqual({ toolCallId: "t1", kind: "edit" });
    expect(toolCallOf({ ...permission, tool_call: {} })).toEqual({ toolCallId: "prm_1" });
    expect(toolCallOf({ ...permission, tool_call: null })).toEqual({ toolCallId: "prm_1" });
    expect(permissionOptions(permission)).toEqual(PERMISSION_OPTIONS);
  });

  it("maps sessions to session/list entries", () => {
    expect(sessionInfo(session({ title: "标题" }))).toEqual({
      sessionId: "ses_1",
      cwd: "/ws/a",
      title: "标题",
      updatedAt: NOW,
    });
  });
});
