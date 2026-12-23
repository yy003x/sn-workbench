import { CheckIcon, CopyIcon } from "lucide-react";
import type { ComponentProps } from "react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useCopy } from "@/lib/hooks";

/** 复制按钮：有 label 时显示文字，否则只显示图标（带提示）。 */
export function CopyButton({
  text,
  label,
  tooltip = "复制",
  variant = "ghost",
  size,
  className,
}: {
  text: string | (() => string);
  label?: string;
  tooltip?: string;
  variant?: ComponentProps<typeof Button>["variant"];
  size?: ComponentProps<typeof Button>["size"];
  className?: string;
}) {
  const { copied, copy } = useCopy();
  const onClick = () => void copy(typeof text === "function" ? text() : text);
  const icon = copied ? <CheckIcon data-icon="inline-start" /> : <CopyIcon data-icon="inline-start" />;
  if (label) {
    return (
      <Button type="button" variant={variant} size={size ?? "sm"} className={className} onClick={onClick}>
        {icon}
        {copied ? "已复制" : label}
      </Button>
    );
  }
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant={variant}
          size={size ?? "icon-xs"}
          className={className}
          onClick={onClick}
          aria-label={tooltip}
        >
          {copied ? <CheckIcon /> : <CopyIcon />}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{copied ? "已复制" : tooltip}</TooltipContent>
    </Tooltip>
  );
}
