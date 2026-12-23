/** `sn-workbench tui` 的入口：连接服务，用 Ink 在终端的备用屏幕上渲染界面。 */
import { parseArgs } from "node:util";
import { render } from "ink";
import { connectErrorText } from "../lib/connect.js";
import { colorEnabled, type ServiceConnection, type TerminalIo } from "../lib/io.js";
import { App } from "./app.js";

export const TUI_USAGE = `用法：sn-workbench tui [--tcp]

终端界面：会话列表（待审批的排在最前，可按状态和执行器筛选）、会话详情（实时过程）、新建会话、审批、取消、追问。

选项：
  --tcp        通过 TCP 连接服务（带 token），默认走 Unix socket
  -h, --help   显示帮助

快捷键：n 新建 · 回车 打开 · c 取消 · / 追问 · q 返回或退出
审批：a 允许（仅本次） · d 拒绝（仅本次） · 1-9 选择具体选项
`;

export async function tuiMain(argv: readonly string[], io: TerminalIo): Promise<number> {
  let tcp = false;
  try {
    const { values } = parseArgs({
      args: [...argv],
      strict: true,
      allowPositionals: false,
      options: { tcp: { type: "boolean" }, help: { type: "boolean", short: "h" } },
    });
    if (values.help) {
      io.stdout.write(TUI_USAGE);
      return 0;
    }
    tcp = values.tcp ?? false;
  } catch (error) {
    io.stderr.write(`sn-workbench tui：${error instanceof Error ? error.message : String(error)}\n\n${TUI_USAGE}`);
    return 2;
  }
  if (!io.stdin.isTTY || !io.stdout.isTTY) {
    io.stderr.write("sn-workbench tui：需要在终端里运行（标准输入和标准输出都要是终端）；在脚本里请用 sn-workbench run\n");
    return 2;
  }

  let connection: ServiceConnection | undefined;
  try {
    connection = await io.connect({ tcp });
    await connection.client.health();
  } catch (error) {
    io.stderr.write(`${connectErrorText(error)}\n`);
    await connection?.close().catch(() => {});
    return 1;
  }
  try {
    const instance = render(
      <App
        client={connection.client}
        subscribe={connection.subscribe}
        cwd={io.cwd}
        color={colorEnabled(io.stdout, io.env)}
      />,
      {
        stdin: io.stdin,
        stdout: io.stdout as NodeJS.WriteStream,
        stderr: io.stderr as NodeJS.WriteStream,
        // 上面已经确认是终端：不让 CI 环境变量把界面变成只在退出时输出一次
        interactive: true,
        alternateScreen: true,
        exitOnCtrlC: true,
      },
    );
    await instance.waitUntilExit();
    return 0;
  } finally {
    await Promise.race([connection.close().catch(() => {}), new Promise((resolve) => setTimeout(resolve, 1000).unref())]);
  }
}
