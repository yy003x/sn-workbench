/**
 * 会话详情：用共享的时间线逻辑实时显示过程；有待审批项时弹出审批框。
 * 快捷键：/ 追问、c 取消、q 返回；审批框里 a 允许、d 拒绝、1–9 选择选项；↑↓ PgUp PgDn 滚动。
 */
import { useCallback, useRef, useState } from "react";
import { Box, Text, useInput } from "ink";
import { Spinner, TextInput } from "@inkjs/ui";
import { activeTurn, isApiError, type Permission, type PermissionOption } from "@snw/api-client";
import { describeError, errorInfoText } from "../lib/format.js";
import type { ServiceClient, SubscribeFn } from "../lib/io.js";
import { sessionStatusLabel, tierLabel } from "../lib/labels.js";
import { optionLabel, pickOption } from "../lib/permissions.js";
import { ApprovalBox } from "./approval.js";
import { useSessionTimeline } from "./hooks.js";
import { TimelineView } from "./timeline-view.js";
import { KeyHints, Viewport } from "./widgets.js";

export interface SessionDetailProps {
  id: string;
  client: ServiceClient;
  subscribe: SubscribeFn;
  rows: number;
  columns: number;
  color: boolean;
  onBack(): void;
}

type Notice = { text: string; tone: "info" | "error" | "success" };

export function SessionDetail({ id, client, subscribe, rows, columns, color, onBack }: SessionDetailProps) {
  const { session, timeline, error, connected } = useSessionTimeline(id, client, subscribe);
  const [composing, setComposing] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  /** 从底部往上翻的行数；可能超过 maxScroll（例如按 g 时），显示时按 maxScroll 截断。 */
  const [scrollBack, setScrollBack] = useState(0);
  const [maxScroll, setMaxScroll] = useState(0);
  const maxScrollRef = useRef(0);
  const [submitting, setSubmitting] = useState<string | null>(null);
  /** 本地已经回复、但还没收到 permission.resolved 的审批：先不再显示。 */
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());

  const pending = (timeline?.pending ?? []).filter((permission) => !answered.has(permission.id));
  const approval = pending[0];
  const running = timeline ? activeTurn(timeline) : undefined;

  const decide = async (permission: Permission, option: PermissionOption) => {
    setSubmitting(permission.id);
    try {
      await client.decidePermission(id, permission.id, option.optionId);
      setAnswered((prev) => new Set(prev).add(permission.id));
      setNotice({ text: `${option.kind.startsWith("allow") ? "已允许" : "已拒绝"}：${optionLabel(option)}`, tone: "success" });
    } catch (err) {
      if (isApiError(err, "permission_not_pending")) {
        setAnswered((prev) => new Set(prev).add(permission.id));
        setNotice({ text: "这个审批已经有了结果", tone: "info" });
      } else {
        setNotice({ text: `提交审批失败：${describeError(err)}`, tone: "error" });
      }
    } finally {
      setSubmitting(null);
    }
  };

  const cancel = async () => {
    if (!running && session?.status !== "busy") {
      setNotice({ text: "没有运行中或排队中的轮次", tone: "info" });
      return;
    }
    setNotice({ text: "正在取消…", tone: "info" });
    try {
      const result = await client.cancel(id);
      setNotice(
        result.canceled_turns.length > 0
          ? { text: `已取消 ${result.canceled_turns.length} 轮`, tone: "success" }
          : { text: "没有需要取消的轮次", tone: "info" },
      );
    } catch (err) {
      setNotice({ text: `取消失败：${describeError(err)}`, tone: "error" });
    }
  };

  const send = async (prompt: string) => {
    setComposing(false);
    if (!prompt.trim()) return;
    setScrollBack(0);
    setNotice({ text: "已发送", tone: "info" });
    try {
      await client.createTurn(id, prompt);
    } catch (err) {
      setNotice({ text: `追问失败：${describeError(err)}`, tone: "error" });
    }
  };

  const page = Math.max(1, rows - 8);
  useInput(
    (input, key) => {
      if (approval && !submitting) {
        if (input === "a" || input === "d") {
          const option = pickOption(approval.options, input === "a" ? "allow" : "reject");
          if (option) void decide(approval, option);
          else setNotice({ text: `执行器没有给出「${input === "a" ? "允许" : "拒绝"}一次」的选项，用数字键选择`, tone: "error" });
          return;
        }
        if (/^[1-9]$/.test(input)) {
          const option = approval.options[Number(input) - 1];
          if (option) void decide(approval, option);
          return;
        }
      }
      if (input === "/") {
        setNotice(null);
        setComposing(true);
      } else if (input === "c") {
        void cancel();
      } else if (input === "q" || key.escape) {
        onBack();
      } else if (key.upArrow || input === "k") {
        setScrollBack((value) => Math.min(maxScroll, Math.min(value, maxScroll) + 1));
      } else if (key.downArrow || input === "j") {
        setScrollBack((value) => Math.max(0, Math.min(value, maxScroll) - 1));
      } else if (key.pageUp) {
        setScrollBack((value) => Math.min(maxScroll, Math.min(value, maxScroll) + page));
      } else if (key.pageDown) {
        setScrollBack((value) => Math.max(0, Math.min(value, maxScroll) - page));
      } else if (key.home || input === "g") {
        setScrollBack(Number.MAX_SAFE_INTEGER);
      } else if (key.end || input === "G") {
        setScrollBack(0);
      }
    },
    { isActive: !composing },
  );
  useInput(
    (_input, key) => {
      if (key.escape) setComposing(false);
    },
    { isActive: composing },
  );

  // 往上翻着的时候有新内容进来：翻的行数跟着增加，眼前的内容不动
  const onMaxScroll = useCallback((max: number) => {
    const grown = max - maxScrollRef.current;
    maxScrollRef.current = max;
    setMaxScroll(max);
    if (grown > 0) setScrollBack((value) => (value > 0 && value < Number.MAX_SAFE_INTEGER ? value + grown : value));
  }, []);
  const shownBack = Math.min(scrollBack, maxScroll);

  const model = session?.model || "默认";
  const effort = session?.effort || "默认";

  return (
    <Box flexDirection="column" width={columns} height={rows}>
      <Box flexShrink={0}>
        <Text bold wrap="truncate-end">
          {session ? session.title?.trim() || "未命名会话" : "会话"}
          <Text dimColor>{`  ${id}`}</Text>
        </Text>
      </Box>
      <Box flexShrink={0}>
        {session ? (
          <Text wrap="truncate-end">
            <Text color={session.status === "failed" ? "red" : session.status === "busy" ? "cyan" : "green"}>
              {sessionStatusLabel(session.status)}
            </Text>
            <Text dimColor>{` · ${session.agent} · `}</Text>
            <Text color={session.mode === "full-access" ? "red" : undefined}>{tierLabel(session.mode)}</Text>
            <Text dimColor>{` · 模型 ${model} · 推理强度 ${effort} · ${session.workspace}`}</Text>
            {!connected && timeline && <Text color="yellow">{"  · 事件流连接中…"}</Text>}
          </Text>
        ) : (
          <Text dimColor> </Text>
        )}
      </Box>
      {session?.last_error && session.status === "failed" && (
        <Text color="red" wrap="truncate-end">{`会话出错：${errorInfoText(session.last_error)}`}</Text>
      )}
      <Viewport scrollBack={scrollBack} onMaxScroll={onMaxScroll}>
        {timeline ? (
          <TimelineView timeline={timeline} color={color} width={columns} />
        ) : error ? (
          <Text color="red">{`读取会话失败：${error}`}</Text>
        ) : (
          <Spinner label="正在加载会话…" />
        )}
      </Viewport>
      {approval && (
        <ApprovalBox
          permission={approval}
          position={1}
          total={pending.length}
          submitting={submitting === approval.id}
          inputActive={composing}
        />
      )}
      {composing && (
        <Box flexShrink={0}>
          <Text color="cyan">{"追问："}</Text>
          <TextInput placeholder="输入追问，回车发送，Esc 取消" onSubmit={(value) => void send(value)} />
        </Box>
      )}
      <Box flexShrink={0}>
        {notice ? (
          <Text color={notice.tone === "error" ? "red" : notice.tone === "success" ? "green" : "yellow"} wrap="truncate-end">
            {notice.text}
          </Text>
        ) : timeline && error ? (
          <Text color="red" wrap="truncate-end">
            {error}
          </Text>
        ) : (
          <Text dimColor wrap="truncate-end">
            {shownBack > 0 ? `已向上翻 ${shownBack} 行，按 G 回到底部` : " "}
          </Text>
        )}
      </Box>
      <Box flexShrink={0}>
        <KeyHints
          hints={
            composing
              ? [
                  ["回车", "发送"],
                  ["Esc", "取消输入"],
                ]
              : [
                  ["/", "追问"],
                  ["c", "取消"],
                  ["↑↓", "滚动"],
                  ["q", "返回"],
                  ...(approval ? ([["a/d/1-9", "审批"]] as const) : []),
                ]
          }
        />
      </Box>
    </Box>
  );
}
