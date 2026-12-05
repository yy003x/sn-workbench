import {
FileText,
Square
} from "lucide-react";
import { type RuntimeActionAvailability } from "../runtimeCapabilities";
import type {
SessionDetail
} from "../types";
import { statusClass } from "../utils";
import { activeOwnerLabel,compactDuration,contextPercent,contextSummary,taskStateDescription,taskStateLabel } from "../workbenchState";
export function TaskPanel({ session, active, stopAvailability, onStop, onFiles }: {
  session: SessionDetail | null;
  active: boolean;
  stopAvailability: RuntimeActionAvailability;
  onStop: () => Promise<void>;
  onFiles: () => void;
}) {
  const progress = session?.operator?.progress;
  const state = String(
    session?.active_run?.state
    || progress?.status
    || session?.runtime_status?.state
    || session?.latest_run_state
    || session?.state
    || ""
  );
  const context = session?.latest_context;
  const outputs = session?.operator?.outputs ?? session?.linked_outputs ?? [];
  return (
    <div className="drawer-stack">
      {!session && <div className="gentle-empty">开始对话后，这里会显示任务进度和结果。</div>}
      {session && (
        <>
          <section className={`task-overview ${statusClass(state)}`}>
            <span className={active ? "task-spinner" : "task-state-icon"}>{!active && (state === "failed" ? "!" : "✓")}</span>
            <div>
              <span>{taskStateLabel(state)}</span>
              <h3>{progress?.current_step || progress?.title || (active ? "正在处理任务" : "最近一次任务")}</h3>
              <p>{progress?.activity || taskStateDescription(state)}</p>
            </div>
          </section>
          {progress?.friendly_error && <div className="friendly-error">{progress.friendly_error}</div>}
          <section className="drawer-section">
            <div className="section-title"><h3>任务概览</h3></div>
            <dl className="product-facts">
              <div><dt>状态</dt><dd>{taskStateLabel(state)}</dd></div>
              <div><dt>处理者</dt><dd>{activeOwnerLabel(session.agent?.active_owner)}</dd></div>
              <div><dt>耗时</dt><dd>{progress?.elapsed_seconds != null ? compactDuration(progress.elapsed_seconds) : "暂未提供"}</dd></div>
              <div><dt>产物</dt><dd>{outputs.length ? `${outputs.length} 个文件` : "暂无"}</dd></div>
            </dl>
          </section>
          {context && (
            <section className="drawer-section">
              <div className="section-title"><h3>对话上下文</h3><span>{context.compacted ? "已整理" : "正常"}</span></div>
              <div className="context-meter">
                <span style={{ width: `${contextPercent(context.estimated_input_tokens, context.input_budget_tokens)}%` }} />
              </div>
              <p className="muted-note">{contextSummary(context.estimated_input_tokens, context.input_budget_tokens, context.compacted)}</p>
            </section>
          )}
          <div className="drawer-actions">
            {outputs.length > 0 && <button onClick={onFiles}><FileText size={15} /> 查看产物</button>}
            {active && (
              <button
                className="danger-button"
                disabled={stopAvailability.blocked}
                aria-label={stopAvailability.blocked ? `无法停止任务：${stopAvailability.message}` : "停止任务"}
                title={
                  stopAvailability.blocked || stopAvailability.warning
                    ? stopAvailability.message
                    : "停止任务"
                }
                onClick={() => void onStop()}
              >
                <Square size={14} /> 停止任务
              </button>
            )}
          </div>
          {active && (stopAvailability.blocked || stopAvailability.warning) && (
            <p className="muted-note">{stopAvailability.message}</p>
          )}
          <details className="technical-details">
            <summary>技术信息</summary>
            <dl>
              <div><dt>Session ID</dt><dd>{session.session_id}</dd></div>
              {session.active_run?.run_id && <div><dt>Run ID</dt><dd>{session.active_run.run_id}</dd></div>}
              <div><dt>事件数</dt><dd>{session.events?.length ?? 0}</dd></div>
            </dl>
          </details>
        </>
      )}
    </div>
  );
}
