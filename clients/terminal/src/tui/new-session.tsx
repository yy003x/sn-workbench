/**
 * 新建会话的表单，字段和网页一致：工作区、执行器、模型、推理强度、权限档、标题、指令。
 * 换执行器时模型和推理强度回到默认值，权限档尽量保留，不可用时退到最严的一档。
 */
import { homedir } from "node:os";
import path from "node:path";
import { useEffect, useState, type ReactNode } from "react";
import { Box, Text, useInput } from "ink";
import { Spinner, TextInput } from "@inkjs/ui";
import type { Agent, CreateSessionRequest, Tier } from "@snw/api-client";
import { agentTiers, configOption, defaultAgent, pickTier, valueName } from "../lib/agents.js";
import { describeError } from "../lib/format.js";
import type { ServiceClient } from "../lib/io.js";
import { TIER_DESCRIPTION, tierLabel } from "../lib/labels.js";
import { KeyHints } from "./widgets.js";

export type FieldId = "workspace" | "agent" | "model" | "effort" | "mode" | "title" | "prompt";

export const FIELDS: readonly FieldId[] = ["workspace", "agent", "model", "effort", "mode", "title", "prompt"];
const TEXT_FIELDS: ReadonlySet<FieldId> = new Set(["workspace", "title", "prompt"]);

const LABELS: Record<FieldId, string> = {
  workspace: "工作区",
  agent: "执行器",
  model: "模型",
  effort: "推理强度",
  mode: "权限档",
  title: "标题",
  prompt: "指令",
};

export interface NewSessionProps {
  client: ServiceClient;
  cwd: string;
  /** 最近使用的工作区，作为工作区输入的补全。 */
  recentWorkspaces: readonly string[];
  rows: number;
  columns: number;
  onCancel(): void;
  onCreated(sessionId: string): void;
}

function cycle<T>(values: readonly T[], current: T, delta: number): T {
  if (values.length === 0) return current;
  const index = values.indexOf(current);
  return values[(((index < 0 ? 0 : index + delta) % values.length) + values.length) % values.length]!;
}

/** 工作区输入：支持 ~ 和相对路径（相对于启动 TUI 的目录）。 */
export function resolveWorkspace(input: string, cwd: string): string {
  const value = input.trim();
  if (value === "~") return homedir();
  if (value.startsWith("~/")) return path.join(homedir(), value.slice(2));
  return path.resolve(cwd, value);
}

export function NewSession({ client, cwd, recentWorkspaces, rows, columns, onCancel, onCreated }: NewSessionProps) {
  const [agents, setAgents] = useState<Agent[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [focus, setFocus] = useState<FieldId>("prompt");
  const [workspace, setWorkspace] = useState(cwd);
  const [agentId, setAgentId] = useState<string | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [effort, setEffort] = useState<string | null>(null);
  const [wantedTier, setWantedTier] = useState<Tier>("read-only");
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    client
      .listAgents()
      .then((list) => {
        if (!alive) return;
        setAgents(list);
        setAgentId(defaultAgent(list)?.id ?? null);
      })
      .catch((err: unknown) => {
        if (alive) setLoadError(describeError(err));
      });
    return () => {
      alive = false;
    };
  }, [client]);

  const agent = agents?.find((a) => a.id === agentId);
  const modelOption = configOption(agent, "model");
  const effortOption = configOption(agent, "thought_level");
  const tiers = agentTiers(agent);
  // 记住用户选的档：换到不支持它的执行器时显示最严的一档，换回来时恢复
  const tier = pickTier(agent, wantedTier);
  const missing = !agent?.available ? "选择一个可用的执行器" : !workspace.trim() ? "填写工作区" : !tier ? "选择权限档" : null;

  const changeAgent = (delta: number) => {
    if (!agents || agents.length === 0) return;
    const next = cycle(agents, agent ?? agents[0]!, delta);
    setAgentId(next.id);
    setModel(null);
    setEffort(null);
  };

  const change = (field: FieldId, delta: number) => {
    switch (field) {
      case "agent":
        changeAgent(delta);
        break;
      case "model":
        setModel((current) => cycle([null, ...(modelOption?.options.map((o) => o.value) ?? [])], current, delta));
        break;
      case "effort":
        setEffort((current) => cycle([null, ...(effortOption?.options.map((o) => o.value) ?? [])], current, delta));
        break;
      case "mode":
        if (tier) setWantedTier(cycle(tiers, tier, delta));
        break;
      default:
        break;
    }
  };

  const move = (delta: number) => setFocus((current) => cycle(FIELDS, current, delta));

  const submit = async () => {
    if (submitting) return;
    if (missing || !agent || !tier) {
      setError(`还需要：${missing ?? "选择执行器和权限档"}`);
      return;
    }
    const body: CreateSessionRequest = { agent: agent.id, workspace: resolveWorkspace(workspace, cwd), mode: tier };
    if (model) body.model = model;
    if (effort) body.effort = effort;
    if (title.trim()) body.title = title.trim();
    if (prompt.trim()) body.prompt = prompt;
    setSubmitting(true);
    setError(null);
    try {
      const result = await client.createSession(body);
      onCreated(result.session.id);
    } catch (err) {
      setError(`创建失败：${describeError(err)}`);
      setSubmitting(false);
    }
  };

  useInput(
    (input, key) => {
      if (key.escape) {
        onCancel();
      } else if ((key.tab && key.shift) || key.upArrow) {
        move(-1);
      } else if (key.tab || key.downArrow) {
        move(1);
      } else if (!TEXT_FIELDS.has(focus)) {
        if (key.leftArrow) change(focus, -1);
        else if (key.rightArrow || input === " ") change(focus, 1);
        else if (key.return) move(1);
        else if (input === "q") onCancel();
      }
    },
    { isActive: !submitting },
  );

  const textField = (field: FieldId, value: string, setValue: (value: string) => void, placeholder: string) => (
    <TextInput
      key={field}
      isDisabled={focus !== field || submitting}
      defaultValue={value}
      placeholder={placeholder}
      suggestions={field === "workspace" ? [...recentWorkspaces] : undefined}
      onChange={setValue}
      onSubmit={() => (field === "prompt" ? void submit() : move(1))}
    />
  );

  const choice = (field: FieldId, text: string, extra?: ReactNode, danger = false) => (
    <Text>
      <Text dimColor={focus !== field}>{focus === field ? "‹ " : "  "}</Text>
      <Text color={danger ? "red" : undefined} bold={focus === field}>
        {text}
      </Text>
      <Text dimColor={focus !== field}>{focus === field ? " ›" : "  "}</Text>
      {extra}
    </Text>
  );

  const row = (field: FieldId, content: ReactNode) => (
    <Box key={field}>
      <Box width={2}>
        <Text color="cyan">{focus === field ? "›" : " "}</Text>
      </Box>
      <Box width={10} flexShrink={0}>
        <Text bold={focus === field}>{LABELS[field]}</Text>
      </Box>
      <Box flexGrow={1}>{content}</Box>
    </Box>
  );

  if (!agents) {
    return (
      <Box flexDirection="column" width={columns} height={rows}>
        <Text bold>新建会话</Text>
        {loadError ? <Text color="red">{`读取执行器失败：${loadError}`}</Text> : <Spinner label="正在读取执行器…" />}
        <KeyHints hints={[["Esc", "返回"]]} />
      </Box>
    );
  }

  const agentExtra = agent ? (
    agent.available ? null : (
      <Text color="red">{`  不可用：${agent.unavailable_reason ?? "原因未知"}${agent.install_hint ? `（安装：${agent.install_hint}）` : ""}`}</Text>
    )
  ) : (
    <Text color="red">  没有可用的执行器</Text>
  );

  return (
    <Box flexDirection="column" width={columns} height={rows}>
      <Text bold>新建会话</Text>
      <Text> </Text>
      {row("workspace", textField("workspace", workspace, setWorkspace, "工作区的绝对路径"))}
      {row(
        "agent",
        choice("agent", agent ? `${agent.name}（${agent.id}）` : "—", agentExtra),
      )}
      {row(
        "model",
        choice(
          "model",
          valueName(modelOption, model) ?? "默认",
          !modelOption && agent ? <Text dimColor>{agent.probed_at ? "  这个执行器没有可选的模型" : "  还没探测这个执行器，只能用默认值"}</Text> : null,
        ),
      )}
      {row(
        "effort",
        choice("effort", valueName(effortOption, effort) ?? "默认", !effortOption && agent ? <Text dimColor>  这个执行器没有可选的推理强度</Text> : null),
      )}
      {row(
        "mode",
        choice(
          "mode",
          tier ? tierLabel(tier) : "—",
          tier ? (
            <Text color={tier === "full-access" ? "red" : undefined} dimColor={tier !== "full-access"}>
              {`  ${tier === "full-access" ? "⚠ " : ""}${TIER_DESCRIPTION[tier]}`}
            </Text>
          ) : null,
          tier === "full-access",
        ),
      )}
      {row("title", textField("title", title, setTitle, "可选，不填时取指令的第一行"))}
      {row("prompt", textField("prompt", prompt, setPrompt, "要执行器做什么？留空只创建会话"))}
      <Text> </Text>
      {submitting ? (
        <Spinner label="正在创建…" />
      ) : error ? (
        <Text color="red">{error}</Text>
      ) : missing ? (
        <Text dimColor>{`还需要：${missing}`}</Text>
      ) : (
        <Text dimColor>{prompt.trim() ? "在「指令」上按回车创建并开始" : "在「指令」上按回车创建会话"}</Text>
      )}
      <Box flexGrow={1} />
      <KeyHints
        hints={[
          ["Tab/↑↓", "切换字段"],
          ["←→", "选择"],
          ["回车", "下一项，在「指令」上提交"],
          ["Esc", "返回"],
        ]}
      />
    </Box>
  );
}
