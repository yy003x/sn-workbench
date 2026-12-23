import { Link } from "@tanstack/react-router";
import { ShieldAlertIcon } from "lucide-react";
import type { Agent, Session } from "@snw/api-client";
import { SessionStatusBadge, TierBadge } from "@/components/status-badge";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatDateTime, formatRelative, shortPath } from "@/lib/format";
import { useNow } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/** 待审批的会话排在最前，其余保持服务端的顺序（updated_at 倒序）。 */
export function orderSessions(sessions: readonly Session[]): Session[] {
  const waiting = sessions.filter((s) => s.pending_permissions > 0 && s.status !== "closed");
  const rest = sessions.filter((s) => !(s.pending_permissions > 0 && s.status !== "closed"));
  return [...waiting, ...rest];
}

export function sessionTitle(session: Pick<Session, "title" | "id">): string {
  return session.title?.trim() || "未命名会话";
}

export function SessionList({ sessions, agents }: { sessions: readonly Session[]; agents: readonly Agent[] }) {
  const now = useNow(30_000);
  const agentName = (id: string) => agents.find((a) => a.id === id)?.name ?? id;
  return (
    <div className="divide-y rounded-lg border bg-card" role="list" aria-label="会话">
      {orderSessions(sessions).map((session) => {
        const waiting = session.pending_permissions > 0 && session.status !== "closed";
        return (
          <Link
            key={session.id}
            to="/sessions/$id"
            params={{ id: session.id }}
            role="listitem"
            data-testid="session-row"
            data-waiting={waiting}
            className={cn(
              "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-0.5 px-3 py-2 transition-colors hover:bg-muted/50 sm:grid-cols-[minmax(0,1fr)_9rem_7rem_6rem]",
              waiting && "bg-amber-50/70 hover:bg-amber-100/60 dark:bg-amber-500/10 dark:hover:bg-amber-500/15",
              session.status === "closed" && "text-muted-foreground",
            )}
          >
            <div className="min-w-0">
              <div className="flex min-w-0 items-center gap-1.5">
                {waiting && <ShieldAlertIcon className="size-4 shrink-0 text-amber-600 dark:text-amber-400" aria-label="等待审批" />}
                <span className="truncate text-sm font-medium">{sessionTitle(session)}</span>
              </div>
              <div className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
                <span className="shrink-0">{agentName(session.agent)}</span>
                <span aria-hidden>·</span>
                <span className="truncate font-mono" title={session.workspace}>
                  {shortPath(session.workspace, 3)}
                </span>
                <span aria-hidden className="hidden sm:inline">
                  ·
                </span>
                <span className="hidden shrink-0 sm:inline">{session.turn_count} 轮</span>
              </div>
            </div>
            <div className="hidden sm:block">
              <TierBadge tier={session.mode} />
            </div>
            <div className="justify-self-end sm:justify-self-start">
              <SessionStatusBadge status={session.status} pending={session.pending_permissions} />
            </div>
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="hidden text-right text-xs text-muted-foreground tabular-nums sm:block">
                  {formatRelative(session.updated_at, now)}
                </span>
              </TooltipTrigger>
              <TooltipContent>更新于 {formatDateTime(session.updated_at)}</TooltipContent>
            </Tooltip>
          </Link>
        );
      })}
    </div>
  );
}
