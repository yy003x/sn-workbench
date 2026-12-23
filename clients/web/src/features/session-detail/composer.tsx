import { SendHorizontalIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { errorMessage, isApiError } from "@snw/api-client";
import { Button } from "@/components/ui/button";
import { Kbd, KbdGroup } from "@/components/ui/kbd";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";
import { isMac, isSubmitShortcut } from "@/lib/hooks";
import { cn } from "@/lib/utils";

export function SubmitHint() {
  return (
    <KbdGroup className="text-xs text-muted-foreground">
      <Kbd>{isMac ? "⌘" : "Ctrl"}</Kbd>
      <Kbd>↩</Kbd>
    </KbdGroup>
  );
}

function composerError(error: unknown): string {
  if (isApiError(error, "queue_full")) return "排队的轮次太多了，等前面的结束后再发。";
  if (isApiError(error, "session_closed")) return "会话已经关闭。";
  if (isApiError(error, "prompt_too_large")) return "指令太长了。";
  if (isApiError(error, "resume_unsupported")) return "执行器无法续接这个会话，新建一个会话继续。";
  return errorMessage(error);
}

/** 追问输入框：⌘↩ 发送。有轮次在运行时，新的指令会排在后面。 */
export function Composer({
  onSubmit,
  disabled = false,
  disabledReason,
  queued = false,
  value,
  onValueChange,
  actions,
}: {
  onSubmit: (prompt: string) => Promise<unknown>;
  disabled?: boolean;
  disabledReason?: string;
  /** 有轮次在运行：提示新指令会排队 */
  queued?: boolean;
  value: string;
  onValueChange: (value: string) => void;
  actions?: ReactNode;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const canSubmit = !disabled && !submitting && value.trim().length > 0;

  const submit = async () => {
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      await onSubmit(value);
      onValueChange("");
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      aria-label="追问"
    >
      <div
        className={cn(
          "rounded-lg border bg-background shadow-xs transition-shadow focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30",
          disabled && "opacity-60",
        )}
      >
        <Textarea
          value={value}
          onChange={(event) => onValueChange(event.target.value)}
          onKeyDown={(event) => {
            if (isSubmitShortcut(event)) {
              event.preventDefault();
              void submit();
            }
          }}
          disabled={disabled}
          placeholder={disabled ? (disabledReason ?? "不能发送") : queued ? "继续输入，会排在当前轮次之后…" : "追问，或者给出下一步指令…"}
          aria-label="指令"
          rows={3}
          className="max-h-64 min-h-16 resize-none border-0 bg-transparent shadow-none focus-visible:ring-0 dark:bg-transparent"
        />
        <div className="flex items-center gap-2 px-2 pb-2">
          <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <SubmitHint /> 发送
          </span>
          {error !== null && (
            <span role="alert" className="min-w-0 truncate text-xs text-red-700 dark:text-red-300">
              {composerError(error)}
            </span>
          )}
          <div className="ml-auto flex items-center gap-1.5">
            {actions}
            <Button type="submit" size="sm" disabled={!canSubmit}>
              {submitting ? <Spinner data-icon="inline-start" /> : <SendHorizontalIcon data-icon="inline-start" />}
              {queued ? "排队发送" : "发送"}
            </Button>
          </div>
        </div>
      </div>
    </form>
  );
}
