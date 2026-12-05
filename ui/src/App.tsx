import { useState } from "react";
import { ConversationPage } from "./pages/ConversationPage";
import { RunsPage } from "./pages/RunsPage";
import { SettingsPage } from "./pages/SettingsPage";
import type { WorkspaceView } from "./types";

export function App({ project, initialTab, runId }: {project?: string; initialTab?: string; runId?: string}) {
  const [page, setPage] = useState<"conversation" | "runs" | "settings">(initialTab === "runs" || initialTab === "settings" ? initialTab : "conversation");
  const [workspace, setWorkspace] = useState<WorkspaceView | null>(null);
  return <>
    <nav className="page-nav" aria-label="工作台页面">
      <strong>Runtime</strong>
      {([["conversation", "会话"], ["runs", "任务"], ["settings", "设置"]] as const).map(([id, title]) =>
        <button key={id} aria-current={page === id ? "page" : undefined} onClick={() => setPage(id)}>{title}</button>)}
      <span>{workspace?.workspace_name || "正在加载工作区"}</span>
    </nav>
    <div hidden={page !== "conversation"}><ConversationPage active={page === "conversation"} project={project} onScope={setWorkspace} /></div>
    {page === "runs" && <RunsPage workspace={workspace} initialRun={runId} />}
    {page === "settings" && <SettingsPage workspace={workspace} />}
  </>;
}
