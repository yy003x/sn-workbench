import { describe, expect, it } from "vitest";
import type { Permission } from "@snw/api-client";
import { ALLOW_ALWAYS, ALLOW_ONCE, REJECT_ONCE } from "../testing/fake.js";
import { CaptureStream, stripAnsi } from "../testing/streams.js";
import { formatCountdown, parseDuration } from "./duration.js";
import { describeError, usageSummary } from "./format.js";
import { colorEnabled } from "./io.js";
import { MarkdownStream, renderMarkdown, safeMarkdownCut } from "./markdown.js";
import { permissionDetails, permissionTitle, pickOption, resolutionText } from "./permissions.js";
import { ApiError } from "@snw/api-client";

describe("parseDuration", () => {
  it("accepts Go durations and bare seconds", () => {
    expect(parseDuration("90s")).toBe(90_000);
    expect(parseDuration("10m")).toBe(600_000);
    expect(parseDuration("1h30m")).toBe(5_400_000);
    expect(parseDuration("1.5h")).toBe(5_400_000);
    expect(parseDuration("500ms")).toBe(500);
    expect(parseDuration("2")).toBe(2000);
    expect(parseDuration(" 3s ")).toBe(3000);
  });

  it("rejects garbage, zero and negative values", () => {
    for (const bad of ["", "abc", "10x", "s", "-1s", "0", "0s", "1m garbage", "m10"]) {
      expect(parseDuration(bad), bad).toBeNull();
    }
  });

  it("formats countdowns", () => {
    expect(formatCountdown(599_001)).toBe("10:00");
    expect(formatCountdown(5_000)).toBe("0:05");
    expect(formatCountdown(3_723_000)).toBe("1:02:03");
    expect(formatCountdown(-10)).toBe("0:00");
  });
});

describe("markdown", () => {
  it("renders with styles when color is on and plain structure when off", () => {
    const colored = renderMarkdown("# 标题\n\n这是 **粗体** 和 `代码`。", { color: true });
    expect(colored).toContain("\u001b[1m粗体\u001b[22m");
    expect(colored).not.toContain("**");
    const plain = renderMarkdown("这是 **粗体**。", { color: false });
    expect(plain).toBe("这是 粗体。\n");
    expect(renderMarkdown("  \n", { color: true })).toBe("");
  });

  it("cuts only after blank lines outside code fences", () => {
    expect(safeMarkdownCut("第一段\n\n第二段")).toBe("第一段\n\n".length);
    expect(safeMarkdownCut("没有空行")).toBe(0);
    expect(safeMarkdownCut("```js\nconst a = 1;\n\nconst b = 2;\n")).toBe(0);
    const closed = "```js\nconst a = 1;\n\n```\n\n后面";
    expect(safeMarkdownCut(closed)).toBe(closed.length - "后面".length);
  });

  it("streams paragraph by paragraph and flushes the rest", () => {
    let out = "";
    const stream = new MarkdownStream((text) => (out += text), { color: true });
    stream.push("第一段 **粗");
    expect(out).toBe("");
    stream.push("体**\n\n第二");
    expect(out).toContain("\u001b[1m粗体\u001b[22m");
    expect(out).not.toContain("第二");
    expect(stream.pending).toBe(true);
    stream.flush(true);
    expect(stripAnsi(out)).toBe("第一段 粗体\n\n第二\n");
    expect(stream.pending).toBe(false);
  });
});

describe("colorEnabled", () => {
  it("uses colors only on terminals that support them, honoring NO_COLOR and FORCE_COLOR", () => {
    expect(colorEnabled(new CaptureStream(false), {})).toBe(false);
    expect(colorEnabled(new CaptureStream(true), {})).toBe(true);
    expect(colorEnabled(new CaptureStream(true, false), {})).toBe(false);
    expect(colorEnabled(new CaptureStream(true), { NO_COLOR: "1" })).toBe(false);
    expect(colorEnabled(new CaptureStream(true), { FORCE_COLOR: "0" })).toBe(false);
    expect(colorEnabled(new CaptureStream(false), { FORCE_COLOR: "1" })).toBe(false);
  });
});

describe("permissions", () => {
  const permission: Permission = {
    id: "prm_1",
    session_id: "ses_1",
    turn_id: "trn_1",
    tool_call: { toolCallId: "t1", title: "Edit /ws/mock.txt", kind: "edit", locations: [{ path: "/ws/mock.txt" }], rawInput: { path: "/ws/mock.txt" } },
    options: [ALLOW_ONCE, ALLOW_ALWAYS, REJECT_ONCE],
    status: "pending",
    decision_option_id: null,
    decided_by: null,
    created_at: "2026-12-23T08:00:00.000Z",
    expires_at: "2026-12-23T08:10:00.000Z",
    decided_at: null,
  };

  it("only picks one-time options for approval shortcuts", () => {
    expect(pickOption(permission.options, "allow")).toBe(ALLOW_ONCE);
    expect(pickOption(permission.options, "reject")).toBe(REJECT_ONCE);
    expect(pickOption([ALLOW_ALWAYS], "allow")).toBeUndefined();
    expect(pickOption([{ ...REJECT_ONCE, kind: "reject_always" }], "reject")).toBeUndefined();
    expect(pickOption([ALLOW_ONCE], "reject")).toBeUndefined();
  });

  it("describes the request", () => {
    expect(permissionTitle(permission)).toBe("编辑 · Edit /ws/mock.txt");
    const details = permissionDetails(permission, Date.parse("2026-12-23T08:00:01.000Z"));
    expect(details[0]).toBe("位置：/ws/mock.txt");
    expect(details[1]).toBe('参数：{"path":"/ws/mock.txt"}');
    expect(details[2]).toContain("Allow（允许一次） [allow]");
    expect(details[3]).toContain("还剩 9:59");
  });

  it("describes resolutions", () => {
    const resolved = { ...permission, status: "resolved" as const };
    expect(resolutionText({ ...resolved, decision_option_id: "allow", decided_by: "user" })).toBe("已允许（用户）");
    expect(resolutionText({ ...resolved, decision_option_id: "reject", decided_by: "policy" })).toBe("已拒绝（策略）");
    expect(resolutionText({ ...resolved, decided_by: "timeout" })).toBe("超时，按拒绝处理");
    expect(resolutionText({ ...resolved, decided_by: "user" })).toBe("已取消");
  });
});

describe("format", () => {
  it("summarizes usage reported in different shapes", () => {
    expect(usageSummary({ inputTokens: 3, outputTokens: 4, totalTokens: 7 })).toBe("用量 输入 3 · 输出 4 tokens");
    expect(usageSummary({ input_tokens: 1, output_tokens: 2 })).toBe("用量 输入 1 · 输出 2 tokens");
    expect(usageSummary({ totalTokens: 9 })).toBe("用量 合计 9 tokens");
    expect(usageSummary(null)).toBe("");
    expect(usageSummary("x")).toBe("");
  });

  it("describes API errors", () => {
    expect(describeError(new ApiError(400, "unknown_agent", "没有执行器 x"))).toBe("unknown_agent：没有执行器 x");
    expect(describeError(new ApiError(0, "network_error", "连不上服务：ECONNREFUSED"))).toBe("连不上服务：ECONNREFUSED");
    expect(describeError(new Error("boom"))).toBe("boom");
  });
});
