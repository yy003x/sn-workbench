import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createRoute, Link, useNavigate } from "@tanstack/react-router";
import { ArrowDownIcon, SearchXIcon } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { activeTurn, isApiError, type PatchSessionRequest, type Session, type SessionDetail } from "@snw/api-client";
import { ErrorAlert, PageBody, PageHeader } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { Composer } from "@/features/session-detail/composer";
import { PermissionCard } from "@/features/session-detail/permission-card";
import { SessionHeader } from "@/features/session-detail/session-header";
import { TimelineView } from "@/features/session-detail/timeline";
import { useSessionTimeline, type StreamState } from "@/features/session-detail/use-session-timeline";
import { queryKeys, useApi } from "@/lib/api";
import { cn } from "@/lib/utils";
import { rootRoute } from "./root";

export const sessionDetailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/sessions/$id",
  component: SessionDetailRoute,
});

function SessionDetailRoute() {
  const { id } = sessionDetailRoute.useParams();
  // 换会话时整页重建：输入框、滚动位置、时间线都从头开始
  return <SessionDetailPage key={id} id={id} />;
}

const STREAM_LABEL: Record<StreamState, string> = {
  connecting: "连接中…",
  open: "实时",
  reconnecting: "重新连接中…",
};

function StreamIndicator({ state }: { state: StreamState }) {
  return (
    <span className="flex items-center gap-1.5 rounded-full border bg-background/90 px-2 py-0.5 text-[11px] text-muted-foreground shadow-xs backdrop-blur">
      <span
        className={cn(
          "size-1.5 rounded-full",
          state === "open" ? "bg-emerald-500" : state === "connecting" ? "bg-muted-foreground/50" : "animate-pulse bg-amber-500",
        )}
      />
      {STREAM_LABEL[state]}
    </span>
  );
}

/** 时间线的滚动区：在底部时跟随新内容，用户往上翻时停止跟随，并显示「回到最新」。 */
function FollowScroll({ children, overlay }: { children: ReactNode; overlay?: ReactNode }) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const [atBottom, setAtBottom] = useState(true);

  const toBottom = useCallback(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, []);

  useLayoutEffect(() => {
    if (stick.current) toBottom();
  });

  useEffect(() => {
    if (typeof ResizeObserver === "undefined" || !content.current) return;
    const observer = new ResizeObserver(() => {
      if (stick.current) toBottom();
    });
    observer.observe(content.current);
    return () => observer.disconnect();
  }, [toBottom]);

  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={scroller}
        className="h-full overflow-y-auto"
        onScroll={() => {
          const el = scroller.current!;
          const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          stick.current = near;
          setAtBottom(near);
        }}
      >
        <div ref={content} className="mx-auto max-w-4xl px-4 py-5">
          {children}
        </div>
      </div>
      <div className="pointer-events-none absolute top-2 right-4">{overlay}</div>
      {!atBottom && (
        <Button
          variant="secondary"
          size="sm"
          className="absolute bottom-3 left-1/2 -translate-x-1/2 shadow-md"
          onClick={() => {
            stick.current = true;
            setAtBottom(true);
            toBottom();
          }}
        >
          <ArrowDownIcon data-icon="inline-start" />
          回到最新
        </Button>
      )}
    </div>
  );
}

function SessionDetailPage({ id }: { id: string }) {
  const api = useApi();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const detail = useQuery({
    queryKey: queryKeys.session(id),
    queryFn: ({ signal }) => api.getSession(id, { signal }),
    refetchInterval: 15_000,
  });
  const agents = useQuery({ queryKey: queryKeys.agents, queryFn: ({ signal }) => api.listAgents({ signal }) });
  const config = useQuery({ queryKey: queryKeys.config, queryFn: ({ signal }) => api.getConfig({ signal }), staleTime: 60_000 });
  // 会话不存在（例如在别处被删除）时不再订阅事件流，免得一直重连
  const missing = detail.isError && isApiError(detail.error, 404);
  const { timeline, stream } = useSessionTimeline(id, missing ? undefined : detail.data);
  const [draft, setDraft] = useState("");

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.session(id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
  };
  const storeSession = (session: Session) =>
    queryClient.setQueryData<SessionDetail>(queryKeys.session(id), (old) => (old ? { ...old, session } : old));

  if (detail.isPending) {
    return (
      <>
        <PageHeader title={<Skeleton className="h-4 w-48" />} />
        <div className="mx-auto w-full max-w-4xl space-y-4 p-4">
          <Skeleton className="h-10 w-2/3 self-end" />
          <Skeleton className="h-24" />
          <Skeleton className="h-8" />
          <Skeleton className="h-32" />
        </div>
      </>
    );
  }
  if (detail.isError) {
    return (
      <>
        <PageHeader title="会话" />
        <PageBody className="p-4">
          {missing ? (
            <Empty className="border">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <SearchXIcon />
                </EmptyMedia>
                <EmptyTitle>会话不存在</EmptyTitle>
                <EmptyDescription className="font-mono">{id}</EmptyDescription>
              </EmptyHeader>
              <EmptyContent>
                <Button asChild variant="outline" size="sm">
                  <Link to="/">回到会话列表</Link>
                </Button>
              </EmptyContent>
            </Empty>
          ) : (
            <ErrorAlert error={detail.error} title="读取会话失败" />
          )}
        </PageBody>
      </>
    );
  }

  const session = detail.data.session;
  const agent = agents.data?.find((a) => a.id === session.agent);
  const running = timeline ? activeTurn(timeline) !== undefined : session.status === "busy";
  const pending = timeline?.pending ?? detail.data.pending_permissions;
  const closed = session.status === "closed";

  return (
    <div className="flex h-full min-h-0 flex-col">
      <SessionHeader
        session={session}
        agent={agent}
        socket={config.data?.listen.unix}
        active={running}
        usage={timeline?.usage ?? null}
        currentModeId={timeline?.currentModeId ?? null}
        draft={draft}
        onPatch={async (body: PatchSessionRequest) => {
          storeSession(await api.updateSession(id, body));
          refresh();
        }}
        onCancel={async () => {
          await api.cancel(id);
          refresh();
        }}
        onClose={async () => {
          storeSession(await api.closeSession(id));
          refresh();
        }}
        onDelete={async () => {
          await api.deleteSession(id);
          void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
          await navigate({ to: "/" });
          queryClient.removeQueries({ queryKey: queryKeys.session(id) });
        }}
      />
      <FollowScroll overlay={<StreamIndicator state={stream} />}>
        {timeline ? (
          <TimelineView timeline={timeline} />
        ) : (
          <div className="space-y-3">
            <Skeleton className="h-10" />
            <Skeleton className="h-24" />
          </div>
        )}
      </FollowScroll>
      <div className="shrink-0 border-t bg-background">
        <div className="mx-auto max-w-4xl space-y-2 px-4 py-3">
          {pending.length > 0 && (
            <div className="max-h-[45vh] space-y-2 overflow-y-auto" aria-label="待审批">
              {pending.map((permission) => (
                <PermissionCard
                  key={permission.id}
                  permission={permission}
                  onDecide={async (optionId) => {
                    await api.decidePermission(id, permission.id, optionId);
                    refresh();
                  }}
                />
              ))}
            </div>
          )}
          <Composer
            value={draft}
            onValueChange={setDraft}
            disabled={closed}
            disabledReason="会话已关闭，不能再追问"
            queued={running}
            onSubmit={async (prompt) => {
              await api.createTurn(id, prompt);
              refresh();
            }}
          />
        </div>
      </div>
    </div>
  );
}
