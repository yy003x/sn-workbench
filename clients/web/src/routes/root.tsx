import { useQuery } from "@tanstack/react-query";
import { createRootRoute, Link, Outlet, useLocation } from "@tanstack/react-router";
import { BotIcon, MessagesSquareIcon, MonitorIcon, MoonIcon, PlusIcon, SettingsIcon, SunIcon, type LucideIcon } from "lucide-react";
import { useEffect } from "react";
import { PageBody, PageHeader } from "@/components/page";
import { UnauthorizedPage } from "@/components/unauthorized";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { queryKeys, useApi, useUnauthorized } from "@/lib/api";
import { setTheme, useTheme, type ThemeChoice } from "@/lib/theme";
import { cn } from "@/lib/utils";

function NavLink({
  to,
  icon: Icon,
  label,
  badge,
  section,
}: {
  to: string;
  icon: LucideIcon;
  label: string;
  badge?: number;
  /** 也算在这一项下面的其他页面，例如会话详情属于「会话」 */
  section?: RegExp;
}) {
  const pathname = useLocation({ select: (location) => location.pathname });
  const inSection = section?.test(pathname) ?? false;
  return (
    <Link
      to={to}
      activeOptions={{ exact: to === "/", includeSearch: false }}
      title={label}
      aria-current={inSection ? "true" : undefined}
      className={cn(
        "relative flex h-8 items-center justify-center gap-2 rounded-md px-2 text-sm text-sidebar-foreground/80 md:justify-start transition-colors hover:bg-sidebar-accent hover:text-sidebar-accent-foreground data-[status=active]:bg-sidebar-accent data-[status=active]:font-medium data-[status=active]:text-sidebar-accent-foreground",
        inSection && "bg-sidebar-accent font-medium text-sidebar-accent-foreground",
      )}
    >
      <Icon className="size-4 shrink-0" aria-hidden />
      <span className="hidden flex-1 md:inline">{label}</span>
      {badge ? (
        <span
          className="absolute -top-1 -right-1 rounded-full bg-amber-500 px-1.5 text-[11px] leading-4 font-medium text-white md:static"
          aria-label={`${badge} 个会话等待审批`}
          title={`${badge} 个会话等待审批`}
        >
          {badge}
        </span>
      ) : null}
    </Link>
  );
}

const THEME_NEXT: Record<ThemeChoice, ThemeChoice> = { system: "light", light: "dark", dark: "system" };
const THEME_LABEL: Record<ThemeChoice, string> = { system: "跟随系统", light: "浅色", dark: "深色" };
const THEME_ICON: Record<ThemeChoice, LucideIcon> = { system: MonitorIcon, light: SunIcon, dark: MoonIcon };

function ThemeToggle() {
  const theme = useTheme();
  const Icon = THEME_ICON[theme];
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="icon-sm" onClick={() => setTheme(THEME_NEXT[theme])} aria-label={`外观：${THEME_LABEL[theme]}`}>
          <Icon />
        </Button>
      </TooltipTrigger>
      <TooltipContent>外观：{THEME_LABEL[theme]}（点击切换）</TooltipContent>
    </Tooltip>
  );
}

function ServerStatus() {
  const api = useApi();
  const health = useQuery({
    queryKey: queryKeys.health,
    queryFn: ({ signal }) => api.health({ signal }),
    refetchInterval: 15_000,
    retry: false,
  });
  const ok = health.data?.ok === true && !health.isError;
  const label = ok ? `服务运行中 · ${health.data?.version}` : health.isPending ? "连接中…" : "连不上服务";
  return (
    <div className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground" title={label}>
      <span className={cn("size-2 shrink-0 rounded-full", ok ? "bg-emerald-500" : health.isPending ? "bg-muted-foreground/40" : "bg-red-500")} />
      <span className="hidden truncate md:inline">{label}</span>
    </div>
  );
}

/** 等待审批的会话数：显示在侧栏和标签页标题上，不会漏看。 */
function useWaitingCount(): number {
  const api = useApi();
  const query = useQuery({
    queryKey: queryKeys.attention,
    queryFn: ({ signal }) => api.listSessions({ limit: 200 }, { signal }),
    refetchInterval: 5_000,
  });
  const count = query.data?.sessions.filter((s) => s.pending_permissions > 0 && s.status !== "closed").length ?? 0;
  useEffect(() => {
    document.title = count > 0 ? `(${count}) 待审批 · sn-workbench` : "sn-workbench";
  }, [count]);
  return count;
}

export function RootLayout() {
  const unauthorized = useUnauthorized();
  if (unauthorized) return <UnauthorizedPage />;
  return <Shell />;
}

function Shell() {
  const waiting = useWaitingCount();
  return (
    <div className="flex h-svh overflow-hidden">
      <aside className="flex w-14 shrink-0 flex-col border-r bg-sidebar text-sidebar-foreground md:w-52">
        <div className="flex h-12 items-center gap-2 border-b px-3">
          <span className="flex size-6 items-center justify-center rounded-md bg-primary text-[11px] font-bold text-primary-foreground">
            SN
          </span>
          <span className="hidden text-sm font-semibold tracking-tight md:inline">sn-workbench</span>
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 p-2" aria-label="导航">
          <NavLink to="/" icon={MessagesSquareIcon} label="会话" badge={waiting} section={/^\/sessions\//} />
          <NavLink to="/new" icon={PlusIcon} label="新建会话" />
          <NavLink to="/agents" icon={BotIcon} label="执行器" />
          <NavLink to="/settings" icon={SettingsIcon} label="设置" />
        </nav>
        <div className="flex flex-col items-center gap-1 border-t px-3 py-2 md:flex-row">
          <ServerStatus />
          <div className="md:ml-auto">
            <ThemeToggle />
          </div>
        </div>
      </aside>
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <Outlet />
      </main>
    </div>
  );
}

function NotFound() {
  return (
    <>
      <PageHeader title="页面不存在" />
      <PageBody className="p-6">
        <p className="text-sm text-muted-foreground">
          这个地址没有对应的页面。<Link to="/" className="text-foreground underline underline-offset-4">回到会话列表</Link>
        </p>
      </PageBody>
    </>
  );
}

export const rootRoute = createRootRoute({
  component: RootLayout,
  notFoundComponent: NotFound,
});
