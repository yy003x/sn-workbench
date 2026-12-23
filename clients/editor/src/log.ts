/**
 * 编辑器桥的日志，一律写到 stderr：stdout 是 ACP 消息流，多写一个字节都会破坏它。
 */
export interface Logger {
  info(message: string): void;
  warn(message: string): void;
  error(message: string): void;
  /** 只在 `--verbose` 时输出。 */
  debug(message: string): void;
}

export interface TextSink {
  write(text: string): unknown;
}

export const LOG_PREFIX = "sn-workbench acp";

export function createLogger(sink: TextSink, options: { verbose?: boolean } = {}): Logger {
  const write = (level: string, message: string) => {
    try {
      sink.write(`${LOG_PREFIX}：${level}${message}\n`);
    } catch {
      // stderr 已关闭时放弃这条日志，不能影响 ACP 连接
    }
  };
  return {
    info: (message) => write("", message),
    warn: (message) => write("警告：", message),
    error: (message) => write("错误：", message),
    debug: options.verbose ? (message) => write("调试：", message) : () => {},
  };
}

/** 不输出任何内容的日志。 */
export const silentLogger: Logger = { info() {}, warn() {}, error() {}, debug() {} };
