import { ChevronRightIcon, FolderOpenIcon, PlayIcon } from "lucide-react";
import { useId, useMemo, useState, type ReactNode } from "react";
import type { Agent, Config, CreateSessionRequest, Tier } from "@snw/api-client";
import { CodeBlock } from "@/components/code-block";
import { ConfigOptionSelect } from "@/components/config-option-select";
import { CopyButton } from "@/components/copy-button";
import { ErrorAlert } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import { SubmitHint } from "@/features/session-detail/composer";
import { agentTiers, configOption, defaultAgent, pickTier } from "@/lib/agents";
import { createSessionBody, createSessionCurl } from "@/lib/curl";
import { baseName } from "@/lib/format";
import { isSubmitShortcut } from "@/lib/hooks";
import { DirBrowserDialog } from "./dir-browser";
import { ExecutorPicker } from "./executor-picker";
import { TierPicker } from "./tier-picker";

function Field({
  label,
  htmlFor,
  hint,
  children,
}: {
  label: string;
  htmlFor?: string;
  hint?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="space-y-1.5">
      {htmlFor ? (
        <Label htmlFor={htmlFor} className="text-sm font-medium">
          {label}
        </Label>
      ) : (
        <div className="text-sm font-medium">{label}</div>
      )}
      {children}
      {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

export interface NewSessionFormProps {
  agents: readonly Agent[];
  config: Config | undefined;
  /** 最近使用的工作区，最近的在前 */
  recentWorkspaces: readonly string[];
  initial?: { agent?: string; workspace?: string };
  onSubmit: (body: CreateSessionRequest) => Promise<unknown>;
}

/**
 * 新建会话的表单。执行器决定可选的模型、推理强度和权限档：换执行器时，模型和推理强度回到默认值，
 * 权限档尽量保留，不可用时退到最严的一档。⌘↩ 提交。
 */
export function NewSessionForm({ agents, config, recentWorkspaces, initial, onSubmit }: NewSessionFormProps) {
  const ids = useId();
  const [agentId, setAgentId] = useState<string | null>(() => {
    const preferred = agents.find((a) => a.id === initial?.agent && a.available);
    return (preferred ?? defaultAgent(agents))?.id ?? null;
  });
  const agent = agents.find((a) => a.id === agentId);
  const [workspace, setWorkspace] = useState(initial?.workspace ?? recentWorkspaces[0] ?? "");
  const [model, setModel] = useState<string | null>(null);
  const [effort, setEffort] = useState<string | null>(null);
  const [tier, setTier] = useState<Tier | null>(() => pickTier(agent, "read-only"));
  const [title, setTitle] = useState("");
  const [prompt, setPrompt] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const modelOption = configOption(agent, "model");
  const effortOption = configOption(agent, "thought_level");
  const tiers = agentTiers(agent);

  const body = useMemo(
    () =>
      createSessionBody({
        agent: agentId ?? "",
        workspace: workspace.trim(),
        model: model ?? undefined,
        effort: effort ?? undefined,
        mode: tier ?? undefined,
        title,
        prompt,
      }),
    [agentId, workspace, model, effort, tier, title, prompt],
  );
  const curl = createSessionCurl(config?.listen.unix, body);

  const missing = !agent?.available
    ? "选择一个可用的执行器"
    : tiers.length === 0
      ? "换一个有可用权限档的执行器"
      : !workspace.trim()
        ? "填写工作区"
        : !tier
          ? "选择权限档"
          : null;
  const canSubmit = missing === null && !submitting;

  const changeAgent = (id: string) => {
    const next = agents.find((a) => a.id === id);
    setAgentId(id);
    setModel(null);
    setEffort(null);
    setTier((current) => pickTier(next, current));
  };

  const submit = async () => {
    if (!canSubmit || !tier) return;
    setSubmitting(true);
    setError(null);
    try {
      await onSubmit({ ...body, mode: tier });
    } catch (err) {
      setError(err);
      setSubmitting(false);
    }
  };

  const recent = recentWorkspaces.filter((path) => path !== workspace.trim()).slice(0, 6);

  return (
    <form
      aria-label="新建会话"
      className="space-y-6"
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      onKeyDown={(event) => {
        // 目录浏览器在 portal 里，按键事件也会冒泡到这里：只处理表单本身的输入框
        if (!event.currentTarget.contains(event.target as Node)) return;
        if (isSubmitShortcut(event)) {
          event.preventDefault();
          void submit();
        }
      }}
    >
      <Field
        label="工作区"
        htmlFor={`${ids}-workspace`}
        hint={config?.workspace_roots.length ? `必须在允许的根目录之内：${config.workspace_roots.join("、")}` : undefined}
      >
        <div className="flex gap-2">
          <Input
            id={`${ids}-workspace`}
            value={workspace}
            onChange={(event) => setWorkspace(event.target.value)}
            placeholder="/Users/me/projects/demo"
            className="font-mono"
            autoComplete="off"
            spellCheck={false}
          />
          <Button type="button" variant="outline" onClick={() => setBrowsing(true)}>
            <FolderOpenIcon data-icon="inline-start" />
            浏览…
          </Button>
        </div>
        {recent.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5" aria-label="最近使用的工作区">
            <span className="text-xs text-muted-foreground">最近：</span>
            {recent.map((path) => (
              <Button key={path} type="button" variant="outline" size="xs" title={path} onClick={() => setWorkspace(path)}>
                {baseName(path)}
              </Button>
            ))}
          </div>
        )}
      </Field>

      <Field label="执行器">
        <ExecutorPicker
          agents={agents}
          value={agentId}
          onChange={changeAgent}
          allowFullAccess={config?.policy.allow_full_access}
        />
      </Field>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          label="模型"
          htmlFor={`${ids}-model`}
          hint={agent && !modelOption ? (agent.probed_at ? "这个执行器没有可选的模型。" : "还没探测这个执行器，只能用默认值。") : undefined}
        >
          <ConfigOptionSelect id={`${ids}-model`} label="模型" option={modelOption} value={model} onChange={setModel} className="w-full" />
        </Field>
        <Field
          label="推理强度"
          htmlFor={`${ids}-effort`}
          hint={agent && !effortOption ? "这个执行器没有可选的推理强度。" : undefined}
        >
          <ConfigOptionSelect
            id={`${ids}-effort`}
            label="推理强度"
            option={effortOption}
            value={effort}
            onChange={setEffort}
            className="w-full"
          />
        </Field>
      </div>

      <Field label="权限档">
        {agent ? (
          <TierPicker
            tiers={tiers}
            value={tier}
            onChange={setTier}
            idPrefix={`${ids}-tier`}
            allowFullAccess={config?.policy.allow_full_access}
          />
        ) : (
          <p className="text-sm text-muted-foreground">先选择执行器。</p>
        )}
      </Field>

      <Field label="标题（可选）" htmlFor={`${ids}-title`} hint="不填时取指令的第一行。">
        <Input id={`${ids}-title`} value={title} onChange={(event) => setTitle(event.target.value)} autoComplete="off" />
      </Field>

      <Field label="指令" htmlFor={`${ids}-prompt`} hint="留空则只创建会话，之后在会话页里发送。">
        <Textarea
          id={`${ids}-prompt`}
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          rows={6}
          placeholder="要执行器做什么？"
          className="min-h-32"
        />
      </Field>

      {error !== null && <ErrorAlert error={error} title="创建失败" />}

      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!canSubmit}>
          {submitting ? <Spinner data-icon="inline-start" /> : <PlayIcon data-icon="inline-start" />}
          {prompt.trim() ? "创建并开始" : "创建会话"}
        </Button>
        <SubmitHint />
        {missing && <span className="text-xs text-muted-foreground">还需要：{missing}</span>}
        <CopyButton label="复制等价 curl" variant="outline" text={curl} className="ml-auto" />
      </div>

      <Collapsible className="group/curl">
        <CollapsibleTrigger className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
          <ChevronRightIcon className="size-3.5 transition-transform group-data-[state=open]/curl:rotate-90" />
          查看等价的 curl 命令
        </CollapsibleTrigger>
        <CollapsibleContent className="mt-2">
          <CodeBlock label="通过 Unix socket 调用，不需要 token" maxHeight="12rem">
            {curl}
          </CodeBlock>
        </CollapsibleContent>
      </Collapsible>

      <DirBrowserDialog
        open={browsing}
        onOpenChange={setBrowsing}
        initialPath={workspace}
        roots={config?.workspace_roots ?? []}
        onSelect={setWorkspace}
      />
    </form>
  );
}
