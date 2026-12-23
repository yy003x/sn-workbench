import type { ConfigOption } from "@snw/api-client";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { DEFAULT_OPTION, valueName } from "@/lib/agents";
import { cn } from "@/lib/utils";

/**
 * 模型或推理强度的选择框，可选值来自执行器的探测结果。value 为 null 表示用执行器的默认值。
 * 执行器没有这个配置项（或还没探测）时禁用，只显示「默认」。
 */
export function ConfigOptionSelect({
  id,
  label,
  option,
  value,
  onChange,
  disabled = false,
  allowDefault = true,
  className,
}: {
  id?: string;
  label: string;
  option: ConfigOption | undefined;
  value: string | null;
  onChange: (value: string | null) => void;
  disabled?: boolean;
  /** 是否提供「默认」这一项（会话已经指定过值时，服务端不能再改回默认） */
  allowDefault?: boolean;
  className?: string;
}) {
  const defaultName = valueName(option, option?.current_value);
  const unavailable = !option;
  return (
    <Select
      value={value ?? DEFAULT_OPTION}
      onValueChange={(next) => onChange(next === DEFAULT_OPTION ? null : next)}
      disabled={disabled || unavailable}
    >
      <SelectTrigger id={id} aria-label={label} size="sm" className={cn("min-w-36", className)}>
        <SelectValue placeholder="默认" />
      </SelectTrigger>
      <SelectContent>
        {(allowDefault || value === null) && (
          <SelectItem value={DEFAULT_OPTION} data-value="">
            {defaultName ? `默认（${defaultName}）` : "默认"}
          </SelectItem>
        )}
        {option?.options.map((item) => (
          <SelectItem
            key={item.value}
            value={item.value}
            data-value={item.value}
            title={[item.value, item.description].filter(Boolean).join("：")}
          >
            {item.name}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
