/** 时长：解析 `--timeout` 这类参数，以及给人看的时长和倒计时。 */

const UNITS: Record<string, number> = {
  ns: 1e-6,
  us: 1e-3,
  "µs": 1e-3,
  ms: 1,
  s: 1000,
  m: 60_000,
  h: 3_600_000,
};

/**
 * 解析时长，单位为毫秒。写法和服务层的 `?wait=` 一样用 Go 的格式，例如 `90s`、`10m`、`1h30m`、`1.5h`、`500ms`；
 * 只写数字时按秒计算。无法解析或不大于 0 时返回 null。
 */
export function parseDuration(text: string): number | null {
  const value = text.trim();
  if (value === "") return null;
  if (/^\d+(\.\d+)?$/.test(value)) {
    const ms = Number(value) * 1000;
    return ms > 0 ? ms : null;
  }
  const part = /(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)/gy;
  let total = 0;
  let index = 0;
  for (const match of value.matchAll(part)) {
    if (match.index !== index) return null;
    total += Number(match[1]) * UNITS[match[2]!]!;
    index += match[0].length;
  }
  if (index !== value.length || index === 0) return null;
  return total > 0 ? total : null;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** 0.8 秒、12 秒、3 分 05 秒、1 小时 03 分 */
export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${(ms / 1000).toFixed(1)} 秒`;
  const total = Math.floor(ms / 1000);
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分 ${pad(total % 60)} 秒`;
  return `${Math.floor(minutes / 60)} 小时 ${pad(minutes % 60)} 分`;
}

/** 倒计时：9:59、0:05、1:02:03；已过期为 0:00 */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}
