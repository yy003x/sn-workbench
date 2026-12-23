/** 审批弹窗：a 允许（allow_once），d 拒绝（reject_once），1–9 选择具体选项（执行计划 §12）。 */
import { Box, Text } from "ink";
import type { Permission } from "@snw/api-client";
import { formatCountdown } from "../lib/duration.js";
import { optionLabel, permissionContext, permissionTitle } from "../lib/permissions.js";
import { useNow } from "./hooks.js";

export interface ApprovalBoxProps {
  permission: Permission;
  /** 第几个待审批项（从 1 开始）和总数。 */
  position: number;
  total: number;
  /** 正在提交决定。 */
  submitting: boolean;
  /** 正在输入追问：审批的按键暂时不起作用。 */
  inputActive: boolean;
}

export function ApprovalBox({ permission, position, total, submitting, inputActive }: ApprovalBoxProps) {
  const deadline = permission.expires_at ? Date.parse(permission.expires_at) : NaN;
  const now = useNow(1000, Number.isFinite(deadline));
  const remaining = deadline - now;
  return (
    <Box flexDirection="column" borderStyle="round" borderColor="yellow" paddingX={1} flexShrink={0}>
      <Text>
        <Text color="yellow" bold>{`⚠ 需要审批${total > 1 ? `（${position}/${total}）` : ""}：`}</Text>
        <Text bold>{permissionTitle(permission)}</Text>
        {Number.isFinite(deadline) && (
          <Text color={remaining < 60_000 ? "red" : "yellow"}>
            {remaining > 0 ? `  剩余 ${formatCountdown(remaining)}` : "  已超时，服务会按拒绝处理"}
          </Text>
        )}
      </Text>
      {permissionContext(permission).map((line) => (
        <Text key={line} dimColor wrap="truncate-end">
          {line}
        </Text>
      ))}
      <Box flexWrap="wrap" columnGap={2}>
        {permission.options.map((option, i) => (
          <Text key={option.optionId}>
            <Text color="cyan">{i < 9 ? `${i + 1}` : " "}</Text>
            <Text color={option.kind.startsWith("allow") ? "green" : "red"}>{` ${optionLabel(option)}`}</Text>
          </Text>
        ))}
        {permission.options.length === 0 && <Text dimColor>执行器没有给出选项，只能等待超时或取消这一轮</Text>}
      </Box>
      <Text dimColor>
        {submitting
          ? "正在提交…"
          : inputActive
            ? "正在输入追问：按 Esc 结束输入后再审批"
            : "a 允许（仅本次） · d 拒绝（仅本次） · 1-9 选择上面的选项"}
      </Text>
    </Box>
  );
}
