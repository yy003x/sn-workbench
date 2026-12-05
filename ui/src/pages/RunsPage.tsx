import { useEffect,useRef,useState } from "react";
import { api,ApiError,apiUrl } from "../api";
import { AssetsDrawer,FilePreview } from "../components/AssetsDrawer";
import { Markdown } from "../components/Markdown";
import type { FilePreviewPayload,OutputList,OutputRef,RunList,RuntimeRun,WorkspaceView } from "../types";
import { appendRuns, fetchRunPage,friendlyError,isAbort,ScopeRequests,subscribeRuntime,withScope } from "../workbenchState";

export function RunsPage({ workspace, initialRun }: { workspace: WorkspaceView | null; initialRun?: string }) {
  const [runs, setRuns] = useState<RuntimeRun[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [selected, setSelected] = useState<RuntimeRun | null>(null);
  const [state, setState] = useState("");
  const [profile, setProfile] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [connected, setConnected] = useState(false);
  const [logs, setLogs] = useState<string | null>(null);
  const [files, setFiles] = useState<OutputRef[]>([]);
  const [assetsOpen, setAssetsOpen] = useState(false);
  const [preview, setPreview] = useState<FilePreviewPayload | null>(null);
  const requests = useRef(new ScopeRequests());
  const selection = useRef(0);

  async function query<T>(path: string, options: RequestInit = {}): Promise<T> {
    if (!workspace) throw new Error("请先选择工作区");
    const token = requests.current.capture();
    const value = await api<T>(withScope(path, workspace), { ...options, signal: token.signal });
    if (!requests.current.current(token)) throw new DOMException("scope changed", "AbortError");
    return value;
  }
  async function load(cursor = "") {
    const scopeToken = requests.current.capture();
    setLoading(true); setError("");
    try {
      const { page, reset } = await fetchRunPage(cursor => query<RunList>(
        `/api/runtime/runs?${new URLSearchParams({ limit: "20", state, profile_id: profile, before_run_id: cursor })}`),
        cursor, () => { setNext(null); setRuns([]); });
      setRuns(previous => cursor && !reset ? appendRuns(previous, page.runs) : page.runs);
      setNext(page.next_cursor);
    } catch (error) {
      if (isAbort(error)) return;
      setError(friendlyError(error));
    } finally { if (requests.current.current(scopeToken)) setLoading(false); }
  }
  async function detail(runId: string, token = selection.current) {
    const value = await query<RuntimeRun>(`/api/runtime/runs/${encodeURIComponent(runId)}`);
    if (token === selection.current) setSelected(value);
  }
  useEffect(() => {
    requests.current.reset(); selection.current += 1;
    setRuns([]); setNext(null); setSelected(null); setFiles([]); setPreview(null); setAssetsOpen(false);
    setLogs(null);
    if (workspace) {
      void load();
      if (initialRun) void detail(initialRun).catch(cause => { if (!isAbort(cause)) setError(friendlyError(cause)); });
    }
    return () => requests.current.reset();
  }, [workspace?.workspace_cwd, workspace?.project_id, state, profile]);

  useEffect(() => {
    setConnected(false);
    if (!workspace || !selected?.run_id || (selected.settled_sequence && selected.settled_sequence !== "0")) return;
    const id = selected.run_id, token = selection.current;
    let healthy = false, refreshPromise: Promise<void> | null = null;
    const refresh = async () => {
      if (refreshPromise) await refreshPromise;
      refreshPromise = detail(id, token).catch(error => { if (!isAbort(error) && token === selection.current) setError(friendlyError(error)); throw error; });
      try { await refreshPromise; } finally { refreshPromise = null; }
    };
    const close = subscribeRuntime(apiUrl(withScope(`/api/runtime/runs/${encodeURIComponent(id)}/events`, workspace)), {
      connection: ready => { healthy = ready; setConnected(ready); },
      event: async event => { await refresh(); if (event.type === "run.settled") { healthy = true; setConnected(false); } },
      closeOnSettled: true
    });
    const timer = window.setInterval(() => { if (!healthy && document.visibilityState === "visible") void refresh().catch(() => {}); }, 10000);
    return () => { window.clearInterval(timer); close(); };
  }, [selected?.run_id, selected?.settled_sequence, workspace?.workspace_cwd, workspace?.project_id]);

  async function openAssets() {
    setAssetsOpen(true);
    try { setFiles((await query<OutputList>("/api/outputs")).entries); }
    catch (error) { if (!isAbort(error)) setError(friendlyError(error)); }
  }
  if (!workspace) return <main className="standalone-page"><h1>任务</h1><p>请先在会话页面选择有效工作区。</p></main>;
  const active = selected && ["queued", "running", "paused", "needs_reconciliation"].includes(selected.state || "");
  const unsupported = selected?.kind === "native_tui" || ["paused", "requires_action", "needs_reconciliation"].includes(selected?.state || "");
  return <main className="standalone-page runs-page">
    <header><h1>Runtime 任务</h1><p>{workspace.workspace_name} · {workspace.overlay === "none" ? "纯 Runtime" : workspace.project_id}</p></header>
    <div className="run-filters">
      <label>状态<select aria-label="任务状态筛选" value={state} onChange={event => setState(event.target.value)}>
        <option value="">全部</option>{["queued", "running", "completed", "failed", "cancelled", "paused", "needs_reconciliation"].map(value => <option key={value}>{value}</option>)}
      </select></label>
      <label>Profile<input aria-label="任务 Profile 筛选" value={profile} onChange={event => setProfile(event.target.value)} placeholder="全部 Profile" /></label>
      <button disabled={loading} onClick={() => void load()}>刷新任务</button>
      <button onClick={() => void openAssets()}>工作区资产</button>
    </div>
    {error && <p role="alert" className="friendly-error">{error}</p>}
    <div className="runs-layout"><section aria-label="任务列表">
      {runs.map(run => <button className={`run-row ${selected?.run_id === run.run_id ? "selected" : ""}`} key={run.run_id} onClick={() => {
        selection.current += 1; setPreview(null); setSelected(run);
        setLogs(null);
        void detail(run.run_id).catch(error => { if (!isAbort(error)) setError(friendlyError(error)); });
      }}><strong>{run.run_id}</strong><span>{run.state} · {run.profile_id}</span><small>{run.created_at}</small></button>)}
      {!runs.length && !loading && <p className="gentle-empty">当前筛选下没有任务。</p>}
      {loading && <p role="status">正在读取任务…</p>}
      {next && <button disabled={loading} onClick={() => void load(next)}>继续加载</button>}
    </section><section aria-label="任务详情" className="run-detail">
      {!selected ? <p>选择任务查看结果。</p> : <>
        <h2>{selected.state}</h2><dl><div><dt>Run</dt><dd>{selected.run_id}</dd></div><div><dt>Session</dt><dd>{selected.session_id || "无关联 Session"}</dd></div></dl>
        <button onClick={async () => { const token=selection.current; try { const data=await query<Record<string,unknown>>(`/api/runtime/runs/${encodeURIComponent(selected.run_id)}/logs`); if(token===selection.current) setLogs(JSON.stringify(data,null,2)); }
          catch(cause){ if(!isAbort(cause)&&token===selection.current) setError(friendlyError(cause)); } }}>查看运行日志</button>
        {logs && <pre className="technical-details">{logs}</pre>}
        <p>{connected ? "实时连接已建立" : selected.settled_sequence && selected.settled_sequence !== "0" ? "已回读终态" : "连接未确认；将低频刷新"}</p>
        {selected.message && <p role="alert">{selected.error_code}: {selected.message}</p>}
        {unsupported && <p className="capability-notice">此状态不支持 managed 继续执行；请使用 Runtime 的对应公开控制。不会自动恢复。</p>}
        {active && selected.kind !== "native_tui" && <button className="danger-button" onClick={async () => {
          const runId = selected.run_id, token = selection.current;
          try { await query(`/api/runtime/runs/${encodeURIComponent(runId)}/stop`, { method: "POST", body: "{}" }); await detail(runId, token); }
          catch (error) { if (!isAbort(error) && token === selection.current) setError(friendlyError(error)); }
        }}>取消任务</button>}
        <h3>结果</h3><Markdown content={selected.result_text || "暂无已确认结果"} />
      </>}
    </section></div>
    {assetsOpen && <section className="assets-panel"><button onClick={() => setAssetsOpen(false)}>关闭资产</button>
      <AssetsDrawer workspace={workspace} files={files} onPreview={async path => { setPreview(await query<FilePreviewPayload>(`/api/files?path=${encodeURIComponent(path)}`)); }}
        onCopy={async path => { const value = await query<FilePreviewPayload>(`/api/files?path=${encodeURIComponent(path)}`); await navigator.clipboard.writeText(value.text || ""); }}
        onOpen={async path => { await query("/api/files/open", { method: "POST", body: JSON.stringify({ path }) }); }} />
      {preview && <FilePreview preview={preview} />}
    </section>}
  </main>;
}
