/** 最近使用的工作区，存在浏览器本地（不含任何敏感信息）。 */
const STORAGE_KEY = "snw.recentWorkspaces";
const LIMIT = 8;

export function loadRecentWorkspaces(): string[] {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string").slice(0, LIMIT) : [];
  } catch {
    return [];
  }
}

export function rememberWorkspace(path: string): void {
  const next = [path, ...loadRecentWorkspaces().filter((p) => p !== path)].slice(0, LIMIT);
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // 存不了就算了
  }
}

/** 合并本地记录和会话里出现过的工作区，去重后保留前 limit 个。 */
export function mergeWorkspaces(local: readonly string[], fromSessions: readonly string[], limit = LIMIT): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const path of [...local, ...fromSessions]) {
    if (!path || seen.has(path)) continue;
    seen.add(path);
    out.push(path);
    if (out.length >= limit) break;
  }
  return out;
}
