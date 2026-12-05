import {
Bot,
Check,
Sparkles
} from "lucide-react";
import type {
AgentView,
RuntimeChoice,
RuntimeConfig,
UsageView,
WorkbenchSkill
} from "../types";
import { statusClass } from "../utils";
import { agentStatusLabel,compactDuration,compactNumber,normalizeExecution,normalizeOwner,selectedExecution,skillCapability } from "../workbenchState";
export function AgentDrawer({ agent, usage, skills, runtimeChoices, config }: {
  agent: AgentView;
  usage?: UsageView;
  skills: WorkbenchSkill[];
  runtimeChoices: RuntimeChoice[];
  config: RuntimeConfig;
}) {
  const owner = normalizeOwner(agent.active_owner);
  const execution = normalizeExecution(agent.execution) ?? selectedExecution(runtimeChoices, config.chat_profile);
  const executionLabel = execution?.label
    || (config.chat_profile ? `${config.chat_profile}（当前不可用）` : "未选择执行器");
  const capabilities = agent.capabilities?.length ? agent.capabilities : skills.map(skillCapability);
  return (
    <div className="drawer-stack">
      <section className="agent-hero">
        <div className="agent-hero-icon"><Sparkles size={24} /></div>
        <div>
          <h3>{agent.name || "Workbench 助手"}</h3>
          <p>自动理解任务，并分配给最合适的业务 Agent。</p>
        </div>
        <span className={`status-badge ${statusClass(agent.status || "ok")}`}>{agentStatusLabel(agent.status)}</span>
      </section>

      <section className="drawer-section">
        <div className="section-title"><h3>当前处理者</h3><span>自动路由</span></div>
        <article className="owner-card">
          <div className="owner-icon"><Bot size={18} /></div>
          <div>
            <strong>{owner.label || owner.display_name || owner.name || "自动分配"}</strong>
            <p>{owner.short_description || owner.description || "根据每条消息的目标和上下文自动选择。"}</p>
          </div>
        </article>
      </section>

      <section className="drawer-section">
        <div className="section-title"><h3>使用信息</h3><span>当前对话</span></div>
        <div className="metric-grid">
          <div><strong>{usage?.turns ?? usage?.turn_count ?? "—"}</strong><span>对话轮次</span></div>
          <div><strong>{usage?.elapsed_seconds != null ? compactDuration(usage.elapsed_seconds) : "—"}</strong><span>处理时长</span></div>
          <div><strong>{usage?.available ? compactNumber(usage.total_tokens) : "—"}</strong><span>Tokens</span></div>
        </div>
        {!usage?.available && <p className="muted-note">当前执行方式未提供 token usage，轮次和时长仍会正常记录。</p>}
      </section>

      <section className="drawer-section">
        <div className="section-title"><h3>可用能力</h3><span>{capabilities.length} 项</span></div>
        <div className="capability-list">
          {capabilities.slice(0, 10).map((capability, index) => (
            <article key={capability.id || capability.name || index}>
              <span><Check size={13} /></span>
              <div><strong>{capability.display_name || capability.label || capability.name || "工作能力"}</strong><p>{capability.short_description || capability.description}</p></div>
            </article>
          ))}
          {!capabilities.length && <div className="gentle-empty">能力信息暂未加载。</div>}
        </div>
      </section>

      <details className="technical-details">
        <summary>执行方式详情</summary>
        <dl>
          <div><dt>执行器</dt><dd>{executionLabel}</dd></div>
          {execution?.kind && <div><dt>类型</dt><dd>{execution.kind === "api" ? "API" : "CLI"}</dd></div>}
          {execution?.model && <div><dt>模型</dt><dd>{execution.model}</dd></div>}
          {execution?.id && <div><dt>Profile ID</dt><dd>{execution.id}</dd></div>}
          {execution?.driver && <div><dt>驱动</dt><dd>{execution.driver}</dd></div>}
        </dl>
      </details>
    </div>
  );
}
