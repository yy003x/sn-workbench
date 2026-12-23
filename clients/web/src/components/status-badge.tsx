import { Badge } from "@/components/ui/badge";
import { Spinner } from "@/components/ui/spinner";
import { SESSION_STATUS_LABEL, TIER_INFO, TURN_STATUS_LABEL, tierLabel } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { Tier } from "@snw/api-client";

type Tone = "neutral" | "info" | "success" | "warning" | "danger" | "muted";

const TONE_CLASS: Record<Tone, string> = {
  neutral: "border-border bg-background text-foreground",
  info: "border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  success: "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  warning: "border-amber-500/40 bg-amber-500/15 text-amber-800 dark:text-amber-300",
  danger: "border-red-500/30 bg-red-500/10 text-red-700 dark:text-red-300",
  muted: "border-border bg-muted text-muted-foreground",
};

function ToneBadge({ tone, spin, children, className }: { tone: Tone; spin?: boolean; children: React.ReactNode; className?: string }) {
  return (
    <Badge variant="outline" className={cn("gap-1 font-normal", TONE_CLASS[tone], className)}>
      {spin && <Spinner className="size-3" aria-hidden />}
      {children}
    </Badge>
  );
}

const SESSION_TONE: Record<string, Tone> = {
  starting: "info",
  ready: "success",
  busy: "info",
  detached: "muted",
  failed: "danger",
  closed: "muted",
};

export function SessionStatusBadge({ status, pending = 0 }: { status: string; pending?: number }) {
  if (pending > 0 && status !== "closed") {
    return <ToneBadge tone="warning">等待审批{pending > 1 ? ` ×${pending}` : ""}</ToneBadge>;
  }
  return (
    <ToneBadge tone={SESSION_TONE[status] ?? "neutral"} spin={status === "busy" || status === "starting"}>
      {SESSION_STATUS_LABEL[status] ?? status}
    </ToneBadge>
  );
}

const TURN_TONE: Record<string, Tone> = {
  queued: "muted",
  running: "info",
  awaiting_approval: "warning",
  succeeded: "success",
  failed: "danger",
  canceled: "muted",
  interrupted: "warning",
};

export function TurnStatusBadge({ status }: { status: string | null }) {
  if (!status) return null;
  return (
    <ToneBadge tone={TURN_TONE[status] ?? "neutral"} spin={status === "running"}>
      {TURN_STATUS_LABEL[status] ?? status}
    </ToneBadge>
  );
}

export function TierBadge({ tier, className }: { tier: string; className?: string }) {
  const tone = TIER_INFO[tier as Tier]?.tone;
  return (
    <ToneBadge tone={tone === "danger" ? "danger" : tone === "safe" ? "neutral" : "info"} className={className}>
      {tierLabel(tier)}
    </ToneBadge>
  );
}

export function AvailabilityBadge({ available }: { available: boolean }) {
  return <ToneBadge tone={available ? "success" : "danger"}>{available ? "可用" : "不可用"}</ToneBadge>;
}

export { ToneBadge };
