/**
 * 端到端测试的工具：在临时目录里启动真实的服务（mock 执行器），通过 bin/sn-workbench 运行 run。
 * 数据目录和配置都显式指向测试服务，不会碰 ~/.sn/workbench，也不会启动默认配置的服务。
 */
import { spawn } from "node:child_process";
import { access } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { findRepoRoot, startTestServer, type TestServer, type TestServerOptions } from "@snw/api-client/testing";

export const repoRoot = findRepoRoot(path.dirname(fileURLToPath(import.meta.url)));

/** 启动测试服务；run 还需要构建好的终端客户端。 */
export async function startServer(options: Omit<TestServerOptions, "root"> = {}): Promise<TestServer> {
  const mainJs = path.join(repoRoot, "clients", "terminal", "dist", "main.js");
  try {
    await access(mainJs);
  } catch {
    throw new Error(`缺少 ${mainJs}（先运行 make build）`);
  }
  return startTestServer({ root: repoRoot, ...options });
}

export interface CliResult {
  code: number | null;
  signal: NodeJS.Signals | null;
  stdout: string;
  stderr: string;
}

export interface CliOptions {
  /** 工作目录，默认是测试服务的工作区根目录。 */
  cwd?: string;
  /** 写到标准输入的内容；标准输入总是管道（不是终端），写完就关闭。 */
  input?: string;
  /** stderr 里出现这段文字后给进程发信号。 */
  signal?: { when: string | RegExp; name: NodeJS.Signals };
  /** 超时后 SIGKILL 并让测试失败，默认 60 秒。 */
  timeoutMs?: number;
}

/** 测试进程的环境变量：去掉 SN_WORKBENCH_*，HOME 指向测试服务的临时 HOME。 */
export function cliEnv(server: TestServer): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const [name, value] of Object.entries(process.env)) {
    if (!name.startsWith("SN_WORKBENCH_")) env[name] = value;
  }
  env.HOME = server.home;
  return env;
}

/** `sn-workbench --data-dir <dataDir> --config <configFile> run <args>`。 */
export function runCli(server: TestServer, args: readonly string[], options: CliOptions = {}): Promise<CliResult> {
  return new Promise((resolve, reject) => {
    const child = spawn(server.binary, ["--data-dir", server.dataDir, "--config", server.configFile, "run", ...args], {
      cwd: options.cwd ?? server.workspaceRoot,
      env: cliEnv(server),
      stdio: ["pipe", "pipe", "pipe"],
    });
    let stdout = "";
    let stderr = "";
    let signaled = false;
    child.stdout.setEncoding("utf8").on("data", (chunk: string) => (stdout += chunk));
    child.stderr.setEncoding("utf8").on("data", (chunk: string) => {
      stderr += chunk;
      const signal = options.signal;
      if (signal && !signaled && (typeof signal.when === "string" ? stderr.includes(signal.when) : signal.when.test(stderr))) {
        signaled = true;
        child.kill(signal.name);
      }
    });
    child.stdin.on("error", () => {});
    child.stdin.end(options.input ?? "");
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new Error(`sn-workbench run ${args.join(" ")} 超时\nstdout:\n${stdout}\nstderr:\n${stderr}\n服务输出：\n${server.output()}`));
    }, options.timeoutMs ?? 60_000);
    child.once("error", (error) => {
      clearTimeout(timer);
      reject(error);
    });
    child.once("close", (code, signal) => {
      clearTimeout(timer);
      resolve({ code, signal, stdout, stderr });
    });
  });
}

/** 从 run 写在 stderr 开头的说明里取会话 id。 */
export function sessionIdOf(stderr: string): string {
  const match = /会话 (\S+) ·/.exec(stderr);
  if (!match) throw new Error(`stderr 里没有会话 id：\n${stderr}`);
  return match[1]!;
}

/** 失败时把输出带上，方便排查。 */
export function describeRun(result: CliResult): string {
  return `退出码 ${result.code}（信号 ${result.signal}）\nstdout:\n${result.stdout}\nstderr:\n${result.stderr}`;
}
