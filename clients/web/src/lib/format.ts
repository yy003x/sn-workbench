import type { Tier } from "@snw/api-client";

export interface TierInfo {
  label: string;
  description: string;
  /** danger 用红色警示 */
  tone: "safe" | "normal" | "danger";
}

/** 四个权限档的说明，对应执行计划 §9 的决策表。 */
export const TIER_INFO: Record<Tier, TierInfo> = {
  "read-only": {
    label: "只读",
    description: "只能读取和搜索，修改文件、执行命令、联网都会被拒绝。",
    tone: "safe",
  },
  "workspace-write": {
    label: "工作区可写",
    description: "可以修改工作区内的文件；执行命令、联网和工作区外的修改会被拒绝。",
    tone: "normal",
  },
  ask: {
    label: "逐项审批",
    description: "修改工作区内的文件、执行命令、联网前先问你；工作区外的修改一律拒绝。",
    tone: "normal",
  },
  "full-access": {
    label: "完全访问",
    description: "不做任何限制：执行器可以修改任何文件、执行任何命令、访问网络。",
    tone: "danger",
  },
};

export function tierLabel(tier: string): string {
  return TIER_INFO[tier as Tier]?.label ?? tier;
}

export const SESSION_STATUS_LABEL: Record<string, string> = {
  starting: "启动中",
  ready: "就绪",
  busy: "运行中",
  detached: "已断开",
  failed: "失败",
  closed: "已关闭",
};

export const TURN_STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  awaiting_approval: "等待审批",
  succeeded: "完成",
  failed: "失败",
  canceled: "已取消",
  interrupted: "已中断",
};

export const DECIDED_BY_LABEL: Record<string, string> = {
  policy: "策略",
  user: "用户",
  timeout: "超时",
  shutdown: "服务关闭",
};

export const OPTION_KIND_LABEL: Record<string, string> = {
  allow_once: "允许一次",
  allow_always: "总是允许",
  reject_once: "拒绝",
  reject_always: "总是拒绝",
};

/** 执行器给出的结束原因（ACP 的 StopReason）；end_turn 是正常结束，不显示。 */
export const STOP_REASON_LABEL: Record<string, string> = {
  end_turn: "正常结束",
  max_tokens: "达到输出长度上限",
  max_turn_requests: "达到单轮请求次数上限",
  refusal: "执行器拒绝回答",
  cancelled: "已取消",
};

/** 轮次和会话的错误码（Turn.error.code、Session.last_error.code）。 */
export const RUN_ERROR_LABEL: Record<string, string> = {
  agent_error: "执行器报错",
  agent_crashed: "执行器进程意外退出",
  agent_auth_required: "执行器需要先登录",
  agent_start_failed: "执行器启动失败",
  config_rejected: "执行器拒绝了设置",
  refusal: "执行器拒绝回答",
  permission_rejected: "操作被拒绝后执行器结束了这一轮",
  agent_cancelled: "执行器自己取消了这一轮",
  resume_unsupported: "执行器无法续接会话",
};

/** 轮次和会话错误的处理建议。 */
export const RUN_ERROR_HINT: Record<string, string> = {
  agent_auth_required: "先在终端里登录这个执行器，再追问或新建会话。",
  agent_start_failed: "可以到执行器页重新探测，确认命令和凭据可用。",
  config_rejected: "换一个模型、推理强度或权限档后再试。",
  permission_rejected: "需要这个操作时，换宽一些的权限档或在审批时允许。",
  resume_unsupported: "这个会话不能再追问，新建一个会话继续。",
};

/** 接口的错误码（Problem.code）。 */
export const API_ERROR_LABEL: Record<string, string> = {
  invalid_request: "请求不正确",
  unknown_agent: "没有这个执行器",
  agent_unavailable: "执行器不可用",
  workspace_not_allowed: "工作区不在允许的根目录内",
  workspace_not_found: "工作区不存在",
  mode_not_supported: "执行器没有开放这个权限档",
  option_unsupported: "执行器不支持这个设置",
  invalid_option_value: "取值不在执行器的可选范围内",
  prompt_too_large: "指令太长",
  not_found: "找不到",
  session_busy: "会话有轮次在运行",
  session_closed: "会话已关闭",
  resume_unsupported: "执行器无法续接会话",
  permission_not_pending: "这个审批已经有了结果",
  validation_failed: "请求校验失败",
  queue_full: "排队的轮次已满",
  unavailable: "服务暂时不可用",
  unauthorized: "需要登录",
  payload_too_large: "请求太大",
  internal: "服务内部错误",
};

/** 错误码的中文说明，不认识的错误码返回 null。 */
export function errorCodeLabel(code: string | null | undefined): string | null {
  if (!code) return null;
  return RUN_ERROR_LABEL[code] ?? API_ERROR_LABEL[code] ?? null;
}

export const TOOL_KIND_LABEL: Record<string, string> = {
  read: "读取",
  edit: "编辑",
  delete: "删除",
  move: "移动",
  search: "搜索",
  execute: "执行",
  think: "思考",
  fetch: "联网",
  switch_mode: "切换模式",
  other: "其他",
};

const pad = (n: number) => String(n).padStart(2, "0");

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** 2026-12-23 08:15:02（本地时间） */
export function formatDateTime(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return "—";
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 刚刚、3 分钟前、2 小时前、昨天 14:03、12月20日 14:03、2025-12-20 */
export function formatRelative(iso: string | null | undefined, now: number = Date.now()): string {
  const d = parse(iso);
  if (!d) return "—";
  const seconds = Math.round((now - d.getTime()) / 1000);
  if (seconds < 0) return formatDateTime(iso).slice(11, 16);
  if (seconds < 45) return "刚刚";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.round(minutes / 60);
  if (hours < 6) return `${hours} 小时前`;
  const today = new Date(now);
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sameDay = (a: Date, b: Date) =>
    a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  if (sameDay(d, today)) return `今天 ${time}`;
  const yesterday = new Date(now - 86_400_000);
  if (sameDay(d, yesterday)) return `昨天 ${time}`;
  if (d.getFullYear() === today.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日 ${time}`;
  return formatDateTime(iso).slice(0, 10);
}

/** 0.8 秒、12 秒、3 分 05 秒、1 小时 03 分 */
export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 100) return "不到 0.1 秒";
  if (ms < 1000) return `${(ms / 1000).toFixed(1)} 秒`;
  const total = Math.floor(ms / 1000);
  if (total < 60) return `${total} 秒`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes} 分 ${pad(total % 60)} 秒`;
  return `${Math.floor(minutes / 60)} 小时 ${pad(minutes % 60)} 分`;
}

export function durationBetween(start: string | null | undefined, end: string | null | undefined, now = Date.now()): string | null {
  const s = parse(start);
  if (!s) return null;
  const e = parse(end);
  return formatDuration((e ? e.getTime() : now) - s.getTime());
}

/** 倒计时：9:59、0:05、1:02:03；已过期为 0:00 */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

/** 1234 → 1.2k，3400000 → 3.4M */
export function formatCount(n: number): string {
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) < 1000) return String(Math.round(n));
  if (Math.abs(n) < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

/** 路径的最后两级，前面用 … 代替；用于列表里节省空间，完整路径放在 title 里。 */
export function shortPath(path: string, keep = 2): string {
  const parts = path.split("/").filter(Boolean);
  if (parts.length <= keep) return path;
  return `…/${parts.slice(-keep).join("/")}`;
}

/** 路径最后一级的名字 */
export function baseName(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts.at(-1) ?? path;
}
