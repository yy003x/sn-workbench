import { CheckIcon, ChevronDownIcon, CircleAlertIcon, SquareIcon, TerminalIcon, Trash2Icon, XCircleIcon } from "lucide-react";
import { useState } from "react";
import {
  errorMessage,
  isApiError,
  type Agent,
  type PatchSessionRequest,
  type Session,
  type Tier,
  type UsageInfo,
} from "@snw/api-client";
import { ConfigOptionSelect } from "@/components/config-option-select";
import { CopyButton } from "@/components/copy-button";
import { SessionStatusBadge } from "@/components/status-badge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Spinner } from "@/components/ui/spinner";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { sessionTitle } from "@/features/sessions/session-list";
import { agentTiers, configOption } from "@/lib/agents";
import { cancelCurl, createTurnCurl, eventsCurl, getSessionCurl } from "@/lib/curl";
import { errorCodeLabel, formatCount, formatDateTime, RUN_ERROR_HINT, TIER_INFO } from "@/lib/format";
import { useCopy } from "@/lib/hooks";
import { cn } from "@/lib/utils";

function CurlMenu({ session, socket, draft }: { session: Session; socket: string | undefined; draft: string }) {
  const { copied, copy } = useCopy();
  const items: { label: string; hint: string; text: () => string }[] = [
    {
      label: "追问",
      hint: "同步等到这一轮结束",
      text: () => createTurnCurl(socket, session.id, draft.trim() || "继续"),
    },
    { label: "查看会话", hint: "会话、最近的轮次和待审批项", text: () => getSessionCurl(socket, session.id) },
    { label: "订阅事件流", hint: "SSE，从头回放后实时推送", text: () => eventsCurl(socket, session.id) },
    { label: "取消运行中的轮次", hint: "包括排队中的", text: () => cancelCurl(socket, session.id) },
  ];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm">
          {copied ? <CheckIcon data-icon="inline-start" /> : <TerminalIcon data-icon="inline-start" />}
          {copied ? "已复制" : "复制 curl"}
          <ChevronDownIcon data-icon="inline-end" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">通过 Unix socket 调用，不需要 token</DropdownMenuLabel>
        <DropdownMenuSeparator />
        {items.map((item) => (
          <DropdownMenuItem key={item.label} onSelect={() => void copy(item.text())} className="flex-col items-start gap-0">
            <span>{item.label}</span>
            <span className="text-xs text-muted-foreground">{item.hint}</span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function TierSelect({
  tiers,
  value,
  disabled,
  onChange,
}: {
  tiers: readonly Tier[];
  value: Tier;
  disabled: boolean;
  onChange: (tier: Tier) => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const options = tiers.includes(value) ? tiers : [value, ...tiers];
  return (
    <>
      <Select
        value={value}
        disabled={disabled}
        onValueChange={(next) => {
          if (next === "full-access") setConfirm(true);
          else onChange(next as Tier);
        }}
      >
        <SelectTrigger size="sm" aria-label="权限档" className={cn("min-w-28", value === "full-access" && "border-red-500/60 text-red-700 dark:text-red-400")}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((tier) => (
            <SelectItem key={tier} value={tier} className={cn(tier === "full-access" && "text-red-700 dark:text-red-400")}>
              {TIER_INFO[tier].label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <AlertDialog open={confirm} onOpenChange={setConfirm}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>切换到完全访问？</AlertDialogTitle>
            <AlertDialogDescription>{TIER_INFO["full-access"].description} 只在可信的任务和工作区里使用。</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => onChange("full-access")}>
              切换到完全访问
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}

function UsageMeter({ usage }: { usage: UsageInfo }) {
  const ratio = usage.size > 0 ? Math.min(1, usage.used / usage.size) : 0;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex items-center gap-1.5">
          <span className="h-1.5 w-16 overflow-hidden rounded-full bg-muted" aria-hidden>
            <span
              className={cn("block h-full rounded-full", ratio > 0.85 ? "bg-red-500" : ratio > 0.6 ? "bg-amber-500" : "bg-emerald-500")}
              style={{ width: `${ratio * 100}%` }}
            />
          </span>
          <span className="tabular-nums">
            {formatCount(usage.used)} / {formatCount(usage.size)}
          </span>
        </span>
      </TooltipTrigger>
      <TooltipContent>
        上下文已用 {usage.used} / {usage.size} token
        {usage.cost ? `，费用 ${usage.cost.amount.toFixed(4)} ${usage.cost.currency}` : ""}
      </TooltipContent>
    </Tooltip>
  );
}

export interface SessionHeaderProps {
  session: Session;
  agent: Agent | undefined;
  socket: string | undefined;
  /** 有轮次在排队、运行或等待审批 */
  active: boolean;
  usage: UsageInfo | null;
  currentModeId: string | null;
  draft: string;
  onPatch: (body: PatchSessionRequest) => Promise<unknown>;
  onCancel: () => Promise<unknown>;
  onClose: () => Promise<unknown>;
  /** 删除会话（连同全部记录），成功后由调用方离开这个页面 */
  onDelete: () => Promise<unknown>;
}

/** 会话详情的标题栏：基本信息、模型 / 推理强度 / 权限档的切换、取消、关闭、删除、复制 curl。 */
export function SessionHeader({
  session,
  agent,
  socket,
  active,
  usage,
  currentModeId,
  draft,
  onPatch,
  onCancel,
  onClose,
  onDelete,
}: SessionHeaderProps) {
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [confirmClose, setConfirmClose] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const closed = session.status === "closed";
  const locked = closed || active || pending !== null;
  const lockReason = closed ? "会话已关闭" : active ? "有轮次在运行，结束后才能修改" : undefined;

  const run = async (key: string, action: () => Promise<unknown>) => {
    setPending(key);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err);
    } finally {
      setPending(null);
    }
  };

  const patch = (body: PatchSessionRequest) => void run("patch", () => onPatch(body));

  return (
    <header className="shrink-0 space-y-2 border-b px-4 py-2.5">
      <div className="flex min-w-0 items-center gap-2">
        <h1 className="min-w-0 truncate text-sm font-semibold" title={sessionTitle(session)}>
          {sessionTitle(session)}
        </h1>
        <SessionStatusBadge status={session.status} pending={session.pending_permissions} />
        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          {active && !closed && (
            <Button variant="outline" size="sm" onClick={() => void run("cancel", onCancel)} disabled={pending === "cancel"}>
              {pending === "cancel" ? <Spinner data-icon="inline-start" /> : <SquareIcon data-icon="inline-start" />}
              取消
            </Button>
          )}
          <CurlMenu session={session} socket={socket} draft={draft} />
          <Button
            variant="ghost"
            size="sm"
            disabled={closed || pending !== null}
            onClick={() => setConfirmClose(true)}
            title={closed ? "会话已关闭" : "结束执行器进程，历史保留"}
          >
            <XCircleIcon data-icon="inline-start" />
            关闭
          </Button>
          <AlertDialog open={confirmClose} onOpenChange={setConfirmClose}>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>关闭这个会话？</AlertDialogTitle>
                <AlertDialogDescription>
                  执行器进程会退出，运行中和排队中的轮次会被取消。会话的历史记录保留，但不能再追问。
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>取消</AlertDialogCancel>
                <AlertDialogAction variant="destructive" onClick={() => void run("close", onClose)}>
                  关闭会话
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
          <Button
            variant="ghost"
            size="sm"
            className="text-destructive hover:bg-destructive/10 hover:text-destructive"
            disabled={pending !== null}
            onClick={() => setConfirmDelete(true)}
            title="删除会话和它的全部记录"
          >
            {pending === "delete" ? <Spinner data-icon="inline-start" /> : <Trash2Icon data-icon="inline-start" />}
            删除
          </Button>
          <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>删除这个会话？</AlertDialogTitle>
                <AlertDialogDescription>
                  {closed ? "" : "执行器进程会退出，运行中和排队中的轮次会被取消。"}
                  会话的全部轮次、事件、审批记录和执行器日志都会删除，不能恢复。工作区里的文件不受影响。
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>取消</AlertDialogCancel>
                <AlertDialogAction variant="destructive" onClick={() => void run("delete", onDelete)}>
                  删除会话
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </div>
      </div>

      <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span>{agent?.name ?? session.agent}</span>
        <span className="flex min-w-0 items-center gap-0.5">
          <span className="truncate font-mono" title={session.workspace}>
            {session.workspace}
          </span>
          <CopyButton text={session.workspace} tooltip="复制工作区路径" />
        </span>
        <span title={formatDateTime(session.created_at)}>创建于 {formatDateTime(session.created_at)}</span>
        {currentModeId && (
          <span>
            原生模式 <span className="font-mono text-foreground">{currentModeId}</span>
          </span>
        )}
        {usage && usage.size > 0 && <UsageMeter usage={usage} />}
        <span className="flex min-w-0 items-center gap-0.5">
          <span className="truncate font-mono" title="会话 ID">
            {session.id}
          </span>
          <CopyButton text={session.id} tooltip="复制会话 ID" />
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-2" title={lockReason}>
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
          模型
          <ConfigOptionSelect
            label="模型"
            option={configOption(agent, "model")}
            value={session.model}
            allowDefault={false}
            disabled={locked}
            onChange={(model) => model && patch({ model })}
          />
        </label>
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
          推理强度
          <ConfigOptionSelect
            label="推理强度"
            option={configOption(agent, "thought_level")}
            value={session.effort}
            allowDefault={false}
            disabled={locked}
            onChange={(effort) => effort && patch({ effort })}
          />
        </label>
        <label className="flex items-center gap-1.5 text-xs text-muted-foreground">
          权限档
          <TierSelect tiers={agentTiers(agent)} value={session.mode} disabled={locked} onChange={(mode) => patch({ mode })} />
        </label>
        {pending === "patch" && <Spinner className="size-3.5 text-muted-foreground" />}
        {lockReason && !closed && <span className="text-xs text-muted-foreground">{lockReason}</span>}
      </div>

      {error !== null && (
        <p role="alert" className="flex items-center gap-1.5 text-xs text-red-700 dark:text-red-300">
          <CircleAlertIcon className="size-3.5" />
          {isApiError(error, "session_busy") ? "有轮次在运行，结束后再修改。" : errorMessage(error)}
        </p>
      )}
      {session.last_error && (session.status === "failed" || session.status === "detached") && (
        <p role="alert" className="flex items-start gap-1.5 text-xs text-red-700 dark:text-red-300">
          <CircleAlertIcon className="mt-0.5 size-3.5 shrink-0" />
          <span className="break-words">
            {errorCodeLabel(session.last_error.code) && (
              <span className="font-medium">{errorCodeLabel(session.last_error.code)}：</span>
            )}
            {session.last_error.message} <span className="font-mono opacity-75">（{session.last_error.code}）</span>
            {RUN_ERROR_HINT[session.last_error.code] && (
              <span className="block text-muted-foreground">{RUN_ERROR_HINT[session.last_error.code]}</span>
            )}
          </span>
        </p>
      )}
    </header>
  );
}
