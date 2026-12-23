/** 给人看的格式：路径、时间、用量、错误。 */
import { errorMessage, isApiError, type ErrorInfo } from "@snw/api-client";

const pad = (n: number) => String(n).padStart(2, "0");

function parseTime(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** 本地时间 08:15:02 */
export function formatClock(iso: string | null | undefined): string {
  const d = parseTime(iso);
  return d ? `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` : "—";
}

/** 刚刚、3 分钟前、2 小时前、昨天 14:03、12月20日 14:03、2025-12-20 */
export function formatRelative(iso: string | null | undefined, now: number = Date.now()): string {
  const d = parseTime(iso);
  if (!d) return "—";
  const seconds = Math.round((now - d.getTime()) / 1000);
  if (seconds < 45) return "刚刚";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.round(minutes / 60);
  if (hours < 6) return `${hours} 小时前`;
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const today = new Date(now);
  const sameDay = (a: Date, b: Date) =>
    a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(d, today)) return `今天 ${time}`;
  if (sameDay(d, new Date(now - 86_400_000))) return `昨天 ${time}`;
  if (d.getFullYear() === today.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日 ${time}`;
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** 路径的最后几级，前面用 … 代替。 */
export function shortPath(path: string, keep = 2): string {
  const parts = path.split("/").filter(Boolean);
  if (parts.length <= keep) return path;
  return `…/${parts.slice(-keep).join("/")}`;
}

/** 多行文本压成一行。 */
export function oneLine(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

/** 按字符截断，超出时以 … 结尾。 */
export function truncate(text: string, max: number): string {
  const chars = Array.from(text);
  if (chars.length <= max) return text;
  return `${chars.slice(0, Math.max(0, max - 1)).join("")}…`;
}

/** 指令的第一行，用作标题。 */
export function firstLine(text: string | null | undefined): string {
  return (text ?? "").split("\n").find((line) => line.trim() !== "")?.trim() ?? "";
}

/** 工具参数等对象的单行预览。 */
export function jsonPreview(value: unknown, max = 160): string {
  if (value === undefined || value === null) return "";
  let text: string;
  try {
    text = typeof value === "string" ? value : JSON.stringify(value);
  } catch {
    text = String(value);
  }
  return truncate(oneLine(text ?? ""), max);
}

function numberField(record: Record<string, unknown>, ...names: string[]): number | null {
  for (const name of names) {
    const value = record[name];
    if (typeof value === "number" && Number.isFinite(value)) return value;
  }
  return null;
}

/** 执行器报告的用量（原样保存，字段名不固定），整理成「输入 12 · 输出 34」；看不懂时返回空字符串。 */
export function usageSummary(usage: unknown): string {
  if (!usage || typeof usage !== "object" || Array.isArray(usage)) return "";
  const record = usage as Record<string, unknown>;
  const parts: string[] = [];
  const input = numberField(record, "inputTokens", "input_tokens");
  const output = numberField(record, "outputTokens", "output_tokens");
  const total = numberField(record, "totalTokens", "total_tokens");
  if (input !== null) parts.push(`输入 ${input}`);
  if (output !== null) parts.push(`输出 ${output}`);
  if (parts.length === 0 && total !== null) parts.push(`合计 ${total}`);
  return parts.length > 0 ? `用量 ${parts.join(" · ")} tokens` : "";
}

/** 轮次或会话的错误：`agent_crashed：说明`。 */
export function errorInfoText(error: ErrorInfo | null | undefined): string {
  if (!error) return "";
  return error.message ? `${error.code}：${error.message}` : error.code;
}

/** 接口调用失败的说明：服务层的错误码和说明，或连不上服务的原因。 */
export function describeError(error: unknown): string {
  if (isApiError(error)) {
    if (error.status === 0) return error.detail || "连不上服务";
    return error.detail && error.detail !== error.code ? `${error.code}：${error.detail}` : error.code;
  }
  return errorMessage(error);
}
