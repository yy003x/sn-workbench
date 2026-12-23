import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowUpIcon, FolderGit2Icon, FolderIcon, HouseIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { ErrorAlert } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { queryKeys, useApi } from "@/lib/api";
import { baseName } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 目录浏览器：只能浏览允许的根目录之内；点进子目录，选中当前目录。 */
export function DirBrowserDialog({
  open,
  onOpenChange,
  initialPath,
  roots,
  onSelect,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  initialPath?: string;
  roots: readonly string[];
  onSelect: (path: string) => void;
}) {
  const api = useApi();
  const [path, setPath] = useState<string>("");
  const [draft, setDraft] = useState("");
  const [hidden, setHidden] = useState(false);

  // 每次打开都从输入框里的路径开始（不在根目录内时服务会报错，用户可以点根目录跳回）
  useEffect(() => {
    if (open) {
      setPath(initialPath?.trim() ?? "");
      setDraft(initialPath?.trim() ?? "");
    }
  }, [open, initialPath]);

  const listing = useQuery({
    queryKey: queryKeys.dirs(path, hidden),
    queryFn: ({ signal }) => api.listDirs({ path: path || undefined, hidden }, { signal }),
    enabled: open,
    placeholderData: keepPreviousData,
    retry: false,
  });
  const data = listing.data;

  useEffect(() => {
    if (data) setDraft(data.path);
  }, [data]);

  const go = (next: string) => setPath(next);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>选择工作区</DialogTitle>
          <DialogDescription>
            只能选择允许的根目录之内的目录。带 <FolderGit2Icon className="inline size-3.5" /> 的是 Git 仓库。
          </DialogDescription>
        </DialogHeader>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="icon-sm"
            aria-label="上一级"
            disabled={!data?.parent}
            onClick={() => data?.parent && go(data.parent)}
          >
            <ArrowUpIcon />
          </Button>
          <Input
            aria-label="目录路径"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                go(draft.trim());
              }
            }}
            className="h-7 font-mono text-xs"
          />
        </div>
        {roots.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            根目录：
            {roots.map((root) => (
              <Button key={root} type="button" variant="outline" size="xs" title={root} onClick={() => go(root)}>
                <HouseIcon data-icon="inline-start" />
                {root}
              </Button>
            ))}
          </div>
        )}
        <div className="h-72 overflow-y-auto rounded-md border" aria-label="子目录">
          {listing.isPending ? (
            <div className="space-y-2 p-2">
              {Array.from({ length: 6 }, (_, i) => (
                <Skeleton key={i} className="h-6" />
              ))}
            </div>
          ) : listing.isError && !data ? (
            <ErrorAlert error={listing.error} title="打不开这个目录" className="m-2 w-auto" />
          ) : data && data.entries.length === 0 ? (
            <p className="p-3 text-sm text-muted-foreground">没有子目录。</p>
          ) : (
            <ul className={cn("p-1", listing.isFetching && "opacity-60")}>
              {data?.entries.map((entry) => (
                <li key={entry.path}>
                  <button
                    type="button"
                    className="flex w-full items-center gap-2 rounded px-2 py-1 text-left text-sm hover:bg-muted"
                    onClick={() => go(entry.path)}
                    title={entry.path}
                  >
                    {entry.is_git ? (
                      <FolderGit2Icon className="size-4 shrink-0 text-amber-600 dark:text-amber-400" aria-label="Git 仓库" />
                    ) : (
                      <FolderIcon className="size-4 shrink-0 text-muted-foreground" />
                    )}
                    <span className="truncate">{entry.name}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        {listing.isError && data && <ErrorAlert error={listing.error} title="打不开这个目录" />}
        <div className="flex items-center gap-2">
          <Checkbox id="dir-hidden" checked={hidden} onCheckedChange={(checked) => setHidden(checked === true)} />
          <Label htmlFor="dir-hidden" className="text-xs font-normal">
            显示隐藏目录
          </Label>
        </div>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            type="button"
            disabled={!data || listing.isError}
            onClick={() => {
              if (!data) return;
              onSelect(data.path);
              onOpenChange(false);
            }}
          >
            选择 {data ? baseName(data.path) : ""}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
