import { useQuery } from "@tanstack/react-query";
import { createRoute } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { CopyButton } from "@/components/copy-button";
import { ErrorAlert, PageBody, PageHeader } from "@/components/page";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { queryKeys, useApi } from "@/lib/api";
import { rootRoute } from "./root";

export const settingsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/settings",
  component: SettingsPage,
});

function Row({ label, children, copy }: { label: string; children: ReactNode; copy?: string }) {
  return (
    <div className="grid grid-cols-[9rem_minmax(0,1fr)] items-start gap-3 py-1.5 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="flex min-w-0 items-center gap-1">
        <span className="min-w-0 break-words">{children}</span>
        {copy && <CopyButton text={copy} />}
      </dd>
    </div>
  );
}

function Path({ value, empty = "（未设置）" }: { value: string; empty?: string }) {
  return value ? <span className="font-mono text-xs break-all">{value}</span> : <span className="text-muted-foreground">{empty}</span>;
}

function Section({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {description && <CardDescription>{description}</CardDescription>}
      </CardHeader>
      <CardContent>
        <dl className="divide-y">{children}</dl>
      </CardContent>
    </Card>
  );
}

function SettingsPage() {
  const api = useApi();
  const config = useQuery({ queryKey: queryKeys.config, queryFn: ({ signal }) => api.getConfig({ signal }) });
  const health = useQuery({ queryKey: queryKeys.health, queryFn: ({ signal }) => api.health({ signal }) });
  const c = config.data;

  return (
    <>
      <PageHeader title="设置" description="只读：修改配置文件后重启服务生效" />
      <PageBody>
        <div className="mx-auto max-w-3xl space-y-3 p-4">
          {config.isPending ? (
            Array.from({ length: 3 }, (_, i) => <Skeleton key={i} className="h-40" />)
          ) : config.isError ? (
            <ErrorAlert error={config.error} title="读取配置失败" />
          ) : c ? (
            <>
              <Section title="工作区" description="会话的工作区必须在这些根目录之内（已解析符号链接）">
                {c.workspace_roots.length ? (
                  c.workspace_roots.map((root, i) => (
                    <Row key={root} label={i === 0 ? "允许的根目录" : ""} copy={root}>
                      <Path value={root} />
                    </Row>
                  ))
                ) : (
                  <Row label="允许的根目录">
                    <span className="text-muted-foreground">没有配置，不能新建会话</span>
                  </Row>
                )}
              </Section>
              <Section title="并发与时限">
                <Row label="同时存活的会话">{c.limits.max_live_sessions}</Row>
                <Row label="同时运行的轮次">{c.limits.max_running_turns}</Row>
                <Row label="每个会话排队上限">{c.limits.max_queued_turns}</Row>
                <Row label="审批超时">{c.limits.approval_timeout}（超时按拒绝处理）</Row>
                <Row label="空闲回收">{c.limits.idle_timeout}</Row>
                <Row label="同步等待上限">{c.limits.max_wait}</Row>
                <Row label="指令大小上限">{c.limits.prompt_max_bytes.toLocaleString()} 字节</Row>
                <Row label="请求大小上限">{c.limits.request_max_bytes.toLocaleString()} 字节</Row>
              </Section>
              <Section title="权限策略">
                <Row label="允许完全访问">{c.policy.allow_full_access ? "是" : "否（full-access 档不开放）"}</Row>
                <Row label="只读档允许联网">{c.policy.allow_fetch ? "是" : "否"}</Row>
                <Row label="透传的环境变量">
                  {c.agent_env.allow.length ? (
                    <span className="flex flex-wrap gap-1">
                      {c.agent_env.allow.map((name) => (
                        <code key={name} className="rounded bg-muted px-1 py-px font-mono text-[11px]">
                          {name}
                        </code>
                      ))}
                    </span>
                  ) : (
                    <span className="text-muted-foreground">无</span>
                  )}
                </Row>
              </Section>
              <Section title="服务">
                <Row label="数据目录" copy={c.data_dir}>
                  <Path value={c.data_dir} />
                </Row>
                <Row label="配置文件" copy={c.config_file || undefined}>
                  <Path value={c.config_file} empty="（没有，使用内置默认值）" />
                </Row>
                <Row label="执行器注册表" copy={c.agents_file || undefined}>
                  <Path value={c.agents_file} empty="（内置注册表）" />
                </Row>
                <Row label="仓库根目录" copy={c.root_dir}>
                  <Path value={c.root_dir} />
                </Row>
                <Row label="Unix socket" copy={c.listen.unix}>
                  <Path value={c.listen.unix} />
                </Row>
                <Row label="TCP">
                  <Path value={c.listen.tcp} empty="（没有开 TCP）" />
                </Row>
                {health.data && <Row label="版本">{health.data.version}</Row>}
              </Section>
            </>
          ) : null}
        </div>
      </PageBody>
    </>
  );
}
