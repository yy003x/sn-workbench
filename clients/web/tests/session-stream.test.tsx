import { QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Event, type SessionDetail } from "@snw/api-client";
import { UnauthorizedPage } from "@/components/unauthorized";
import { TooltipProvider } from "@/components/ui/tooltip";
import { TimelineView } from "@/features/session-detail/timeline";
import { useSessionTimeline } from "@/features/session-detail/use-session-timeline";
import { authState, createQueryClient } from "@/lib/api";
import { eventFactory, permission, session, SESSION_ID, TURN_ID } from "./fixtures";
import { renderWithProviders } from "./render";

class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readyState = 0;
  private listeners = new Map<string, ((e: unknown) => void)[]>();
  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  addEventListener(type: string, listener: (e: unknown) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }
  close() {
    this.readyState = FakeEventSource.CLOSED;
  }
  emit(type: string, data?: string) {
    const event = Object.assign(new globalThis.Event(type), data === undefined ? {} : { data });
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }
  open() {
    this.readyState = FakeEventSource.OPEN;
    this.emit("open");
  }
  send(event: Event) {
    this.emit(event.type, JSON.stringify(event));
  }
}

const detail: SessionDetail = {
  session: session({ status: "busy" }),
  turns: [
    {
      id: TURN_ID,
      session_id: SESSION_ID,
      index: 1,
      prompt: "scenario:edit-in",
      status: "running",
      stop_reason: null,
      result_text: null,
      error: null,
      usage: null,
      created_at: "2026-12-23T08:00:00.000Z",
      started_at: "2026-12-23T08:00:01.000Z",
      finished_at: null,
    },
  ],
  pending_permissions: [],
};

function Probe({ detail }: { detail: SessionDetail | undefined }) {
  const { timeline, stream } = useSessionTimeline(SESSION_ID, detail, {
    EventSource: FakeEventSource as unknown as typeof EventSource,
  });
  return (
    <div data-testid="probe" data-stream={stream}>
      {timeline && <TimelineView timeline={timeline} />}
      {timeline?.pending.map((p) => (
        <span key={p.id} data-testid="pending">
          {p.id}
        </span>
      ))}
    </div>
  );
}

const nextFrame = () => act(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())));

afterEach(() => {
  FakeEventSource.instances = [];
  authState.set(false);
});

describe("会话事件流", () => {
  it("用会话详情预置时间线，再从头订阅事件并按帧合批更新", async () => {
    const { queryClient } = renderWithProviders(<Probe detail={detail} />);
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    expect(screen.getByTestId("user-message").textContent).toContain("scenario:edit-in");
    const source = FakeEventSource.instances[0]!;
    expect(source.url).toBe(`/api/sessions/${SESSION_ID}/events`);
    expect(screen.getByTestId("probe").getAttribute("data-stream")).toBe("connecting");

    const { ev, chunk } = eventFactory();
    act(() => {
      source.open();
      source.send(ev("turn.queued", { id: TURN_ID, index: 1, prompt: "scenario:edit-in" }));
      source.send(ev("turn.started", {}));
      source.send(chunk("agent_message_chunk", "正在"));
      source.send(chunk("agent_message_chunk", "写文件"));
    });
    expect(screen.getByTestId("probe").getAttribute("data-stream")).toBe("open");
    await nextFrame();
    expect(await screen.findByText("正在写文件")).toBeTruthy();

    act(() => source.send(ev("permission.requested", permission())));
    await nextFrame();
    expect(screen.getAllByTestId("pending").map((el) => el.textContent)).toEqual(["prm_1"]);

    act(() => source.send(ev("permission.resolved", permission({ status: "resolved", decision_option_id: "allow-once", decided_by: "user" }))));
    await nextFrame();
    expect(screen.queryAllByTestId("pending")).toEqual([]);
    expect(screen.getByTestId("permission-record").textContent).toContain("Allow once");

    // 状态类事件会刷新会话详情和列表（合并成一次）
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["session", SESSION_ID] }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["sessions"] });
  });

  it("连接被服务关闭后，从已收到的位置重新订阅", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    renderWithProviders(<Probe detail={detail} />);
    const first = FakeEventSource.instances[0]!;
    const { ev } = eventFactory();
    act(() => {
      first.open();
      first.send(ev("turn.started", {}));
      first.send(ev("agent.stderr", { line: "x" }));
    });
    act(() => {
      first.readyState = FakeEventSource.CLOSED;
      first.emit("error");
    });
    expect(screen.getByTestId("probe").getAttribute("data-stream")).toBe("reconnecting");
    act(() => vi.advanceTimersByTime(1000));
    const second = FakeEventSource.instances[1]!;
    expect(second.url).toBe(`/api/sessions/${SESSION_ID}/events?after=2`);
    act(() => second.open());
    expect(screen.getByTestId("probe").getAttribute("data-stream")).toBe("open");
  });

  it("没有会话详情时不订阅", () => {
    renderWithProviders(<Probe detail={undefined} />);
    expect(FakeEventSource.instances).toEqual([]);
  });
});

describe("未登录", () => {
  it("接口返回 401 时切到登录提示页，重试后恢复", async () => {
    const queryClient = createQueryClient();
    await queryClient
      .fetchQuery({
        queryKey: ["x"],
        queryFn: () => Promise.reject(new ApiError(401, "unauthorized", "需要登录")),
      })
      .catch(() => {});
    expect(authState.get()).toBe(true);

    render(
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <UnauthorizedPage />
        </TooltipProvider>
      </QueryClientProvider>,
    );
    expect(screen.getByRole("heading", { name: "需要登录" })).toBeTruthy();
    expect(screen.getByText("sn-workbench open")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /已经登录，重试/ }));
    expect(authState.get()).toBe(false);
  });

  it("其他错误不会切换", async () => {
    const queryClient = createQueryClient();
    await queryClient
      .fetchQuery({ queryKey: ["y"], queryFn: () => Promise.reject(new ApiError(404, "not_found", "没有")), retry: false })
      .catch(() => {});
    expect(authState.get()).toBe(false);
  });
});
