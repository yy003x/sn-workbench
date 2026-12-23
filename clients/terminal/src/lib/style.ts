/** 终端文字样式。不用颜色时原样返回，所以纯文本输出里不会出现 ANSI 转义序列。 */
import { styleText } from "node:util";

type Format = Parameters<typeof styleText>[0];

export type StyleFn = (text: string) => string;

export interface Styles {
  readonly color: boolean;
  bold: StyleFn;
  dim: StyleFn;
  italic: StyleFn;
  red: StyleFn;
  green: StyleFn;
  yellow: StyleFn;
  blue: StyleFn;
  cyan: StyleFn;
  magenta: StyleFn;
  gray: StyleFn;
}

/** 生成一个样式函数；多行文本逐行加样式，换行符本身不带转义序列。 */
export function styleFn(color: boolean, format: Format): StyleFn {
  if (!color) return (text) => text;
  return (text) =>
    text
      .split(/(\r?\n)/)
      .map((part, i) => (i % 2 === 1 || part === "" ? part : styleText(format, part, { validateStream: false })))
      .join("");
}

export function makeStyles(color: boolean): Styles {
  return {
    color,
    bold: styleFn(color, "bold"),
    dim: styleFn(color, "dim"),
    italic: styleFn(color, "italic"),
    red: styleFn(color, "red"),
    green: styleFn(color, "green"),
    yellow: styleFn(color, "yellow"),
    blue: styleFn(color, "blue"),
    cyan: styleFn(color, "cyan"),
    magenta: styleFn(color, "magenta"),
    gray: styleFn(color, "gray"),
  };
}
