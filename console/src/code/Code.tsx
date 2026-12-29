import { Fragment, useMemo, useRef, type CSSProperties, type ReactNode, type RefObject } from "react";
import { Code, useComputedColorScheme, type CodeProps } from "@mantine/core";
import { readDiff, type DiffLine } from "./diff";
import { DIFF } from "./languages";
import { codePart, hasHunk, linesOf, type Block, type CodePart, type Part } from "./parts";
import { useTokens, type Theme, type Token, type Tokens } from "./tokens";
import "./code.css";

// Every piece of code the console draws, colored as VS Code colors it. The text shows at once and its colors follow
// (tokens.ts), in the same font on the same lines, so nothing on the page moves. Colors go on as React text in spans,
// never as HTML.

// The background of each kind of line in a diff.
export const TINTS: Record<DiffLine["kind"], string | undefined> = { add: "var(--code-added)", del: "var(--code-removed)", hunk: "var(--code-hunk)", ctx: undefined, words: undefined };

function styleOf([, color, style, background]: Token): CSSProperties | undefined {
  if (!color && !style && !background) return undefined;
  return {
    color: color || undefined,
    background: background || undefined,
    fontStyle: style & 1 ? "italic" : undefined,
    fontWeight: style & 2 ? 700 : undefined,
    textDecoration: [style & 4 && "underline", style & 8 && "line-through"].filter(Boolean).join(" ") || undefined,
  };
}

// One line of code in its colors. The words are the line's own, cut where the colors change.
function Colored({ line, tokens }: { line: string; tokens: Token[] | undefined }) {
  let at = 0;
  const cut = (tokens ?? []).map((token, i) => {
    const words = line.slice(at, (at += token[0]));
    const style = styleOf(token);
    return style ? <span key={i} style={style}>{words}</span> : words;
  });
  return <>{cut}{line.slice(at)}</>;
}

function CodeLines({ part, language, near, theme }: { part: CodePart; language: string; near: RefObject<Element | null>; theme: Theme }) {
  const { block, from, to, indent } = part;
  const tokens = useTokens(near, language ? { language, text: block.text } : null, theme);
  const lines = useMemo(() => linesOf(block).slice(from, to), [block, from, to]);
  if (!tokens) return <>{lines.map((line) => indent + line).join("\n")}</>;
  return (
    <span style={{ color: tokens.color || undefined }}>
      {lines.map((line, i) => <Fragment key={i}>{i ? "\n" : ""}{indent}<Colored line={line} tokens={tokens.lines[from + i]} /></Fragment>)}
    </span>
  );
}

// The lines on one side of a hunk as one block, and which of its lines each of the hunk's is: a removed line is only in
// the file as it was, and an added one only in the file as it is.
function sideOf(lines: readonly Pick<DiffLine, "kind" | "text">[], out: "add" | "del", language: string): { block: Block; at: Map<number, number> } {
  const at = new Map<number, number>();
  const texts: string[] = [];
  lines.forEach(({ kind, text }, i) => {
    if (kind !== "ctx" && kind !== (out === "add" ? "del" : "add")) return;
    at.set(i, texts.length);
    texts.push(text);
  });
  return { block: { language, text: texts.join("\n") }, at };
}

// One hunk of a diff, each line's code in its file's colors. `children` draws a line around its code: its number, its
// marker and its tint. side: the one side shown in a split view.
export function Hunk<L extends Pick<DiffLine, "kind" | "text">>({ lines, language, theme, side = "both", component: Box = "span", children }: {
  lines: readonly L[];
  language: string;
  theme: Theme;
  side?: "old" | "new" | "both";
  component?: "div" | "span";
  children: (line: L, code: ReactNode, i: number) => ReactNode;
}) {
  const near = useRef<HTMLDivElement & HTMLSpanElement>(null);
  const [was, is] = useMemo(() => [sideOf(lines, "add", language), sideOf(lines, "del", language)], [lines, language]);
  const removes = side === "old" || (side === "both" && lines.some((line) => line.kind === "del"));
  const before = useTokens(near, removes ? was.block : null, theme);
  const after = useTokens(near, side === "old" ? null : is.block, theme);
  const code = ({ kind, text }: L, i: number): ReactNode => {
    const old = kind === "del" || (kind === "ctx" && side === "old");
    const tokens: Tokens | null = kind === "hunk" || kind === "words" ? null : old ? before : after;
    if (!tokens) return text;
    return <span style={{ color: tokens.color }}><Colored line={text} tokens={tokens.lines[(old ? was : is).at.get(i)!]} /></span>;
  };
  const skipped = side === "old" ? "add" : side === "new" ? "del" : null;
  return <Box ref={near} style={{ display: "block" }}>{lines.map((line, i) => (line.kind === skipped ? null : children(line, code(line, i), i)))}</Box>;
}

// The lines of a diff as text, each with its marker and its tint. from and to pick the lines shown.
function DiffLines({ lines, from = 0, to = Infinity, indent = "", theme }: { lines: DiffLine[]; from?: number; to?: number; indent?: string; theme: Theme }) {
  const hunks = useMemo(() => {
    const out: { first: number; lines: DiffLine[] }[] = [];
    lines.forEach((line, i) => {
      if (!i || line.hunk !== lines[i - 1].hunk) out.push({ first: i, lines: [] });
      out[out.length - 1].lines.push(line);
    });
    return out;
  }, [lines]);
  return hunks
    .filter((hunk) => hunk.first < to && hunk.first + hunk.lines.length > from)
    .map((hunk) => (
      <Hunk key={hunk.first} lines={hunk.lines} language={hunk.lines.find((line) => line.language)?.language ?? ""} theme={theme}>
        {(line, code, i) => hunk.first + i >= from && hunk.first + i < to && (
          <span key={i} className="code-line" style={{ background: TINTS[line.kind] }}>{indent}{line.mark}{code}{"\n"}</span>
        )}
      </Hunk>
    ));
}

// A text in parts, its code colored while `near`, the element around it, is in view. language: the one of a block no
// name says, such as the output of a call whose file the caller knows.
export function Parts({ parts, near, theme, language = "" }: { parts: Part[]; near: RefObject<Element | null>; theme: Theme; language?: string }) {
  let afterLines = false;
  return parts.map((part, i) => {
    if (typeof part === "string") {
      // A diff's last line ends its own box, so the line break written after it would show as an empty line.
      const text = afterLines ? part.replace(/^\n/, "") : part;
      afterLines = false;
      return text;
    }
    const own = part.block.language || language;
    // A diff with no hunk, such as a few + and - lines a model wrote, names no file to take colors from. Shiki's own
    // diff language colors its lines whole.
    afterLines = own === DIFF && hasHunk(part.block.text);
    return afterLines
      ? <Diff key={i} part={part} theme={theme} />
      : <CodeLines key={i} part={part} language={own} near={near} theme={theme} />;
  });
}

function Diff({ part, theme }: { part: CodePart; theme: Theme }) {
  // The line break that ends a diff starts no line of its own.
  const lines = useMemo(() => readDiff(part.block.text.replace(/\n$/, "")), [part.block.text]);
  return <DiffLines lines={lines} from={part.from} to={part.to} indent={part.indent} theme={theme} />;
}

// The page's theme, for the code on it.
export function usePageTheme(): Theme {
  return useComputedColorScheme("light", { getInitialValueInEffect: false });
}

interface CodeBlockProps extends Omit<CodeProps, "block"> {
  language?: string;
  text?: string;
  // In place of the two, a text only some of which is code.
  parts?: Part[];
  // Puts the text in a <code> element, as Markdown's fenced block has it.
  marked?: boolean;
  "data-testid"?: string;
}

// A block of code on a page, in the page's theme.
export function CodeBlock({ language = "", text = "", parts, marked = false, ...box }: CodeBlockProps) {
  const theme = usePageTheme();
  const near = useRef<HTMLElement>(null);
  const shown = useMemo(() => parts ?? [codePart(language, text)], [parts, language, text]);
  const code = <Parts parts={shown} near={near} theme={theme} />;
  return <Code block {...box} ref={near}>{marked ? <code>{code}</code> : code}</Code>;
}

// A diff on a page whose lines the caller worked out itself.
export function DiffBlock({ lines }: { lines: DiffLine[] }) {
  return <Code block><DiffLines lines={lines} theme={usePageTheme()} /></Code>;
}
