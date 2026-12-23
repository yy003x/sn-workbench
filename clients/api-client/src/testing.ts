/**
 * 测试专用入口：在临时目录里启动一个真实的 `sn-workbench serve`，执行器注册表换成测试用的 mock 和 pyexample
 * （执行计划 §5、§12）。只用于测试，不碰真实的数据目录 `~/.sn/workbench`。
 */
import { spawn, type ChildProcess } from "node:child_process";
import { existsSync, realpathSync } from "node:fs";
import { access, mkdir, mkdtemp, realpath, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { Agent, fetch as undiciFetch } from "undici";
import { readEndpoint, readToken, type Endpoint } from "./node.js";

export interface TestServerOptions {
  /** 仓库根目录：可执行文件、mock 和 pyexample 都从这里找。 */
  root: string;
  /** 为 true 时在 127.0.0.1 的空闲端口上开 TCP。 */
  tcp?: boolean;
  /** policy.allow_full_access，测试 full-access 时打开。 */
  allowFullAccess?: boolean;
  /** policy.allow_fetch。 */
  allowFetch?: boolean;
  /** limits.approval_timeout，例如 `1s`。 */
  approvalTimeout?: string;
  /** 其余 limits 字段，原样写进配置。 */
  limits?: Record<string, string | number>;
  /** 可执行文件，默认 `<root>/bin/sn-workbench`。 */
  binary?: string;
  /** 额外的环境变量（会传给服务，服务再按白名单传给执行器）。 */
  env?: Record<string, string>;
  /** 等待服务就绪的时间，默认 20 秒。 */
  startTimeoutMs?: number;
  /** 为 true 时 stop() 之后保留临时目录，便于排查。 */
  keep?: boolean;
}

export interface TestServer {
  root: string;
  binary: string;
  /** 临时目录（`/tmp/snw-…`），其他目录都在它下面。 */
  base: string;
  dataDir: string;
  /** Unix socket 的路径。 */
  socket: string;
  /** `http://127.0.0.1:<端口>`；没有开 TCP 时为 undefined。 */
  tcpUrl?: string;
  /** TCP 用的 token。 */
  token: string;
  /** 允许的工作区根目录（已解析符号链接）。 */
  workspaceRoot: string;
  /** 服务进程的 HOME（空的临时目录）。 */
  home: string;
  configFile: string;
  agentsFile: string;
  /** mock 执行器保存会话状态的目录（SNW_MOCK_STATE_DIR）。 */
  mockStateDir: string;
  endpoint: Endpoint;
  /** 在工作区根目录下新建一个目录，返回它的绝对路径。 */
  makeWorkspace(name?: string): Promise<string>;
  /** 服务进程最近的 stdout 和 stderr。 */
  output(): string;
  /** 结束服务（SIGTERM，超时后 SIGKILL）并删除临时目录。可以重复调用。 */
  stop(): Promise<void>;
}

/** 注册表里一个执行器的条目，字段和服务层的严格解析器一致（§5）。 */
export interface RegistryAgent {
  id: string;
  name: string;
  command: string;
  args: string[];
  requires: string[];
  env: { pass: string[]; set: Record<string, string> };
  modes: Record<string, { acp_mode?: string; config?: Record<string, string | number | boolean> }>;
  sandboxed_exec: boolean;
  isolation: "full" | "partial";
  install_hint: string;
  notes: string;
}

/** 测试用的执行器注册表：mock（TS）和 pyexample（Python）。 */
export function testRegistry(root: string, mockStateDir: string): { agents: RegistryAgent[] } {
  return {
    agents: [
      {
        id: "mock",
        name: "Mock",
        command: "node",
        args: [path.join(root, "agents", "typescript", "mock", "dist", "main.js")],
        requires: [],
        env: { pass: [], set: { SNW_MOCK_STATE_DIR: mockStateDir } },
        modes: {
          "read-only": { acp_mode: "plan", config: {} },
          "workspace-write": { acp_mode: "acceptEdits", config: {} },
          ask: { acp_mode: "default", config: {} },
          "full-access": { acp_mode: "default", config: {} },
        },
        sandboxed_exec: false,
        isolation: "full",
        install_hint: "make setup && make build-agents",
        notes: "测试用的 TypeScript mock 执行器",
      },
      {
        id: "pyexample",
        name: "Python Example",
        command: path.join(root, "agents", "python", ".venv", "bin", "snw-example-agent"),
        args: [],
        requires: [],
        env: { pass: [], set: {} },
        modes: {
          "read-only": { config: {} },
          "workspace-write": { config: {} },
          ask: { config: {} },
        },
        sandboxed_exec: false,
        isolation: "full",
        install_hint: "make setup",
        notes: "测试用的 Python 示例执行器",
      },
    ],
  };
}

/** 测试服务的配置文件内容。 */
export function testConfig(options: {
  root: string;
  agentsFile: string;
  workspaceRoot: string;
  tcp?: boolean;
  allowFullAccess?: boolean;
  allowFetch?: boolean;
  approvalTimeout?: string;
  limits?: Record<string, string | number>;
}): Record<string, unknown> {
  const limits: Record<string, string | number> = { ...options.limits };
  if (options.approvalTimeout) limits.approval_timeout = options.approvalTimeout;
  return {
    listen: { tcp: options.tcp ? "127.0.0.1:0" : "", unix: "" },
    root_dir: options.root,
    workspace_roots: [options.workspaceRoot],
    agents_file: options.agentsFile,
    policy: { allow_full_access: options.allowFullAccess ?? false, allow_fetch: options.allowFetch ?? false },
    ...(Object.keys(limits).length > 0 ? { limits } : {}),
  };
}

/** 依赖的构建产物，缺少时直接失败并提示怎么补齐（不跳过测试）。 */
export function requiredArtifacts(root: string, binary: string): { path: string; hint: string }[] {
  return [
    { path: binary, hint: "make build" },
    { path: path.join(root, "agents", "typescript", "mock", "dist", "main.js"), hint: "make setup && make build-agents" },
    { path: path.join(root, "agents", "python", ".venv", "bin", "snw-example-agent"), hint: "make setup" },
  ];
}

/** 从 start 向上找到仓库根目录（含 apps/go.mod 的目录），返回解析过符号链接的路径。 */
export function findRepoRoot(start: string = process.cwd()): string {
  let dir = path.resolve(start);
  for (;;) {
    if (existsSync(path.join(dir, "apps", "go.mod")) && existsSync(path.join(dir, "clients"))) {
      return realpathSync(dir);
    }
    const parent = path.dirname(dir);
    if (parent === dir) throw new Error(`从 ${start} 向上找不到仓库根目录（含 apps/go.mod 的目录）`);
    dir = parent;
  }
}

const OUTPUT_LIMIT = 64 * 1024;

export async function startTestServer(options: TestServerOptions): Promise<TestServer> {
  const root = await realpath(options.root);
  const binary = options.binary ?? path.join(root, "bin", "sn-workbench");
  const missing: string[] = [];
  for (const artifact of requiredArtifacts(root, binary)) {
    try {
      await access(artifact.path);
    } catch {
      missing.push(`${artifact.path}（先运行 ${artifact.hint}）`);
    }
  }
  if (missing.length > 0) {
    throw new Error(`测试服务缺少构建产物：\n  ${missing.join("\n  ")}`);
  }

  // macOS 的 Unix socket 路径不能超过 104 字节，所以放在 /tmp 下的短路径里
  const base = await realpath(await mkdtemp("/tmp/snw-"));
  const dataDir = path.join(base, "data");
  const home = path.join(base, "home");
  const workspaceRoot = path.join(base, "ws");
  const mockStateDir = path.join(base, "mock-state");
  const configFile = path.join(base, "config.yaml");
  const agentsFile = path.join(base, "agents.yaml");
  await mkdir(dataDir, { mode: 0o700 });
  for (const dir of [home, workspaceRoot, mockStateDir]) await mkdir(dir, { recursive: true });

  // JSON 是合法的 YAML，服务层的严格解析器可以直接读取
  await writeFile(agentsFile, `${JSON.stringify(testRegistry(root, mockStateDir), null, 2)}\n`, { mode: 0o600 });
  await writeFile(
    configFile,
    `${JSON.stringify(testConfig({ ...options, root, agentsFile, workspaceRoot }), null, 2)}\n`,
    { mode: 0o600 },
  );

  const env: NodeJS.ProcessEnv = {};
  for (const [name, value] of Object.entries(process.env)) {
    if (!name.startsWith("SN_WORKBENCH_")) env[name] = value;
  }
  Object.assign(env, { HOME: home }, options.env);

  let output = "";
  const append = (chunk: Buffer) => {
    output = (output + chunk.toString("utf8")).slice(-OUTPUT_LIMIT);
  };
  const child = spawn(binary, ["--data-dir", dataDir, "--config", configFile, "serve"], {
    cwd: base,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stdout?.on("data", append);
  child.stderr?.on("data", append);
  const exited = new Promise<number | null>((resolve) => {
    child.once("exit", (code, signal) => resolve(code ?? (signal ? -1 : null)));
    child.once("error", (error) => {
      append(Buffer.from(`启动失败：${error.message}\n`));
      resolve(-1);
    });
  });
  const killOnExit = () => child.kill("SIGKILL");
  process.once("exit", killOnExit);

  let stopped = false;
  const stop = async () => {
    if (stopped) return;
    stopped = true;
    process.removeListener("exit", killOnExit);
    await terminate(child, exited);
    if (!options.keep) await rm(base, { recursive: true, force: true });
  };

  try {
    const endpoint = await waitReady(dataDir, exited, options.startTimeoutMs ?? 20_000, () => output);
    const token = await readToken(dataDir);
    let counter = 0;
    return {
      root,
      binary,
      base,
      dataDir,
      socket: endpoint.unix,
      ...(endpoint.tcp ? { tcpUrl: `http://${endpoint.tcp}` } : {}),
      token,
      workspaceRoot,
      home,
      configFile,
      agentsFile,
      mockStateDir,
      endpoint,
      makeWorkspace: async (name) => {
        const dir = path.join(workspaceRoot, name ?? `ws-${++counter}`);
        await mkdir(dir, { recursive: true });
        return realpath(dir);
      },
      output: () => output,
      stop,
    };
  } catch (error) {
    await stop();
    throw error;
  }
}

/** 等 endpoint.json 出现、再通过 Unix socket 请求 /api/health 成功。 */
async function waitReady(
  dataDir: string,
  exited: Promise<number | null>,
  timeoutMs: number,
  output: () => string,
): Promise<Endpoint> {
  const deadline = Date.now() + timeoutMs;
  let exitCode: number | null | undefined;
  void exited.then((code) => {
    exitCode = code;
  });
  let lastError: unknown;
  while (Date.now() < deadline) {
    if (exitCode !== undefined) {
      throw new Error(`测试服务启动后立即退出（退出码 ${exitCode}）：\n${output()}`);
    }
    try {
      const endpoint = await readEndpoint(dataDir);
      const agent = new Agent({ connect: { socketPath: endpoint.unix } });
      try {
        const response = await undiciFetch("http://local/api/health", {
          dispatcher: agent,
          signal: AbortSignal.timeout(2000),
        });
        if (response.ok) return endpoint;
        lastError = new Error(`/api/health 返回 ${response.status}`);
      } finally {
        await agent.close();
      }
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(
    `测试服务在 ${timeoutMs} 毫秒内没有就绪：${(lastError as Error | undefined)?.message ?? "未知原因"}\n${output()}`,
  );
}

async function terminate(child: ChildProcess, exited: Promise<number | null>): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) return;
  child.kill("SIGTERM");
  const timeout = new Promise<"timeout">((resolve) => setTimeout(() => resolve("timeout"), 15_000).unref());
  if ((await Promise.race([exited, timeout])) === "timeout") {
    child.kill("SIGKILL");
    await exited;
  }
}
