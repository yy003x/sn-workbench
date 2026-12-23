import { ShieldAlertIcon } from "lucide-react";
import type { Agent } from "@snw/api-client";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { agentTiers, configOption, noTierReason } from "@/lib/agents";
import { cn } from "@/lib/utils";

function summary(agent: Agent): string {
  const models = configOption(agent, "model")?.options.length ?? 0;
  const parts = [models ? `${models} 个模型` : agent.probed_at ? "没有可选模型" : "还没探测"];
  if (agent.sandboxed_exec) parts.push("命令在执行器自带的沙箱里运行");
  return parts.join(" · ");
}

/** 执行器：不可用或没有可用权限档的置灰，显示原因和安装提示。 */
export function ExecutorPicker({
  agents,
  value,
  onChange,
  allowFullAccess,
}: {
  agents: readonly Agent[];
  value: string | null;
  onChange: (id: string) => void;
  /** 服务配置的 policy.allow_full_access，用来解释为什么没有可用的权限档 */
  allowFullAccess?: boolean | undefined;
}) {
  if (agents.length === 0) {
    return <p className="text-sm text-muted-foreground">注册表里没有执行器。</p>;
  }
  return (
    <RadioGroup value={value ?? ""} onValueChange={onChange} aria-label="执行器" className="grid gap-2 sm:grid-cols-2">
      {agents.map((agent) => {
        const id = `agent-${agent.id}`;
        const noTiers = agent.available && agentTiers(agent).length === 0;
        const usable = agent.available && !noTiers;
        return (
          <label
            key={agent.id}
            htmlFor={id}
            data-testid={`executor-${agent.id}`}
            data-available={agent.available}
            data-usable={usable}
            className={cn(
              "flex items-start gap-2.5 rounded-md border p-2.5 transition-colors",
              usable
                ? "cursor-pointer hover:bg-muted/40 has-data-[state=checked]:border-primary has-data-[state=checked]:bg-muted/50"
                : "cursor-not-allowed bg-muted/30",
            )}
          >
            <RadioGroupItem id={id} value={agent.id} disabled={!usable} className="mt-0.5" />
            <span className="min-w-0 flex-1 space-y-0.5">
              <span className="flex items-center gap-2">
                <span className={cn("text-sm font-medium", !usable && "text-muted-foreground")}>{agent.name}</span>
                <span className="font-mono text-xs text-muted-foreground">{agent.id}</span>
                {agent.available && agent.isolation === "partial" && (
                  <span title="部分隔离：未能确认已关闭用户级的 MCP、连接器和插件" className="ml-auto">
                    <ShieldAlertIcon className="size-3.5 text-amber-600 dark:text-amber-400" aria-label="部分隔离" />
                  </span>
                )}
              </span>
              {noTiers ? (
                <>
                  <span className="block text-xs font-medium text-amber-800 dark:text-amber-300">没有可用的权限档</span>
                  <span className="block text-xs text-muted-foreground">{noTierReason(allowFullAccess)}</span>
                </>
              ) : agent.available ? (
                <span className="block text-xs text-muted-foreground">{summary(agent)}</span>
              ) : (
                <>
                  <span className="block text-xs text-red-700 dark:text-red-400">
                    不可用：{agent.unavailable_reason ?? "找不到执行器命令"}
                  </span>
                  {agent.install_hint && (
                    <span className="block text-xs text-muted-foreground">
                      安装：<code className="rounded bg-muted px-1">{agent.install_hint}</code>
                    </span>
                  )}
                </>
              )}
            </span>
          </label>
        );
      })}
    </RadioGroup>
  );
}
