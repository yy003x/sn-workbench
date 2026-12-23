import { act, fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@snw/api-client";
import { PermissionCard } from "@/features/session-detail/permission-card";
import { permission } from "./fixtures";
import { renderWithProviders } from "./render";

const NOW = new Date("2026-12-23T08:00:00.000Z");

function at(offsetMs: number): string {
  return new Date(NOW.getTime() + offsetMs).toISOString();
}

describe("审批卡片", () => {
  it("列出全部选项，显示工具调用的详情", () => {
    vi.useFakeTimers({ now: NOW });
    renderWithProviders(<PermissionCard permission={permission({ expires_at: at(600_000) })} onDecide={vi.fn()} />);
    const card = screen.getByTestId("permission-card");
    expect(card.textContent).toContain("需要审批");
    expect(card.textContent).toContain("Write mock.txt");
    expect(card.textContent).toContain("/tmp/ws/mock.txt");
    const buttons = screen.getAllByRole("button").filter((b) => b.hasAttribute("data-option-id"));
    expect(buttons.map((b) => [b.getAttribute("data-option-id"), b.textContent])).toEqual([
      ["allow-once", "Allow once"],
      ["allow-always", "Always allow"],
      ["reject-once", "Reject"],
      ["reject-always", "Always reject"],
    ]);
  });

  it("always 类选项的名字没说明「总是」时补上提示", () => {
    vi.useFakeTimers({ now: NOW });
    const options = [
      { optionId: "yes", name: "Yes", kind: "allow_once" },
      { optionId: "yes-session", name: "Yes, and don't ask again", kind: "allow_always" },
    ];
    renderWithProviders(<PermissionCard permission={permission({ options, expires_at: at(600_000) })} onDecide={vi.fn()} />);
    const buttons = screen.getAllByRole("button").filter((b) => b.hasAttribute("data-option-id"));
    expect(buttons.map((b) => b.textContent)).toEqual(["Yes", "Yes, and don't ask again（总是）"]);
  });

  it("倒计时到 expires_at，最后一分钟变红，到期后禁用选项", () => {
    vi.useFakeTimers({ now: NOW });
    renderWithProviders(<PermissionCard permission={permission({ expires_at: at(65_000) })} onDecide={vi.fn()} />);
    const timer = screen.getByRole("timer");
    expect(timer.textContent).toBe("1:05");
    expect(timer.className).toContain("amber");

    act(() => vi.advanceTimersByTime(10_000));
    expect(timer.textContent).toBe("0:55");
    expect(timer.className).toContain("red");

    act(() => vi.advanceTimersByTime(55_000));
    expect(timer.textContent).toBe("已超时");
    expect(screen.getByText("已超时，服务会按拒绝处理。")).toBeTruthy();
    const options = screen.getAllByRole("button").filter((b) => b.hasAttribute("data-option-id"));
    expect(options.every((b) => (b as HTMLButtonElement).disabled)).toBe(true);
  });

  it("点击选项提交 optionId，提交期间禁用所有选项", async () => {
    let resolve!: () => void;
    const onDecide = vi.fn(() => new Promise<void>((r) => (resolve = r)));
    renderWithProviders(<PermissionCard permission={permission({ expires_at: null })} onDecide={onDecide} />);
    expect(screen.queryByRole("timer")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Always allow/ }));
    expect(onDecide).toHaveBeenCalledWith("allow-always");
    const options = screen.getAllByRole("button").filter((b) => b.hasAttribute("data-option-id"));
    expect(options.every((b) => (b as HTMLButtonElement).disabled)).toBe(true);
    await act(async () => resolve());
  });

  it("提交失败时显示原因并恢复按钮", async () => {
    const onDecide = vi.fn().mockRejectedValue(new ApiError(409, "permission_not_pending", "审批项已经不是 pending"));
    renderWithProviders(<PermissionCard permission={permission({ expires_at: null })} onDecide={onDecide} />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    });
    expect(screen.getByRole("alert").textContent).toBe("这个审批已经有了结果。");
    expect((screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement).disabled).toBe(false);
  });
});
