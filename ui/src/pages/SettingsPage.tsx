import {
Clock3,
FolderOpen,
RefreshCw,
Settings,
Sparkles
} from "lucide-react";
import { FormEvent,useEffect,useRef,useState } from "react";
import { api } from "../api";
import { validationMessages } from "../runtimeCapabilities";
import type {
HealthPayload,
KnowledgePanelPayload,
RuntimeChoice,
RuntimeConfig,
RuntimeConfigPayload,
SkillInventoryPayload,
TaskPanelPayload,
WorkbenchSkill,
WorkspaceView
} from "../types";
import { statusClass } from "../utils";
import { choiceLabel,filterSkills,friendlyError,healthStatusLabel,isAbort,knowledgeBucketLabel,knowledgeFileCount,runtimeChoiceAvailable,ScopeRequests,taskStatusLabel } from "../workbenchState";
export function SettingsPage({ workspace }: { workspace: WorkspaceView | null }) {
  const [projectTasks,setProjectTasks]=useState<TaskPanelPayload|null>(null);
  const [projectKnowledge,setProjectKnowledge]=useState<KnowledgePanelPayload|null>(null);
  const [runtime, setRuntime] = useState<RuntimeConfigPayload>({});
  const [health, setHealth] = useState<HealthPayload>({});
  const [skills, setSkills] = useState<WorkbenchSkill[]>([]);
  const [error, setError] = useState("");
  const requests = useRef(new ScopeRequests());
  async function save(path: string, body: unknown) {
    const token = requests.current.capture();
    try {
      const value = await api<RuntimeConfigPayload>(path, { method: "POST", body: JSON.stringify(body), signal: token.signal });
      if (requests.current.current(token)) setRuntime(value);
    } catch (error) { if (requests.current.current(token) && !isAbort(error)) setError(friendlyError(error)); }
  }
  useEffect(() => {
    requests.current.reset(); setError(""); setSkills([]); setProjectTasks(null); setProjectKnowledge(null);
    const controller = requests.current.controller;
    const project = workspace?.project_id || "";
    const params = project ? "?project=" + encodeURIComponent(project) : "";
    Promise.allSettled([
      api<RuntimeConfigPayload>("/api/config/runtime", { signal: controller.signal }),
      api<HealthPayload>("/api/health", { signal: controller.signal }),
      api<SkillInventoryPayload>("/api/skills/internal/skills" + params, { signal: controller.signal }),
      project ? api<TaskPanelPayload>("/api/skills/internal/tasks" + params, {signal:controller.signal}) : null,
      project ? api<KnowledgePanelPayload>("/api/skills/internal/knowledge" + params, {signal:controller.signal}) : null
    ]).then(results => {
      if (controller.signal.aborted) return;
      const [config, health, inventory, tasks, knowledge] = results;
      if (config.status === "fulfilled") setRuntime(config.value);
      if (health.status === "fulfilled") setHealth(health.value);
      if (tasks.status === "fulfilled") setProjectTasks(tasks.value);
      if (knowledge.status === "fulfilled") setProjectKnowledge(knowledge.value);
      if (inventory.status === "fulfilled" && project) setSkills(filterSkills(inventory.value.skills || [], project));
      setError([...new Set(results.flatMap(item => item.status === "rejected" ? [friendlyError(item.reason)] : []))].join(" · "));
    });
    return () => controller.abort();
  }, [workspace?.workspace_cwd,workspace?.project_id]);
  return <main className="standalone-page"><h1>设置与能力</h1>
    {error && <p role="alert" className="friendly-error">{error}</p>}
    <section className="readiness-card" aria-label="Runtime 就绪状态">
      <p>{runtime.service?.binary_available && runtime.service.contract_matches === false
        ? "本机 sn-cli 与 Runtime v9 接口不兼容，Runtime 任务当前无法提交。"
        : runtime.service?.message || "正在检查 Runtime"}</p>
      <dl>{([ ["binary_available", "二进制可用"], ["contract_matches", "v9 契约匹配"],
        ["server_running", "受管服务运行"], ["http_ready", "HTTP 就绪"], ["execution_ready", "允许提交"] ] as const)
        .map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{runtime.service?.[key] ? "已确认" : "未确认 / 不可用"}</dd></div>)}</dl>
    </section>
    <SettingsPanel config={runtime.config || {}} runtimeChoices={runtime.profiles || []} validation={runtime.validation}
      health={health} skills={skills} tasks={projectTasks} knowledge={projectKnowledge}
      onSave={async event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        await save("/api/config/runtime", { chat_profile: form.get("chat_profile") });
      }}
      onValidate={() => save("/api/config/runtime/validate", {})}
    />
  </main>;
}

export function SettingsPanel({ config, runtimeChoices, validation, health, skills, tasks, knowledge, onSave, onValidate }: {
  config: RuntimeConfig;
  runtimeChoices: RuntimeChoice[];
  validation?: Record<string, unknown>;
  health: HealthPayload;
  skills: WorkbenchSkill[];
  tasks: TaskPanelPayload | null;
  knowledge: KnowledgePanelPayload | null;
  onSave: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onValidate: () => Promise<void>;
}) {
  const [selectedProfile, setSelectedProfile] = useState(config.chat_profile || "");
  const configuredProfile = config.chat_profile || "";
  const configuredChoice = runtimeChoices.find((choice) => choice.id === configuredProfile);
  const configuredUnavailable = Boolean(
    configuredProfile && (!configuredChoice || !runtimeChoiceAvailable(configuredChoice))
  );
  const selectedChoice = runtimeChoices.find((choice) => choice.id === selectedProfile);
  const selectedAvailable = Boolean(selectedChoice && runtimeChoiceAvailable(selectedChoice));
  const messages = validationMessages(validation);

  useEffect(() => {
    setSelectedProfile(configuredProfile);
  }, [configuredProfile]);

  return (
    <div className="drawer-stack settings-drawer">
      <form className="execution-settings" onSubmit={(event) => void onSave(event)}>
        <div className="section-title"><h3>执行方式</h3><span>由 sn-cli 提供</span></div>
        <label>
          <span>默认执行器</span>
          <select
            name="chat_profile"
            value={selectedProfile}
            onChange={(event) => setSelectedProfile(event.target.value)}
          >
            {!selectedProfile && <option value="" disabled>请选择可用执行器</option>}
            {configuredUnavailable && (
              <option value={configuredProfile} disabled>{configuredProfile}（当前不可用）</option>
            )}
            {runtimeChoices
              .filter((choice) => choice.id !== configuredProfile || !configuredUnavailable)
              .map((choice) => (
                <option
                  key={`profile-${choice.id}`}
                  value={choice.id}
                  disabled={!runtimeChoiceAvailable(choice)}
                >
                  {choiceLabel(choice)}{runtimeChoiceAvailable(choice) ? "" : "（当前不可用）"}
                </option>
              ))}
          </select>
        </label>
        <p className="muted-note">新对话和后台任务统一使用这个 Profile；每轮任务仍可由 Agent 路由到对应 Skill。</p>
        {!runtimeChoices.length && <div className="gentle-empty">暂无可用执行器，请先检查 Runtime。</div>}
        {messages.map((message) => <p className="muted-note" key={message}>{message}</p>)}
        <div className="drawer-actions">
          <button className="primary-button" type="submit" disabled={!selectedAvailable}>保存设置</button>
          <button type="button" onClick={() => void onValidate()}><RefreshCw size={14} /> 检查可用性</button>
        </div>
        <details className="technical-details">
          <summary>Profile 技术信息</summary>
          <dl>
            {runtimeChoices.map((choice) => (
              <div key={`detail-${choice.id}`}><dt>{choiceLabel(choice)}</dt><dd>{choice.id}{choice.model ? ` · ${choice.model}` : ""}</dd></div>
            ))}
          </dl>
        </details>
      </form>

      <details className="settings-group" open>
        <summary><span><Sparkles size={16} /> Skills</span><b>{skills.length}</b></summary>
        <div className="settings-list">
          {skills.slice(0, 12).map((skill) => (
            <article key={skill.name}><strong>{skill.display_name || skill.name}</strong><span>{skill.short_description || skill.description}</span></article>
          ))}
          {!skills.length && <div className="gentle-empty">能力信息暂未加载。</div>}
        </div>
      </details>

      <details className="settings-group">
        <summary><span><FolderOpen size={16} /> 项目知识</span><b>{knowledgeFileCount(knowledge)}</b></summary>
        <div className="settings-list">
          {(knowledge?.buckets ?? []).map((bucket, index) => (
            <article key={`${bucket.path}-${index}`}><strong>{knowledgeBucketLabel(bucket.path)}</strong><span>{bucket.files ?? 0} 个文件</span></article>
          ))}
          {!knowledge?.buckets?.length && <div className="gentle-empty">知识库信息暂未加载。</div>}
        </div>
      </details>

      <details className="settings-group">
        <summary><span><Clock3 size={16} /> 定时计划</span><b>{tasks?.summary?.total ?? 0}</b></summary>
        <div className="settings-list">
          {tasks?.catalog_only && <p>启停状态来自项目资料仓的调度配置。</p>}
          {(tasks?.tasks ?? []).map((task) => (
            <article key={task.id}><strong>{task.name || task.label || "自动任务"}</strong><span>{task.schedule_desc || "按需运行"} · {taskStatusLabel(task.status)}</span></article>
          ))}
          {!tasks?.tasks?.length && <div className="gentle-empty">当前项目没有自动任务。</div>}
        </div>
      </details>

      <details className="settings-group">
        <summary>
          <span><Settings size={16} /> 系统状态</span>
          <b className={health.summary?.missing ? "text-bad" : health.summary?.warn ? "text-warn" : ""}>
            {health.summary?.missing ? "需处理" : health.summary?.warn ? "需关注" : "正常"}
          </b>
        </summary>
        <div className="health-overview">
          <span className="ok">正常 {health.summary?.ok ?? 0}</span>
          <span className="warn">提醒 {health.summary?.warn ?? 0}</span>
          <span className="bad">缺失 {health.summary?.missing ?? 0}</span>
        </div>
        <div className="settings-list">
          {(health.checks ?? []).map((check) => (
            <details className="health-row" key={check.id}>
              <summary><strong>{check.label}</strong><span className={statusClass(check.status)}>{healthStatusLabel(check.status)}</span></summary>
              <p>{check.detail}</p>
            </details>
          ))}
        </div>
      </details>
    </div>
  );
}
