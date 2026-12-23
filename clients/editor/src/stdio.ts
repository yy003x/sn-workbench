/**
 * Node 流和 Web 流之间的转换，以及在 stdio 上运行桥。
 * stdin 读、stdout 写，每行一条 JSON-RPC 消息；stdout 只能用来传输 ACP 消息。
 */
import type { Readable, Writable } from "node:stream";
import * as acp from "@agentclientprotocol/sdk";

/** 可以接上 ACP 消息流的对象（见 bridge.ts 的 Bridge）。 */
export interface Connectable {
  connect(stream: acp.Stream): acp.AgentConnection;
  dispose(): void;
}

/**
 * Node 可写流 → Web WritableStream。
 *
 * 每次 write 在 Node 的写回调之后才完成，所以一条消息写完返回时，数据已经交给了操作系统。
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
        if (!done) controller.enqueue(typeof chunk === "string" ? Buffer.from(chunk) : new Uint8Array(chunk));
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

/** 在一对 Node 流上运行桥，直到对端关闭输入或连接出错。返回前释放桥的全部订阅。 */
export async function serveStdio(bridge: Connectable, input: Readable, output: Writable): Promise<void> {
  const connection = bridge.connect(acp.ndJsonStream(nodeToWebWritable(output), nodeToWebReadable(input)));
  // 编辑器提前关闭管道时 stdout 会报 EPIPE：结束连接。连接结束后也不移除这个监听，
  // 否则退出前的写入错误会变成未捕获的异常。
  output.on("error", (error: unknown) => connection.close(error));
  try {
    await connection.closed;
  } finally {
    bridge.dispose();
  }
}
