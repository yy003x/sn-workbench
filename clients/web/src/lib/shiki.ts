/**
 * Streamdown 的代码高亮插件（Shiki）。只打包常用的语言，第一次遇到时按需加载；
 * 用 JavaScript 正则引擎，不需要 WebAssembly。
 */
import type { LanguageRegistration } from "shiki/core";
import { createHighlighterCore, type HighlighterCore } from "shiki/core";
import { createJavaScriptRegexEngine } from "shiki/engine/javascript";
import type { CodeHighlighterPlugin, HighlightResult } from "streamdown/core";

type Loader = () => Promise<{ default: LanguageRegistration[] }>;

const LANGUAGES: Record<string, Loader> = {
  bash: () => import("shiki/langs/shellscript.mjs"),
  c: () => import("shiki/langs/c.mjs"),
  cpp: () => import("shiki/langs/cpp.mjs"),
  csharp: () => import("shiki/langs/csharp.mjs"),
  css: () => import("shiki/langs/css.mjs"),
  diff: () => import("shiki/langs/diff.mjs"),
  docker: () => import("shiki/langs/docker.mjs"),
  go: () => import("shiki/langs/go.mjs"),
  graphql: () => import("shiki/langs/graphql.mjs"),
  html: () => import("shiki/langs/html.mjs"),
  ini: () => import("shiki/langs/ini.mjs"),
  java: () => import("shiki/langs/java.mjs"),
  javascript: () => import("shiki/langs/javascript.mjs"),
  json: () => import("shiki/langs/json.mjs"),
  jsonc: () => import("shiki/langs/jsonc.mjs"),
  jsx: () => import("shiki/langs/jsx.mjs"),
  kotlin: () => import("shiki/langs/kotlin.mjs"),
  lua: () => import("shiki/langs/lua.mjs"),
  make: () => import("shiki/langs/make.mjs"),
  markdown: () => import("shiki/langs/markdown.mjs"),
  php: () => import("shiki/langs/php.mjs"),
  python: () => import("shiki/langs/python.mjs"),
  ruby: () => import("shiki/langs/ruby.mjs"),
  rust: () => import("shiki/langs/rust.mjs"),
  scss: () => import("shiki/langs/scss.mjs"),
  sql: () => import("shiki/langs/sql.mjs"),
  swift: () => import("shiki/langs/swift.mjs"),
  toml: () => import("shiki/langs/toml.mjs"),
  tsx: () => import("shiki/langs/tsx.mjs"),
  typescript: () => import("shiki/langs/typescript.mjs"),
  xml: () => import("shiki/langs/xml.mjs"),
  yaml: () => import("shiki/langs/yaml.mjs"),
};

const ALIASES: Record<string, string> = {
  sh: "bash",
  shell: "bash",
  shellscript: "bash",
  zsh: "bash",
  console: "bash",
  "c++": "cpp",
  cs: "csharp",
  "c#": "csharp",
  dockerfile: "docker",
  golang: "go",
  gql: "graphql",
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  kt: "kotlin",
  makefile: "make",
  md: "markdown",
  patch: "diff",
  py: "python",
  rb: "ruby",
  rs: "rust",
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  yml: "yaml",
  svg: "xml",
  conf: "ini",
};

const THEMES = ["github-light", "github-dark"] as const;
/** shiki 里 shellscript 的 id；其余语言的 id 与上面的键相同。 */
const SHIKI_ID: Record<string, string> = { bash: "shellscript" };
const CACHE_LIMIT = 300;

function canonical(language: string): string | null {
  const name = language.trim().toLowerCase();
  const id = ALIASES[name] ?? name;
  return id in LANGUAGES ? id : null;
}

let highlighter: Promise<HighlighterCore> | null = null;
const loaded = new Map<string, Promise<void>>();
const cache = new Map<string, HighlightResult>();

function getHighlighter(): Promise<HighlighterCore> {
  highlighter ??= createHighlighterCore({
    themes: [import("shiki/themes/github-light.mjs"), import("shiki/themes/github-dark.mjs")],
    langs: [],
    engine: createJavaScriptRegexEngine({ forgiving: true }),
  });
  return highlighter;
}

function loadLanguage(core: HighlighterCore, id: string): Promise<void> {
  let pending = loaded.get(id);
  if (!pending) {
    pending = LANGUAGES[id]!().then((module) => core.loadLanguage(module.default));
    pending.catch(() => loaded.delete(id));
    loaded.set(id, pending);
  }
  return pending;
}

function remember(key: string, result: HighlightResult) {
  cache.delete(key);
  cache.set(key, result);
  if (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value!);
}

function tokenize(core: HighlighterCore, id: string, code: string): HighlightResult {
  const result = core.codeToTokens(code, {
    lang: SHIKI_ID[id] ?? id,
    themes: { light: THEMES[0], dark: THEMES[1] },
  });
  return { tokens: result.tokens, bg: result.bg, fg: result.fg, rootStyle: result.rootStyle };
}

export const codeHighlighter: CodeHighlighterPlugin = {
  name: "shiki",
  type: "code-highlighter",
  supportsLanguage: (language) => canonical(language) !== null,
  getSupportedLanguages: () => [...Object.keys(LANGUAGES), ...Object.keys(ALIASES)],
  getThemes: () => [THEMES[0], THEMES[1]],
  highlight({ code, language, isIncomplete }, callback) {
    const id = canonical(language);
    if (!id) return null;
    const key = `${id}\n${code}`;
    const cached = cache.get(key);
    if (cached) return cached;
    getHighlighter()
      .then(async (core) => {
        await loadLanguage(core, id);
        const result = tokenize(core, id, code);
        // 还在流式输出的代码块马上会被新内容替换，不缓存
        if (!isIncomplete) remember(key, result);
        callback?.(result);
      })
      .catch(() => {
        // 高亮失败时保持纯文本
      });
    return null;
  },
};
