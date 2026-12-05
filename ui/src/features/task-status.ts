const labels = new Map([
  ["starting", "启动中"], ["running", "执行中"], ["degrading", "异常确认中"], ["degraded", "异常待恢复"],
  ["stopping", "正在停止"], ["finalizing", "正在收尾"], ["stopped", "已停止"], ["failed", "失败"],
  ["succeeded", "已完成"], ["pending", "等待中"], ["unknown", "未知"], ["unavailable", "不可用"],
]);
export const statusText = (value: string) => labels.get(value) ?? String(value ?? "未知");
export const taskStatuses = [...labels.keys()];
export function statusTone(value: string) {
  if (["starting", "running", "finalizing", "stopping"].includes(value)) return "blue";
  if (value === "succeeded") return "green";
  if (["failed", "degraded", "degrading"].includes(value)) return "red";
  return "";
}
