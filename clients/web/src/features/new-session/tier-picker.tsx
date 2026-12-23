import { ShieldOffIcon, TriangleAlertIcon } from "lucide-react";
import type { Tier } from "@snw/api-client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { noTierReason } from "@/lib/agents";
import { TIER_INFO } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 全权访问的警示：选中 full-access 时显示。 */
export function FullAccessWarning() {
  return (
    <Alert variant="destructive" data-testid="full-access-warning" className="border-red-500/40 bg-red-500/5">
      <TriangleAlertIcon />
      <AlertTitle>完全访问不做任何限制</AlertTitle>
      <AlertDescription>
        执行器可以修改任何文件、执行任何命令、访问网络，等同于你本人在终端里操作。只在可信的任务和工作区里使用。
      </AlertDescription>
    </Alert>
  );
}

/** 权限档：选项来自执行器开放的档位（Agent.modes），full-access 用红色警示。 */
export function TierPicker({
  tiers,
  value,
  onChange,
  disabled = false,
  idPrefix = "tier",
  allowFullAccess,
}: {
  tiers: readonly Tier[];
  value: Tier | null;
  onChange: (tier: Tier) => void;
  disabled?: boolean;
  idPrefix?: string;
  /** 服务配置的 policy.allow_full_access，用来解释为什么没有可用的权限档 */
  allowFullAccess?: boolean | undefined;
}) {
  if (tiers.length === 0) {
    return (
      <Alert data-testid="no-tier" className="border-amber-500/40 bg-amber-500/5 text-amber-900 dark:text-amber-200">
        <ShieldOffIcon />
        <AlertTitle>这个执行器没有可用的权限档，不能新建会话</AlertTitle>
        <AlertDescription>{noTierReason(allowFullAccess)}</AlertDescription>
      </Alert>
    );
  }
  return (
    <div className="space-y-2">
      <RadioGroup
        value={value ?? ""}
        onValueChange={(next) => onChange(next as Tier)}
        disabled={disabled}
        aria-label="权限档"
        className="grid grid-cols-2 gap-2 lg:grid-cols-4"
      >
        {tiers.map((tier) => {
          const info = TIER_INFO[tier];
          const danger = info.tone === "danger";
          const id = `${idPrefix}-${tier}`;
          return (
            <label
              key={tier}
              htmlFor={id}
              className={cn(
                "flex cursor-pointer items-start gap-2 rounded-md border p-2.5 transition-colors hover:bg-muted/40",
                "has-data-[state=checked]:border-primary has-data-[state=checked]:bg-muted/50",
                danger &&
                  "border-red-500/40 has-data-[state=checked]:border-red-600 has-data-[state=checked]:bg-red-500/10 dark:has-data-[state=checked]:border-red-500",
              )}
            >
              <RadioGroupItem
                id={id}
                value={tier}
                className={cn("mt-0.5", danger && "data-checked:border-red-600 data-checked:bg-red-600")}
              />
              <span className="min-w-0">
                <span className={cn("block text-sm font-medium", danger && "text-red-700 dark:text-red-400")}>{info.label}</span>
                <span className="block font-mono text-[11px] text-muted-foreground">{tier}</span>
              </span>
            </label>
          );
        })}
      </RadioGroup>
      {value && <p className="text-xs text-muted-foreground">{TIER_INFO[value].description}</p>}
      {value === "full-access" && <FullAccessWarning />}
    </div>
  );
}
