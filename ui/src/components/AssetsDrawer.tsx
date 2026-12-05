import { ChevronRight,Copy,FileText,FolderOpen } from "lucide-react";
import { useEffect,useState } from "react";
import { api } from "../api";
import type { FilePreviewPayload,KnowledgePanelPayload,OutputList,OutputRef,SkillInventoryPayload,WorkbenchSkill,WorkspaceView } from "../types";
import { displayFileName,filterSkills,friendlyError,isAbort,knowledgeBucketLabel,withScope } from "../workbenchState";
import { Markdown } from "./Markdown";
export function AssetsDrawer({ files, workspace, onPreview, onCopy, onOpen }: {
  files: OutputRef[];
  workspace?: WorkspaceView | null;
  onPreview: (path: string) => Promise<void>;
  onCopy: (path: string) => Promise<void>;
  onOpen: (path: string) => Promise<void>;
}) {
  const [ownedFiles, setOwnedFiles] = useState<OutputRef[] | null>(null);
  const [skills, setSkills] = useState<WorkbenchSkill[]>([]);
  const [knowledge, setKnowledge] = useState<KnowledgePanelPayload | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    setOwnedFiles(null); setSkills([]); setKnowledge(null); setError("");
    if (!workspace) return;
    const controller = new AbortController();
    setLoading(true);
    Promise.all([
      api<OutputList>(withScope("/api/outputs", workspace), { signal: controller.signal }).then(value => {
        if (!controller.signal.aborted) setOwnedFiles(value.entries);
      }),
      ...(workspace.project_id ? [
        api<SkillInventoryPayload>(withScope("/api/skills/internal/skills", workspace), { signal: controller.signal }).then(value => {
          if (!controller.signal.aborted) setSkills(filterSkills(value.skills || [], workspace.project_id || ""));
        }),
        api<KnowledgePanelPayload>(withScope("/api/skills/internal/knowledge", workspace), { signal: controller.signal }).then(value => {
          if (!controller.signal.aborted) setKnowledge(value);
        })
      ] : [])
    ]).catch(error => { if (!isAbort(error)) setError(friendlyError(error)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [workspace?.workspace_cwd, workspace?.project_id]);
  const visibleFiles = ownedFiles ?? files;
  const action = async (handler: (path: string) => Promise<void>, path: string) => {
    try { await handler(path); } catch (error) { if (!isAbort(error)) setError(friendlyError(error)); }
  };
  return (
    <div className="drawer-stack">
      {error && <p role="alert" className="friendly-error">{error}</p>}
      {loading && <p role="status">正在读取工作区资产…</p>}
      {workspace && <p>{workspace.workspace_name} · {workspace.overlay === "none" ? "纯 Runtime；不加载项目 Skills / 知识" : "现有 owner 资产（只读）"}</p>}
      {!!workspace?.project_id && <>
        <details className="settings-group"><summary>Skills · {skills.length}</summary>
          {skills.map(skill => <article key={skill.name}><strong>{skill.display_name || skill.name}</strong><p>{skill.short_description || skill.description}</p></article>)}
          {!skills.length && <p>当前没有可展示的 Skill。</p>}
        </details>
        <details className="settings-group"><summary>项目知识</summary>
          {(knowledge?.buckets || []).map(bucket => <p key={bucket.path}>{knowledgeBucketLabel(bucket.path)} · {bucket.files || 0} 个文件</p>)}
          {!knowledge?.buckets?.length && <p>知识 owner 尚无可展示的内容。</p>}
        </details>
      </>}
      {visibleFiles.length > 0 && <p className="drawer-intro">任务产生的文件会集中在这里，点击即可预览。</p>}
      <div className="file-list">
        {visibleFiles.map((file) => (
          <article className="file-card" key={file.path}>
            <button className="file-main" onClick={() => void action(onPreview, file.path)}>
              <span className="file-icon"><FileText size={19} /></span>
              <span><strong>{file.label || file.name || displayFileName(file.path)}</strong><small>{file.type || "任务产物"} · {file.status || "已生成"}</small></span>
              <ChevronRight size={15} />
            </button>
            <div className="file-actions">
              <button onClick={() => void action(onCopy, file.path)}><Copy size={14} /> 复制内容</button>
              <button onClick={() => void action(onOpen, file.path)}><FolderOpen size={14} /> 在 Finder 中显示</button>
            </div>
            <details className="file-path"><summary>文件位置</summary><code>{file.path}</code></details>
          </article>
        ))}
      </div>
      {!visibleFiles.length && <div className="gentle-empty"><FileText size={24} /><strong>还没有任务产物</strong><span>完成任务后，生成的文件会出现在这里。</span></div>}
    </div>
  );
}

export function FilePreview({ preview }: { preview: FilePreviewPayload }) {
  if (preview.kind === "image" && preview.data_url) {
    return <div className="file-preview image"><img src={preview.data_url} alt={displayFileName(preview.path)} /></div>;
  }
  if (preview.kind === "text") {
    return <div className="file-preview text"><Markdown content={preview.text || ""} /></div>;
  }
  return <div className="file-preview unsupported">{preview.message || "该文件暂不支持在线预览。"}</div>;
}
