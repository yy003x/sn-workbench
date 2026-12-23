/** 会话列表：按状态和执行器筛选，待审批的会话排在最前（执行计划 §12）。 */
import { useMemo, useState } from "react";
import { Box, Text, useInput } from "ink";
import { Spinner } from "@inkjs/ui";
import { isAbortError, SESSION_STATUSES, type Agent, type Session, type SessionStatus } from "@snw/api-client";
import { describeError, formatRelative, shortPath } from "../lib/format.js";
import type { ServiceClient } from "../lib/io.js";
import { sessionStatusLabel } from "../lib/labels.js";
import { useNow, usePolling } from "./hooks.js";
import { KeyHints } from "./widgets.js";

/** 等待用户审批的会话（已关闭的不算）。 */
export function isWaiting(session: Pick<Session, "pending_permissions" | "status">): boolean {
  return session.pending_permissions > 0 && session.status !== "closed";
}

/** 待审批的会话排在最前，其余保持服务端的顺序（updated_at 倒序）。 */
export function orderSessions(sessions: readonly Session[]): Session[] {
  return [...sessions.filter(isWaiting), ...sessions.filter((session) => !isWaiting(session))];
}

/** 状态筛选的取值：空字符串表示全部。 */
export const STATUS_FILTERS: readonly (SessionStatus | "")[] = ["", ...SESSION_STATUSES];

function nextOf<T>(values: readonly T[], current: T): T {
  const index = values.indexOf(current);
  return values[(index + 1) % values.length]!;
}

const STATUS_COLOR: Record<string, string> = {
  starting: "cyan",
  ready: "green",
  busy: "cyan",
  detached: "gray",
  failed: "red",
  closed: "gray",
};

export interface SessionListProps {
  client: ServiceClient;
  pollMs: number;
  rows: number;
  columns: number;
  onOpen(id: string): void;
  onNew(): void;
  onQuit(): void;
  /** 列表里出现过的工作区（最近的在前），给新建表单做补全。 */
  onWorkspaces?(workspaces: string[]): void;
}

export function SessionList({ client, pollMs, rows, columns, onOpen, onNew, onQuit, onWorkspaces }: SessionListProps) {
  const [status, setStatus] = useState<SessionStatus | "">("");
  const [agent, setAgent] = useState("");
  const [agents, setAgents] = useState<Agent[]>([]);
  const [sessions, setSessions] = useState<Session[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const now = useNow(30_000);

  usePolling(
    async (signal) => {
      if (agents.length === 0) {
        try {
          setAgents(await client.listAgents({ signal }));
        } catch {
          // 执行器列表只用于筛选，取不到时用会话里出现过的执行器
        }
      }
      try {
        const list = await client.listSessions(
          { ...(status ? { status } : {}), ...(agent ? { agent } : {}), limit: 200 },
          { signal },
        );
        if (signal.aborted) return;
        setSessions(list.sessions);
        setError(null);
        if (!status && !agent) onWorkspaces?.([...new Set(list.sessions.map((s) => s.workspace))]);
      } catch (err) {
        if (!signal.aborted && !isAbortError(err)) setError(describeError(err));
      }
    },
    pollMs,
    [client, status, agent, reload],
  );

  const ordered = useMemo(() => orderSessions(sessions ?? []), [sessions]);
  const found = ordered.findIndex((session) => session.id === selected);
  const index = found >= 0 ? found : 0;
  const current = ordered[index];
  const waiting = ordered.filter(isWaiting).length;

  const agentIds = useMemo(() => {
    const ids = agents.map((a) => a.id);
    for (const session of sessions ?? []) if (!ids.includes(session.agent)) ids.push(session.agent);
    if (agent && !ids.includes(agent)) ids.push(agent);
    return ["", ...ids];
  }, [agents, sessions, agent]);

  useInput((input, key) => {
    if (key.upArrow || input === "k") {
      setSelected(ordered[Math.max(0, index - 1)]?.id ?? null);
    } else if (key.downArrow || input === "j") {
      setSelected(ordered[Math.min(ordered.length - 1, index + 1)]?.id ?? null);
    } else if (key.return) {
      if (current) onOpen(current.id);
    } else if (input === "n") {
      onNew();
    } else if (input === "s") {
      setStatus((value) => nextOf(STATUS_FILTERS, value));
    } else if (input === "a") {
      setAgent((value) => nextOf(agentIds, value));
    } else if (input === "r") {
      setReload((value) => value + 1);
    } else if (input === "q" || key.escape) {
      onQuit();
    }
  });

  const agentName = (id: string) => agents.find((a) => a.id === id)?.name ?? id;
  // 标题、筛选、表头各一行，底部提示一行，错误一行
  const visible = Math.max(1, rows - 5);
  const start = Math.max(0, Math.min(index - Math.floor(visible / 2), ordered.length - visible));
  const shown = ordered.slice(start, start + visible);
  const wide = columns >= 90;

  return (
    <Box flexDirection="column" width={columns} height={rows}>
      <Box>
        <Text bold>sn-workbench · 会话</Text>
        <Text dimColor>{sessions ? `（${ordered.length}）` : ""}</Text>
        {waiting > 0 && <Text color="yellow" bold>{`  ⚠ ${waiting} 个会话等待审批`}</Text>}
      </Box>
      <Text dimColor>
        {`状态：${status ? sessionStatusLabel(status) : "全部"}  ·  执行器：${agent ? agentName(agent) : "全部"}`}
      </Text>
      <Box>
        <Box width={2} />
        <Box width={10}>
          <Text dimColor>状态</Text>
        </Box>
        <Box width={14}>
          <Text dimColor>执行器</Text>
        </Box>
        <Box flexGrow={1}>
          <Text dimColor>标题</Text>
        </Box>
        {wide && (
          <Box width={26}>
            <Text dimColor>工作区</Text>
          </Box>
        )}
        <Box width={12}>
          <Text dimColor>更新</Text>
        </Box>
      </Box>
      <Box flexDirection="column" flexGrow={1}>
        {sessions === null && !error && <Spinner label="正在加载会话…" />}
        {sessions !== null && ordered.length === 0 && (
          <Text dimColor>{status || agent ? "没有符合筛选条件的会话。按 s、a 换筛选条件。" : "还没有会话。按 n 新建。"}</Text>
        )}
        {shown.map((session) => {
          const active = session.id === current?.id;
          const pending = isWaiting(session);
          return (
            <Box key={session.id}>
              <Box width={2}>
                <Text color="cyan">{active ? "›" : " "}</Text>
              </Box>
              <Box width={10}>
                {pending ? (
                  <Text color="yellow" bold wrap="truncate-end">
                    {session.pending_permissions > 1 ? `待审批×${session.pending_permissions}` : "待审批"}
                  </Text>
                ) : (
                  <Text color={STATUS_COLOR[session.status] ?? "white"} wrap="truncate-end">
                    {sessionStatusLabel(session.status)}
                  </Text>
                )}
              </Box>
              <Box width={14}>
                <Text wrap="truncate-end">{agentName(session.agent)}</Text>
              </Box>
              <Box flexGrow={1} flexBasis={0}>
                <Text bold={active} dimColor={session.status === "closed"} wrap="truncate-end">
                  {session.title?.trim() || "未命名会话"}
                </Text>
              </Box>
              {wide && (
                <Box width={26}>
                  <Text dimColor wrap="truncate-start">
                    {shortPath(session.workspace, 3)}
                  </Text>
                </Box>
              )}
              <Box width={12}>
                <Text dimColor wrap="truncate-end">
                  {formatRelative(session.updated_at, now)}
                </Text>
              </Box>
            </Box>
          );
        })}
      </Box>
      {error ? <Text color="red">{`读取会话失败：${error}`}</Text> : <Text> </Text>}
      <KeyHints
        hints={[
          ["↑↓", "选择"],
          ["回车", "打开"],
          ["n", "新建"],
          ["s", "状态筛选"],
          ["a", "执行器筛选"],
          ["r", "刷新"],
          ["q", "退出"],
        ]}
      />
    </Box>
  );
}
