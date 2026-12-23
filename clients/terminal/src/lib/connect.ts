/** 连接服务：默认走 Unix socket，`--tcp` 时走 TCP 并带 token（都由 api-client 的 connect 完成）。 */
import { connect, NotRunningError } from "@snw/api-client/node";
import { describeError } from "./format.js";
import type { ConnectFn, ServiceConnection } from "./io.js";

/** 生产环境的 connect：数据目录取 SN_WORKBENCH_HOME（由 sn-workbench 启动交互层时设置），没有时用默认目录。 */
export function serviceConnector(env: NodeJS.ProcessEnv): ConnectFn {
  return async ({ tcp }) => (await connect({ tcp, env })) satisfies ServiceConnection;
}

/** 连不上服务时给人看的说明。 */
export function connectErrorText(error: unknown): string {
  if (error instanceof NotRunningError) return error.message;
  const text = describeError(error);
  return text.startsWith("连不上服务") ? text : `连不上服务：${text}`;
}
