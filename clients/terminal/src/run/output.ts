/**
 * run 的输出（执行计划 §12）：
 *
 * - 过程（思考、工具调用、计划、审批结果、错误）写到 stderr；
 * - 回答文本实时显示：stdout 是终端时直接写到 stdout，这样结束时不必再输出一遍；
 *   stdout 被重定向时写到 stderr，结束后再把完整结果写到 stdout；
 * - 写到终端的回答用 marked-terminal 按段落渲染 Markdown，不是终端时原样输出纯文本；
 * - `--json` 时 stdout 只有事件（由调用方写出），这里只在 stderr 上写审批、提示和错误；
 * - `--no-stream` 时不显示过程，结束时只输出结果。
 */
import {
  contentText,
  type AcpUpdate,
  type ContentBlock,
  type Event,
  type Permission,
  type PermissionOption,
  type PlanEntry,
  type Session,
  type Timeline,
  type ToolCallState,
  type Turn,
} from "@snw/api-client";
import { errorInfoText, usageSummary } from "../lib/format.js";
import { colorEnabled, type OutputStream } from "../lib/io.js";
import { tierLabel, toolKindLabel } from "../lib/labels.js";
import { MarkdownStream, renderMarkdown } from "../lib/markdown.js";
import { optionLabel, permissionDetails, permissionTitle, resolutionText } from "../lib/permissions.js";
import { makeStyles, type Styles } from "../lib/style.js";

/** 记录是否停在行首，用来在切换输出内容时补换行。 */
class Sink {
  atLineStart = true;

  constructor(readonly stream: OutputStream) {}

  write(text: string): void {
    if (!text) return;
    this.stream.write(text);
    this.atLineStart = text.endsWith("\n");
  }

  newline(): void {
    if (!this.atLineStart) this.write("\n");
  }
}

export interface RunOutputOptions {
  stdout: OutputStream;
  stderr: OutputStream;
  env: NodeJS.ProcessEnv;
  json: boolean;
  stream: boolean;
}

const PLAN_MARK: Record<string, string> = { completed: "[x]", in_progress: "[~]" };

export class RunOutput {
  private readonly out: Sink;
  private readonly err: Sink;
  private readonly s: Styles;
  private readonly answerSink: Sink;
  private readonly answerMarkdown: MarkdownStream | null;
  /** 回答已经实时写到了 stdout（stdout 是终端时）。 */
  private readonly answerOnStdout: boolean;
  private answerText = "";
  /** 回答写到一半（还没有收尾）。 */
  private answering = false;
  private thinking = false;
  private readonly toolsStarted = new Set<string>();
  private readonly toolsEnded = new Set<string>();
  /** 在本进程里回复过的审批：permission.resolved 到达时不再重复显示。 */
  private readonly decidedHere = new Set<string>();
  private lastPlan = "";

  constructor(private readonly options: RunOutputOptions) {
    this.out = new Sink(options.stdout);
    this.err = new Sink(options.stderr);
    this.s = makeStyles(colorEnabled(options.stderr, options.env));
    this.answerOnStdout = this.live && options.stdout.isTTY === true;
    this.answerSink = this.answerOnStdout ? this.out : this.err;
    const answerStream = this.answerSink.stream;
    this.answerMarkdown = answerStream.isTTY
      ? new MarkdownStream((text) => this.answerSink.write(text), {
          color: colorEnabled(answerStream, options.env),
          width: answerStream.columns,
        })
      : null;
  }

  /** 是否实时显示过程。 */
  get live(): boolean {
    return this.options.stream && !this.options.json;
  }

  // --- 开头和结尾 ------------------------------------------------------------

  header(session: Session, turn: Turn): void {
    if (this.options.json) return;
    const parts = [`会话 ${session.id}`, session.agent, tierLabel(session.mode), session.workspace];
    this.line(this.s.dim(`${parts.join(" · ")}\n第 ${turn.index} 轮 ${turn.id}`));
  }

  /** 轮次结束：写出剩下的回答、结尾说明，成功时把结果写到 stdout。 */
  finish(turn: Turn): void {
    this.breakAnswer(true);
    this.endThought();
    const error = errorInfoText(turn.error);
    switch (turn.status) {
      case "succeeded": {
        if (this.live) {
          const usage = usageSummary(turn.usage);
          const reason = turn.stop_reason ? `（${turn.stop_reason}）` : "";
          this.line(this.s.dim(`✓ 完成${reason}${usage ? ` · ${usage}` : ""}`));
        }
        if (!this.options.json) this.result(turn);
        break;
      }
      case "canceled":
        this.line(this.s.yellow("这一轮已被取消"));
        break;
      case "interrupted":
        this.line(this.s.red(`✗ 这一轮被中断（服务重启）${error ? `：${error}` : ""}`));
        break;
      default:
        this.line(this.s.red(`✗ 失败${error ? `：${error}` : `（${turn.status}）`}`));
    }
  }

  private result(turn: Turn): void {
    const text = turn.result_text ?? this.answerText;
    if (this.answerOnStdout) {
      // 回答已经实时写在 stdout 上
      this.out.newline();
      return;
    }
    if (!text) return;
    if (this.options.stdout.isTTY) {
      this.out.write(renderMarkdown(text, { color: colorEnabled(this.options.stdout, this.options.env), width: this.options.stdout.columns }));
      return;
    }
    this.out.write(text.endsWith("\n") ? text : `${text}\n`);
  }

  // --- 事件 ---------------------------------------------------------------

  /** 显示一个事件；timeline 是已经应用了这个事件的时间线（用来取合并后的工具调用）。 */
  event(event: Event, timeline: Timeline): void {
    if (!this.live) return;
    const data = record(event.data);
    switch (event.type) {
      case "agent.update":
        this.update((isRecord(data.update) ? data.update : data) as AcpUpdate, timeline);
        break;
      case "permission.resolved": {
        const permission = (isRecord(data.permission) ? data.permission : data) as unknown as Permission;
        if (typeof permission.id !== "string" || this.decidedHere.has(permission.id)) break;
        this.line(`${this.s.yellow("审批")} ${permissionTitle(permission)}：${resolutionText({ ...permission, options: permission.options ?? [] })}`);
        break;
      }
      case "error": {
        const source = isRecord(data.error) ? data.error : data;
        const code = typeof source.code === "string" ? source.code : "error";
        const message = typeof source.message === "string" ? source.message : "";
        this.line(this.s.red(`⚠ 错误：${message ? `${code}：${message}` : code}`));
        break;
      }
      default:
        break;
    }
  }

  private update(update: AcpUpdate, timeline: Timeline): void {
    switch (update.sessionUpdate) {
      case "agent_message_chunk":
        this.answer(contentText(update.content as ContentBlock | undefined));
        break;
      case "agent_thought_chunk":
        this.thought(contentText(update.content as ContentBlock | undefined));
        break;
      case "tool_call":
      case "tool_call_update":
        this.tool(update, timeline);
        break;
      case "plan": {
        const entries = Array.isArray(update.entries) ? (update.entries as PlanEntry[]) : [];
        const text = entries.map((entry) => `  ${PLAN_MARK[entry.status] ?? "[ ]"} ${entry.content}`).join("\n");
        if (text && text !== this.lastPlan) {
          this.lastPlan = text;
          this.line(`${this.s.cyan("计划")}\n${text}`);
        }
        break;
      }
      case "current_mode_update": {
        const mode = typeof update.currentModeId === "string" ? update.currentModeId : null;
        if (mode) this.line(this.s.dim(`执行器切换到模式 ${mode}`));
        break;
      }
      default:
        break;
    }
  }

  private tool(update: AcpUpdate, timeline: Timeline): void {
    const id = typeof update.toolCallId === "string" ? update.toolCallId : "";
    if (!id) return;
    const tool = findTool(timeline, id);
    if (!tool) return;
    const title = tool.title || id;
    if (!this.toolsStarted.has(id)) {
      this.toolsStarted.add(id);
      this.line(`${this.s.cyan("→")} ${toolKindLabel(tool.kind)} ${title}`);
    }
    if ((tool.status === "completed" || tool.status === "failed") && !this.toolsEnded.has(id)) {
      this.toolsEnded.add(id);
      this.line(tool.status === "completed" ? `${this.s.green("✓")} ${title}` : `${this.s.red("✗")} ${title}（失败）`);
    }
  }

  private answer(text: string): void {
    if (!text) return;
    this.endThought();
    this.answerText += text;
    this.answering = true;
    if (this.answerMarkdown) this.answerMarkdown.push(text);
    else this.answerSink.write(text);
  }

  private thought(text: string): void {
    if (!text) return;
    this.breakAnswer();
    if (!this.thinking) {
      this.err.newline();
      this.err.write(this.s.dim(this.s.italic("思考：")));
      this.thinking = true;
    }
    this.err.write(this.s.dim(this.s.italic(text)));
  }

  // --- 审批 ---------------------------------------------------------------

  /** 交互式审批：说明待审批的内容，随后由调用方提问。 */
  approvalPrompt(permission: Permission): void {
    this.line(`${this.s.yellow(this.s.bold("⚠ 需要审批："))}${this.s.bold(permissionTitle(permission))}`);
    for (const detail of permissionDetails(permission)) this.line(`  ${detail}`);
  }

  /** 写出问题（不换行，等待输入）。 */
  question(text: string): void {
    this.breakAnswer();
    this.endThought();
    this.err.newline();
    this.err.write(this.s.bold(text));
  }

  /** 问题结束：用户按回车时终端回显已经换了行；被中止、输入结束或 stderr 不是终端时补一个换行。 */
  questionDone(answered: boolean): void {
    if (answered && this.options.stderr.isTTY) this.err.atLineStart = true;
    else this.err.newline();
  }

  /** 没法交互：把待审批的内容和处理办法写到 stderr。 */
  approvalBlocked(permission: Permission, reason: string): void {
    this.line(`${this.s.yellow(this.s.bold(`⚠ 需要审批，但${reason}：`))}${this.s.bold(permissionTitle(permission))}`);
    for (const detail of permissionDetails(permission)) this.line(`  ${detail}`);
    this.line(`  会话 ${permission.session_id} · 轮次 ${permission.turn_id} · 审批 ${permission.id}`);
    this.line(
      `  这一轮会一直等待审批：可以在 sn-workbench tui 或网页里处理，` +
        `或者调用 POST /api/sessions/${permission.session_id}/permissions/${permission.id}（body 为 {"optionId":"<选项>"}）`,
    );
  }

  decided(permission: Permission, option: PermissionOption): void {
    this.decidedHere.add(permission.id);
    const allowed = option.kind.startsWith("allow");
    this.line(allowed ? this.s.green(`已允许：${optionLabel(option)}`) : this.s.yellow(`已拒绝：${optionLabel(option)}`));
  }

  // --- 提示和错误：不受 --json、--no-stream 影响 ------------------------------

  notice(text: string): void {
    this.line(this.s.yellow(text));
  }

  error(text: string): void {
    this.line(this.s.red(text));
  }

  // --- 写出 ---------------------------------------------------------------

  /** 在 stderr 上写一整行：先收尾正在写的回答和思考。 */
  private line(text: string): void {
    this.breakAnswer();
    this.endThought();
    this.err.newline();
    this.err.write(`${text}\n`);
  }

  /** 收尾正在写的回答：渲染缓冲里的 Markdown，并保证停在行首。 */
  private breakAnswer(last = false): void {
    if (!this.answering) return;
    this.answering = false;
    if (this.answerMarkdown?.pending) this.answerMarkdown.flush(last);
    this.answerSink.newline();
  }

  private endThought(): void {
    if (!this.thinking) return;
    this.thinking = false;
    this.err.newline();
  }
}

/** 时间线里合并后的工具调用。 */
export function findTool(timeline: Timeline, toolCallId: string): ToolCallState | undefined {
  const key = `tool-${toolCallId}`;
  for (let i = timeline.turns.length - 1; i >= 0; i--) {
    const item = timeline.turns[i]!.items.find((candidate) => candidate.key === key);
    if (item?.kind === "tool") return item.tool;
  }
  return undefined;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function record(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}
