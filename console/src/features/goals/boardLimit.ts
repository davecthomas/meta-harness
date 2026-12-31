// Created by Muxxy in run t-4eba2d2a7bf7:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { useSyncExternalStore } from "react";

// How many cards a Board column shows until the person presses Show all.
export const COLUMN_CARD_LIMIT = 25;

// The goals whose Board shows every card. Kept outside the tab so it holds when the person changes tab, and so a
// link to a card past the limit (tabs/needMarks.tsx) can open them all. It ends when the goal's page is left.
const open = new Set<string>();
const listeners = new Set<() => void>();

function changed(): void {
  listeners.forEach((l) => l());
}

export function showAllCards(goalId: string): void {
  if (open.has(goalId)) return;
  open.add(goalId);
  changed();
}

export function resetCards(goalId: string): void {
  if (open.delete(goalId)) changed();
}

// Whether the goal's Board shows every card.
export function useAllCards(goalId: string): boolean {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => open.has(goalId),
  );
}
