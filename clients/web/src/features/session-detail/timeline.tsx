import {
  BrainIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDashedIcon,
  CircleDotIcon,
  InfoIcon,
  ListChecksIcon,
  RepeatIcon,
  SquareTerminalIcon,
  UserIcon,
} from "lucide-react";
import { memo } from "react";
import {
  isTurnActive,
  type AcpUpdate,
  type PlanEntry,
  type Timeline,
  type TimelineItem,
  type TimelineTurn,
} from "@snw/api-client";
import { CodeBlock, formatValue } from "@/components/code-block";
import { Markdown } from "@/components/markdown";
import { TurnStatusBadge } from "@/components/status-badge";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  durationBetween,
  errorCodeLabel,
  formatCount,
  formatDateTime,
  RUN_ERROR_HINT,
  STOP_REASON_LABEL,
} from "@/lib/format";
import { useNow } from "@/lib/hooks";
import { cn } from "@/lib/utils";
import { PermissionRecord } from "./permission-card";
import { ToolCallView } from "./tool-call";

const PRIORITY_LABEL: Record<string, string> = { high: "高", medium: "中", low: "低" };

export function PlanView({ entries }: { entries: readonly PlanEntry[] }) {
  const done = entries.filter((e) => e.status === "completed").length;
  return (
    <div className="rounded-md border bg-card px-3 py-2" data-testid="plan">
      <div className="mb-1.5 flex items-center gap-1.5 text-xs text-muted-foreground">
        <ListChecksIcon className="size-3.5" aria-hidden />
        <span className="font-medium text-foreground">计划</span>
        <span>
          {done}/{entries.length}
        </span>
      </div>
      <ul className="space-y-1">
        {entries.map((entry, i) => (
          <li key={i} className="flex items-start gap-2 text-sm" data-status={entry.status}>
            <span className="mt-0.5 shrink-0" aria-label={entry.status}>
              {entry.status === "completed" ? (
                <CircleCheckIcon className="size-4 text-emerald-600 dark:text-emerald-400" />
              ) : entry.status === "in_progress" ? (
                <CircleDotIcon className="size-4 text-sky-600 dark:text-sky-400" />
              ) : (
                <CircleDashedIcon className="size-4 text-muted-foreground" />
              )}
            </span>
            <span className={cn("min-w-0 flex-1 break-words", entry.status === "completed" && "text-muted-foreground line-through")}>
              {entry.content}
            </span>
            {entry.priority && entry.priority !== "medium" && (
              <span
                className={cn(
                  "shrink-0 rounded px-1 text-[10px] leading-4",
                  entry.priority === "high" ? "bg-red-500/10 text-red-700 dark:text-red-300" : "bg-muted text-muted-foreground",
                )}
              >
                {PRIORITY_LABEL[entry.priority] ?? entry.priority}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** 思考过程：默认折叠，标题行显示开头的一部分。 */
export function ThoughtView({ text, streaming }: { text: string; streaming: boolean }) {
  const preview = text.replace(/\s+/g, " ").trim().slice(0, 80);
  return (
    <Collapsible className="group/thought" data-testid="thought">
      <CollapsibleTrigger className="flex w-full min-w-0 items-center gap-1.5 rounded-md py-1 text-left text-xs text-muted-foreground hover:text-foreground">
        <ChevronRightIcon className="size-3.5 shrink-0 transition-transform group-data-[state=open]/thought:rotate-90" aria-hidden />
        <BrainIcon className="size-3.5 shrink-0" aria-hidden />
        <span className="shrink-0 font-medium">{streaming ? "思考中…" : "思考"}</span>
        <span className="min-w-0 truncate opacity-80 group-data-[state=open]/thought:hidden">{preview}</span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mt-1 border-l-2 pl-3 text-muted-foreground">
          <Markdown streaming={streaming}>{text}</Markdown>
        </div>
      </CollapsibleContent>
    </Collapsible>
  );
}

export function UserBubble({ text, label = "你" }: { text: string; label?: string }) {
  return (
    <div className="flex justify-end" data-testid="user-message">
      <div className="max-w-[85%] min-w-0 rounded-lg bg-muted px-3 py-2">
        <div className="mb-0.5 flex items-center gap-1 text-[11px] text-muted-foreground">
          <UserIcon className="size-3" aria-hidden />
          {label}
        </div>
        <div className="text-sm break-words whitespace-pre-wrap">{text}</div>
      </div>
    </div>
  );
}

function StderrView({ lines }: { lines: readonly string[] }) {
  return (
    <Collapsible className="group/stderr" data-testid="stderr">
      <CollapsibleTrigger className="flex items-center gap-1.5 py-0.5 text-xs text-muted-foreground hover:text-foreground">
        <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]/stderr:rotate-90" aria-hidden />
        <SquareTerminalIcon className="size-3.5" aria-hidden />
        stderr（{lines.length} 行）
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-1">
        <CodeBlock maxHeight="16rem">{lines.join("\n")}</CodeBlock>
      </CollapsibleContent>
    </Collapsible>
  );
}

function UnknownUpdate({ updateType, update }: { updateType: string; update: AcpUpdate }) {
  return (
    <Collapsible className="group/update" data-testid="unknown-update">
      <CollapsibleTrigger className="flex items-center gap-1.5 py-0.5 text-xs text-muted-foreground hover:text-foreground">
        <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]/update:rotate-90" aria-hidden />
        <InfoIcon className="size-3.5" aria-hidden />
        <span className="font-mono">{updateType}</span>
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-1">
        <CodeBlock maxHeight="16rem">{formatValue(update)}</CodeBlock>
      </CollapsibleContent>
    </Collapsible>
  );
}

function ErrorLine({ code, message }: { code: string | null; message: string }) {
  const label = errorCodeLabel(code);
  const hint = code ? RUN_ERROR_HINT[code] : undefined;
  return (
    <div role="alert" className="flex items-start gap-2 rounded-md border border-red-500/30 bg-red-500/5 px-3 py-2 text-sm text-red-800 dark:text-red-300">
      <CircleAlertIcon className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 space-y-0.5">
        {label && <p className="font-medium">{label}</p>}
        {message && message !== label && <p className="break-words whitespace-pre-wrap">{message}</p>}
        {hint && <p className="text-xs text-red-700/80 dark:text-red-300/80">{hint}</p>}
        {code && <p className="font-mono text-xs opacity-75">{code}</p>}
      </div>
    </div>
  );
}

/** 时间线里的一项。streaming 表示这一项还可能继续变长（最后一项且轮次还在运行）。 */
export const TimelineItemView = memo(function TimelineItemView({ item, streaming }: { item: TimelineItem; streaming: boolean }) {
  switch (item.kind) {
    case "message":
      return (
        <div data-testid="agent-message">
          <Markdown streaming={streaming}>{item.text}</Markdown>
        </div>
      );
    case "thought":
      return <ThoughtView text={item.text} streaming={streaming} />;
    case "user":
      return <UserBubble text={item.text} label="用户消息" />;
    case "tool":
      return <ToolCallView tool={item.tool} />;
    case "plan":
      return <PlanView entries={item.entries} />;
    case "mode":
      return (
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="mode-change">
          <RepeatIcon className="size-3.5" aria-hidden />
          执行器切换到模式 <span className="font-mono text-foreground">{item.modeId}</span>
        </div>
      );
    case "permission":
      return <PermissionRecord permission={item.permission} />;
    case "stderr":
      return <StderrView lines={item.lines} />;
    case "error":
      return <ErrorLine code={item.code} message={item.message} />;
    case "update":
      return <UnknownUpdate updateType={item.updateType} update={item.update} />;
    default:
      return null;
  }
});

function usageSummary(usage: unknown): string | null {
  if (!usage || typeof usage !== "object") return null;
  const u = usage as Record<string, unknown>;
  const pick = (...keys: string[]) => keys.map((k) => u[k]).find((v): v is number => typeof v === "number");
  const input = pick("inputTokens", "input_tokens");
  const output = pick("outputTokens", "output_tokens");
  const total = pick("totalTokens", "total_tokens");
  const parts: string[] = [];
  if (input !== undefined) parts.push(`输入 ${formatCount(input)}`);
  if (output !== undefined) parts.push(`输出 ${formatCount(output)}`);
  if (!parts.length && total !== undefined) parts.push(`共 ${formatCount(total)}`);
  return parts.length ? `${parts.join(" · ")} token` : null;
}

function TurnFooter({ turn }: { turn: TimelineTurn }) {
  const active = isTurnActive(turn);
  const now = useNow(1000, active && turn.startedAt !== null);
  const duration = durationBetween(turn.startedAt, turn.finishedAt, now);
  const usage = usageSummary(turn.usage);
  const bits = [
    duration && `${active ? "已运行" : "用时"} ${duration}`,
    // 正常结束、以及取消后的 cancelled 都和状态重复，不再显示
    turn.stopReason &&
      turn.stopReason !== "end_turn" &&
      !(turn.stopReason === "cancelled" && turn.status === "canceled") &&
      `结束原因：${STOP_REASON_LABEL[turn.stopReason] ?? turn.stopReason}`,
    usage,
  ].filter(Boolean);
  if (!bits.length) return null;
  return <div className="text-xs text-muted-foreground">{bits.join(" · ")}</div>;
}

/** 一轮：指令、执行器的输出（按事件顺序）、结果。 */
export const TurnView = memo(function TurnView({ turn }: { turn: TimelineTurn }) {
  const active = isTurnActive(turn);
  const lastIndex = turn.items.length - 1;
  const hasMessages = turn.items.some((item) => item.kind === "message");
  return (
    <section className="space-y-3" data-testid="turn" data-turn-id={turn.id} data-status={turn.status ?? ""}>
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <span className="font-medium text-foreground">{turn.id ? `第 ${turn.index ?? "?"} 轮` : "会话"}</span>
        <TurnStatusBadge status={turn.status} />
        {turn.createdAt && <span title={formatDateTime(turn.createdAt)}>{formatDateTime(turn.createdAt).slice(11, 19)}</span>}
        <div className="h-px flex-1 bg-border" />
      </div>
      {turn.prompt && <UserBubble text={turn.prompt} />}
      {turn.items.map((item, i) => (
        <TimelineItemView key={item.key} item={item} streaming={active && i === lastIndex} />
      ))}
      {!hasMessages && !active && turn.resultText && (
        <div data-testid="agent-message">
          <Markdown>{turn.resultText}</Markdown>
        </div>
      )}
      {turn.status === "queued" && <p className="text-xs text-muted-foreground">排队中，前面的轮次结束后开始。</p>}
      {turn.error && <ErrorLine code={turn.error.code} message={turn.error.message} />}
      <TurnFooter turn={turn} />
    </section>
  );
});

/** 整条时间线。 */
export function TimelineView({ timeline }: { timeline: Timeline }) {
  if (timeline.turns.length === 0) {
    return <p className="py-8 text-center text-sm text-muted-foreground">还没有内容。在下面输入指令开始第一轮。</p>;
  }
  return (
    <div className="space-y-6">
      {timeline.turns.map((turn) => (
        <TurnView key={turn.id || "session"} turn={turn} />
      ))}
    </div>
  );
}
