// Created by the meta-harness in run t-bd036949ce9c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

// A test helper: fails when a page draws one fact twice. Each page's test calls it on what it renders.

import { sentences, unmarked } from "./said";

const BREAKS = new Set(["ADDRESS", "ARTICLE", "ASIDE", "BR", "DETAILS", "DIV", "H1", "H2", "H3", "H4", "H5", "H6", "LI", "OL", "P", "SECTION", "SUMMARY", "TABLE", "TD", "TH", "TR", "UL"]);

export interface SaysOnceOptions {
  // Facts that must each appear once across the whole element: a string, or a regular expression for the words
  // that name it (a pull request number, a commit, "merged").
  facts?: (string | RegExp)[];
}

// The element's text, with a line break at each block, so sentences in sibling elements stay apart.
function linesOf(node: Node): string {
  if (node.nodeType === 3) return node.textContent ?? "";
  if (node.nodeType !== 1) return "";
  const inner = Array.from(node.childNodes).map(linesOf).join("");
  return BREAKS.has((node as Element).tagName) ? `\n${inner}\n` : inner;
}

// A sentence with case, punctuation and refs (#12, owner/repo#12, a link's address) left out.
function plain(sentence: string): string {
  return sentence
    .replace(/https?:\/\/\S+/g, " ")
    .replace(/[\w.:-]*[\w./-]*#\d+/g, " ")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function count(text: string, fact: string | RegExp): number {
  if (typeof fact === "string") {
    const needle = fact.toLowerCase();
    return needle ? text.toLowerCase().split(needle).length - 1 : 0;
  }
  const flags = fact.flags.includes("g") ? fact.flags : `${fact.flags}g`;
  return Array.from(text.matchAll(new RegExp(fact.source, flags))).length;
}

// Throws when one sentence appears twice in the element's text, or when any one of `options.facts` matches more
// than once across the whole element.
export function saysOnce(element: Element, options: SaysOnceOptions = {}): void {
  const text = linesOf(element);
  const seen = new Set<string>();
  // Each line's sentences by said.ts' one rule, so "e.g." or a list item's number never cuts one in two, and a
  // sentence compares the same with or without the number that leads its line.
  for (const sentence of text.split(/\n+/).flatMap(sentences)) {
    const key = plain(unmarked(sentence));
    if (!key) continue;
    if (seen.has(key)) throw new Error(`The text says one sentence twice: "${sentence.trim()}"`);
    seen.add(key);
  }
  for (const fact of options.facts ?? []) {
    const times = count(text, fact);
    if (times > 1) throw new Error(`The text states the fact ${String(fact)} ${times} times`);
  }
}
