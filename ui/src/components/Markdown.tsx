import type { ReactNode } from "react";

export function Markdown({ content }: { content: string }) {
  const lines = content.split(/\r?\n/);
  const nodes: ReactNode[] = [];
  let codeLines: string[] = [];
  let inCode = false;

  function flushCode(key: number) {
    if (!codeLines.length) return;
    nodes.push(
      <pre className="md-code" key={`code-${key}`}>
        <code>{codeLines.join("\n")}</code>
      </pre>
    );
    codeLines = [];
  }

  lines.forEach((line, index) => {
    if (line.trimStart().startsWith("```")) {
      if (inCode) flushCode(index);
      inCode = !inCode;
      return;
    }
    if (inCode) {
      codeLines.push(line);
      return;
    }
    if (!line.trim()) {
      nodes.push(<div className="md-space" key={`space-${index}`} />);
      return;
    }
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) {
      const level = heading[1].length;
      if (level === 1) nodes.push(<h2 key={`heading-${index}`}>{inline(heading[2])}</h2>);
      else if (level === 2) nodes.push(<h3 key={`heading-${index}`}>{inline(heading[2])}</h3>);
      else nodes.push(<h4 key={`heading-${index}`}>{inline(heading[2])}</h4>);
      return;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    if (bullet) {
      nodes.push(<div className="md-list-item" key={`bullet-${index}`}><span>•</span><p>{inline(bullet[1])}</p></div>);
      return;
    }
    const numbered = line.match(/^\s*(\d+)\.\s+(.*)$/);
    if (numbered) {
      nodes.push(<div className="md-list-item" key={`number-${index}`}><span>{numbered[1]}.</span><p>{inline(numbered[2])}</p></div>);
      return;
    }
    const quote = line.match(/^>\s?(.*)$/);
    if (quote) {
      nodes.push(<blockquote key={`quote-${index}`}>{inline(quote[1])}</blockquote>);
      return;
    }
    nodes.push(<p key={`paragraph-${index}`}>{inline(line)}</p>);
  });
  flushCode(lines.length);
  return <div className="markdown">{nodes}</div>;
}

function inline(text: string) {
  const nodes: ReactNode[] = [];
  const pattern = /(\[([^\]]+)\]\((https?:\/\/[^)]+)\)|`([^`]+)`|\*\*([^*]+)\*\*)/g;
  let cursor = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > cursor) nodes.push(text.slice(cursor, match.index));
    if (match[2] && match[3]) {
      nodes.push(<a href={match[3]} target="_blank" rel="noreferrer" key={`link-${match.index}`}>{match[2]}</a>);
    } else if (match[4]) {
      nodes.push(<code className="md-inline-code" key={`code-${match.index}`}>{match[4]}</code>);
    } else if (match[5]) {
      nodes.push(<strong key={`strong-${match.index}`}>{match[5]}</strong>);
    }
    cursor = pattern.lastIndex;
  }
  if (cursor < text.length) nodes.push(text.slice(cursor));
  return nodes.length ? nodes : text;
}
