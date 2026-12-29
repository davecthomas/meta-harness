import { ANSI, DIFF, FENCE, named } from "./languages";

// A piece of code and its language (languages.ts); "" for one no name says.
export interface Block {
  language: string;
  text: string;
}

// A text in parts, where a part is plain words or lines of a block of code. A block is colored whole, so a string or a
// comment that runs over several lines is right, and `from` and `to` pick the lines shown: a long output shows its
// first lines, and the rest under them. `indent` goes before each line and is not part of the code.
export interface CodePart {
  block: Block;
  from: number;
  to: number;
  indent: string;
}
export type Part = string | CodePart;

// Every line of a block, or the lines asked for.
export function codePart(language: string, text: string, from = 0, to = Infinity, indent = ""): CodePart {
  return { block: { language, text }, from, to, indent };
}

// The escape codes a program writes for a terminal: a color, a cursor move, a window title.
// eslint-disable-next-line no-control-regex
const ESCAPES = /\x1B(?:[\]PX^_][^\x07\x1B]*(?:\x07|\x1B\\)|\[[0-?]*[ -/]*[@-~]|[ -/]*[0-OQ-WYZ\\`-~])/g;
// The one that sets a color or a weight.
// eslint-disable-next-line no-control-regex
const COLORS = /\x1B\[[\d;:]*m/;

export function withoutEscapes(text: string): string {
  return text.includes("\x1B") ? text.replace(ESCAPES, "") : text;
}

// A block's lines as they read. An escape code is never shown: it names a color.
export function linesOf(block: Block): string[] {
  return (block.language === ANSI ? withoutEscapes(block.text) : block.text).split("\n");
}

// What a part or a list of them reads as, with no colors.
export function textOf(parts: Part[]): string {
  return parts.map((part) => (typeof part === "string" ? part : linesOf(part.block).slice(part.from, part.to).map((line) => part.indent + line).join("\n"))).join("");
}

// Whether a diff has a hunk, so its lines can be read (diff.ts).
export function hasHunk(text: string): boolean {
  return /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/m.test(text);
}

// The language of a command's output, from what the output says of itself: escape codes, or a diff's own headers. ""
// for any other, which only the file it came from can name.
export function languageOfOutput(text: string): string {
  if (COLORS.test(text)) return ANSI;
  return /^\+\+\+ \S/m.test(text) && hasHunk(text) ? DIFF : "";
}

// Markdown's fenced code blocks as code, by the name on each fence. The fences and every other line stay as written.
export function fencedParts(text: string): Part[] {
  const parts: Part[] = [];
  const lines = text.split("\n");
  let words: string[] = [];
  for (let i = 0; i < lines.length; i++) {
    words.push(lines[i]);
    const [, mark, name] = FENCE.exec(lines[i]) ?? [];
    if (!mark) continue;
    let end = i + 1;
    while (end < lines.length && !lines[end].trim().startsWith(mark)) end++;
    if (name && end > i + 1) {
      parts.push(words.join("\n") + "\n", codePart(named(name), lines.slice(i + 1, end).join("\n")));
      words = end < lines.length ? ["", lines[end]] : [];
    } else words.push(...lines.slice(i + 1, end + 1));
    i = end;
  }
  if (words.length) parts.push(words.join("\n"));
  return parts;
}
