/**
 * `sn-workbench acp` 的入口逻辑：解析参数、连接服务、在 stdio 上运行编辑器桥。
 *
 * 由 `sn-workbench acp [参数]` 以 `node clients/editor/dist/main.js [参数]` 启动，
 * 环境变量 `SN_WORKBENCH_HOME` 指向数据目录（执行计划 §11）。
 * stdout 只传输 ACP 消息，提示和日志一律写到 stderr。
 */
import type { Readable, Writable } from "node:stream";
import { parseArgs } from "node:util";
import { TIERS, errorMessage, type Tier, type WorkbenchClient } from "@snw/api-client";
import { connect, type Connection, type ConnectOptions } from "@snw/api-client/node";
import { Bridge, DEFAULT_VERSION, type BridgeApi } from "./bridge.js";
import { createLogger, LOG_PREFIX, type TextSink } from "./log.js";
import { serveStdio } from "./stdio.js";

export const DEFAULT_MODE: Tier = "ask";

export const USAGE = `用法：sn-workbench acp --agent <执行器> [--mode <权限档>] [--verbose]

在 stdio 上扮演 ACP agent，供 Zed 等编辑器使用；会话、审批和历史都由 sn-workbench 服务管理，
这些会话在网页和 TUI 里同样可见。

  --agent <id>     新建会话用的执行器（见网页的「执行器」页，或 GET /api/agents）
  --mode <权限档>  新建会话的权限档：${TIERS.join("、")}，默认 ${DEFAULT_MODE}
  --verbose        在 stderr 输出调试日志
  -h, --help       显示本说明

stdout 只传输 ACP 消息，日志一律写到 stderr。
`;

export interface CliArgs {
  agent: string;
  mode: Tier;
  verbose: boolean;
  help: boolean;
}

/** 参数错误，退出码 2。 */
export class UsageError extends Error {
  override name = "UsageError";
}

export function parseCliArgs(argv: readonly string[]): CliArgs {
  let values: { agent?: string; mode?: string; verbose?: boolean; help?: boolean };
  try {
    ({ values } = parseArgs({
      args: [...argv],
      options: {
        agent: { type: "string" },
        mode: { type: "string" },
        verbose: { type: "boolean" },
        help: { type: "boolean", short: "h" },
      },
      strict: true,
      allowPositionals: false,
    }));
  } catch (error) {
    throw new UsageError(`参数无效：${errorMessage(error)}`);
  }
  const help = values.help ?? false;
  const agent = values.agent?.trim() ?? "";
  if (!agent && !help) throw new UsageError("缺少 --agent：要用哪个执行器");
  const mode = values.mode ?? DEFAULT_MODE;
  if (!(TIERS as readonly string[]).includes(mode)) {
    throw new UsageError(`未知的权限档 ${mode}；可用的权限档：${TIERS.join("、")}`);
  }
  return { agent, mode: mode as Tier, verbose: values.verbose ?? false, help };
}

/** 桥需要的服务连接（`@snw/api-client/node` 的 Connection 的子集），测试时换成假的。 */
export interface ServiceConnection {
  client: BridgeApi & Pick<WorkbenchClient, "health">;
  subscribe: Connection["subscribe"];
  close(): Promise<void>;
}

export interface CliIo {
  stdin: Readable;
  stdout: Writable;
  stderr: TextSink;
  env: NodeJS.ProcessEnv;
  connect(options: ConnectOptions): Promise<ServiceConnection>;
}

function processIo(): CliIo {
  return { stdin: process.stdin, stdout: process.stdout, stderr: process.stderr, env: process.env, connect };
}

/** 运行编辑器桥，返回进程退出码：0 正常结束（编辑器关闭了连接），1 连不上服务，2 参数错误。 */
export async function main(argv: readonly string[], io: CliIo = processIo()): Promise<number> {
  let args: CliArgs;
  try {
    args = parseCliArgs(argv);
  } catch (error) {
    io.stderr.write(`${LOG_PREFIX}：${errorMessage(error)}\n\n${USAGE}`);
    return 2;
  }
  if (args.help) {
    io.stderr.write(USAGE);
    return 0;
  }
  const log = createLogger(io.stderr, { verbose: args.verbose });

  let service: ServiceConnection;
  let version: string;
  try {
    service = await io.connect({ env: io.env });
  } catch (error) {
    log.error(`连不上 sn-workbench 服务：${errorMessage(error)}`);
    return 1;
  }
  try {
    version = (await service.client.health()).version;
  } catch (error) {
    log.error(`sn-workbench 服务没有响应：${errorMessage(error)}`);
    await closeQuietly(service);
    return 1;
  }

  const bridge = new Bridge({
    api: service.client,
    subscribe: (sessionId, options) => service.subscribe(sessionId, options),
    agent: args.agent,
    mode: args.mode,
    log,
    version: version || DEFAULT_VERSION,
  });
  try {
    await serveStdio(bridge, io.stdin, io.stdout);
  } finally {
    await closeQuietly(service);
  }
  log.debug("编辑器关闭了连接，退出");
  return 0;
}

/** 关闭到服务的连接池；还有没完成的请求时最多等 1 秒。 */
async function closeQuietly(service: ServiceConnection): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    service.close().catch(() => {}),
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, 1000);
    }),
  ]);
  clearTimeout(timer);
}
