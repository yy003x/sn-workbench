import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { createRoute, Link, useNavigate } from "@tanstack/react-router";
import { MessagesSquareIcon, PlusIcon, XIcon } from "lucide-react";
import { SESSION_STATUSES, type SessionStatus } from "@snw/api-client";
import { ErrorAlert, PageBody, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { SessionList } from "@/features/sessions/session-list";
import { queryKeys, useApi } from "@/lib/api";
import { SESSION_STATUS_LABEL, shortPath } from "@/lib/format";
import { loadRecentWorkspaces, mergeWorkspaces } from "@/lib/recent-workspaces";
import { rootRoute } from "./root";

export interface SessionFilters {
  status?: SessionStatus;
  agent?: string;
  workspace?: string;
}

const ALL = "__all__";

function text(value: unknown): string | undefined {
  return typeof value === "string" && value.trim() ? value : undefined;
}

/** 网址里的状态筛选只接受已知的会话状态，其他值当作没有筛选。 */
function sessionStatus(value: unknown): SessionStatus | undefined {
  return SESSION_STATUSES.find((status) => status === value);
}

export const sessionsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  validateSearch: (search: Record<string, unknown>): SessionFilters => ({
    status: sessionStatus(search.status),
    agent: text(search.agent),
    workspace: text(search.workspace),
  }),
  component: SessionsPage,
});

function FilterSelect({
  label,
  value,
  allLabel,
  options,
  onChange,
}: {
  label: string;
  value: string | undefined;
  allLabel: string;
  options: { value: string; label: string; title?: string }[];
  onChange: (value: string | undefined) => void;
}) {
  return (
    <Select value={value ?? ALL} onValueChange={(next) => onChange(next === ALL ? undefined : next)}>
      <SelectTrigger size="sm" aria-label={label} className="min-w-32">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{allLabel}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value} title={option.title}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function SessionsPage() {
  const api = useApi();
  const filters = sessionsRoute.useSearch();
  const navigate = useNavigate({ from: "/" });
  const filtered = Boolean(filters.status || filters.agent || filters.workspace);

  const agents = useQuery({ queryKey: queryKeys.agents, queryFn: ({ signal }) => api.listAgents({ signal }) });
  const attention = useQuery({
    queryKey: queryKeys.attention,
    queryFn: ({ signal }) => api.listSessions({ limit: 200 }, { signal }),
  });
  const list = useInfiniteQuery({
    queryKey: queryKeys.sessionList(filters),
    queryFn: ({ pageParam, signal }) =>
      api.listSessions({ ...filters, limit: 50, cursor: pageParam }, { signal }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 5_000,
  });

  const sessions = list.data?.pages.flatMap((page) => page.sessions) ?? [];
  const workspaces = mergeWorkspaces(
    [...(filters.workspace ? [filters.workspace] : []), ...loadRecentWorkspaces()],
    attention.data?.sessions.map((s) => s.workspace) ?? [],
    20,
  );

  const setFilter = (key: keyof SessionFilters, value: string | undefined) =>
    void navigate({ search: (prev: SessionFilters) => ({ ...prev, [key]: value }) });

  return (
    <>
      <PageHeader
        title="会话"
        description="待审批的会话排在最前面"
        actions={
          <Button asChild size="sm">
            <Link to="/new">
              <PlusIcon data-icon="inline-start" />
              新建会话
            </Link>
          </Button>
        }
      />
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <FilterSelect
          label="按状态筛选"
          value={filters.status}
          allLabel="全部状态"
          options={SESSION_STATUSES.map((status) => ({ value: status, label: SESSION_STATUS_LABEL[status] ?? status }))}
          onChange={(value) => setFilter("status", value)}
        />
        <FilterSelect
          label="按执行器筛选"
          value={filters.agent}
          allLabel="全部执行器"
          options={(agents.data ?? []).map((agent) => ({ value: agent.id, label: agent.name }))}
          onChange={(value) => setFilter("agent", value)}
        />
        <FilterSelect
          label="按工作区筛选"
          value={filters.workspace}
          allLabel="全部工作区"
          options={workspaces.map((path) => ({ value: path, label: shortPath(path, 3), title: path }))}
          onChange={(value) => setFilter("workspace", value)}
        />
        {filtered && (
          <Button variant="ghost" size="sm" onClick={() => void navigate({ search: {} })}>
            <XIcon data-icon="inline-start" />
            清除筛选
          </Button>
        )}
        {list.isFetching && !list.isPending && <span className="ml-auto text-xs text-muted-foreground">刷新中…</span>}
      </div>
      <PageBody className="p-4 *:max-w-5xl">
        {list.isPending ? (
          <div className="space-y-2">
            {Array.from({ length: 6 }, (_, i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : list.isError ? (
          <ErrorAlert error={list.error} title="读取会话列表失败" />
        ) : sessions.length === 0 ? (
          <Empty className="border">
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <MessagesSquareIcon />
              </EmptyMedia>
              <EmptyTitle>{filtered ? "没有符合条件的会话" : "还没有会话"}</EmptyTitle>
              <EmptyDescription>
                {filtered ? "换个筛选条件试试。" : "新建一个会话，选择执行器和工作区，然后给出指令。"}
              </EmptyDescription>
            </EmptyHeader>
            <EmptyContent>
              {filtered ? (
                <Button variant="outline" size="sm" onClick={() => void navigate({ search: {} })}>
                  清除筛选
                </Button>
              ) : (
                <Button asChild size="sm">
                  <Link to="/new">
                    <PlusIcon data-icon="inline-start" />
                    新建会话
                  </Link>
                </Button>
              )}
            </EmptyContent>
          </Empty>
        ) : (
          <div className="space-y-3">
            <SessionList sessions={sessions} agents={agents.data ?? []} />
            {list.hasNextPage && (
              <div className="flex justify-center">
                <Button variant="outline" size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
                  {list.isFetchingNextPage ? "加载中…" : "加载更多"}
                </Button>
              </div>
            )}
          </div>
        )}
      </PageBody>
    </>
  );
}
