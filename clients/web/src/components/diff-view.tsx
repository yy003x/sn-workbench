import { FileDiffIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { diffLines, diffStats, toHunks, type DiffLine } from "@/lib/diff";
import { cn } from "@/lib/utils";

/** 超过这么多行时先折叠，点击后全部显示。 */
const COLLAPSED_LINES = 400;

function Row({ line }: { line: DiffLine }) {
  return (
    <tr
      className={cn(
        line.type === "add" && "bg-emerald-500/10",
        line.type === "del" && "bg-red-500/10",
      )}
    >
      <td className="w-10 border-r px-1.5 text-right text-muted-foreground/70 select-none">{line.oldNo ?? ""}</td>
      <td className="w-10 border-r px-1.5 text-right text-muted-foreground/70 select-none">{line.newNo ?? ""}</td>
      <td
        className={cn(
          "w-4 pl-1.5 select-none",
          line.type === "add" && "text-emerald-700 dark:text-emerald-400",
          line.type === "del" && "text-red-700 dark:text-red-400",
        )}
      >
        {line.type === "add" ? "+" : line.type === "del" ? "-" : " "}
      </td>
      <td className="pr-3 whitespace-pre-wrap break-all">{line.text}</td>
    </tr>
  );
}

/** ACP diff 内容：oldText 为 null 表示新建文件。 */
export function DiffView({ path, oldText, newText }: { path: string; oldText: string | null; newText: string }) {
  const lines = useMemo(() => diffLines(oldText, newText), [oldText, newText]);
  const hunks = useMemo(() => toHunks(lines), [lines]);
  const stats = useMemo(() => diffStats(lines), [lines]);
  const total = hunks.reduce((n, h) => n + h.lines.length, 0);
  const [expanded, setExpanded] = useState(false);
  let budget = expanded ? Infinity : COLLAPSED_LINES;

  return (
    <div className="min-w-0 overflow-hidden rounded-md border" data-testid="diff-view">
      <div className="flex h-8 items-center gap-2 border-b bg-muted/40 px-2.5 text-xs">
        <FileDiffIcon className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="min-w-0 truncate font-mono" title={path}>
          {path}
        </span>
        {oldText === null && <span className="text-muted-foreground">（新文件）</span>}
        <span className="ml-auto shrink-0 font-mono">
          <span className="text-emerald-700 dark:text-emerald-400">+{stats.added}</span>{" "}
          <span className="text-red-700 dark:text-red-400">-{stats.removed}</span>
        </span>
      </div>
      {hunks.length === 0 ? (
        <div className="px-3 py-2 text-xs text-muted-foreground">内容没有变化</div>
      ) : (
        <div className="max-h-[32rem] overflow-auto">
          <table className="w-full border-collapse font-mono text-xs leading-5">
            {hunks.map((hunk, index) => {
              if (budget <= 0) return null;
              const shown = hunk.lines.slice(0, budget);
              budget -= shown.length;
              return (
                <tbody key={index}>
                  <tr className="bg-sky-500/5 text-muted-foreground">
                    <td colSpan={4} className="px-2 py-0.5 select-none">
                      @@ -{hunk.oldStart},{hunk.oldLines} +{hunk.newStart},{hunk.newLines} @@
                    </td>
                  </tr>
                  {shown.map((line, i) => (
                    <Row key={i} line={line} />
                  ))}
                </tbody>
              );
            })}
          </table>
        </div>
      )}
      {!expanded && total > COLLAPSED_LINES && (
        <div className="border-t px-2 py-1">
          <Button variant="ghost" size="xs" onClick={() => setExpanded(true)}>
            显示全部 {total} 行
          </Button>
        </div>
      )}
    </div>
  );
}
