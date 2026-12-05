import { computed, inject, onScopeDispose, ref, watchEffect, type InjectionKey } from "vue";

export const themes = { system: "跟随系统", light: "浅色", dark: "深色" } as const;
type Theme = keyof typeof themes;
const storageKey = "pi-expert.appearance.v1";
function valid(value: string | null): Theme {
  return value === "dark" || value === "light" ? value : "system";
}

export function createAppearance() {
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const systemDark = ref(media.matches);
  const mode = ref<Theme>("system");
  const notice = ref("");
  try { mode.value = valid(localStorage.getItem(storageKey)); }
  catch { notice.value = "浏览器存储不可用，主题仅在本页生效。"; }
  const resolved = computed(() => mode.value === "system" ? (systemDark.value ? "dark" : "light") : mode.value);
  watchEffect(() => { document.documentElement.dataset.theme = resolved.value; });
  const syncMedia = () => { systemDark.value = media.matches; };
  const syncStorage = (e: StorageEvent) => { if (e.key === storageKey || e.key === null) mode.value = valid(e.newValue); };
  media.addEventListener("change", syncMedia);
  window.addEventListener("storage", syncStorage);
  onScopeDispose(() => {
    media.removeEventListener("change", syncMedia);
    window.removeEventListener("storage", syncStorage);
  });
  function select(value: Theme) {
    mode.value = value;
    try { localStorage.setItem(storageKey, value); notice.value = ""; }
    catch { notice.value = "浏览器存储不可用，主题仅在本页生效。"; }
  }
  return { mode, resolved, notice, select };
}
export const appearanceKey: InjectionKey<ReturnType<typeof createAppearance>> = Symbol("appearance");
export function useAppearance() {
  const appearance = inject(appearanceKey);
  if (!appearance) throw new Error("未初始化工作台外观");
  return appearance;
}
