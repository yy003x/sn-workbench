/**
 * 终端程序的入口逻辑：把子命令分发到 run 或 tui，返回进程退出码。
 * 由 `sn-workbench run …`、`sn-workbench tui …` 启动（服务层设置好 SN_WORKBENCH_HOME 后用 node 接管进程）。
 */
import { serviceConnector } from "./lib/connect.js";
import type { SignalName, TerminalIo } from "./lib/io.js";

export const USAGE = `用法：
  sn-workbench run --agent <id> [选项] <指令>   执行一轮任务，过程写到 stderr，结果写到 stdout
  sn-workbench tui [--tcp]                      打开终端界面：会话列表、详情、新建、审批

查看 run 的全部选项：sn-workbench run --help
`;

/** 生产环境的输入输出：process 的标准输入输出、环境变量、信号和 api-client 的 connect。 */
export function processIo(): TerminalIo {
  return {
    stdin: process.stdin,
    stdout: process.stdout,
    stderr: process.stderr,
    env: process.env,
    cwd: process.cwd(),
    connect: serviceConnector(process.env),
    onSignal(signal: SignalName, handler: () => void) {
      process.on(signal, handler);
      return () => {
        process.off(signal, handler);
      };
    },
  };
}

export async function main(argv: readonly string[], io: TerminalIo = processIo()): Promise<number> {
  const [command, ...rest] = argv;
  switch (command) {
    case "run": {
      const { runMain } = await import("./run/index.js");
      return runMain(rest, io);
    }
    case "tui": {
      // React 和 Ink 在开发模式下更慢、还会输出调试信息；终端界面默认用生产模式
      io.env.NODE_ENV ??= "production";
      const { tuiMain } = await import("./tui/index.js");
      return tuiMain(rest, io);
    }
    case "help":
    case "-h":
    case "--help":
      io.stdout.write(USAGE);
      return 0;
    case undefined:
      io.stderr.write(USAGE);
      return 2;
    default:
      io.stderr.write(`sn-workbench：不认识的子命令 ${JSON.stringify(command)}\n\n${USAGE}`);
      return 2;
  }
}
