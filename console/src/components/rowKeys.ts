import { useEffect, useRef, useState } from "react";

// The keys a list's rows answer, apart from the command palette (CommandPalette.tsx), which reads every feature's
// commands: a page that lists rows must not load the palette to move through them.

// Whether a dialog is open over the page.
export function dialogOpen(): boolean {
  return document.querySelector('[role="dialog"][aria-modal="true"]') !== null;
}

// Whether the key was typed into a field, where it is text and no shortcut.
function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || (target instanceof HTMLElement && target.isContentEditable);
}

// Whether a key was pressed by itself, with no ⌘, Ctrl or Alt, and outside a field.
export function alone(e: KeyboardEvent): boolean {
  return !typing(e.target) && !e.metaKey && !e.ctrlKey && !e.altKey;
}

// Whether a key is the page's to answer as a shortcut. While a dialog is open, every key is the dialog's.
export function plainKey(e: KeyboardEvent): boolean {
  return alone(e) && !dialogOpen();
}

// j and k move through a list's rows and Enter opens the one picked. Returns the picked row's index.
export function useRowKeys(count: number, open: (index: number) => void): number | null {
  const [at, setAt] = useState<number | null>(null);
  const latest = useRef(open);
  latest.current = open;
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!plainKey(e) || !count) return;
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
