import { ref, shallowRef } from "vue";
import type { CenterHost } from "../host.ts";
import { isObject, readCenter } from "../services/center-client.ts";

// 中心保存的流程草稿，以及旧版页面存在本浏览器的草稿（一次性导入中心后从浏览器删除）。
export type SavedDraftSummary = { id: string; title: string; release: string | null; savedAt: string; stages: number; messages: number };
type LegacyDraft = { draft: unknown; baseline?: unknown; publishedRelease?: unknown; history?: unknown };
const LEGACY_CURRENT = "pi-expert.design.v1";
const LEGACY_RECENT = "pi-expert.recent.design.v1";

export function useSavedDrafts(host: CenterHost, signal: AbortSignal) {
  const drafts = ref<SavedDraftSummary[]>([]);
  const legacy = shallowRef<LegacyDraft[]>([]);
  const error = ref("");
  let originals = new Map<string, string>();
  const call = (operation: string, body: Record<string, unknown> = {}) => readCenter(host, "/api/designer/" + operation, body, signal);

  // 旧页面把当前草稿和最近 12 份分别存放，内容可能重复；按内容去重。
  function readLegacy() {
    const found: LegacyDraft[] = [], seen = new Set<string>();
    const unreadable = () => { error.value = "此浏览器的旧草稿有记录无法读取，已保留原始记录。"; };
    const add = (value: unknown) => {
      if (!isObject(value) || !isObject(value.draft)) { unreadable(); return; }
      const key = JSON.stringify(value);
      if (!seen.has(key)) { seen.add(key); found.push(value as LegacyDraft); }
    };
    originals = new Map();
    error.value = "";
    for (const key of [LEGACY_CURRENT, LEGACY_RECENT]) {
      try {
        const raw = host.readLocal(key);
        if (raw === null) continue;
        originals.set(key, raw);
        const value: unknown = JSON.parse(raw);
        if (key === LEGACY_CURRENT) add(value);
        else if (Array.isArray(value)) for (const row of value) add(isObject(row) ? row.saved : null);
        else throw new Error("旧列表格式无效");
      } catch { unreadable(); }
    }
    legacy.value = found;
  }
  return {
    drafts, legacy, error,
    async refresh() {
      const data = await call("drafts");
      if (!Array.isArray(data.drafts)) throw new Error("草稿列表无效");
      drafts.value = data.drafts as SavedDraftSummary[];
    },
    remove: (id: string) => call("draft-delete", { id }),
    readLegacy,
    // 逐份导入，单份失败不影响其它；全部成功才清除浏览器中的旧记录，失败的保留以便重试。
    async importLegacy() {
      const failed: Array<{ draft: LegacyDraft; error: string }> = [];
      const selected = legacy.value, source = originals, parsed = !error.value;
      for (const draft of selected) {
        try {
          const { draft: design, baseline = null, publishedRelease = null, history = [] } = draft;
          const reply = await call("draft-import", { items: [{ draft: design, baseline, publishedRelease, history }] });
          const result = Array.isArray(reply.results) && isObject(reply.results[0]) ? reply.results[0] : null;
          if (typeof result?.id !== "string" || result.error) failed.push({ draft, error: typeof result?.error === "string" ? result.error : "导入结果无效" });
        } catch (cause) { failed.push({ draft, error: cause instanceof Error ? cause.message : String(cause) }); }
      }
      const imported = selected.length - failed.length;
      if (!failed.length && parsed) {
        for (const [key, raw] of source) if (host.readLocal(key) === raw) host.removeLocal(key);
      }
      readLegacy();
      return { imported, errors: [...failed.map(item => item.error), ...(error.value ? [error.value] : [])] };
    },
  };
}
export type SavedDrafts = ReturnType<typeof useSavedDrafts>;
