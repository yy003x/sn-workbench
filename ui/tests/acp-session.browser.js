async (page) => {
  const startUrl = new URL(page.url());
  const settings = new URLSearchParams(startUrl.hash.slice(1));
  const cwd = settings.get("cwd");
  const expected = settings.get("expected");
  if (startUrl.pathname !== "/tasks" || !cwd?.startsWith("/") || !expected) {
    throw new Error("从 /tasks 打开测试，片段参数 cwd 指向含 brief.md 的测试资料目录，expected 指定预期正文");
  }
  const goal = "只读取资料目录的 brief.md。把文件里的校验词原样写入本次 Attempt 的 result.md，交付正文只含校验词。";

  async function startTask(runner, instruction) {
    await page.getByRole("link", {name: "新建 ACP 任务"}).click();
    await page.getByLabel("资料目录").fill(cwd);
    await page.getByLabel("执行工具").selectOption(runner);
    await page.getByLabel("模型").fill(settings.get(runner + "Model") || "");
    await page.getByLabel("任务目标").fill(instruction);
    await page.getByRole("button", {name: "开始执行"}).click();
    await page.waitForURL(url => url.pathname === "/tasks/session" && !!url.searchParams.get("id"));
    const actualDirectory = page.getByLabel("任务资料目录");
    await actualDirectory.waitFor();
    if (await actualDirectory.textContent() !== cwd) throw new Error("执行目录与输入的物理路径不符");
    return page.url();
  }

  const completed = await startTask("pi", goal);
  const terminal = page.getByRole("heading", {level: 2, name: /^(已完成|失败|已停止|异常待恢复)$/});
  await terminal.waitFor({timeout: 180_000});
  if (await terminal.textContent() !== "已完成") throw new Error("任务未交付，请查看会话 " + completed);
  const sid = new URL(completed).searchParams.get("id");
  await page.getByRole("link", {name: "返回任务"}).click();
  await page.locator('main a[href*="' + sid + '"]').click();
  await page.reload();
  await page.getByRole("button", {name: "查看正文"}).click();
  const body = page.getByRole("region", {name: "交付正文"}).locator("pre");
  await body.waitFor();
  const preview = await body.textContent();
  if (page.url() !== completed || preview.trim() !== expected) throw new Error("刷新后的会话或交付正文有误");

  const [download] = await Promise.all([
    page.waitForEvent("download"), page.getByRole("link", {name: "下载", exact: true}).click()
  ]);
  const stream = await download.createReadStream();
  let content = "";
  for await (const chunk of stream) content += chunk.toString("utf8");
  if (download.suggestedFilename() !== "result.md" || content !== preview) throw new Error("浏览器下载与页面预览不一致");

  await page.getByRole("link", {name: "返回任务"}).click();
  const cancelled = await startTask("codex", "请使用 Codex 的权限请求工具申请对资料目录下 cancel-check.txt 的单次写权限。"
    + "等待操作者决定，获准后才能写文件并交付 result.md。");
  await page.getByRole("heading", {name: "权限请求", exact: true}).waitFor({timeout: 90_000});
  const note = "本次用来验证取消，后续步骤沿用这条补充要求。";
  await page.getByLabel("补充要求", {exact: true}).fill(note);
  await page.getByRole("button", {name: "发送补充要求"}).click();
  await page.getByText(note, {exact: true}).waitFor();
  await page.getByRole("button", {name: "取消执行"}).click();
  await page.getByRole("heading", {name: "已停止", exact: true}).waitFor({timeout: 90_000});
  await page.reload();
  await page.getByText(note, {exact: true}).waitFor();
  await page.getByRole("heading", {name: "已停止", exact: true}).waitFor();
  if (page.url() !== cancelled || await page.getByRole("link", {name: "下载", exact: true}).count()) {
    throw new Error("取消后会话或交付文件状态有误");
  }
  return {completed, downloaded: download.suggestedFilename(), result: content.trim(), cancelled};
}
