import { computed, inject, onMounted, onScopeDispose, ref, type InjectionKey } from "vue";
import { initialProject, projectLink, type CenterHost } from "./host";
import { isObject, readCenter } from "./services/center-client";
import { taskLink } from "../web-routes";

export const assetLabels = { knowledge: "项目知识", skills: "项目技能", documents: "项目文档", outputs: "项目输出", deliveries: "任务交付物" } as const;
export type AssetGroup = keyof typeof assetLabels;
export interface Asset { group: AssetGroup; ref: string; name: string; title?: string; updated: string; bytes?: number; url?: string; workspace?: string; taskId?: string; sessionId?: string }
export interface AssetPage { counts: Record<AssetGroup, number>; total: number; items: Asset[] }
export interface Preview { name: string; text: string | null; bytes: number; truncated: boolean; url: string; workspace?: string; taskId?: string; sessionId?: string }

export function createStudio(host: CenterHost) {
  const project = initialProject(host.currentUrl());
  const choices = ref<{id: string; title: string}[]>([]);
  const error = ref("");
  const name = computed(() => choices.value.find(p => p.id === project)?.title || project);
  const lifetime = new AbortController();
  onScopeDispose(() => lifetime.abort());
  // 项目清单无需先选定项目；失效的收藏链接仍可切换回已有项目。
  onMounted(async () => {
    try {
      const resp = await fetch("/api/studio/projects", {method: "POST", headers: {"Content-Type":"application/json"}, body:"{}", signal:lifetime.signal});
      if (!resp.ok) throw new Error("项目清单不可用");
      const data = await resp.json();
      if (!Array.isArray(data.items)) throw new Error("项目清单格式无效");
      choices.value = data.items.filter((p: unknown) => isObject(p) && typeof p.id === "string" && typeof p.title === "string");
      if (!choices.value.some(p => p.id === project)) error.value = "此项目尚未登记，请选择其他项目。";
    } catch (cause) { if (!lifetime.signal.aborted) error.value = String(cause); }
  });
  function change(id: string) {
    if (id === project || !choices.value.some(p => p.id === id)) return;
    try { localStorage.setItem("sinan.studio.project", id); } catch { /* 地址也会保留项目。 */ }
    const path = host.currentUrl().pathname;
    window.location.assign(projectLink(["/chat", "/flows", "/tasks", "/assets", "/settings", "/sinan"].includes(path) ? path : "/chat", id));
  }
  async function ensureBrief() {
    const data = await readCenter(host, "/api/studio/starter", {}, lifetime.signal);
    if (typeof data.release !== "string") throw new Error("专家登记失败");
    return data.release;
  }
  async function startBrief(asset?: Pick<Asset, "group" | "ref">) {
    const url = new URL(taskLink(await ensureBrief()), window.location.origin);
    if (asset) { url.searchParams.set("assetGroup", asset.group); url.searchParams.set("asset", asset.ref); }
    host.openPage(url.pathname + url.search + url.hash);
  }
  return { project, choices, name, error, change, ensureBrief, startBrief };
}
export const studioKey: InjectionKey<ReturnType<typeof createStudio>> = Symbol("studio");
export function useStudio() {
  const studio = inject(studioKey);
  if (!studio) throw new Error("缺少项目上下文");
  return studio;
}
export function sizeLabel(bytes?: number) {
  if (bytes === undefined) return "";
  return bytes < 1024 ? bytes + " B" : bytes < 1048576 ? (bytes / 1024).toFixed(1) + " KB" : (bytes / 1048576).toFixed(1) + " MB";
}
