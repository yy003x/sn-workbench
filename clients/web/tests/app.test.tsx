import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type WorkbenchClient } from "@snw/api-client";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiProvider, authState, createQueryClient, queryKeys } from "@/lib/api";
import { createAppRouter } from "@/router";
import { claudeAgent, config, mockAgent, permission, pyAgent, session, SESSION_ID, TURN_ID } from "./fixtures";
import { fakeClient } from "./render";

class SilentEventSource {
  static readonly CLOSED = 2;
  static urls: string[] = [];
  static closed = 0;
  readyState = 0;
  constructor(url: string) {
    SilentEventSource.urls.push(url);
  }
  addEventListener() {}
  close() {
    SilentEventSource.closed++;
  }
}

const waiting = session({ id: "ses_WAIT", title: "等审批的会话", status: "busy", pending_permissions: 1, mode: "ask" });
const done = session({ id: SESSION_ID, title: "演示会话", status: "ready" });

function client(overrides: Partial<WorkbenchClient> = {}): WorkbenchClient {
  return fakeClient({
    health: async () => ({ ok: true, version: "test", uptime_s: 1 }),
    getConfig: async () => config,
    listAgents: async () => [mockAgent, pyAgent, claudeAgent],
    listSessions: async () => ({ sessions: [done, waiting], next_cursor: null }),
    getSession: async (id) => ({
      session: id === waiting.id ? waiting : done,
      turns: [
        {
          id: TURN_ID,
          session_id: id,
          index: 1,
          prompt: "scenario:edit-in",
          status: "awaiting_approval",
          stop_reason: null,
          result_text: null,
          error: null,
          usage: null,
          created_at: "2026-12-23T08:00:00.000Z",
          started_at: "2026-12-23T08:00:01.000Z",
          finished_at: null,
        },
      ],
      pending_permissions: [permission({ session_id: id, expires_at: null })],
    }),
    ...overrides,
  });
}

function renderApp(path: string, api: WorkbenchClient = client()) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }));
  const queryClient = createQueryClient();
  render(
    <ApiProvider client={api}>
      <QueryClientProvider client={queryClient}>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>
    </ApiProvider>,
  );
  return { router, queryClient };
}

beforeEach(() => {
  SilentEventSource.urls = [];
  SilentEventSource.closed = 0;
  vi.stubGlobal("EventSource", SilentEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
  authState.set(false);
});

describe("页面", () => {
  it("会话列表：待审批的排在最前并高亮，侧栏显示待审批数", async () => {
    renderApp("/");
    const rows = await screen.findAllByTestId("session-row");
    expect(rows.map((r) => [r.textContent?.includes("等审批的会话"), r.getAttribute("data-waiting")])).toEqual([
      [true, "true"],
      [false, "false"],
    ]);
    expect(rows[0]!.getAttribute("href")).toBe("/sessions/ses_WAIT");
    expect(await screen.findByLabelText("1 个会话等待审批")).toBeTruthy();
    await waitFor(() => expect(document.title).toBe("(1) 待审批 · sn-workbench"));
  });

  it("新建会话：提交后跳到会话详情", async () => {
    const createSession = vi.fn(async () => ({ session: session({ id: "ses_NEW" }) }));
    const { router } = renderApp("/new?workspace=%2Ftmp%2Fws%2Fx", client({ createSession }));
    const input = (await screen.findByLabelText("工作区")) as HTMLInputElement;
    expect(input.value).toBe("/tmp/ws/x");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /创建会话/ }));
    });
    expect(createSession).toHaveBeenCalledWith({ agent: "mock", workspace: "/tmp/ws/x", mode: "read-only" });
    await waitFor(() => expect(router.state.location.pathname).toBe("/sessions/ses_NEW"));
    expect(JSON.parse(localStorage.getItem("snw.recentWorkspaces") ?? "[]")).toEqual(["/tmp/ws/demo"]);
  });

  it("会话详情：订阅事件流，显示审批卡片，审批后提交选项", async () => {
    const decidePermission = vi.fn(async () => permission({ status: "resolved" }));
    renderApp(`/sessions/${SESSION_ID}`, client({ decidePermission }));
    const card = await screen.findByTestId("permission-card");
    expect(SilentEventSource.urls).toEqual([`/api/sessions/${SESSION_ID}/events`]);
    expect(screen.getByRole("heading", { name: "演示会话" })).toBeTruthy();
    await act(async () => {
      fireEvent.click(within(card).getByRole("button", { name: "Allow once" }));
    });
    expect(decidePermission).toHaveBeenCalledWith(SESSION_ID, "prm_1", "allow-once");
    // 有轮次在等审批：可以取消，模型等配置锁定
    expect(screen.getByRole("button", { name: "取消" })).toBeTruthy();
    expect((screen.getByRole("combobox", { name: "模型" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("会话详情：追问", async () => {
    const createTurn = vi.fn(async () => ({}) as never);
    renderApp(`/sessions/${SESSION_ID}`, client({ createTurn }));
    const box = await screen.findByLabelText("指令");
    fireEvent.change(box, { target: { value: "再加一个测试" } });
    await act(async () => {
      fireEvent.keyDown(box, { key: "Enter", metaKey: true });
    });
    expect(createTurn).toHaveBeenCalledWith(SESSION_ID, "再加一个测试");
    expect((box as HTMLTextAreaElement).value).toBe("");
  });

  it("会话详情：确认后删除会话，回到会话列表", async () => {
    const deleteSession = vi.fn(async () => done);
    const { router } = renderApp(`/sessions/${SESSION_ID}`, client({ deleteSession }));
    await screen.findByRole("heading", { name: "演示会话" });
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog.textContent).toContain("不能恢复");
    expect(deleteSession).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(within(dialog).getByRole("button", { name: "删除会话" }));
    });
    expect(deleteSession).toHaveBeenCalledWith(SESSION_ID);
    await waitFor(() => expect(router.state.location.pathname).toBe("/"));
  });

  it("会话详情：会话在别处被删除后显示提示，断开事件流", async () => {
    let deleted = false;
    const base = client();
    const getSession: WorkbenchClient["getSession"] = async (id, options) => {
      if (deleted) throw new ApiError(404, "not_found", `会话不存在：${id}`);
      return base.getSession(id, options);
    };
    const { queryClient } = renderApp(`/sessions/${SESSION_ID}`, client({ getSession }));
    await screen.findByRole("heading", { name: "演示会话" });
    expect(SilentEventSource.urls).toEqual([`/api/sessions/${SESSION_ID}/events`]);
    expect(SilentEventSource.closed).toBe(0);
    deleted = true;
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.session(SESSION_ID) });
    });
    await screen.findByText("会话不存在");
    expect(SilentEventSource.closed).toBe(1);
    expect(SilentEventSource.urls).toHaveLength(1);
  });

  it("执行器：显示可用性、隔离、能力和可选值，可以重新探测", async () => {
    const probeAgent = vi.fn(async () => ({ ...mockAgent, probed_at: "2026-12-23T09:00:00.000Z" }));
    renderApp("/agents", client({ probeAgent }));
    const mock = await screen.findByTestId("agent-mock");
    expect(mock.textContent).toContain("完全隔离");
    expect(mock.textContent).toContain("加载会话");
    expect(mock.textContent).toContain("Mock Large");
    expect(screen.getByTestId("agent-claude").textContent).toContain("找不到命令 claude-agent-acp");
    await act(async () => {
      fireEvent.click(within(mock).getByRole("button", { name: /重新探测/ }));
    });
    expect(probeAgent).toHaveBeenCalledWith("mock");
  });

  it("设置：只读显示允许的根目录、并发上限和数据目录", async () => {
    renderApp("/settings");
    expect(await screen.findByText("/tmp/snw/data")).toBeTruthy();
    expect(screen.getByText("/tmp/ws")).toBeTruthy();
    expect(screen.getByText("同时运行的轮次").nextElementSibling?.textContent).toBe("4");
  });

  it("接口返回 401 时整页显示登录提示", async () => {
    const { ApiError } = await import("@snw/api-client");
    renderApp(
      "/",
      client({
        listSessions: async () => {
          throw new ApiError(401, "unauthorized", "需要登录");
        },
      }),
    );
    expect(await screen.findByRole("heading", { name: "需要登录" })).toBeTruthy();
    expect(screen.getByText("sn-workbench open")).toBeTruthy();
  });
});
