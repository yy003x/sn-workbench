/**
 * 用户示例（执行计划 T11）：在网页里用真实的 Claude Code 看一遍当前项目。
 *
 * 只在 SNW_E2E_USER=1 时运行：连接已经在运行的真实服务（默认数据目录，先运行 `make start`），
 * 会调用模型、产生费用。用 `make e2e-user` 运行。可以用环境变量调整：
 * - SNW_E2E_MODEL：模型的取值。默认从 Claude 当前的模型列表里按显示名选 Opus 5.5（列表里有
 *   claude-opus-5-5 时用它）：取值会变，例如别名 opus 在同一天里先后显示为 Opus 5.5 和 Opus 5.6；
 * - SNW_E2E_WORKSPACE：工作区，默认仓库根目录。
 */
import { execFile } from "node:child_process";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test } from "@playwright/test";
import { findRepoRoot } from "@snw/api-client/testing";
import { loginUrl, screenshot } from "./support";

const execFileAsync = promisify(execFile);

const AGENT = "claude";
const MODEL_NAME = "Opus 5.5";
const PINNED_MODEL = "claude-opus-5-5";
const PROMPT = "看看当前项目实现了什么";
const TURN_TIMEOUT_MS = 15 * 60_000;

test.skip(process.env.SNW_E2E_USER !== "1", "设置 SNW_E2E_USER=1 才运行：连接真实服务，会产生费用");

type ModelValue = { value: string; name: string };
type AgentsBody = {
  agents: {
    id: string;
    available: boolean;
    config_options: { category?: string | null; options: ModelValue[] }[];
  }[];
};

/** 从探测结果里找 Opus 5.5 的取值：有固定版本的取值时用它，否则按显示名找。 */
function pickModel(body: AgentsBody): string {
  const agent = body.agents.find((item) => item.id === AGENT);
  if (!agent?.available) throw new Error(`执行器 ${AGENT} 不可用`);
  const values = agent.config_options.filter((option) => option.category === "model").flatMap((option) => option.options);
  const picked =
    values.find((item) => item.value === PINNED_MODEL) ?? values.find((item) => item.name.trim() === MODEL_NAME);
  if (!picked) {
    const listing = values.map((item) => `${item.value}（${item.name}）`).join("、");
    throw new Error(`执行器 ${AGENT} 的模型列表里没有 ${MODEL_NAME}，可选：${listing}`);
  }
  return picked.value;
}

test("用户示例：网页里用 Claude Code 看看当前项目实现了什么", async ({ page }) => {
  test.setTimeout(TURN_TIMEOUT_MS + 5 * 60_000);
  const root = findRepoRoot();
  const binary = path.join(root, "bin", "sn-workbench");
  const workspace = process.env.SNW_E2E_WORKSPACE || root;

  await test.step("登录真实服务", async () => {
    // 服务不在运行时 open 会自己启动服务：这里要求先用 make start 启动
    try {
      await execFileAsync(binary, ["status"], { timeout: 30_000 });
    } catch {
      throw new Error("真实服务没有在运行：先运行 make start");
    }
    await page.goto(await loginUrl(binary, [], process.env));
    await expect(page.getByRole("heading", { name: "会话" })).toBeVisible();
  });

  let model = process.env.SNW_E2E_MODEL ?? "";
  if (!model) {
    await test.step(`在探测结果里找 ${MODEL_NAME} 的取值`, async () => {
      // page.request 带着浏览器里的登录 cookie
      const response = await page.request.get(new URL("/api/agents", page.url()).toString());
      expect(response.ok()).toBe(true);
      model = pickModel((await response.json()) as AgentsBody);
    });
  }
  console.log(`模型：${model}`);

  await test.step("填写新建会话表单并提交", async () => {
    await page.getByRole("navigation", { name: "导航" }).getByRole("link", { name: "新建会话" }).click();
    const form = page.getByRole("form", { name: "新建会话" });
    await expect(page.getByTestId(`executor-${AGENT}`)).toHaveAttribute("data-usable", "true");
    await form.getByLabel("工作区", { exact: true }).fill(workspace);
    await form.getByRole("radio", { name: /Claude Code/ }).check();
    await form.getByRole("combobox", { name: "模型" }).click();
    await expect(page.getByRole("listbox")).toBeVisible();
    const option = page.locator(`[role="option"][data-value="${model}"]`);
    if ((await option.count()) === 0) {
      const values = await page.locator('[role="option"][data-value]').evaluateAll((nodes) =>
        nodes.map((node) => node.getAttribute("data-value")).filter(Boolean),
      );
      throw new Error(`执行器 ${AGENT} 没有模型 ${model}，可选值：${values.join("、")}（先在执行器页重新探测）`);
    }
    await option.click();
    await form.getByRole("radio", { name: /只读/ }).check();
    await form.getByLabel("指令", { exact: true }).fill(PROMPT);
    await form.getByRole("button", { name: "创建并开始" }).click();
    await expect(page).toHaveURL(/\/sessions\/ses_[A-Za-z0-9]+$/);
  });

  const sessionId = new URL(page.url()).pathname.split("/").at(-1) ?? "";
  console.log(`用户示例会话：${sessionId}`);
  test.info().annotations.push({ type: "session", description: sessionId });

  await test.step("等这一轮结束（最多 15 分钟），结果不为空", async () => {
    const first = page.getByTestId("turn").filter({ hasText: "第 1 轮" });
    await expect(first).toHaveAttribute("data-status", /^(succeeded|failed|canceled|interrupted)$/, {
      timeout: TURN_TIMEOUT_MS,
    });
    const file = await screenshot(page, "user-example", sessionId);
    console.log(`截图：${file}`);
    await expect(first).toHaveAttribute("data-status", "succeeded");

    const response = await page.request.get(new URL(`/api/sessions/${sessionId}`, page.url()).toString());
    expect(response.ok()).toBe(true);
    const detail = (await response.json()) as { turns: { status: string; result_text: string | null }[] };
    expect(detail.turns[0]?.status).toBe("succeeded");
    expect(detail.turns[0]?.result_text?.trim()).toBeTruthy();
    expect((await first.getByTestId("agent-message").last().innerText()).trim()).not.toBe("");
  });
});
