import { useEffect, useRef, useState } from "react";

// The keys a list's rows answer, apart from the command palette (CommandPalette.tsx), which reads every feature's
// commands: a page that lists rows must not load the palette to move through them.

// Whether the key was typed into a field, where it is text and no shortcut.
export function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || (target instanceof HTMLElement && target.isContentEditable);
}

// j and k move through a list's rows and Enter opens the one picked. Returns the picked row's index.
export function useRowKeys(count: number, open: (index: number) => void): number | null {
  const [at, setAt] = useState<number | null>(null);
  const latest = useRef(open);
  latest.current = open;
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (typing(e.target) || e.metaKey || e.ctrlKey || e.altKey || !count) return;
      if (e.key === "j") setAt((i) => (i === null ? 0 : Math.min(count - 1, i + 1)));
      if (e.key === "k") setAt((i) => (i === null ? 0 : Math.max(0, i - 1)));
      if (e.key === "Enter") setAt((i) => {
        if (i !== null) latest.current(i);
        return i;
      });
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [count]);
  return at;
}
