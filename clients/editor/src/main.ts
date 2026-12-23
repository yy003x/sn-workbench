/**
 * 编辑器 ACP 桥的进程入口：`node clients/editor/dist/main.js --agent <id> [--mode <权限档>]`。
 * 通常由 `sn-workbench acp` 启动。
 */
import { main } from "./cli.js";
import { LOG_PREFIX } from "./log.js";

// stdout 只传输 ACP 消息：万一有依赖用 console.log 之类输出，也改写到 stderr
console.log = console.error;
console.info = console.error;
console.debug = console.error;

// 个别请求的意外错误不能让桥退出，编辑器里的会话还要继续用
process.on("unhandledRejection", (reason) => {
  const text = reason instanceof Error ? (reason.stack ?? reason.message) : String(reason);
  process.stderr.write(`${LOG_PREFIX}：错误：未处理的异常：${text}\n`);
});

const code = await main(process.argv.slice(2));
process.exitCode = code;
// 连接结束后如果还有没完成的请求（例如正在等执行器探测），最多再等 2 秒就退出
setTimeout(() => process.exit(code), 2000).unref();
