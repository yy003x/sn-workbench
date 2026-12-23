/**
 * 进程入口：`node clients/terminal/dist/main.js <run|tui> [参数]`。
 * 等标准输出和标准错误写完再退出：管道上的写入是异步的，直接 process.exit 可能丢掉结果。
 */
import { main } from "./cli.js";

// 读结果的一方提前关闭管道（例如 `| head`）时不报错
const ignoreBrokenPipe = (error: NodeJS.ErrnoException) => {
  if (error.code !== "EPIPE") throw error;
};
process.stdout.on("error", ignoreBrokenPipe);
process.stderr.on("error", ignoreBrokenPipe);

const code = await main(process.argv.slice(2));
process.exitCode = code;
let waiting = 2;
const done = () => {
  if (--waiting === 0) process.exit(code);
};
process.stdout.write("", done);
process.stderr.write("", done);
