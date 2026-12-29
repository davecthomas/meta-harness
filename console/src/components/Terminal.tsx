import { memo, useCallback, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type UIEvent } from "react";
import { Parts } from "../code/Code";
import { languageOfPath } from "../code/languages";
import { filesShown, type Line } from "../terminal";
import { collapsedPrompts, setPromptCollapsed } from "./promptFold";

const DETAIL = { margin: "2px 0 6px 16px", whiteSpace: "pre-wrap", font: "inherit" } as const;

// One line, drawn again only when it changes itself: a long run holds thousands, and each new one would otherwise draw
// every colored line before it again. file: the one its output shows.
const TerminalLine = memo(function TerminalLine({ line, file, open, onToggle }: { line: Line; file: string; open: boolean; onToggle: (event: MouseEvent<HTMLElement>, line: Line, open: boolean) => void }) {
  const near = useRef<HTMLDivElement & HTMLElement>(null);
  const nearDetail = useRef<HTMLPreElement>(null);
  const language = languageOfPath(file);
  const text = line.parts ? <Parts parts={line.parts} near={near} theme="dark" language={language} /> : line.text;
  if (line.detail === undefined) return <div ref={near} className={`t-${line.kind}`}>{text}</div>;
  // A line with more to it, such as a run's prompt, shows its full text until it is collapsed.
  return (
    <details className={`t-${line.kind}`} open={open}>
      <summary ref={near} style={{ cursor: "pointer" }} onClick={(event) => onToggle(event, line, open)}>{text}</summary>
      <pre ref={nearDetail} style={DETAIL}>{line.detailParts ? <Parts parts={line.detailParts} near={nearDetail} theme="dark" language={language} /> : line.detail}</pre>
    </details>
  );
});

// A terminal window: dark in both themes, scrolled to the newest line unless the reader scrolled up.
export function Terminal(props: { lines: Line[]; className?: string; onScrollTop?: () => void }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const pinned = useRef(true);
  const previousHeight = useRef(0);
  const previousFirst = useRef<number | null>(null);
  const [collapsed, setCollapsed] = useState<Set<number>>(collapsedPrompts);
  // Folded lines the reader opened, such as a long output: they start closed.
  const [opened, setOpened] = useState<Set<number>>(() => new Set());
  const files = useMemo(() => filesShown(props.lines), [props.lines]);
  const isOpen = (line: Line) => (line.folded ? opened.has(line.position) : !collapsed.has(line.position));

  // The open state is the terminal's, not the browser's, so a collapsed prompt stays collapsed.
  const toggle = useCallback((event: MouseEvent<HTMLElement>, line: Line, open: boolean) => {
    event.preventDefault();
    if (line.folded) setOpened((held) => new Set(open ? [...held].filter((n) => n !== line.position) : [...held, line.position]));
    else setCollapsed(setPromptCollapsed(line.position, open));
  }, []);

  useLayoutEffect(() => {
    const node = ref.current;
    if (!node) return;
    const first = props.lines[0]?.position ?? null;
    if (previousFirst.current !== null && first !== null && first < previousFirst.current) {
      // Older lines were added above: keep the reader's place.
      node.scrollTop += node.scrollHeight - previousHeight.current;
    } else if (pinned.current) {
      node.scrollTop = node.scrollHeight;
    }
    previousHeight.current = node.scrollHeight;
    previousFirst.current = first;
  }, [props.lines]);

  function onScroll(event: UIEvent<HTMLDivElement>) {
    const node = event.currentTarget;
    pinned.current = node.scrollTop + node.clientHeight >= node.scrollHeight - 8;
    if (node.scrollTop < 24 && props.onScrollTop) props.onScrollTop();
  }

  return (
    <div ref={ref} className={`terminal ${props.className ?? ""}`} onScroll={onScroll} role="log" aria-live="off">
      {props.lines.map((line) => (
        <TerminalLine key={line.position + line.kind} line={line} file={files.get(line.position) ?? ""} open={line.detail !== undefined && isOpen(line)} onToggle={toggle} />
      ))}
    </div>
  );
}
