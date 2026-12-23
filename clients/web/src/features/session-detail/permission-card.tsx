import { CheckIcon, ShieldAlertIcon, TimerIcon, XIcon } from "lucide-react";
import { useState } from "react";
import { errorMessage, isApiError, permissionToolCall, type Permission, type PermissionOption } from "@snw/api-client";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { DECIDED_BY_LABEL, formatCountdown, OPTION_KIND_LABEL, TOOL_KIND_LABEL } from "@/lib/format";
import { useNow } from "@/lib/hooks";
import { cn } from "@/lib/utils";
import { ToolDetails, ToolKindIcon } from "./tool-call";

/** 剩余不到这么多毫秒时倒计时变红。 */
const URGENT_MS = 60_000;

function optionVariant(option: PermissionOption): "default" | "outline" | "destructive" | "secondary" {
  switch (option.kind) {
    case "allow_once":
      return "default";
    case "allow_always":
      return "outline";
    case "reject_once":
      return "destructive";
    default:
      return "outline";
  }
}

/** 倒计时：到 expires_at 为止；没有截止时间时不显示。 */
export function Countdown({ expiresAt }: { expiresAt: string | null }) {
  const deadline = expiresAt ? Date.parse(expiresAt) : NaN;
  const now = useNow(1000, Number.isFinite(deadline));
  if (!Number.isFinite(deadline)) return null;
  const remaining = deadline - now;
  const expired = remaining <= 0;
  return (
    <span
      role="timer"
      aria-live="off"
      className={cn(
        "inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-mono text-xs tabular-nums",
        expired || remaining < URGENT_MS
          ? "bg-red-500/10 text-red-700 dark:text-red-300"
          : "bg-amber-500/15 text-amber-800 dark:text-amber-300",
      )}
      title={`截止 ${new Date(deadline).toLocaleString()}`}
    >
      <TimerIcon className="size-3" aria-hidden />
      {expired ? "已超时" : formatCountdown(remaining)}
    </span>
  );
}

/**
 * 待审批卡片：列出执行器给出的全部选项（包括 always 类），显示截止前的倒计时。
 * 超时后服务层按拒绝处理，卡片随 `permission.resolved` 事件消失。
 */
export function PermissionCard({
  permission,
  onDecide,
}: {
  permission: Permission;
  onDecide: (optionId: string) => Promise<unknown>;
}) {
  const tool = permissionToolCall(permission);
  const [submitting, setSubmitting] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const deadline = permission.expires_at ? Date.parse(permission.expires_at) : NaN;
  const now = useNow(1000, Number.isFinite(deadline));
  const expired = Number.isFinite(deadline) && deadline <= now;

  const decide = async (optionId: string) => {
    setSubmitting(optionId);
    setError(null);
    try {
      await onDecide(optionId);
    } catch (err) {
      setError(err);
      setSubmitting(null);
    }
  };

  return (
    <section
      aria-label={`待审批：${tool.title}`}
      data-testid="permission-card"
      className="rounded-lg border border-amber-500/50 bg-amber-50/60 shadow-sm dark:bg-amber-500/5"
    >
      <header className="flex min-w-0 items-center gap-2 px-3 pt-2.5">
        <ShieldAlertIcon className="size-4 shrink-0 text-amber-600 dark:text-amber-400" aria-hidden />
        <span className="shrink-0 text-sm font-semibold">需要审批</span>
        <span className="flex min-w-0 items-center gap-1.5 text-sm">
          <ToolKindIcon kind={tool.kind} />
          <span className="shrink-0 text-muted-foreground">{TOOL_KIND_LABEL[tool.kind] ?? tool.kind}</span>
          <span className="min-w-0 truncate font-medium" title={tool.title}>
            {tool.title}
          </span>
        </span>
        <span className="ml-auto shrink-0">
          <Countdown expiresAt={permission.expires_at} />
        </span>
      </header>
      <div className="max-h-64 overflow-y-auto px-3 py-2">
        <ToolDetails tool={tool} />
      </div>
      <footer className="flex flex-wrap items-center gap-2 border-t border-amber-500/30 px-3 py-2">
        {permission.options.map((option) => (
          <Button
            key={option.optionId}
            size="sm"
            variant={optionVariant(option)}
            disabled={submitting !== null || expired}
            onClick={() => void decide(option.optionId)}
            title={OPTION_KIND_LABEL[option.kind] ?? option.kind}
            data-option-id={option.optionId}
          >
            {submitting === option.optionId ? (
              <Spinner data-icon="inline-start" />
            ) : option.kind.startsWith("allow") ? (
              <CheckIcon data-icon="inline-start" />
            ) : (
              <XIcon data-icon="inline-start" />
            )}
            {option.name || OPTION_KIND_LABEL[option.kind] || option.optionId}
            {option.kind.endsWith("_always") && !/always|总是|始终|永久/i.test(option.name) && (
              <span className="text-xs opacity-70">（总是）</span>
            )}
          </Button>
        ))}
        {permission.options.length === 0 && (
          <span className="text-xs text-muted-foreground">执行器没有给出选项，只能等待超时或取消这一轮。</span>
        )}
        {expired && <span className="text-xs text-red-700 dark:text-red-300">已超时，服务会按拒绝处理。</span>}
        {error !== null && (
          <span role="alert" className="text-xs text-red-700 dark:text-red-300">
            {isApiError(error, "permission_not_pending") ? "这个审批已经有了结果。" : errorMessage(error)}
          </span>
        )}
      </footer>
    </section>
  );
}

/** 时间线里的审批记录（已经有结果的审批）。 */
export function PermissionRecord({ permission }: { permission: Permission }) {
  const tool = permissionToolCall(permission);
  const option = permission.options.find((o) => o.optionId === permission.decision_option_id);
  const allowed = option?.kind.startsWith("allow") ?? false;
  const by = permission.decided_by ? (DECIDED_BY_LABEL[permission.decided_by] ?? permission.decided_by) : null;
  const outcome =
    permission.status === "expired"
      ? "超时，按拒绝处理"
      : option
        ? (option.name || OPTION_KIND_LABEL[option.kind] || option.optionId)
        : "已取消";
  return (
    <div className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground" data-testid="permission-record">
      {allowed ? (
        <CheckIcon className="size-3.5 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden />
      ) : (
        <XIcon className="size-3.5 shrink-0 text-red-600 dark:text-red-400" aria-hidden />
      )}
      <span className="shrink-0">审批</span>
      <span className="min-w-0 truncate text-foreground" title={tool.title}>
        {tool.title}
      </span>
      <span className="shrink-0">→ {outcome}</span>
      {by && <span className="shrink-0">（{by}）</span>}
    </div>
  );
}
