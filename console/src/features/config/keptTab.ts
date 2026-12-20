// Created by Muxxy in run t-a00110722f47:run-2 on harness:pi-careful/claude:claude-opus-5-5.

// The Configuration tab this browser showed last, so `/config` with no `kind` opens on it again. Kept the way the
// console keeps a person's other choices: in the browser, under its own key. A browser that blocks storage keeps
// nothing, and the page opens on its first tab with no error.
export const KEPT_TAB = "mh:config-tab";

export function keptTab(): string | null {
  try {
    return localStorage.getItem(KEPT_TAB);
  } catch {
    return null;
  }
}

export function keepTab(kind: string): void {
  try {
    localStorage.setItem(KEPT_TAB, kind);
  } catch {
    // The tab holds for this visit only.
  }
}
