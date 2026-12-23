import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { applyEvent, buildTimeline } from "@snw/api-client";
import { TimelineView } from "@/features/session-detail/timeline";
import { eventFactory, permission, TURN_ID } from "./fixtures";
import { renderWithProviders } from "./render";

function turnStart(ev: ReturnType<typeof eventFactory>["ev"], prompt = "整理一下 README") {
  return [ev("turn.queued", { id: TURN_ID, index: 1, prompt, status: "queued" }), ev("turn.started", {})];
}

function expand(container: HTMLElement) {
  const trigger = container.querySelector<HTMLElement>('[data-slot="collapsible-trigger"]')!;
  fireEvent.click(trigger);
  return trigger;
}

describe("时间线渲染", () => {
  it("显示轮次的指令和流式拼接的消息（Markdown）", async () => {
    const { ev, chunk } = eventFactory();
    const timeline = buildTimeline([
      ...turnStart(ev),
      chunk("agent_message_chunk", "已经完成："),
      chunk("agent_message_chunk", "**README** 更新了"),
    ]);
    renderWithProviders(<TimelineView timeline={timeline} />);
    const turn = screen.getByTestId("turn");
    expect(turn.getAttribute("data-status")).toBe("running");
    expect(within(turn).getByText("第 1 轮")).toBeTruthy();
    expect(within(turn).getByTestId("user-message").textContent).toContain("整理一下 README");
    const strong = await within(turn).findByText("README", { selector: "strong, [data-streamdown=strong]" });
    expect(strong.closest("[data-testid=agent-message]")?.textContent).toContain("已经完成：");
    expect(screen.getAllByTestId("agent-message")).toHaveLength(1);
  });

  it("思考默认折叠，点开后显示全文", async () => {
    const { ev, chunk } = eventFactory();
    const long = "先读一下目录结构，再决定从哪里开始修改。".repeat(6);
    const timeline = buildTimeline([...turnStart(ev), chunk("agent_thought_chunk", long), chunk("agent_message_chunk", "好的")]);
    renderWithProviders(<TimelineView timeline={timeline} />);
    const thought = screen.getByTestId("thought");
    const trigger = thought.querySelector<HTMLElement>('[data-slot="collapsible-trigger"]')!;
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    // 折叠时内容区是空的，只有标题行里的开头预览
    expect(thought.querySelector('[data-slot="collapsible-content"]')?.textContent ?? "").toBe("");
    fireEvent.click(trigger);
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(await within(thought).findByText(long, { exact: false, selector: "p, div" })).toBeTruthy();
  });

  it("工具调用按 toolCallId 合并后续更新，显示参数、输出和 diff", () => {
    const { ev, update } = eventFactory();
    const timeline = buildTimeline([
      ...turnStart(ev),
      update({
        sessionUpdate: "tool_call",
        toolCallId: "read-1",
        title: "Read README.md",
        kind: "read",
        status: "pending",
        locations: [{ path: "/tmp/ws/README.md", line: 3 }],
        rawInput: { path: "/tmp/ws/README.md" },
      }),
      update({ sessionUpdate: "tool_call_update", toolCallId: "read-1", status: "in_progress" }),
      update({
        sessionUpdate: "tool_call_update",
        toolCallId: "read-1",
        status: "completed",
        content: [{ type: "content", content: { type: "text", text: "# Demo\nhello" } }],
      }),
      update({
        sessionUpdate: "tool_call",
        toolCallId: "edit-1",
        title: "Edit README.md",
        kind: "edit",
        status: "completed",
        content: [{ type: "diff", path: "/tmp/ws/README.md", oldText: "a\nb\nc\n", newText: "a\nB\nc\nd\n" }],
      }),
    ]);
    renderWithProviders(<TimelineView timeline={timeline} />);
    const tools = screen.getAllByTestId("tool-call");
    expect(tools.map((t) => [t.getAttribute("data-tool-call-id"), t.getAttribute("data-status")])).toEqual([
      ["read-1", "completed"],
      ["edit-1", "completed"],
    ]);

    // 读取：默认折叠，点开后看到位置、参数和输出
    const read = tools[0]!;
    expect(within(read).getByText("Read README.md")).toBeTruthy();
    expand(read);
    const details = within(read.querySelector<HTMLElement>('[data-slot="collapsible-content"]')!);
    expect(details.getByText("/tmp/ws/README.md:3")).toBeTruthy();
    expect(details.getByText("参数")).toBeTruthy();
    expect(details.getByText(/"path": "\/tmp\/ws\/README.md"/)).toBeTruthy();
    expect(details.getByText((_, el) => el?.tagName === "PRE" && el.textContent === "# Demo\nhello")).toBeTruthy();

    // 编辑：有 diff 的工具调用默认展开
    const diff = within(tools[1]!).getByTestId("diff-view");
    expect(diff.textContent).toContain("+2");
    expect(diff.textContent).toContain("-1");
    // 每行：旧行号、新行号、标记、内容
    const rows = [...diff.querySelectorAll("tbody tr")].map((tr) => tr.textContent);
    expect(rows).toEqual(["@@ -1,3 +1,4 @@", "11 a", "2-b", "2+B", "33 c", "4+d"]);
  });

  it("diff 在后续更新里才到时自动展开；用户收起后不再自动展开", () => {
    const { ev, update, chunk } = eventFactory();
    const start = [
      ...turnStart(ev),
      update({ sessionUpdate: "tool_call", toolCallId: "e1", title: "Edit mock.txt", kind: "edit", status: "pending" }),
    ];
    const first = buildTimeline(start);
    const { rerender } = renderWithProviders(<TimelineView timeline={first} />);
    expect(screen.queryByTestId("diff-view")).toBeNull();

    const withDiff = buildTimeline([
      ...start,
      update({
        sessionUpdate: "tool_call_update",
        toolCallId: "e1",
        status: "completed",
        content: [{ type: "diff", path: "/tmp/ws/mock.txt", oldText: null, newText: "written\n" }],
      }),
    ]);
    rerender(<TimelineView timeline={withDiff} />);
    expect(screen.getByTestId("diff-view").textContent).toContain("written");

    // 用户收起之后，再来的事件不会把它重新展开
    fireEvent.click(within(screen.getByTestId("tool-call")).getByRole("button"));
    expect(screen.queryByTestId("diff-view")).toBeNull();
    rerender(<TimelineView timeline={applyEvent(withDiff, chunk("agent_message_chunk", "done"))} />);
    expect(screen.getByText("done")).toBeTruthy();
    expect(screen.queryByTestId("diff-view")).toBeNull();
  });

  it("计划以最新一次为准，显示为清单", () => {
    const { ev, update } = eventFactory();
    const timeline = buildTimeline([
      ...turnStart(ev),
      update({ sessionUpdate: "plan", entries: [{ content: "读代码", priority: "high", status: "in_progress" }] }),
      update({
        sessionUpdate: "plan",
        entries: [
          { content: "读代码", priority: "high", status: "completed" },
          { content: "写测试", priority: "medium", status: "in_progress" },
          { content: "更新文档", priority: "low", status: "pending" },
        ],
      }),
    ]);
    renderWithProviders(<TimelineView timeline={timeline} />);
    const plans = screen.getAllByTestId("plan");
    expect(plans).toHaveLength(1);
    const items = [...plans[0]!.querySelectorAll("li")].map((li) => [li.textContent, li.getAttribute("data-status")]);
    expect(items).toEqual([
      ["读代码高", "completed"],
      ["写测试", "in_progress"],
      ["更新文档低", "pending"],
    ]);
    expect(plans[0]!.textContent).toContain("1/3");
  });

  it("显示模式切换、审批记录、stderr、错误、用户消息和未知的 update", () => {
    const { ev, update, chunk } = eventFactory();
    const timeline = buildTimeline([
      ...turnStart(ev),
      chunk("user_message_chunk", "回放的用户消息"),
      update({ sessionUpdate: "current_mode_update", currentModeId: "acceptEdits" }),
      ev("permission.requested", permission()),
      ev("permission.resolved", permission({ status: "resolved", decision_option_id: "allow-once", decided_by: "user" })),
      ev("agent.stderr", { line: "warning: something odd" }),
      update({ sessionUpdate: "compaction_update", status: "done" }),
      ev("error", { code: "agent_error", message: "执行器返回了错误" }),
      ev("turn.finished", { status: "failed", stop_reason: null, error: { code: "agent_crashed", message: "进程退出" } }),
    ]);
    renderWithProviders(<TimelineView timeline={timeline} />);
    expect(screen.getByTestId("turn").getAttribute("data-status")).toBe("failed");
    expect(screen.getAllByTestId("user-message").map((el) => el.textContent)).toEqual([
      expect.stringContaining("整理一下 README"),
      expect.stringContaining("回放的用户消息"),
    ]);
    expect(screen.getByTestId("mode-change").textContent).toContain("acceptEdits");
    const record = screen.getByTestId("permission-record");
    expect(record.textContent).toContain("Write mock.txt");
    expect(record.textContent).toContain("Allow once");
    expect(record.textContent).toContain("用户");

    const stderr = screen.getByTestId("stderr");
    expect(stderr.textContent).toContain("stderr（1 行）");
    expand(stderr);
    expect(within(stderr).getByText("warning: something odd")).toBeTruthy();

    const unknown = screen.getByTestId("unknown-update");
    expect(unknown.textContent).toContain("compaction_update");

    const alerts = screen.getAllByRole("alert").map((el) => el.textContent);
    expect(alerts).toEqual([expect.stringContaining("执行器返回了错误"), expect.stringContaining("进程退出")]);
  });

  it("没有事件时显示轮次的结果文本", async () => {
    const timeline = {
      ...buildTimeline([]),
      turns: [
        {
          id: TURN_ID,
          index: 1,
          prompt: "hi",
          status: "succeeded",
          stopReason: "end_turn",
          error: null,
          usage: { inputTokens: 1200, outputTokens: 34 },
          resultText: "结果文本",
          createdAt: "2026-12-23T08:00:00.000Z",
          startedAt: "2026-12-23T08:00:01.000Z",
          finishedAt: "2026-12-23T08:00:03.500Z",
          items: [],
        },
      ],
    };
    renderWithProviders(<TimelineView timeline={timeline} />);
    expect(await screen.findByText("结果文本")).toBeTruthy();
    expect(screen.getByText(/用时 2\.\d? ?秒|用时 2 秒/)).toBeTruthy();
    expect(screen.getByText(/输入 1\.2k · 输出 34 token/)).toBeTruthy();
  });
});
