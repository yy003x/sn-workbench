import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createRoute } from "@tanstack/react-router";
import { RefreshCwIcon } from "lucide-react";
import type { Agent } from "@snw/api-client";
import { ErrorAlert, PageBody, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { AgentCard } from "@/features/agents/agent-card";
import { queryKeys, useApi } from "@/lib/api";
import { rootRoute } from "./root";

export const agentsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents",
  component: AgentsPage,
});

function AgentsPage() {
  const api = useApi();
  const queryClient = useQueryClient();
  const agents = useQuery({ queryKey: queryKeys.agents, queryFn: ({ signal }) => api.listAgents({ signal }) });
  const config = useQuery({ queryKey: queryKeys.config, queryFn: ({ signal }) => api.getConfig({ signal }) });
  const probe = useMutation({
    mutationFn: (id: string) => api.probeAgent(id),
    onSuccess: (agent) => {
      queryClient.setQueryData<Agent[]>(queryKeys.agents, (old) => old?.map((a) => (a.id === agent.id ? agent : a)));
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: queryKeys.agents }),
  });

  const available = agents.data?.filter((a) => a.available).length ?? 0;

  return (
    <>
      <PageHeader
        title="执行器"
        description={agents.data ? `${agents.data.length} 个执行器，${available} 个可用` : "注册表里的执行器和探测结果"}
        actions={
          <Button variant="outline" size="sm" onClick={() => void agents.refetch()} disabled={agents.isFetching}>
            <RefreshCwIcon data-icon="inline-start" className={agents.isFetching ? "animate-spin" : undefined} />
            刷新
          </Button>
        }
      />
      <PageBody>
        <div className="mx-auto max-w-4xl space-y-3 p-4">
          <p className="text-xs text-muted-foreground">
            可用性检查执行器命令和它依赖的外部命令；能力和可选值来自探测：在空目录里握手并新建一个会话，读取后关闭。重新探测最多需要 60 秒。
          </p>
          {agents.isPending ? (
            Array.from({ length: 3 }, (_, i) => <Skeleton key={i} className="h-48" />)
          ) : agents.isError ? (
            <ErrorAlert error={agents.error} title="读取执行器失败" />
          ) : (
            agents.data.map((agent) => (
              <AgentCard
                key={agent.id}
                agent={agent}
                probing={probe.isPending && probe.variables === agent.id}
                probeError={probe.isError && probe.variables === agent.id ? probe.error : undefined}
                onProbe={() => probe.mutate(agent.id)}
                allowFullAccess={config.data?.policy.allow_full_access}
              />
            ))
          )}
        </div>
      </PageBody>
    </>
  );
}
