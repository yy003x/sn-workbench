import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createRoute, Link, useNavigate } from "@tanstack/react-router";
import { useMemo } from "react";
import type { CreateSessionRequest } from "@snw/api-client";
import { ErrorAlert, PageBody, PageHeader } from "@/components/page";
import { Skeleton } from "@/components/ui/skeleton";
import { NewSessionForm } from "@/features/new-session/new-session-form";
import { queryKeys, useApi } from "@/lib/api";
import { loadRecentWorkspaces, mergeWorkspaces, rememberWorkspace } from "@/lib/recent-workspaces";
import { rootRoute } from "./root";

interface NewSessionSearch {
  agent?: string;
  workspace?: string;
}

export const newSessionRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/new",
  validateSearch: (search: Record<string, unknown>): NewSessionSearch => ({
    agent: typeof search.agent === "string" ? search.agent : undefined,
    workspace: typeof search.workspace === "string" ? search.workspace : undefined,
  }),
  component: NewSessionPage,
});

function NewSessionPage() {
  const api = useApi();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const search = newSessionRoute.useSearch();

  const agents = useQuery({ queryKey: queryKeys.agents, queryFn: ({ signal }) => api.listAgents({ signal }) });
  const config = useQuery({ queryKey: queryKeys.config, queryFn: ({ signal }) => api.getConfig({ signal }), staleTime: 60_000 });
  const recentSessions = useQuery({
    queryKey: queryKeys.attention,
    queryFn: ({ signal }) => api.listSessions({ limit: 200 }, { signal }),
  });
  const recent = useMemo(
    () => mergeWorkspaces(loadRecentWorkspaces(), recentSessions.data?.sessions.map((s) => s.workspace) ?? []),
    [recentSessions.data],
  );

  const submit = async (body: CreateSessionRequest) => {
    const result = await api.createSession(body);
    rememberWorkspace(result.session.workspace);
    void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
    await navigate({ to: "/sessions/$id", params: { id: result.session.id } });
  };

  return (
    <>
      <PageHeader title="新建会话" description="选择工作区和执行器，给出第一轮指令" />
      <PageBody>
        <div className="mx-auto max-w-3xl p-4 sm:p-6">
          {agents.isPending ? (
            <div className="space-y-4">
              <Skeleton className="h-16" />
              <Skeleton className="h-28" />
              <Skeleton className="h-16" />
              <Skeleton className="h-40" />
            </div>
          ) : agents.isError ? (
            <ErrorAlert error={agents.error} title="读取执行器失败" />
          ) : (
            <NewSessionForm
              // 执行器探测结果变化时保留已填的内容：表单只在首次加载时初始化
              agents={agents.data}
              config={config.data}
              recentWorkspaces={recent}
              initial={search}
              onSubmit={submit}
            />
          )}
          <p className="mt-6 text-xs text-muted-foreground">
            执行器的可用性和可选值来自探测结果，可以在 <Link to="/agents" className="underline underline-offset-4">执行器</Link> 页面重新探测。
          </p>
        </div>
      </PageBody>
    </>
  );
}
