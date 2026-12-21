import { computed, inject, onMounted, onScopeDispose, ref, type InjectionKey } from "vue";
import { initialProject, type CenterHost } from "./host";
import { isObject } from "./services/center-client";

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
  onMounted(async () => {
    try {
      const resp = await fetch("/api/studio/projects", {method: "POST", headers: {"Content-Type":"application/json"}, body:"{}", signal:lifetime.signal});
      if (!resp.ok) throw new Error("项目清单不可用");
      const data = await resp.json();
      if (!Array.isArray(data.items)) throw new Error("项目清单格式无效");
      choices.value = data.items.filter((p: unknown) => isObject(p) && typeof p.id === "string" && typeof p.title === "string");
      if (!choices.value.some(p => p.id === project)) error.value = "此链接的项目已退出工作台。";
    } catch (cause) { if (!lifetime.signal.aborted) error.value = String(cause); }
  });
  return { project, name, error };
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
