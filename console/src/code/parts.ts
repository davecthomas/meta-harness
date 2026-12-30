import { ANSI, DIFF, FENCE, languageOfPath, MARKDOWN, named } from "./languages";

// A piece of code and its language (languages.ts); "" for one no name says.
export interface Block {
  language: string;
  text: string;
}

// A text in parts, where a part is plain words or lines of a block of code. A block is colored whole, so a string or a
// comment that runs over several lines is right, and `from` and `to` pick the lines shown: a long output shows its
// first lines, and the rest under them. `indent` goes before each line and is not part of the code, and so does the text
// `before` has for the line, such as the file and the number grep writes.
export interface CodePart {
  block: Block;
  from: number;
  to: number;
  indent: string;
  before?: string[];
}
export type Part = string | CodePart;

// Every line of a block, or the lines asked for.
export function codePart(language: string, text: string, from = 0, to = Infinity, indent = ""): CodePart {
  return { block: { language, text }, from, to, indent };
}

// The escape codes a program writes for a terminal: a color, a cursor move, a window title.
// eslint-disable-next-line no-control-regex
const ESCAPES = /\x1B(?:[\]PX^_][^\x07\x1B]*(?:\x07|\x1B\\)|\[[0-?]*[ -/]*[@-~]|[ -/]*[0-OQ-WYZ\\\x60-~])/g;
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

// What goes before one of a block's lines.
export function leadOf(part: CodePart, line: number): string {
  return part.indent + (part.before?.[line] ?? "");
}

// What a part or a list of them reads as, with no colors.
export function textOf(parts: Part[]): string {
  return parts.map((part) => (typeof part === "string" ? part : linesOf(part.block).slice(part.from, part.to).map((line, i) => leadOf(part, part.from + i) + line).join("\n"))).join("");
}

// Parts that each hold whole lines, one under the other.
function under(parts: Part[]): Part[] {
  return parts.flatMap((part, i) => (i ? ["\n", part] : [part]));
}

// The lines asked for, counted over all the blocks, each block still colored whole.
export function linesFrom(blocks: CodePart[], from: number, to: number, indent: string): Part[] {
  let above = 0;
  return under(blocks.flatMap((part) => {
    const lines = linesOf(part.block).length;
    const shown = { ...part, from: Math.max(from - above, 0), to: Math.min(to - above, lines), indent };
    above += lines;
    return shown.from < shown.to ? [shown] : [];
  }));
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

// Where a line that grep, rg or git grep numbered comes from: `a.py:12:` before a match, `a.py-13-` before a line around
// one. A number after the first is a column, which a checker's message has.
const MATCH = /^([^:]+):(\d+):(?!\d+:)/;
const NUMBER = /^(\d+)[:-]/;

interface Place {
  file: string;
  line: number;
  lead: string;
}

// A path can hold what looks like a line's number too (`a-1-b.py-13-`), so the file is one a match names, or else the
// first with a language.
function around(text: string, matched: Set<string>): Place | null {
  const found = [...text.matchAll(/-(\d+)-/g)].filter(({ index }) => index > 0)
    .map(({ index, 0: mark, 1: line }): Place => ({ file: text.slice(0, index), line: Number(line), lead: text.slice(0, index + mark.length) }));
  return found.find(({ file }) => matched.has(file)) ?? found.find(({ file }) => languageOfPath(file)) ?? found[0] ?? null;
}

// An output whose every line says which line of which file it is, as blocks: lines next to each other in a file are one.
// Null for any other output. file: the one a command searched, when its lines hold a number alone. cut: whether the
// output's end is missing, so its last line may be too short to say.
export function numberedLines(lines: string[], file: string, cut: boolean): CodePart[] | null {
  const matched = new Set(lines.map((text) => MATCH.exec(text)?.[1] ?? ""));
  const told = (text: string): Place | null => {
    const [lead, path, line] = MATCH.exec(text) ?? [];
    return lead ? { file: path, line: Number(line), lead } : around(text, matched);
  };
  const alone = (text: string): Place | null => {
    const [lead, line] = NUMBER.exec(text) ?? [];
    return lead ? { file, line: Number(line), lead } : null;
  };
  // The line between two groups says nothing.
  const says = (place: Place | null, i: number) => place || lines[i] === "--" || (cut && i > 0 && i === lines.length - 1);
  const places = (file ? [alone, told] : [told]).map((read) => lines.map(read)).find((found) => found.every(says));
  if (!places?.some((place) => place && languageOfPath(place.file))) return null;
  const blocks: { language: string; lines: string[]; before: string[] }[] = [];
  places.forEach((place, i) => {
    const last = places[i - 1];
    if (!place || last?.file !== place.file || last.line + 1 !== place.line) blocks.push({ language: place ? languageOfPath(place.file) : "", lines: [], before: [] });
    const lead = place?.lead ?? "";
    blocks[blocks.length - 1].before.push(lead);
    blocks[blocks.length - 1].lines.push(lines[i].slice(lead.length));
  });
  return blocks.map((block) => ({ ...codePart(block.language, block.lines.join("\n")), before: block.before }));
}

// A Markdown text: each fenced block in the language its fence names, and the words between as Markdown. Shiki's
// Markdown grammar colors fenced blocks too, but only for some of the names Shiki knows. The two fences of a block taken
// out stay plain: with the words, the closing one would open a block of its own.
export function markdownParts(text: string): Part[] {
  const parts: Part[] = [];
  const lines = text.split("\n");
  let words: string[] = [];
  const said = () => {
    if (words.length) parts.push(codePart(MARKDOWN, words.join("\n")));
    words = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const [, mark, name] = FENCE.exec(lines[i]) ?? [];
    let end = mark ? i + 1 : i;
    while (mark && end < lines.length && !lines[end].trim().startsWith(mark)) end++;
    if (name && end > i + 1) {
      said();
      parts.push(lines[i], codePart(named(name), lines.slice(i + 1, end).join("\n")), ...lines.slice(end, end + 1));
    } else words.push(...lines.slice(i, end + 1));
    i = end;
  }
  said();
  return under(parts);
}
