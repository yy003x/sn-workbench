import { inject, shallowRef, type InjectionKey } from "vue";

export interface CenterHost {
  currentUrl(): URL;
  previousPage(): string | undefined;
  openPage(target: string): void;
  navigate(target: string, mode: "push" | "replace"): void;
  onNavigate(listener: () => void): () => void;
  request(path: string, options: RequestInit): Promise<Response>;
  // 本浏览器的页面状态（未同步的草稿修改、最近任务、待导入的旧草稿）；不可用时抛错，由调用方提示。
  readLocal(key: string): string | null;
  writeLocal(key: string, value: string): void;
  removeLocal(key: string): void;
  confirm(message: string): boolean;
}

export const centerHost: InjectionKey<CenterHost> = Symbol("centerHost");
export function useCenterHost(): CenterHost {
  const host = inject(centerHost);
  if (!host) throw new Error("页面缺少中心宿主");
  return host;
}

export function browserHost(): CenterHost {
  const route = shallowRef(new URL(window.location.href));
  const project = initialProject(route.value);
  const listeners = new Set<() => void>();
  function changed() {
    if (initialProject(new URL(window.location.href)) !== project) { window.location.reload(); return; }
    route.value = new URL(window.location.href);
    for (const listener of listeners) listener();
  }
  function push(target: string) {
    const { pathname, search, hash } = route.value;
    window.history.pushState({ centerFrom: pathname + search + hash }, "", projectLink(target, project));
  }
  window.addEventListener("popstate", changed);
  return {
    currentUrl: () => route.value,
    previousPage: () => window.history.state?.centerFrom,
    openPage(target) {
      if (new URL(projectLink(target, project), route.value).href !== route.value.href) push(target);
      changed();
    },
    navigate(target, mode) {
      if (mode === "push") push(target);
      else window.history.replaceState(window.history.state, "", projectLink(target, project));
      route.value = new URL(window.location.href);
    },
    onNavigate(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    request(path, options) {
      const url = new URL(path, window.location.origin);
      if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/")) throw new Error("无效中心接口");
      return fetch(projectApi(url.pathname + url.search, project), { ...options, mode: "same-origin", redirect: "error" });
    },
    readLocal: key => window.localStorage.getItem(project === "global" ? key : project + ":" + key),
    writeLocal: (key, value) => window.localStorage.setItem(project === "global" ? key : project + ":" + key, value),
    removeLocal: key => window.localStorage.removeItem(project === "global" ? key : project + ":" + key),
    confirm: message => window.confirm(message),
  };
}

export function initialProject(url: URL): string {
  const explicit = url.searchParams.get("project");
  if (explicit !== null) return explicit;
  // 没有项目的历史任务、发布文件和会话链接始终属于原全局工作区。
  if (url.search || url.hash) return "global";
  try { return localStorage.getItem("sinan.studio.project") || "global"; }
  catch { return "global"; }
}

export function projectLink(target: string, project: string): string {
  const url = new URL(target, window.location.origin);
  if (url.origin !== window.location.origin) throw new Error("无效工作台链接");
  url.searchParams.set("project", project);
  return url.pathname + url.search + url.hash;
}

export function projectApi(path: string, project: string): string {
  return project !== "global" && /^\/api\/(?:acp|studio|agent|designer|services|catalog|workspaces|task-panel|publish|expert-files|expert-releases)(?:[/?]|$)/.test(path)
    ? "/api/p/" + encodeURIComponent(project) + path.slice(4) : path;
}
