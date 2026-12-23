import { CheckIcon, CircleAlertIcon, RefreshCwIcon, ShieldAlertIcon, ShieldCheckIcon, XIcon } from "lucide-react";
import type { Agent } from "@snw/api-client";
import { errorMessage } from "@snw/api-client";
import { AvailabilityBadge, TierBadge } from "@/components/status-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardAction, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Spinner } from "@/components/ui/spinner";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { agentTiers, noTierReason, valueName } from "@/lib/agents";
import { formatDateTime, formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

const CATEGORY_LABEL: Record<string, string> = {
  model: "模型",
  thought_level: "推理强度",
  mode: "模式",
};

function Capability({ on, label }: { on: boolean; label: string }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-xs",
        on ? "border-emerald-500/30 text-foreground" : "text-muted-foreground line-through decoration-muted-foreground/50",
      )}
    >
      {on ? <CheckIcon className="size-3 text-emerald-600 dark:text-emerald-400" /> : <XIcon className="size-3" />}
      {label}
    </span>
  );
}

export function AgentCard({
  agent,
  onProbe,
  probing = false,
  probeError,
  allowFullAccess,
}: {
  agent: Agent;
  onProbe: () => void;
  probing?: boolean;
  probeError?: unknown;
  /** 服务配置的 policy.allow_full_access，用来解释为什么没有可用的权限档 */
  allowFullAccess?: boolean | undefined;
}) {
  const caps = agent.capabilities;
  const tiers = agentTiers(agent);
  return (
    <Card size="sm" data-testid={`agent-${agent.id}`}>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {agent.name}
          <span className="font-mono text-xs font-normal text-muted-foreground">{agent.id}</span>
          <AvailabilityBadge available={agent.available} />
        </CardTitle>
        <CardDescription title={agent.probed_at ? formatDateTime(agent.probed_at) : undefined}>
          {agent.probed_at ? `探测于 ${formatRelative(agent.probed_at)}（${formatDateTime(agent.probed_at)}）` : "还没有成功探测过"}
        </CardDescription>
        <CardAction>
          <Button variant="outline" size="sm" onClick={onProbe} disabled={probing}>
            {probing ? <Spinner data-icon="inline-start" /> : <RefreshCwIcon data-icon="inline-start" />}
            {probing ? "探测中…" : "重新探测"}
          </Button>
        </CardAction>
      </CardHeader>
      <CardContent className="space-y-3">
        {!agent.available && (
          <Alert variant="destructive">
            <CircleAlertIcon />
            <AlertTitle>不可用：{agent.unavailable_reason ?? "找不到执行器命令"}</AlertTitle>
            {agent.install_hint && (
              <AlertDescription>
                安装：<code className="rounded bg-muted px-1 text-foreground">{agent.install_hint}</code>
              </AlertDescription>
            )}
          </Alert>
        )}
        {(probeError !== undefined && probeError !== null) || agent.probe_error ? (
          <Alert variant="destructive">
            <CircleAlertIcon />
            <AlertTitle>最近一次探测失败</AlertTitle>
            <AlertDescription className="break-words">
              {probeError ? errorMessage(probeError) : agent.probe_error}
            </AlertDescription>
          </Alert>
        ) : null}

        <dl className="grid grid-cols-[5.5rem_minmax(0,1fr)] gap-x-3 gap-y-2 text-sm">
          <dt className="text-muted-foreground">隔离</dt>
          <dd>
            {agent.isolation === "full" ? (
              <span className="inline-flex items-center gap-1">
                <ShieldCheckIcon className="size-4 text-emerald-600 dark:text-emerald-400" />
                完全隔离：已确认关闭用户级的 MCP、连接器和插件
              </span>
            ) : (
              <span className="inline-flex items-start gap-1 text-amber-800 dark:text-amber-300">
                <ShieldAlertIcon className="mt-0.5 size-4 shrink-0" />
                部分隔离：未能确认已关闭用户级的 MCP、连接器和插件
              </span>
            )}
          </dd>
          <dt className="text-muted-foreground">执行命令</dt>
          <dd>{agent.sandboxed_exec ? "在执行器自带的沙箱里运行" : "直接在本机运行，没有沙箱"}</dd>
          <dt className="text-muted-foreground">权限档</dt>
          <dd className="flex flex-wrap gap-1">
            {tiers.length ? (
              tiers.map((tier) => <TierBadge key={tier} tier={tier} />)
            ) : (
              <span data-testid="no-tier" className="text-amber-800 dark:text-amber-300">
                <span className="font-medium">没有可用的权限档，不能新建会话。</span>
                <span className="block text-xs text-muted-foreground">{noTierReason(allowFullAccess)}</span>
              </span>
            )}
          </dd>
          <dt className="text-muted-foreground">能力</dt>
          <dd className="flex flex-wrap gap-1">
            {caps ? (
              <>
                <Capability on={caps.load_session} label="加载会话" />
                <Capability on={caps.resume_session} label="续接会话" />
                <Capability on={caps.list_sessions} label="列出会话" />
                <Capability on={caps.close_session} label="关闭会话" />
                <Capability on={caps.prompt.image} label="图片输入" />
                <Capability on={caps.prompt.audio} label="音频输入" />
                <Capability on={caps.prompt.embedded_context} label="内嵌上下文" />
              </>
            ) : (
              <span className="text-muted-foreground">还没探测</span>
            )}
          </dd>
          {agent.native_modes.length > 0 && (
            <>
              <dt className="text-muted-foreground">原生模式</dt>
              <dd className="flex flex-wrap gap-1">
                {agent.native_modes.map((mode) => (
                  <span key={mode.id} className="rounded bg-muted px-1.5 py-0.5 text-xs" title={mode.id}>
                    {mode.name}
                  </span>
                ))}
              </dd>
            </>
          )}
        </dl>

        {agent.config_options.length > 0 && (
          <div className="rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-40">配置项</TableHead>
                  <TableHead className="w-36">当前值</TableHead>
                  <TableHead>可选值</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {agent.config_options.map((option) => (
                  <TableRow key={option.id}>
                    <TableCell className="align-top">
                      <div className="font-medium">{option.name}</div>
                      <div className="font-mono text-xs text-muted-foreground">
                        {option.id}
                        {option.category ? ` · ${CATEGORY_LABEL[option.category] ?? option.category}` : ""}
                      </div>
                    </TableCell>
                    <TableCell className="align-top">{valueName(option, option.current_value) ?? "—"}</TableCell>
                    <TableCell className="align-top whitespace-normal">
                      <div className="flex flex-wrap gap-1">
                        {option.options.map((value) => (
                          <span
                            key={value.value}
                            title={[value.value, value.description].filter(Boolean).join("：")}
                            className={cn(
                              "rounded border px-1.5 py-0.5 text-xs",
                              value.value === option.current_value && "border-primary/50 bg-muted",
                            )}
                          >
                            {value.name}
                          </span>
                        ))}
                        {option.options.length === 0 && <span className="text-xs text-muted-foreground">{option.type}</span>}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
