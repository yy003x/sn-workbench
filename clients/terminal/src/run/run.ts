/**
 * run 命令（执行计划 §12）：新建会话（或对已有会话追问）执行一轮，订阅这一轮的事件直到结束。
 *
 * - 新建会话和追问都用异步方式（202）提交，然后用 `?turn=` 订阅这一轮的事件流：服务从头补发这一轮的事件，
 *   轮次结束后发 end；断线时由 api-client 带 Last-Event-ID 续传。
 * - 审批：收到 permission.requested 后先用会话详情确认它确实在等用户（策略决定的审批不会留下 pending 记录），
 *   再按标准输入是不是终端决定是询问还是以 3 退出。
 * - Ctrl-C：先取消这一轮，再以 130 退出；再按一次立即以 130 退出。
 * - `--timeout`：到时取消这一轮，以 1 退出。
 */
import path from "node:path";
import {
  applyEvent,
  emptyTimeline,
  FINISHED_TURN_STATUSES,
  isApiError,
  type CreateSessionRequest,
  type Event,
  type PatchSessionRequest,
  type Permission,
  type Session,
  type Timeline,
  type Turn,
} from "@snw/api-client";
import type { NodeEventSubscription, StreamResult } from "@snw/api-client/node";
import { connectErrorText } from "../lib/connect.js";
import { describeError } from "../lib/format.js";
import { readAll, type ServiceConnection, type TerminalIo } from "../lib/io.js";
import { pickOption } from "../lib/permissions.js";
import type { RunOptions } from "./args.js";
import { parseVerdict, readLine } from "./ask.js";
import { RunOutput } from "./output.js";

export const EXIT_OK = 0;
export const EXIT_FAILURE = 1;
export const EXIT_USAGE = 2;
export const EXIT_APPROVAL = 3;
export const EXIT_CANCELED = 130;

/** 事件流连续出错这么多次（约 30 秒）就不再等待。 */
const MAX_STREAM_ERRORS = 8;

/** 轮次的最终状态对应的退出码：成功 0，被取消 130，其他（失败、中断）1。 */
export function exitCodeFor(status: string): number {
  if (status === "succeeded") return EXIT_OK;
  if (status === "canceled") return EXIT_CANCELED;
  return EXIT_FAILURE;
}

export async function runCommand(options: RunOptions, io: TerminalIo): Promise<number> {
  const output = new RunOutput({
    stdout: io.stdout,
    stderr: io.stderr,
    env: io.env,
    json: options.json,
    stream: options.stream,
  });
  let prompt = options.prompt;
  if (prompt === null) {
    if (io.stdin.isTTY) {
      output.error("缺少指令：把指令写在参数里，或者通过管道从标准输入传入");
      return EXIT_USAGE;
    }
    prompt = await readAll(io.stdin);
    if (prompt.trim() === "") {
      output.error("缺少指令：标准输入是空的");
      return EXIT_USAGE;
    }
  }

  let connection: ServiceConnection;
  try {
    connection = await io.connect({ tcp: options.tcp });
  } catch (error) {
    output.error(connectErrorText(error));
    return EXIT_FAILURE;
  }
  try {
    return await new TurnRunner(connection, options, prompt, io, output).run();
  } finally {
    // 正常结束时没有进行中的请求；强制退出时不等还没返回的取消请求
    await Promise.race([connection.close().catch(() => {}), delay(1000)]);
  }
}

class TurnRunner {
  private sessionId = "";
  private turnId = "";
  private timeline: Timeline = emptyTimeline();
  private subscription: NodeEventSubscription | null = null;
  private finished = false;
  private resolveOutcome!: (code: number) => void;
  private readonly outcome = new Promise<number>((resolve) => (this.resolveOutcome = resolve));
  /** Ctrl-C 的次数。 */
  private interrupts = 0;
  /** 正在因为 Ctrl-C 或超时取消这一轮：之后到达的 end 不再按轮次结果处理。 */
  private stopping = false;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private approvals: Promise<void> = Promise.resolve();
  private readonly seenPermissions = new Set<string>();
  private asking: { id: string; controller: AbortController } | null = null;
  private streamErrors = 0;

  constructor(
    private readonly connection: ServiceConnection,
    private readonly options: RunOptions,
    private readonly prompt: string,
    private readonly io: TerminalIo,
    private readonly output: RunOutput,
  ) {}

  private get client() {
    return this.connection.client;
  }

  async run(): Promise<number> {
    const offSignal = this.io.onSignal("SIGINT", () => this.interrupt());
    void this.begin().catch((error: unknown) => {
      this.output.error(describeError(error));
      this.finish(EXIT_FAILURE);
    });
    try {
      return await this.outcome;
    } finally {
      offSignal();
      clearTimeout(this.timer);
      this.stopAsking();
      this.subscription?.close();
    }
  }

  private finish(code: number): void {
    if (this.finished) return;
    this.finished = true;
    this.resolveOutcome(code);
  }

  // --- 开始 ---------------------------------------------------------------

  private async begin(): Promise<void> {
    const started = await this.start();
    if (!started) return;
    this.sessionId = started.session.id;
    this.turnId = started.turn.id;
    if (this.finished) return; // 创建期间连按了两次 Ctrl-C
    if (this.interrupts > 0) {
      await this.cancelAndFinish(EXIT_CANCELED);
      return;
    }
    this.output.header(started.session, started.turn);
    if (this.options.timeoutMs !== undefined) {
      this.timer = setTimeout(() => this.timeout(), this.options.timeoutMs);
    }
    this.subscribe();
  }

  /** 提交这一轮：追问时先按需修改会话，再排入一轮；否则新建会话。 */
  private async start(): Promise<{ session: Session; turn: Turn } | null> {
    const { options } = this;
    try {
      if (options.session) {
        const patch: PatchSessionRequest = {};
        if (options.model) patch.model = options.model;
        if (options.effort) patch.effort = options.effort;
        if (options.mode) patch.mode = options.mode;
        if (Object.keys(patch).length > 0) {
          try {
            await this.client.updateSession(options.session, patch);
          } catch (error) {
            this.output.error(`修改会话失败：${describeError(error)}`);
            this.finish(EXIT_FAILURE);
            return null;
          }
        }
        const result = await this.client.createTurn(options.session, this.prompt);
        return { session: result.session, turn: result.turn };
      }
      const body: CreateSessionRequest = {
        agent: options.agent!,
        workspace: path.resolve(this.io.cwd, options.workspace ?? "."),
        prompt: this.prompt,
        mode: options.mode ?? "read-only",
      };
      if (options.model) body.model = options.model;
      if (options.effort) body.effort = options.effort;
      const result = await this.client.createSession(body);
      if (!("turn" in result) || !result.turn) {
        this.output.error("服务只创建了会话，没有开始这一轮");
        this.finish(EXIT_FAILURE);
        return null;
      }
      return { session: result.session, turn: result.turn };
    } catch (error) {
      const what = options.session ? "追问失败" : "创建会话失败";
      this.output.error(isApiError(error) && error.status === 0 ? describeError(error) : `${what}：${describeError(error)}`);
      this.finish(EXIT_FAILURE);
      return null;
    }
  }

  // --- 事件流 ---------------------------------------------------------------

  private subscribe(): void {
    const subscription = this.connection.subscribe(this.sessionId, {
      turn: this.turnId,
      onEvent: (event) => this.onEvent(event),
      onEnd: (data) => void this.onEnd(data),
      onOpen: () => {
        if (this.streamErrors > 0) this.output.notice("事件流已重新连接");
        this.streamErrors = 0;
      },
      onError: ({ fatal, error }) => {
        if (!fatal) this.onStreamError(error);
      },
    });
    this.subscription = subscription;
    void subscription.done.then((result: StreamResult) => {
      if (this.finished || result.reason !== "error") return;
      void this.fallback(`事件流出错：${describeError(result.error)}`);
    });
  }

  private onEvent(event: Event): void {
    if (this.finished) return;
    try {
      if (this.options.json) this.io.stdout.write(`${JSON.stringify(event)}\n`);
      this.timeline = applyEvent(this.timeline, event);
      this.output.event(event, this.timeline);
      if (event.type === "permission.requested") {
        const permission = permissionOf(event.data);
        if (permission?.status === "pending") this.queueApproval(permission);
      } else if (event.type === "permission.resolved") {
        const permission = permissionOf(event.data);
        if (permission && this.asking?.id === permission.id) this.stopAsking();
      }
    } catch (error) {
      this.output.error(`处理事件失败：${describeError(error)}`);
      this.finish(EXIT_FAILURE);
    }
  }

  private async onEnd(data: unknown): Promise<void> {
    if (this.finished || this.stopping) return;
    const turn = isRecord(data) && isRecord(data.turn) ? (data.turn as unknown as Turn) : null;
    if (turn && typeof turn.status === "string" && FINISHED_TURN_STATUSES.has(turn.status)) {
      this.complete(turn);
      return;
    }
    await this.fallback("事件流结束了，但轮次还没有结果");
  }

  private onStreamError(error: unknown): void {
    if (this.finished) return;
    this.streamErrors++;
    if (this.streamErrors === 1) this.output.notice(`事件流中断，正在重连：${describeError(error)}`);
    if (this.streamErrors >= MAX_STREAM_ERRORS) {
      this.subscription?.close();
      void this.fallback("事件流一直连不上，不再等待");
    }
  }

  /** 事件流不能用了：直接查一次轮次，已经结束就按结果处理，否则以 1 退出。 */
  private async fallback(reason: string): Promise<void> {
    if (this.finished || this.stopping) return;
    try {
      const turn = await this.client.getTurn(this.sessionId, this.turnId);
      if (FINISHED_TURN_STATUSES.has(turn.status)) {
        this.complete(turn);
        return;
      }
    } catch {
      // 用下面的说明
    }
    if (this.finished || this.stopping) return;
    this.output.error(reason);
    this.finish(EXIT_FAILURE);
  }

  private complete(turn: Turn): void {
    if (this.finished || this.stopping) return;
    this.stopAsking();
    this.output.finish(turn);
    this.finish(exitCodeFor(turn.status));
  }

  // --- 审批 ---------------------------------------------------------------

  private queueApproval(permission: Permission): void {
    if (this.seenPermissions.has(permission.id)) return;
    this.seenPermissions.add(permission.id);
    this.approvals = this.approvals
      .then(() => this.handleApproval(permission))
      .catch((error: unknown) => {
        this.output.error(`处理审批失败：${describeError(error)}`);
        this.finish(EXIT_FAILURE);
      });
  }

  private async handleApproval(requested: Permission): Promise<void> {
    if (this.finished || this.stopping) return;
    // 确认它确实在等用户：策略决定的审批会紧跟着 permission.resolved，库里也没有 pending 记录
    const detail = await this.client.getSession(this.sessionId);
    const permission = detail.pending_permissions.find((p) => p.id === requested.id && p.status === "pending");
    if (!permission || this.finished || this.stopping) return;
    if (!this.timeline.pending.some((p) => p.id === permission.id)) return; // 等待期间已经有了结果

    if (!pickOption(permission.options, "allow") && !pickOption(permission.options, "reject")) {
      this.output.approvalBlocked(permission, "执行器没有提供单次审批选项，请在 TUI 或网页中明确选择");
      this.finish(EXIT_APPROVAL);
      return;
    }
    if (!this.io.stdin.isTTY) {
      this.output.approvalBlocked(permission, "标准输入不是终端，无法交互");
      this.finish(EXIT_APPROVAL);
      return;
    }
    this.output.approvalPrompt(permission);
    for (;;) {
      const controller = new AbortController();
      this.asking = { id: permission.id, controller };
      this.output.question("允许吗？[y/n] ");
      const answer = await readLine(this.io.stdin, controller.signal);
      if (this.asking?.controller === controller) this.asking = null;
      this.output.questionDone(typeof answer === "string");
      if (answer === undefined || this.finished || this.stopping) return; // 被中止：已在别处处理、轮次结束或取消
      if (answer === null) {
        this.output.approvalBlocked(permission, "标准输入已经关闭，无法交互");
        this.finish(EXIT_APPROVAL);
        return;
      }
      const verdict = parseVerdict(answer);
      if (!verdict) {
        this.output.notice("请输入 y（允许）或 n（拒绝）");
        continue;
      }
      const option = pickOption(permission.options, verdict);
      if (!option) {
        this.output.error(`执行器没有给出「${verdict === "allow" ? "允许" : "拒绝"}一次」的选项`);
        continue;
      }
      try {
        const decided = await this.client.decidePermission(this.sessionId, permission.id, option.optionId);
        this.output.decided(decided, option);
      } catch (error) {
        if (isApiError(error, "permission_not_pending")) {
          this.output.notice("这个审批已经有了结果");
          return;
        }
        this.output.error(`提交审批失败：${describeError(error)}`);
        this.finish(EXIT_FAILURE);
      }
      return;
    }
  }

  private stopAsking(): void {
    const asking = this.asking;
    this.asking = null;
    asking?.controller.abort();
  }

  // --- Ctrl-C 和超时 ----------------------------------------------------------

  private interrupt(): void {
    if (this.finished) return;
    this.interrupts++;
    if (this.interrupts > 1) {
      this.output.notice("立即退出：这一轮可能还在服务里运行");
      this.finish(EXIT_CANCELED);
      return;
    }
    this.output.notice("正在取消这一轮…（再按一次 Ctrl-C 立即退出）");
    this.stopAsking();
    // 还没拿到轮次 id 时，由 begin 在创建完成后取消
    if (this.turnId) void this.cancelAndFinish(EXIT_CANCELED);
  }

  private timeout(): void {
    if (this.finished || this.stopping) return;
    this.output.error(`超时：${this.options.timeoutText ?? ""} 内这一轮没有结束，正在取消…`);
    this.stopAsking();
    void this.cancelAndFinish(EXIT_FAILURE);
  }

  private async cancelAndFinish(code: number): Promise<void> {
    if (this.stopping) return;
    this.stopping = true;
    try {
      const result = await this.client.cancel(this.sessionId, this.turnId);
      if (result.canceled_turns.includes(this.turnId)) this.output.notice("已取消这一轮");
      else this.output.notice("这一轮已经结束，不需要取消");
    } catch (error) {
      this.output.error(`取消失败：${describeError(error)}`);
    }
    this.finish(code);
  }
}

function permissionOf(data: unknown): Permission | null {
  if (!isRecord(data)) return null;
  const source = isRecord(data.permission) ? data.permission : data;
  return typeof source.id === "string" ? (source as unknown as Permission) : null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms).unref?.());
}
