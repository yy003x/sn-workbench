import { computed, reactive, shallowReactive } from "vue";
import type { Design } from "../../design-draft.ts";

export interface DraftMessage { role: "user" | "assistant"; content: string; at?: string }
export interface ChangeField { label: string; before?: string; after?: string; description?: string }
export interface StageChange { id: string; name: string; fields: ChangeField[]; removed?: boolean }
export const runners = new Map([["pi", "Pi"], ["codex", "Codex"], ["claude", "Claude"]]);

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
export function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => same(v, b[i]));
  return record(a) && record(b) && Object.keys(a).length === Object.keys(b).length
    && Object.keys(a).every(k => Object.hasOwn(b, k) && same(a[k], b[k]));
}

// 浏览器校验展示所需结构，Skill 目录与执行语义由中心在发布时校验。
export function validDraft(value: unknown): value is Design {
  const text = (v: unknown): v is string => typeof v === "string" && !!v.trim();
  const slug = (v: unknown) => text(v) && /^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(v);
  const fields = (v: unknown, keys: string[]): v is Record<string, unknown> => record(v) && Object.keys(v).every(k => keys.includes(k));
  if (!fields(value, ["title", "stages"]) || !text(value.title) || !Array.isArray(value.stages) || !value.stages.length) return false;
  const stages = new Set(), steps = new Set();
  for (const stage of value.stages) {
    if (!fields(stage, ["id", "name", "runner", "steps"]) || !slug(stage.id) || stages.has(stage.id)
      || (stage.name !== undefined && !text(stage.name)) || typeof stage.runner !== "string" || !runners.has(stage.runner)
      || !Array.isArray(stage.steps) || !stage.steps.length) return false;
    stages.add(stage.id);
    for (const step of stage.steps) {
      if (!fields(step, ["id", "skill", "instruction", "output"]) || !slug(step.id) || steps.has(step.id)
        || !slug(step.skill) || !text(step.instruction) || !text(step.output)) return false;
      steps.add(step.id);
    }
  }
  return true;
}

function diffStages(baseline: Design | null, draft: Design | null): StageChange[] {
  if (!baseline || !draft) return [];
  const before = new Map(baseline.stages.map(stage => [stage.id, stage]));
  const changes: StageChange[] = [];
  for (const stage of draft.stages) {
    const old = before.get(stage.id);
    before.delete(stage.id);
    const fields: ChangeField[] = [];
    if (!old) fields.push({ label: "新增阶段", after: stage.name ?? stage.id });
    else {
      if (old.runner !== stage.runner) fields.push({ label: "执行器", before: runners.get(old.runner), after: runners.get(stage.runner) });
      if (old.name !== stage.name) fields.push({ label: "阶段名称", before: old.name, after: stage.name });
      if (!same(old.steps, stage.steps)) {
        const ids = new Set([...old.steps, ...stage.steps].map(step => step.id));
        const touched = [...ids].filter(id => {
          const a = old.steps.findIndex(step => step.id === id), b = stage.steps.findIndex(step => step.id === id);
          return a !== b || !same(old.steps[a], stage.steps[b]);
        });
        fields.push({ label: "步骤与交付物", description: touched.join("、") });
      }
    }
    if (fields.length) changes.push({ id: stage.id, name: stage.name ?? stage.id, fields });
  }
  for (const stage of before.values()) changes.push({ id: stage.id, name: stage.name ?? stage.id, removed: true, fields: [{ label: "移除阶段", before: stage.id }] });
  return changes;
}

export function useDesignDraft() {
  const state = shallowReactive({
    draft: null as Design | null, baseline: null as Design | null, publishedRelease: null as string | null,
    history: [] as DraftMessage[], stageExpansion: reactive(new Map<string, boolean>()),
  });
  const changes = computed(() => diffStages(state.baseline, state.draft));
  const published = computed(() => Boolean(state.draft && state.publishedRelease && same(state.draft, state.baseline)));
  return { state, changes, published };
}
export type DesignDraft = ReturnType<typeof useDesignDraft>;
