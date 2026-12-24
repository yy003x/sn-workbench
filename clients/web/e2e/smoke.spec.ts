/**
 * 网页冒烟（执行计划 §12）：登录、用目录浏览器选工作区、新建会话并看到流式文本、在 ask 下审批 edit-in
 * 并确认文件已写入、追问、取消、执行器页。另外覆盖几个错误和空状态：工作区不允许、执行器报错、没有可用权限档的执行器，
 * 以及切换模型和权限档、深色外观、关闭和删除会话。测试服务由 global-setup.ts 启动，执行器是 mock。
 * 每一步都截图，路径在测试结束时打印。
 */
import { mkdir, readFile } from "node:fs/promises";
import path from "node:path";
import { expect, test, type Locator, type Page } from "@playwright/test";
import { isolatedEnv, loginUrl, screenshot, smokeServer } from "./support";

test.skip(process.env.SNW_E2E_USER === "1", "SNW_E2E_USER=1 时只运行用户示例");

/** mock 执行器 edit-in 场景写入的内容。 */
const EDIT_CONTENT = "written by snw-mock-agent\n";
const SHOTS = "smoke";

function turns(page: Page): Locator {
  return page.getByTestId("turn");
}

/** 当前时间线里第 index 轮（从 1 开始）。 */
function turn(page: Page, index: number): Locator {
  return turns(page).filter({ hasText: `第 ${index} 轮` });
}

function messageText(scope: Locator): Promise<string> {
  return scope.getByTestId("agent-message").last().innerText();
}

async function sendFollowUp(page: Page, prompt: string): Promise<void> {
  const composer = page.getByRole("form", { name: "追问" });
  await composer.getByLabel("指令", { exact: true }).fill(prompt);
  await composer.getByRole("button", { name: /发送/ }).click();
}

test("网页冒烟：新建会话、流式输出、审批、追问、取消、执行器页", async ({ page }) => {
  const server = smokeServer();
  const workspace = path.join(server.workspaceRoot, "smoke");
  await mkdir(workspace, { recursive: true });
  const shots: string[] = [];

  await test.step("用一次性登录码登录", async () => {
    const url = await loginUrl(
      server.binary,
      ["--data-dir", server.dataDir, "--config", server.configFile],
      isolatedEnv(server.home),
    );
    expect(new URL(url).origin).toBe(server.baseUrl);
    await page.goto(url);
    await expect(page).toHaveURL(`${server.baseUrl}/`);
    await expect(page.getByRole("heading", { name: "会话" })).toBeVisible();
    await expect(page.getByText("还没有会话")).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "01-sessions-empty"));
  });

  await test.step("新建会话，看到流式文本", async () => {
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: "新建会话" }).click();
    await expect(page).toHaveURL(/\/new$/);
    const form = page.getByRole("form", { name: "新建会话" });
    await form.getByLabel("工作区", { exact: true }).fill(workspace);
    await expect(page.getByTestId("executor-mock")).toHaveAttribute("data-usable", "true");
    await form.getByRole("radio", { name: /Mock/ }).check();
    await form.getByRole("radio", { name: /逐项审批/ }).check();
    await form.getByLabel("指令", { exact: true }).fill("scenario:slow 4000");

    // 工作区不在允许的根目录内：服务拒绝，表单显示原因
    await form.getByLabel("工作区", { exact: true }).fill("/");
    await form.getByRole("button", { name: "创建并开始" }).click();
    const failure = form.getByRole("alert").filter({ hasText: "创建失败" });
    await expect(failure).toContainText("workspace_not_allowed");
    await expect(failure).toContainText("工作区不在允许的根目录内");
    shots.push(await screenshot(page, SHOTS, "02-new-session-error"));

    // 用目录浏览器选回工作区：输入框里的 "/" 在根目录之外，先显示错误，点根目录跳回，再点进 smoke
    await form.getByRole("button", { name: "浏览…" }).click();
    const browser = page.getByRole("dialog", { name: "选择工作区" });
    await expect(browser.getByText("打不开这个目录")).toBeVisible();
    await browser.getByRole("button", { name: server.workspaceRoot, exact: true }).click();
    await browser.getByRole("button", { name: "smoke", exact: true }).click();
    await expect(browser.getByLabel("目录路径")).toHaveValue(workspace);
    shots.push(await screenshot(page, SHOTS, "02-dir-browser"));
    await browser.getByRole("button", { name: "选择 smoke" }).click();
    await expect(browser).toBeHidden();
    await expect(form.getByLabel("工作区", { exact: true })).toHaveValue(workspace);
    shots.push(await screenshot(page, SHOTS, "02-new-session-form"));
    await form.getByRole("button", { name: "创建并开始" }).click();

    await expect(page).toHaveURL(/\/sessions\/ses_[A-Za-z0-9]+$/);
    const first = turn(page, 1);
    await expect(first.getByTestId("agent-message")).toContainText("tick 1");
    // 文本在轮次结束之前就在增长：还在运行时已经能看到后面的片段
    const early = (await messageText(first)).length;
    await expect.poll(async () => (await messageText(first)).length).toBeGreaterThan(early);
    await expect(first).toHaveAttribute("data-status", "running");
    shots.push(await screenshot(page, SHOTS, "03-streaming"));

    await expect(first).toHaveAttribute("data-status", "succeeded", { timeout: 30_000 });
    await expect(first.getByTestId("agent-message")).toContainText("tick 30");
  });

  await test.step("在 ask 下审批 edit-in，文件写入工作区", async () => {
    await sendFollowUp(page, "scenario:edit-in");
    const card = page.getByTestId("permission-card");
    await expect(card).toBeVisible();
    await expect(card).toContainText("Edit");
    await expect(card).toContainText("mock.txt");
    await expect(turn(page, 2)).toHaveAttribute("data-status", "awaiting_approval");
    await expect(page.getByRole("navigation", { name: "导航" }).getByLabel("1 个会话等待审批")).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "04-permission"));

    await card.locator('[data-option-id="allow-once"]').click();
    await expect(card).toBeHidden();
    const second = turn(page, 2);
    await expect(second).toHaveAttribute("data-status", "succeeded");
    await expect(second.getByTestId("agent-message")).toContainText("edit-in: allowed (allow-once)");
    await expect(second.getByTestId("permission-record")).toBeVisible();
    await expect(second.getByTestId("diff-view")).toBeVisible();
    expect(await readFile(path.join(workspace, "mock.txt"), "utf8")).toBe(EDIT_CONTENT);
    shots.push(await screenshot(page, SHOTS, "05-edit-allowed"));
  });

  await test.step("追问后取消", async () => {
    await sendFollowUp(page, "scenario:slow 60000");
    const third = turn(page, 3);
    await expect(third.getByTestId("agent-message")).toContainText("tick 1");
    await expect(third).toHaveAttribute("data-status", "running");
    await page.getByRole("button", { name: "取消", exact: true }).click();
    await expect(third).toHaveAttribute("data-status", "canceled");
    await expect(page.getByRole("button", { name: "取消", exact: true })).toBeHidden();
    shots.push(await screenshot(page, SHOTS, "06-canceled"));
  });

  await test.step("执行器报错时显示错误", async () => {
    await sendFollowUp(page, "scenario:error");
    const fourth = turn(page, 4);
    await expect(fourth).toHaveAttribute("data-status", "failed");
    const error = fourth.getByRole("alert");
    await expect(error).toContainText("执行器报错");
    await expect(error).toContainText("agent_error");
    shots.push(await screenshot(page, SHOTS, "07-turn-failed"));
  });

  await test.step("切换模型和权限档", async () => {
    const header = page.locator("header").filter({ has: page.getByRole("combobox", { name: "模型" }) });
    await header.getByRole("combobox", { name: "模型" }).click();
    await page.locator('[role="option"][data-value="mock-large"]').click();
    await expect(header.getByRole("combobox", { name: "模型" })).toContainText("Mock Large");
    await header.getByRole("combobox", { name: "权限档" }).click();
    await page.getByRole("option", { name: "只读" }).click();
    await expect(header.getByRole("combobox", { name: "权限档" })).toContainText("只读");
    await expect(header.getByRole("alert")).toHaveCount(0);
  });

  await test.step("会话列表", async () => {
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: /^会话/ }).click();
    await expect(page.getByTestId("session-row")).toHaveCount(1);
    await expect(page.getByTestId("session-row")).toContainText("scenario:slow 4000");
    shots.push(await screenshot(page, SHOTS, "08-sessions"));
  });

  await test.step("执行器页", async () => {
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: "执行器" }).click();
    await expect(page).toHaveURL(/\/agents$/);
    await expect(page.getByTestId("agent-mock")).toContainText("可用");
    await expect(page.getByTestId("agent-pyexample")).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "09-agents"));
  });

  await test.step("设置页和深色外观", async () => {
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: "设置" }).click();
    await expect(page.getByText(server.dataDir, { exact: true })).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "10-settings"));

    await page.emulateMedia({ colorScheme: "dark" });
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: /^会话/ }).click();
    await page.getByTestId("session-row").first().click();
    await expect(turn(page, 3)).toHaveAttribute("data-status", "canceled");
    // 重新打开会话：从头回放事件，工具调用、diff 和审批记录都在
    await expect(turn(page, 2).getByTestId("tool-call")).toBeVisible();
    await expect(turn(page, 2).getByTestId("diff-view")).toBeVisible();
    await expect(turn(page, 2).getByTestId("permission-record")).toBeVisible();
    await expect(page.locator("html")).toHaveClass(/dark/);
    shots.push(await screenshot(page, SHOTS, "11-session-dark"));
  });

  await test.step("关闭会话", async () => {
    await page.getByRole("button", { name: "关闭", exact: true }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "关闭会话" }).click();
    await expect(page.locator("header").getByText("已关闭", { exact: true })).toBeVisible();
    await expect(page.getByRole("form", { name: "追问" }).getByLabel("指令", { exact: true })).toBeDisabled();
    shots.push(await screenshot(page, SHOTS, "12-session-closed"));
  });

  await test.step("删除会话：确认后回到会话列表，再打开会话页显示不存在", async () => {
    const sessionUrl = page.url();
    await page.getByRole("button", { name: "删除", exact: true }).click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("不能恢复");
    shots.push(await screenshot(page, SHOTS, "13-session-delete-confirm"));
    await dialog.getByRole("button", { name: "删除会话" }).click();
    await expect(page).toHaveURL(`${server.baseUrl}/`);
    await expect(page.getByRole("heading", { name: "会话" })).toBeVisible();
    await expect(page.locator(`a[href="${new URL(sessionUrl).pathname}"]`)).toHaveCount(0);
    await page.goto(sessionUrl);
    await expect(page.getByText("会话不存在")).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "14-session-deleted"));
  });

  await test.step("没有可用权限档的执行器（在执行器列表里加一个只开放 full-access 的 pi）", async () => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.route("**/api/agents", async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { agents: Record<string, unknown>[] };
      const mock = body.agents.find((agent) => agent.id === "mock");
      body.agents.push({ ...mock, id: "pi", name: "Pi", modes: [], isolation: "partial", config_options: [], native_modes: [] });
      await route.fulfill({ response, json: body });
    });
    await page.goto(`${server.baseUrl}/new?agent=pi`);
    const pi = page.getByTestId("executor-pi");
    await expect(pi).toHaveAttribute("data-usable", "false");
    await expect(pi).toContainText("没有可用的权限档");
    await expect(page.getByTestId("no-tier")).toContainText("policy.allow_full_access");
    await expect(page.getByText("还需要：换一个有可用权限档的执行器")).toBeVisible();
    shots.push(await screenshot(page, SHOTS, "15-no-tier-form"));

    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: "执行器" }).click();
    await expect(page.getByTestId("agent-pi").getByTestId("no-tier")).toBeVisible();
    await page.getByTestId("agent-pi").scrollIntoViewIfNeeded();
    shots.push(await screenshot(page, SHOTS, "16-no-tier-agents"));
    await page.unroute("**/api/agents");
  });

  test.info().annotations.push({ type: "screenshots", description: shots.join("\n") });
  console.log(`截图：\n  ${shots.join("\n  ")}`);
});
