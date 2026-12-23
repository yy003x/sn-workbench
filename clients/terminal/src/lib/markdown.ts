/**
 * 用 marked-terminal 把 Markdown 渲染成终端文本。
 *
 * marked-terminal 自己只在 process.stdout 支持颜色时才上色；run 的过程写在 stderr 上，
 * 所以这里把各个样式函数显式传进去，是否上色由调用方按目标流决定。
 */
import { Marked } from "marked";
import { markedTerminal, type TerminalRendererOptions } from "marked-terminal";
import { styleFn } from "./style.js";

export interface MarkdownOptions {
  /** 是否使用颜色和粗体等样式。 */
  color: boolean;
  /** 水平线等元素的宽度，默认 80。 */
  width?: number;
}

const renderers = new Map<string, Marked>();

function renderer(options: MarkdownOptions): Marked {
  const width = Math.max(20, Math.min(options.width ?? 80, 200));
  const key = `${options.color ? 1 : 0}:${width}`;
  let marked = renderers.get(key);
  if (!marked) {
    const s = (format: Parameters<typeof styleFn>[1]) => styleFn(options.color, format);
    const terminalOptions: TerminalRendererOptions = {
      code: s("yellow"),
      blockquote: s(["gray", "italic"]),
      html: s("gray"),
      heading: s(["green", "bold"]),
      firstHeading: s(["magenta", "bold"]),
      hr: (text) => text,
      listitem: (text) => text,
      table: (text) => text,
      paragraph: (text) => text,
      strong: s("bold"),
      em: s("italic"),
      codespan: s("yellow"),
      del: s(["dim", "strikethrough"]),
      link: s("blue"),
      href: s(["blue", "underline"]),
      width,
      reflowText: false,
      emoji: false,
      hyperlinks: false,
      images: false,
      tab: 2,
    };
    marked = new Marked(markedTerminal(terminalOptions));
    renderers.set(key, marked);
  }
  return marked;
}

/** 渲染一段完整的 Markdown，去掉末尾多余的空行，以一个换行结束（空文本返回空字符串）。 */
export function renderMarkdown(text: string, options: MarkdownOptions): string {
  if (!text.trim()) return "";
  let out: string;
  try {
    out = renderer(options).parse(text, { async: false }) as string;
  } catch {
    out = text;
  }
  return `${out.replace(/\s+$/, "")}\n`;
}

/**
 * 找出可以安全渲染的前缀长度：最后一个不在代码块里的空行之后。
 * 流式输出时按段落渲染，代码块没写完之前不渲染。
 */
export function safeMarkdownCut(text: string): number {
  let cut = 0;
  let fence: string | null = null;
  let lineStart = 0;
  for (;;) {
    const newline = text.indexOf("\n", lineStart);
    if (newline === -1) break; // 最后一行还没写完
    const line = text.slice(lineStart, newline);
    const trimmed = line.trimStart();
    const marker = /^(`{3,}|~{3,})/.exec(trimmed)?.[1];
    if (marker !== undefined) {
      if (fence === null) fence = marker;
      else if (marker[0] === fence[0] && marker.length >= fence.length && trimmed.slice(marker.length).trim() === "") {
        fence = null;
      }
    }
    if (fence === null && line.trim() === "") cut = newline + 1;
    lineStart = newline + 1;
  }
  return cut;
}

/** 流式写出 Markdown：攒够一个完整的段落就渲染并写出，flush 时写出剩下的部分。 */
export class MarkdownStream {
  private buffer = "";

  constructor(
    private readonly write: (text: string) => void,
    private readonly options: MarkdownOptions,
  ) {}

  /** 还有没写出的内容。 */
  get pending(): boolean {
    return this.buffer.trim() !== "";
  }

  push(text: string): void {
    this.buffer += text;
    const cut = safeMarkdownCut(this.buffer);
    if (cut === 0) return;
    const ready = this.buffer.slice(0, cut);
    this.buffer = this.buffer.slice(cut);
    const rendered = renderMarkdown(ready, this.options);
    if (rendered) this.write(`${rendered}\n`);
  }

  /** 写出剩下的内容；last 为 true 时结尾只留一个换行。 */
  flush(last = false): void {
    const rest = this.buffer;
    this.buffer = "";
    const rendered = renderMarkdown(rest, this.options);
    if (rendered) this.write(last ? rendered : `${rendered}\n`);
  }
}
