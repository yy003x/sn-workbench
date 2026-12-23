/** 界面上的中文名称，和网页保持一致。 */
import type { Tier } from "@snw/api-client";

export const TIER_LABEL: Record<Tier, string> = {
  "read-only": "只读",
  "workspace-write": "工作区可写",
  ask: "逐项审批",
  "full-access": "完全访问",
};

export const TIER_DESCRIPTION: Record<Tier, string> = {
  "read-only": "只能读取和搜索，修改文件、执行命令、联网都会被拒绝",
  "workspace-write": "可以修改工作区内的文件；执行命令、联网和工作区外的修改会被拒绝",
  ask: "修改工作区内的文件、执行命令、联网前先问你；工作区外的修改一律拒绝",
  "full-access": "不做任何限制：执行器可以修改任何文件、执行任何命令、访问网络",
};

export function tierLabel(tier: string): string {
  return TIER_LABEL[tier as Tier] ?? tier;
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

export const TOOL_STATUS_LABEL: Record<string, string> = {
  pending: "等待",
  in_progress: "进行中",
  completed: "完成",
  failed: "失败",
};

export function sessionStatusLabel(status: string | null | undefined): string {
  return status ? (SESSION_STATUS_LABEL[status] ?? status) : "—";
}

export function turnStatusLabel(status: string | null | undefined): string {
  return status ? (TURN_STATUS_LABEL[status] ?? status) : "—";
}

export function toolKindLabel(kind: string | null | undefined): string {
  return kind ? (TOOL_KIND_LABEL[kind] ?? kind) : TOOL_KIND_LABEL.other!;
}
