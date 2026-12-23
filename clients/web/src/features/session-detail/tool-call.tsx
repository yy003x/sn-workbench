import {
  ArrowRightLeftIcon,
  BrainIcon,
  ChevronRightIcon,
  CircleCheckIcon,
  CircleDashedIcon,
  CircleXIcon,
  FilePenIcon,
  FileTextIcon,
  GlobeIcon,
  SearchIcon,
  SquareTerminalIcon,
  ToggleLeftIcon,
  Trash2Icon,
  WrenchIcon,
  type LucideIcon,
} from "lucide-react";
import { useState } from "react";
import { contentText, type ToolCallContent, type ToolCallLocation, type ToolCallState } from "@snw/api-client";
import { CodeBlock, formatValue } from "@/components/code-block";
import { DiffView } from "@/components/diff-view";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Spinner } from "@/components/ui/spinner";
import { TOOL_KIND_LABEL } from "@/lib/format";
import { cn } from "@/lib/utils";

const KIND_ICON: Record<string, LucideIcon> = {
  read: FileTextIcon,
  edit: FilePenIcon,
  delete: Trash2Icon,
  move: ArrowRightLeftIcon,
  search: SearchIcon,
  execute: SquareTerminalIcon,
  think: BrainIcon,
  fetch: GlobeIcon,
  switch_mode: ToggleLeftIcon,
};

export const TOOL_STATUS_LABEL: Record<string, string> = {
  pending: "等待中",
  in_progress: "进行中",
  completed: "完成",
  failed: "失败",
};

export function ToolStatusIcon({ status }: { status: string }) {
  const label = TOOL_STATUS_LABEL[status] ?? status;
  if (status === "completed") return <CircleCheckIcon className="size-3.5 text-emerald-600 dark:text-emerald-400" aria-label={label} />;
  if (status === "failed") return <CircleXIcon className="size-3.5 text-red-600 dark:text-red-400" aria-label={label} />;
  if (status === "in_progress") return <Spinner className="size-3.5 text-sky-600 dark:text-sky-400" aria-label={label} />;
  return <CircleDashedIcon className="size-3.5 text-muted-foreground" aria-label={label} />;
}

export function ToolKindIcon({ kind, className }: { kind: string; className?: string }) {
  const Icon = KIND_ICON[kind] ?? WrenchIcon;
  return <Icon className={cn("size-3.5 shrink-0 text-muted-foreground", className)} aria-hidden />;
}

export function locationText(location: ToolCallLocation): string {
  return location.line ? `${location.path}:${location.line}` : location.path;
}

function isDiff(content: ToolCallContent): content is { type: "diff"; path: string; oldText?: string | null; newText: string } {
  return content.type === "diff" && typeof (content as { newText?: unknown }).newText === "string";
}

/** 工具调用产生的一段内容。 */
export function ToolContent({ content }: { content: ToolCallContent }) {
  if (isDiff(content)) {
    return <DiffView path={content.path} oldText={content.oldText ?? null} newText={content.newText} />;
  }
  if (content.type === "content") {
    const block = (content as { content?: Parameters<typeof contentText>[0] }).content;
    const text = contentText(block);
    if (!text) return null;
    return <CodeBlock label="输出">{text}</CodeBlock>;
  }
  if (content.type === "terminal") {
    return (
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <SquareTerminalIcon className="size-3.5" />
        终端 <span className="font-mono">{String((content as { terminalId?: unknown }).terminalId ?? "")}</span>
      </div>
    );
  }
  return <CodeBlock label={content.type}>{formatValue(content)}</CodeBlock>;
}

/** 工具调用的详情：位置、参数、内容（输出、diff）和原始输出。 */
export function ToolDetails({ tool }: { tool: ToolCallState }) {
  const hasInput = tool.rawInput !== undefined && tool.rawInput !== null;
  const hasOutput = tool.rawOutput !== undefined && tool.rawOutput !== null;
  const empty = !hasInput && !hasOutput && tool.content.length === 0 && tool.locations.length === 0;
  return (
    <div className="space-y-2">
      {tool.locations.length > 0 && (
        <ul className="space-y-0.5 font-mono text-xs text-muted-foreground">
          {tool.locations.map((location, i) => (
            <li key={i} className="break-all">
              {locationText(location)}
            </li>
          ))}
        </ul>
      )}
      {hasInput && <CodeBlock label="参数">{formatValue(tool.rawInput)}</CodeBlock>}
      {tool.content.map((content, i) => (
        <ToolContent key={i} content={content} />
      ))}
      {hasOutput && (
        <CodeBlock label="原始输出" tone={tool.status === "failed" ? "error" : "default"}>
          {formatValue(tool.rawOutput)}
        </CodeBlock>
      )}
      {empty && <p className="text-xs text-muted-foreground">执行器没有提供参数和输出。</p>}
    </div>
  );
}

/** 时间线里的一个工具调用：后续更新已按 toolCallId 合并。 */
export function ToolCallView({ tool, defaultOpen }: { tool: ToolCallState; defaultOpen?: boolean }) {
  const hasDiff = tool.content.some(isDiff);
  const firstLocation = tool.locations[0];
  // 有 diff 或失败时自动展开：diff 通常在后续的 tool_call_update 里才到，所以不能只看第一次渲染。
  // 用户手动展开或收起之后，以用户的选择为准。
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const open = userOpen ?? defaultOpen ?? (hasDiff || tool.status === "failed");
  return (
    <Collapsible
      open={open}
      onOpenChange={setUserOpen}
      className={cn(
        "group/tool rounded-md border bg-card",
        tool.status === "failed" && "border-red-500/30",
      )}
      data-testid="tool-call"
      data-tool-call-id={tool.toolCallId}
      data-status={tool.status}
    >
      <CollapsibleTrigger className="flex h-8 w-full min-w-0 items-center gap-2 rounded-md px-2.5 text-left text-xs hover:bg-muted/50">
        <ChevronRightIcon className="size-3.5 shrink-0 text-muted-foreground transition-transform group-data-[state=open]/tool:rotate-90" />
        <ToolKindIcon kind={tool.kind} />
        <span className="shrink-0 text-muted-foreground">{TOOL_KIND_LABEL[tool.kind] ?? tool.kind}</span>
        <span className="min-w-0 truncate font-medium">{tool.title}</span>
        {firstLocation && !tool.title.includes(firstLocation.path) && (
          <span className="hidden min-w-0 truncate font-mono text-muted-foreground sm:inline">{locationText(firstLocation)}</span>
        )}
        <span className="ml-auto flex shrink-0 items-center gap-1.5 text-muted-foreground">
          <span>{TOOL_STATUS_LABEL[tool.status] ?? tool.status}</span>
          <ToolStatusIcon status={tool.status} />
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent className="border-t px-2.5 py-2">
        <ToolDetails tool={tool} />
      </CollapsibleContent>
    </Collapsible>
  );
}
