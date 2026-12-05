import { useState } from "react";
import type { WorkspacePreset,WorkspaceView } from "../types";

export function WorkspaceSelector({ workspace, presets, busy, onSwitch }: {
  workspace: WorkspaceView | null;
  presets: WorkspacePreset[];
  busy: boolean;
  onSwitch: (path: string, presetId?: string) => Promise<void>;
}) {
  const [path, setPath] = useState("");
  const active = presets.find(item => item.workspace_cwd === workspace?.workspace_cwd && (item.project_id || "") === (workspace?.project_id || ""));
  return <div className="workspace-field">
    <label htmlFor="workspace-preset">当前工作区</label>
    <select id="workspace-preset" value={active?.id || "custom"} disabled={busy} onChange={event => {
      const preset = presets.find(item => item.id === event.target.value);
      if (preset) void onSwitch(preset.workspace_cwd,preset.id);
    }}>
      {presets.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
      {!active && <option value="custom">自定义工作区</option>}
    </select>
    <form className="workspace-path-form" onSubmit={event => { event.preventDefault(); void onSwitch(path); }}>
      <input aria-label="工作区绝对路径" value={path} onChange={event => setPath(event.target.value)} placeholder={workspace?.workspace_cwd || "输入允许的绝对路径"} />
      <button disabled={busy || !path.trim()}>切换</button>
    </form>
    <small>{workspace?.overlay === "project" ? `已加载 ${workspace.project_title}` : "纯 Runtime，不注入项目能力"}</small>
  </div>;
}
