/**
 * 全局 setup：用临时数据目录、测试注册表（mock 和 pyexample）启动一个开了 TCP 的测试服务，
 * 测试结束后停止并删除临时目录。服务的输出写到输出目录的 smoke/server.log，便于排查。
 *
 * SNW_E2E_USER=1 时只跑用户示例（连接真实服务），不启动测试服务。
 */
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { findRepoRoot, startTestServer } from "@snw/api-client/testing";
import { exportSmokeServer, outputRoot } from "./support";

export default async function globalSetup(): Promise<(() => Promise<void>) | undefined> {
  if (process.env.SNW_E2E_USER === "1") return undefined;

  const server = await startTestServer({ root: findRepoRoot(), tcp: true });
  if (!server.tcpUrl) {
    await server.stop();
    throw new Error("测试服务没有开 TCP");
  }
  exportSmokeServer({
    baseUrl: server.tcpUrl,
    binary: server.binary,
    dataDir: server.dataDir,
    configFile: server.configFile,
    home: server.home,
    workspaceRoot: server.workspaceRoot,
  });

  return async () => {
    const log = path.join(outputRoot(), "smoke", "server.log");
    await mkdir(path.dirname(log), { recursive: true });
    await writeFile(log, server.output());
    await server.stop();
  };
}
