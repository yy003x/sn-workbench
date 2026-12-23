/** 审批：选项的选择和审批内容的文字说明（run 和 TUI 共用）。 */
import { permissionToolCall, type Permission, type PermissionOption } from "@snw/api-client";
import { formatCountdown } from "./duration.js";
import { formatClock, jsonPreview } from "./format.js";
import { OPTION_KIND_LABEL, toolKindLabel } from "./labels.js";

export type Verdict = "allow" | "reject";

/**
 * 「允许」选 allow_once，「拒绝」选 reject_once（执行计划 §12）。执行器没给这个选项时，
 * 退而选同一方向的其他选项（例如 allow_always），都没有时返回 undefined。
 */
export function pickOption(options: readonly PermissionOption[], verdict: Verdict): PermissionOption | undefined {
  const exact = options.find((option) => option.kind === `${verdict}_once`);
  return exact ?? options.find((option) => option.kind.startsWith(verdict));
}

/** 选项的显示名：执行器给的名字，没有时用种类的中文名。 */
export function optionLabel(option: PermissionOption): string {
  const kind = OPTION_KIND_LABEL[option.kind] ?? option.kind;
  return option.name && option.name !== kind ? `${option.name}（${kind}）` : kind;
}

/** 审批的标题：工具种类和工具调用的标题，例如「编辑 · Edit /ws/mock.txt」。 */
export function permissionTitle(permission: Pick<Permission, "tool_call">): string {
  const tool = permissionToolCall(permission);
  return `${toolKindLabel(tool.kind)} · ${tool.title || tool.toolCallId || "工具调用"}`;
}

/** 审批涉及的位置和参数，每项一行。 */
export function permissionContext(permission: Pick<Permission, "tool_call">): string[] {
  const tool = permissionToolCall(permission);
  const lines: string[] = [];
  const paths = tool.locations.map((location) => location.path).filter(Boolean);
  if (paths.length > 0) lines.push(`位置：${paths.join("、")}`);
  const input = jsonPreview(tool.rawInput);
  if (input) lines.push(`参数：${input}`);
  return lines;
}

/** 审批的详细说明，每项一行：位置、参数、选项、截止时间。 */
export function permissionDetails(permission: Permission, now: number = Date.now()): string[] {
  const lines = permissionContext(permission);
  if (permission.options.length > 0) {
    lines.push(`选项：${permission.options.map((option) => `${optionLabel(option)} [${option.optionId}]`).join("、")}`);
  } else {
    lines.push("选项：执行器没有给出选项，只能等待超时或取消这一轮");
  }
  const deadline = permission.expires_at ? Date.parse(permission.expires_at) : NaN;
  if (Number.isFinite(deadline)) {
    lines.push(`截止：${formatClock(permission.expires_at)}（还剩 ${formatCountdown(deadline - now)}，超时按拒绝处理）`);
  }
  return lines;
}

/** 已有结果的审批：「已允许（用户）」「已拒绝（策略）」「超时，按拒绝处理」。 */
export function resolutionText(permission: Permission): string {
  const option = permission.options.find((o) => o.optionId === permission.decision_option_id);
  const by = permission.decided_by;
  if (by === "timeout") return "超时，按拒绝处理";
  if (by === "shutdown") return "服务关闭，审批已失效";
  if (!option) return permission.status === "expired" ? "已失效" : "已取消";
  const verb = option.kind.startsWith("allow") ? "已允许" : "已拒绝";
  const who = by === "policy" ? "策略" : by === "user" ? "用户" : "";
  return who ? `${verb}（${who}）` : verb;
}
