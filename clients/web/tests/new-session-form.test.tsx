import { act, fireEvent, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CreateSessionRequest } from "@snw/api-client";
import { NewSessionForm } from "@/features/new-session/new-session-form";
import { createSessionCurl } from "@/lib/curl";
import { claudeAgent, config, mockAgent, piAgent, pyAgent } from "./fixtures";
import { renderWithProviders } from "./render";

const agents = [mockAgent, pyAgent, claudeAgent];

function setup(props: Partial<Parameters<typeof NewSessionForm>[0]> = {}) {
  const onSubmit = vi.fn<(body: CreateSessionRequest) => Promise<unknown>>().mockResolvedValue(undefined);
  const view = renderWithProviders(
    <NewSessionForm agents={agents} config={config} recentWorkspaces={["/tmp/ws/demo", "/tmp/ws/other"]} onSubmit={onSubmit} {...props} />,
  );
  return { onSubmit, ...view };
}

function tierRadios() {
  return within(screen.getByRole("radiogroup", { name: "权限档" })).getAllByRole("radio");
}

function openSelect(name: string) {
  const trigger = screen.getByRole("combobox", { name });
  fireEvent.keyDown(trigger, { key: "Enter" });
  return screen.getAllByRole("option").map((o) => o.textContent);
}

let writeText: ReturnType<typeof vi.fn>;
beforeEach(() => {
  writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
});

describe("新建会话表单", () => {
  it("不可用的执行器置灰，显示原因和安装提示", () => {
    setup();
    const claude = screen.getByTestId("executor-claude");
    expect(claude.getAttribute("data-available")).toBe("false");
    expect((within(claude).getByRole("radio") as HTMLButtonElement).disabled).toBe(true);
    expect(claude.textContent).toContain("不可用：找不到命令 claude-agent-acp");
    expect(claude.textContent).toContain("安装：make setup");
    // 默认选中第一个可用的执行器
    expect(within(screen.getByTestId("executor-mock")).getByRole("radio").getAttribute("aria-checked")).toBe("true");
  });

  it("权限档来自执行器的 modes，换执行器时保留可用的档位，否则退回只读", () => {
    setup();
    expect(tierRadios().map((r) => r.getAttribute("value"))).toEqual(["read-only", "workspace-write", "ask", "full-access"]);
    expect(screen.getByRole("radio", { name: /只读/ }).getAttribute("aria-checked")).toBe("true");

    fireEvent.click(screen.getByRole("radio", { name: /逐项审批/ }));
    fireEvent.click(screen.getByRole("radio", { name: /Python Example/ }));
    expect(tierRadios().map((r) => r.getAttribute("value"))).toEqual(["read-only", "workspace-write", "ask"]);
    expect(screen.getByRole("radio", { name: /逐项审批/ }).getAttribute("aria-checked")).toBe("true");

    fireEvent.click(screen.getByRole("radio", { name: /Mock Agent/ }));
    fireEvent.click(screen.getByRole("radio", { name: /完全访问/ }));
    fireEvent.click(screen.getByRole("radio", { name: /Python Example/ }));
    expect(screen.getByRole("radio", { name: /只读/ }).getAttribute("aria-checked")).toBe("true");
  });

  it("选中 full-access 时显示红色警示", () => {
    setup();
    expect(screen.queryByTestId("full-access-warning")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: /完全访问/ }));
    const warning = screen.getByTestId("full-access-warning");
    expect(warning.textContent).toContain("完全访问不做任何限制");
    fireEvent.click(screen.getByRole("radio", { name: /工作区可写/ }));
    expect(screen.queryByTestId("full-access-warning")).toBeNull();
  });

  it("模型和推理强度的选项来自探测结果，换执行器后回到默认", () => {
    setup();
    expect(openSelect("模型")).toEqual(["默认（Mock Small）", "Mock Small", "Mock Large"]);
    fireEvent.click(screen.getByRole("option", { name: "Mock Large" }));
    expect(screen.getByRole("combobox", { name: "模型" }).textContent).toBe("Mock Large");
    expect(openSelect("推理强度")).toEqual(["默认（Low）", "Low", "High"]);
    fireEvent.click(screen.getByRole("option", { name: "High" }));

    fireEvent.click(screen.getByRole("radio", { name: /Python Example/ }));
    const model = screen.getByRole("combobox", { name: "模型" }) as HTMLButtonElement;
    expect(model.disabled).toBe(true);
    expect(model.textContent).toBe("默认");
    expect(screen.getByText("这个执行器没有可选的模型。")).toBeTruthy();
  });

  it("提交时按表单生成请求体；⌘↩ 也能提交", async () => {
    const { onSubmit } = setup();
    fireEvent.change(screen.getByLabelText("工作区"), { target: { value: "/tmp/ws/app" } });
    fireEvent.click(screen.getByRole("radio", { name: /逐项审批/ }));
    openSelect("模型");
    fireEvent.click(screen.getByRole("option", { name: "Mock Large" }));
    fireEvent.change(screen.getByLabelText("指令"), { target: { value: "scenario:edit-in" } });
    expect(screen.getByRole("button", { name: /创建并开始/ })).toBeTruthy();

    await act(async () => {
      fireEvent.keyDown(screen.getByLabelText("指令"), { key: "Enter", metaKey: true });
    });
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({
      agent: "mock",
      workspace: "/tmp/ws/app",
      model: "mock-large",
      mode: "ask",
      prompt: "scenario:edit-in",
    });
  });

  it("没有选可用执行器或工作区时不能提交", async () => {
    const { onSubmit } = setup({ recentWorkspaces: [] });
    const submit = screen.getByRole("button", { name: /创建会话/ }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(screen.getByText("还需要：填写工作区")).toBeTruthy();
    await act(async () => {
      fireEvent.keyDown(screen.getByLabelText("指令"), { key: "Enter", ctrlKey: true });
    });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("没有可用权限档的执行器置灰并说明原因，不能用它提交", () => {
    const noFullAccess = { ...config, policy: { ...config.policy, allow_full_access: false } };
    setup({ agents: [piAgent, mockAgent], config: noFullAccess });
    const pi = screen.getByTestId("executor-pi");
    expect(pi.getAttribute("data-usable")).toBe("false");
    expect((within(pi).getByRole("radio") as HTMLButtonElement).disabled).toBe(true);
    expect(pi.textContent).toContain("没有可用的权限档");
    expect(pi.textContent).toContain("policy.allow_full_access");
    // 默认跳过它，选中第一个能用的执行器
    expect(within(screen.getByTestId("executor-mock")).getByRole("radio").getAttribute("aria-checked")).toBe("true");
  });

  it("网址指定了没有可用权限档的执行器时，权限档处给出说明而不是空的选项", () => {
    const noFullAccess = { ...config, policy: { ...config.policy, allow_full_access: false } };
    const { onSubmit } = setup({ agents: [piAgent, mockAgent], config: noFullAccess, initial: { agent: "pi" } });
    expect(screen.queryByRole("radiogroup", { name: "权限档" })).toBeNull();
    expect(screen.getByTestId("no-tier").textContent).toContain("这个执行器没有可用的权限档，不能新建会话");
    expect(screen.getByText("还需要：换一个有可用权限档的执行器")).toBeTruthy();
    expect((screen.getByRole("button", { name: /创建会话/ }) as HTMLButtonElement).disabled).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("最近使用的工作区可以一键填入", () => {
    setup();
    const input = screen.getByLabelText("工作区") as HTMLInputElement;
    expect(input.value).toBe("/tmp/ws/demo");
    fireEvent.click(within(screen.getByLabelText("最近使用的工作区")).getByRole("button", { name: "other" }));
    expect(input.value).toBe("/tmp/ws/other");
  });

  it("复制等价 curl：走 Unix socket，内容和表单一致", async () => {
    setup();
    fireEvent.change(screen.getByLabelText("指令"), { target: { value: "it's fine" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "复制等价 curl" }));
    });
    const expected = createSessionCurl(config.listen.unix, {
      agent: "mock",
      workspace: "/tmp/ws/demo",
      mode: "read-only",
      prompt: "it's fine",
    });
    expect(writeText).toHaveBeenCalledWith(expected);
    expect(expected).toBe(
      [
        "curl -sS --unix-socket '/tmp/snw/data/workbench.sock' \\",
        "  -X POST 'http://local/api/sessions?wait=10m' \\",
        "  -H 'Content-Type: application/json' \\",
        `  -d '{"agent":"mock","workspace":"/tmp/ws/demo","mode":"read-only","prompt":"it'\\''s fine"}'`,
      ].join("\n"),
    );
    expect(screen.getByRole("button", { name: "已复制" })).toBeTruthy();
  });
});
