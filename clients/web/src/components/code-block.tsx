import { cn } from "@/lib/utils";
import { CopyButton } from "./copy-button";

/** JSON 值格式化成缩进的文本；字符串原样返回。 */
export function formatValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === undefined) return "";
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

/** 等宽文本块：工具调用的参数和输出、stderr、curl 命令等。 */
export function CodeBlock({
  children,
  label,
  className,
  maxHeight = "20rem",
  copy = true,
  tone = "default",
}: {
  children: string;
  label?: string;
  className?: string;
  maxHeight?: string;
  copy?: boolean;
  tone?: "default" | "error";
}) {
  return (
    <div
      className={cn(
        "group/code relative min-w-0 rounded-md border bg-muted/40",
        tone === "error" && "border-destructive/30 bg-destructive/5",
        className,
      )}
    >
      {label && (
        <div className="flex h-7 items-center justify-between border-b px-2.5 text-xs text-muted-foreground">
          <span>{label}</span>
          {copy && <CopyButton text={children} />}
        </div>
      )}
      <pre
        className="overflow-auto px-2.5 py-2 font-mono text-xs leading-relaxed whitespace-pre-wrap break-all"
        style={{ maxHeight }}
      >
        {children}
      </pre>
      {!label && copy && (
        <div className="absolute top-1 right-1 opacity-0 transition-opacity group-hover/code:opacity-100">
          <CopyButton text={children} />
        </div>
      )}
    </div>
  );
}
