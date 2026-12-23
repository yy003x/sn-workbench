/**
 * Playwright 测试的公共部分：输出目录、截图、登录网址、全局 setup 传给测试的测试服务信息。
 */
import { execFile } from "node:child_process";
import { mkdir } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import type { Page } from "@playwright/test";

const execFileAsync = promisify(execFile);

/** 截图和 Playwright 输出的目录：系统临时目录下的 snw-e2e-web，可以用 SNW_E2E_OUTPUT_DIR 换位置。 */
export function outputRoot(): string {
  return process.env.SNW_E2E_OUTPUT_DIR || path.join(os.tmpdir(), "snw-e2e-web");
}

/** 保存整页截图到 `<输出目录>/<group>/<name>.png`，返回路径。 */
export async function screenshot(page: Page, group: string, name: string): Promise<string> {
  const dir = path.join(outputRoot(), group);
  await mkdir(dir, { recursive: true });
  const file = path.join(dir, `${name}.png`);
  // 过渡动画快进到结束，截到的是稳定的画面
  await page.screenshot({ path: file, fullPage: true, animations: "disabled" });
  return file;
}

/**
 * 运行 `sn-workbench [全局参数] open --print-url`，返回一次性登录网址（60 秒内有效）。
 * 网址只交给浏览器，不打印、不写日志。
 */
export async function loginUrl(binary: string, globalArgs: readonly string[], env: NodeJS.ProcessEnv): Promise<string> {
  const { stdout } = await execFileAsync(binary, [...globalArgs, "open", "--print-url"], { env, timeout: 30_000 });
  const url = stdout.trim().split("\n").at(-1)?.trim() ?? "";
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    throw new Error("open --print-url 没有输出网址");
  }
  if (parsed.pathname !== "/auth") throw new Error(`open --print-url 输出的不是登录网址（路径为 ${parsed.pathname}）`);
  return url;
}

/** 全局 setup 启动的测试服务，通过环境变量传给测试进程。 */
export interface SmokeServer {
  /** `http://127.0.0.1:<端口>` */
  baseUrl: string;
  binary: string;
  dataDir: string;
  configFile: string;
  /** 服务进程的 HOME（空的临时目录） */
  home: string;
  /** 允许的工作区根目录 */
  workspaceRoot: string;
}

const SMOKE_ENV: Record<keyof SmokeServer, string> = {
  baseUrl: "SNW_E2E_BASE_URL",
  binary: "SNW_E2E_BINARY",
  dataDir: "SNW_E2E_DATA_DIR",
  configFile: "SNW_E2E_CONFIG_FILE",
  home: "SNW_E2E_HOME",
  workspaceRoot: "SNW_E2E_WORKSPACE_ROOT",
};

/** 全局 setup 调用：把测试服务的信息写进环境变量，测试进程会继承。 */
export function exportSmokeServer(server: SmokeServer): void {
  for (const [key, name] of Object.entries(SMOKE_ENV) as [keyof SmokeServer, string][]) {
    process.env[name] = server[key];
  }
}

/** 测试里读取全局 setup 启动的测试服务。 */
export function smokeServer(): SmokeServer {
  const out: Partial<SmokeServer> = {};
  for (const [key, name] of Object.entries(SMOKE_ENV) as [keyof SmokeServer, string][]) {
    const value = process.env[name];
    if (!value) throw new Error(`缺少环境变量 ${name}：测试服务由 e2e/global-setup.ts 启动，请用 playwright test 运行`);
    out[key] = value;
  }
  return out as SmokeServer;
}

/** 调用 sn-workbench 子命令时的环境：去掉 SN_WORKBENCH_* 变量，HOME 换成测试服务的临时目录。 */
export function isolatedEnv(home: string): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [name, value] of Object.entries(process.env)) {
    if (!name.startsWith("SN_WORKBENCH_")) env[name] = value;
  }
  env.HOME = home;
  return env;
}
