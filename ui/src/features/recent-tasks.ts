import { shallowRef } from "vue";
import type { CenterHost } from "../host.ts";

// 本浏览器最近查看的任务，只作快捷入口；读写失败只提示，不影响任务操作。
type TaskRef = { workspace: string; taskId: string };
const KEY = "pi-expert.recent.task.v1";

export function useRecentTasks(host: CenterHost) {
  const tasks = shallowRef<TaskRef[]>([]), warning = shallowRef("");
  function read(): TaskRef[] {
    const rows = JSON.parse(host.readLocal(KEY) ?? "[]");
    if (!Array.isArray(rows)) throw new Error("最近任务记录无效");
    return rows.filter((row): row is TaskRef => row && typeof row.workspace === "string" && typeof row.taskId === "string");
  }
  try { tasks.value = read(); } catch { warning.value = "此浏览器的最近任务记录无法读取。"; }
  return {
    tasks, warning,
    remember(workspace: string, taskId: string) {
      try {
        const entries = [{ workspace, taskId }, ...read().filter(item => item.workspace !== workspace || item.taskId !== taskId)].slice(0, 12);
        host.writeLocal(KEY, JSON.stringify(entries));
        tasks.value = entries;
      } catch { warning.value = "此浏览器无法保存最近任务，仍可从任务页查看。"; }
    },
  };
}
export type RecentTasks = ReturnType<typeof useRecentTasks>;
