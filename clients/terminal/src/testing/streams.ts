/** 测试用的标准输入输出和等待工具。不参与构建。 */
import { PassThrough } from "node:stream";
import type { OutputStream, SignalName, TerminalIo } from "../lib/io.js";
import type { FakeWorkbench } from "./fake.js";

/** 捕获写入的内容；isTTY、颜色、宽度可以指定。 */
export class CaptureStream implements OutputStream {
  text = "";

  constructor(
    readonly isTTY = false,
    private readonly colors = true,
    readonly columns = 80,
  ) {}

  /** 和 Writable 一样，写完后调用回调（Ink 退出时用空写入等输出写完）。 */
  write(chunk: string, encoding?: BufferEncoding | ((error?: Error | null) => void), callback?: (error?: Error | null) => void): boolean {
    this.text += chunk;
    const done = typeof encoding === "function" ? encoding : callback;
    if (done) queueMicrotask(() => done());
    return true;
  }

  hasColors(): boolean {
    return this.colors;
  }
}

/** 可以写入回答的标准输入。 */
export type FakeInput = PassThrough & { isTTY: boolean };

export function fakeInput(isTTY: boolean): FakeInput {
  const stream = new PassThrough() as FakeInput;
  stream.isTTY = isTTY;
  return stream;
}

export interface TestIo extends TerminalIo {
  stdin: FakeInput;
  stdout: CaptureStream;
  stderr: CaptureStream;
  /** 模拟收到信号（例如 Ctrl-C 的 SIGINT）。 */
  signal(name: SignalName): void;
  /** 当前注册的信号处理函数数量。 */
  readonly signalHandlers: number;
}

export interface TestIoOptions {
  stdinTTY?: boolean;
  stdoutTTY?: boolean;
  stderrTTY?: boolean;
  colors?: boolean;
  env?: NodeJS.ProcessEnv;
  cwd?: string;
}

export function testIo(fake: FakeWorkbench, options: TestIoOptions = {}): TestIo {
  const handlers = new Map<SignalName, Set<() => void>>();
  return {
    stdin: fakeInput(options.stdinTTY ?? false),
    stdout: new CaptureStream(options.stdoutTTY ?? false, options.colors ?? true),
    stderr: new CaptureStream(options.stderrTTY ?? false, options.colors ?? true),
    env: options.env ?? {},
    cwd: options.cwd ?? "/tmp/snw-test/ws",
    connect: fake.connect,
    onSignal(name, handler) {
      let set = handlers.get(name);
      if (!set) handlers.set(name, (set = new Set()));
      set.add(handler);
      return () => set.delete(handler);
    },
    signal(name) {
      for (const handler of handlers.get(name) ?? []) handler();
    },
    get signalHandlers() {
      let count = 0;
      for (const set of handlers.values()) count += set.size;
      return count;
    },
  };
}

/** 反复检查，直到 check 返回真值（可以是异步的），超时就失败。 */
export async function waitFor<T>(check: () => T | Promise<T>, timeoutMs = 3000, label = "条件"): Promise<NonNullable<T>> {
  const deadline = Date.now() + timeoutMs;
  let lastError: unknown;
  for (;;) {
    try {
      const value = await check();
      if (value) return value as NonNullable<T>;
    } catch (error) {
      lastError = error;
    }
    if (Date.now() > deadline) {
      throw new Error(`等待${label}超时${lastError ? `：${String(lastError)}` : ""}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

/** 去掉 ANSI 转义序列。 */
export function stripAnsi(text: string): string {
  return text.replace(/\u001b\[[0-9;?]*[ -/]*[@-~]|\u001b\][^\u0007]*\u0007/g, "");
}
