/**
 * 按行比较两段文本（Myers 算法），给 ACP 的 diff 内容（path、oldText、newText）生成统一格式的差异。
 */

export interface DiffLine {
  type: "context" | "add" | "del";
  text: string;
  /** 旧文件里的行号（从 1 开始），新增的行为 null */
  oldNo: number | null;
  /** 新文件里的行号（从 1 开始），删除的行为 null */
  newNo: number | null;
}

export interface DiffHunk {
  oldStart: number;
  oldLines: number;
  newStart: number;
  newLines: number;
  lines: DiffLine[];
}

/** 编辑距离超过这个值时不再细算，按「全部删除再全部新增」处理。 */
const MAX_EDIT_DISTANCE = 1000;

export function splitLines(text: string | null | undefined): string[] {
  if (!text) return [];
  const lines = text.split(/\r?\n/);
  if (lines.at(-1) === "") lines.pop();
  return lines;
}

type Op = "=" | "+" | "-";

/** 返回把 a 变成 b 的操作序列；超过 maxD 时返回 null。 */
function myers(a: readonly string[], b: readonly string[], maxD: number): Op[] | null {
  const n = a.length;
  const m = b.length;
  const limit = Math.min(n + m, maxD);
  const offset = limit + 1;
  const v = new Int32Array(2 * limit + 3);
  // trace[d] 是第 d 步之前 v 在 k ∈ [-(d+1), d+1] 上的取值
  const trace: Int32Array[] = [];
  let found = -1;
  outer: for (let d = 0; d <= limit; d++) {
    trace.push(v.slice(offset - d - 1, offset + d + 2));
    for (let k = -d; k <= d; k += 2) {
      let x: number;
      if (k === -d || (k !== d && v[offset + k - 1]! < v[offset + k + 1]!)) x = v[offset + k + 1]!;
      else x = v[offset + k - 1]! + 1;
      let y = x - k;
      while (x < n && y < m && a[x] === b[y]) {
        x++;
        y++;
      }
      v[offset + k] = x;
      if (x >= n && y >= m) {
        found = d;
        break outer;
      }
    }
  }
  if (found < 0) return null;

  const ops: Op[] = [];
  let x = n;
  let y = m;
  for (let d = found; d >= 0; d--) {
    const prev = trace[d]!;
    const at = (k: number) => prev[k + d + 1]!;
    const k = x - y;
    const prevK = k === -d || (k !== d && at(k - 1) < at(k + 1)) ? k + 1 : k - 1;
    const prevX = d === 0 ? 0 : at(prevK);
    const prevY = d === 0 ? 0 : prevX - prevK;
    while (x > prevX && y > prevY) {
      ops.push("=");
      x--;
      y--;
    }
    if (d > 0) {
      if (x === prevX) {
        ops.push("+");
        y--;
      } else {
        ops.push("-");
        x--;
      }
    }
  }
  return ops.reverse();
}

export function diffLines(oldText: string | null | undefined, newText: string | null | undefined): DiffLine[] {
  const a = splitLines(oldText);
  const b = splitLines(newText);
  // 先去掉相同的开头和结尾，算法只处理中间变化的部分
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const midA = a.slice(start, endA);
  const midB = b.slice(start, endB);
  const ops: Op[] = [
    ...Array<Op>(start).fill("="),
    ...(myers(midA, midB, MAX_EDIT_DISTANCE) ?? [...Array<Op>(midA.length).fill("-"), ...Array<Op>(midB.length).fill("+")]),
    ...Array<Op>(a.length - endA).fill("="),
  ];

  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  for (const op of ops) {
    if (op === "=") {
      out.push({ type: "context", text: a[i]!, oldNo: i + 1, newNo: j + 1 });
      i++;
      j++;
    } else if (op === "-") {
      out.push({ type: "del", text: a[i]!, oldNo: i + 1, newNo: null });
      i++;
    } else {
      out.push({ type: "add", text: b[j]!, oldNo: null, newNo: j + 1 });
      j++;
    }
  }
  return out;
}

/** 只保留变化附近 context 行的上下文，切成若干块；上下文重叠或相邻的块合并。 */
export function toHunks(lines: readonly DiffLine[], context = 3): DiffHunk[] {
  const ranges: [number, number][] = [];
  lines.forEach((line, i) => {
    if (line.type === "context") return;
    const start = Math.max(0, i - context);
    const end = Math.min(lines.length, i + context + 1);
    const last = ranges.at(-1);
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else ranges.push([start, end]);
  });
  return ranges.map(([start, end]) =>
    withRanges({ oldStart: 0, oldLines: 0, newStart: 0, newLines: 0, lines: lines.slice(start, end) }),
  );
}

function withRanges(hunk: DiffHunk): DiffHunk {
  const firstOld = hunk.lines.find((l) => l.oldNo !== null)?.oldNo ?? 0;
  const firstNew = hunk.lines.find((l) => l.newNo !== null)?.newNo ?? 0;
  return {
    ...hunk,
    oldStart: firstOld,
    oldLines: hunk.lines.filter((l) => l.type !== "add").length,
    newStart: firstNew,
    newLines: hunk.lines.filter((l) => l.type !== "del").length,
  };
}

export function diffStats(lines: readonly DiffLine[]): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const line of lines) {
    if (line.type === "add") added++;
    else if (line.type === "del") removed++;
  }
  return { added, removed };
}
