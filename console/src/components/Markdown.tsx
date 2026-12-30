// Created by the meta-harness in run t-7b74e6fbc8b5:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { ReactNode } from "react";
import { Anchor, Code, List, Text, Title } from "@mantine/core";
import { CodeBlock } from "../code/Code";
import { FENCE, named } from "../code/languages";
import { TicketText } from "./TicketText";

// Markdown as React elements. Text goes in as text nodes, never as raw HTML, so model-written input cannot inject markup.

// An underscore marks bold or italics only at the edges of a word, so snake_case names, __init__.py and
// self.__dict__ show as written. A word runs from one space to the next. Before the opening mark may stand only
// opening brackets and quotes; after the closing mark, only closing brackets, quotes and punctuation. An asterisk
// marks italics inside a word too.
const WORD_START = /(?<=(?:^|\s)[([{"']*)/.source;
const WORD_END = /(?=[)\]}"'.,;:!?]*(?:\s|$))/.source;

const INLINE = new RegExp([
  /(`+)([^`]+?)\1/.source,
  /\*\*([^*]+?)\*\*/.source,
  `${WORD_START}__([^_]+?)__${WORD_END}`,
  /\*([^*\s][^*]*?)\*/.source,
  `${WORD_START}_([^_\s][^_]*?)_${WORD_END}`,
  /\[([^\]]+)\]\(([^)\s]+)\)/.source,
].join("|"), "g");

function safeHref(href: string): string | null {
  return /^(https?:|mailto:)/i.test(href) ? href : null;
}

function inline(text: string, links: boolean): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let key = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) out.push(<TicketText key={`t${key}`} links={links}>{text.slice(last, m.index)}</TicketText>);
    const k = key++;
    if (m[2] !== undefined) out.push(<Code key={k}>{m[2]}</Code>);
    else if (m[3] !== undefined || m[4] !== undefined) out.push(<strong key={k}>{inline(m[3] ?? m[4], links)}</strong>);
    else if (m[5] !== undefined || m[6] !== undefined) out.push(<em key={k}>{inline(m[5] ?? m[6], links)}</em>);
    else {
      const href = safeHref(m[8]);
      out.push(href
        ? <Anchor key={k} href={href} target="_blank" rel="noopener noreferrer">{inline(m[7], false)}</Anchor>
        : m[0]);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(<TicketText key="end" links={links}>{text.slice(last)}</TicketText>);
  return out;
}

const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBER = /^\s*\d+[.)]\s+(.*)$/;
const HEADING = /^(#{1,6})\s+(.*?)\s*#*\s*$/;

function blocks(source: string, size: "xs" | "sm", links: boolean): ReactNode[] {
  const lines = source.replace(/\r\n?/g, "\n").split("\n");
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const key = out.length;
    const fence = FENCE.exec(line);
    if (fence) {
      const body: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) body.push(lines[i++]);
      i++;
      out.push(<CodeBlock key={key} marked style={{ overflowX: "auto", whiteSpace: "pre", maxWidth: "100%" }} language={named(fence[2])} text={body.join("\n")} />);
    } else if (!line.trim()) {
      i++;
    } else if (HEADING.test(line)) {
      const [, hashes, title] = HEADING.exec(line)!;
      out.push(<Title key={key} order={Math.min(hashes.length + 2, 6) as 3 | 4 | 5 | 6} size="sm">{inline(title, links)}</Title>);
      i++;
    } else if (BULLET.test(line) || NUMBER.test(line)) {
      const ordered = !BULLET.test(line);
      const re = ordered ? NUMBER : BULLET;
      const items: ReactNode[] = [];
      while (i < lines.length && re.test(lines[i])) {
        items.push(<List.Item key={items.length}>{inline(re.exec(lines[i])![1], links)}</List.Item>);
        i++;
      }
      out.push(<List key={key} type={ordered ? "ordered" : "unordered"} size={size} withPadding>{items}</List>);
    } else {
      const para: string[] = [];
      while (i < lines.length && lines[i].trim() && !FENCE.test(lines[i]) && !HEADING.test(lines[i])
        && !BULLET.test(lines[i]) && !NUMBER.test(lines[i])) para.push(lines[i++]);
      out.push(<Text key={key} size={size}>{inline(para.join("\n"), links)}</Text>);
    }
  }
  return out;
}

// links={false}: a ticket stays text, for Markdown drawn inside a control. Inside one it is also read from the page.
export function Markdown({ children, size = "sm", links = true }: { children: string; size?: "xs" | "sm"; links?: boolean }) {
  return <div data-testid="markdown" style={{ minWidth: 0, maxWidth: "100%", display: "flex", flexDirection: "column", gap: 6 }}>{blocks(children, size, links)}</div>;
}
