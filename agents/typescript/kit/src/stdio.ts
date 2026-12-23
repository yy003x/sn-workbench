import type { Readable, Writable } from "node:stream";
import * as acp from "@agentclientprotocol/sdk";

/** 返回一个已注册好处理函数的 ACP agent 应用（`acp.agent()`）。 */
export type AgentFactory = () => acp.AgentApp | Promise<acp.AgentApp>;

/** 旁路观察连接上的原始 JSON-RPC 消息；回调抛出的异常会被忽略。 */
export interface StreamTap {
  /** 收到的每条消息，在 SDK 解析和分发之前调用。 */
  onIncoming?: (message: acp.AnyMessage) => void;
  /** 发出的每条消息，在写入之前调用。 */
  onOutgoing?: (message: acp.AnyMessage) => void;
}

export interface RunStdioOptions extends StreamTap {
  /** 默认 `process.stdin`。 */
  input?: Readable;
  /** 默认 `process.stdout`。 */
  output?: Writable;
}

/**
 * 在 stdio 上运行一个 ACP agent：stdin 读、stdout 写，每行一条 JSON-RPC 消息。
 *
 * 对端关闭 stdin 或连接出错时返回；进程是否退出由调用方决定。
 * stdout 只能用来传输 ACP 消息，日志请写 stderr。
 */
export async function runStdioAgent(
  factory: AgentFactory,
  options: RunStdioOptions = {},
): Promise<void> {
  const input = options.input ?? process.stdin;
  const output = options.output ?? process.stdout;
  const app = await factory();
  const stream = tapStream(
    acp.ndJsonStream(nodeToWebWritable(output), nodeToWebReadable(input)),
    options,
  );
  const connection = app.connect(stream);
  // 对端提前关闭管道时 stdout 会报 EPIPE，这时直接结束连接。
  const onOutputError = (error: unknown) => connection.close(error);
  output.on("error", onOutputError);
  try {
    await connection.closed;
  } finally {
    output.off("error", onOutputError);
  }
}

/**
 * Node 可写流 → Web WritableStream。
 *
 * 每次 write 在 Node 的写回调之后才完成，所以 `await` 一条通知返回时，
 * 数据已经交给了操作系统，随后退出进程也不会丢消息。
 */
export function nodeToWebWritable(stream: Writable): WritableStream<Uint8Array> {
  return new WritableStream<Uint8Array>({
    write(chunk) {
      return new Promise<void>((resolve, reject) => {
        stream.write(chunk, (error) => (error ? reject(error) : resolve()));
      });
    },
    close() {
      return new Promise<void>((resolve) => {
        stream.end(() => resolve());
      });
    },
    abort() {
      stream.destroy();
    },
  });
}

/** Node 可读流 → Web ReadableStream，读到 end 时关闭。 */
export function nodeToWebReadable(stream: Readable): ReadableStream<Uint8Array> {
  let done = false;
  return new ReadableStream<Uint8Array>({
    start(controller) {
      stream.on("data", (chunk: Buffer | string) => {
        if (!done) {
          controller.enqueue(typeof chunk === "string" ? Buffer.from(chunk) : new Uint8Array(chunk));
        }
      });
      stream.on("end", () => {
        if (!done) {
          done = true;
          controller.close();
        }
      });
      stream.on("error", (error) => {
        if (!done) {
          done = true;
          controller.error(error);
        }
      });
    },
    cancel() {
      done = true;
      stream.destroy();
    },
  });
}

/** 在 ACP 消息流上加旁路观察，不改变消息本身和顺序。 */
export function tapStream(stream: acp.Stream, tap: StreamTap): acp.Stream {
  const { onIncoming, onOutgoing } = tap;
  const readable = onIncoming
    ? stream.readable.pipeThrough(
        new TransformStream<acp.AnyMessage, acp.AnyMessage>({
          transform(message, controller) {
            observe(onIncoming, message);
            controller.enqueue(message);
          },
        }),
      )
    : stream.readable;
  if (!onOutgoing) {
    return { readable, writable: stream.writable };
  }
  const inner = stream.writable;
  const writable = new WritableStream<acp.AnyMessage>({
    async write(message) {
      observe(onOutgoing, message);
      const writer = inner.getWriter();
      try {
        await writer.write(message);
      } finally {
        writer.releaseLock();
      }
    },
    close() {
      return inner.close();
    },
    abort(reason) {
      return inner.abort(reason);
    },
  });
  return { readable, writable };
}

function observe(callback: (message: acp.AnyMessage) => void, message: acp.AnyMessage): void {
  try {
    callback(message);
  } catch {
    // 旁路观察不能影响连接。
  }
}
