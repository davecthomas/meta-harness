// Created by Muxxy in run t-f6d260f898be:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useRef, useState } from "react";

// A value chosen once for a key (a goal), from the first value offered for it, until the person picks another.
// It is chosen again when the key changes, since the page does not mount again between goals. `first` is undefined
// until the key's own data has arrived. Returns the chosen value and the function that picks one.
export function useChosenOnce<T>(key: string, first: T | undefined): [T | undefined, (value: T) => void] {
  const held = useRef<{ key: string; value: T } | null>(null);
  const [, redraw] = useState(0);
  if (held.current?.key !== key) held.current = null;
  if (!held.current && first !== undefined) held.current = { key, value: first };
  const pick = (value: T) => {
    held.current = { key, value };
    redraw((n) => n + 1);
  };
  return [held.current?.value, pick];
}
