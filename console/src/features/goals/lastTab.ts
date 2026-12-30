import { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";
import { useChosenOnce } from "./chosenOnce";

// The tab each goal was left on, so a link to a goal with no `?tab=`, as in the left list, opens it there again. Kept
// in this browser, as the console keeps a person's other choices. A tab the goal's status opened is not kept: a goal
// left while it was planned would open on Plan for good.
export const KEPT_TABS = "mh:goal-tabs";
// The goals kept, newest last, so the stored list stays small.
const KEEP = 200;

function read(): [string, string][] {
  try {
    const held = JSON.parse(window.localStorage.getItem(KEPT_TABS) ?? "[]");
    return Array.isArray(held) ? held.filter((x): x is [string, string] => Array.isArray(x) && typeof x[0] === "string" && typeof x[1] === "string") : [];
  } catch {
    return [];
  }
}

function lastTab(goalId: string): string | undefined {
  return read().find(([id]) => id === goalId)?.[1];
}

function keepTab(goalId: string, tab: string): void {
  try {
    window.localStorage.setItem(KEPT_TABS, JSON.stringify([...read().filter(([id]) => id !== goalId), [goalId, tab]].slice(-KEEP)));
  } catch {
    // Storage full or blocked: the goal opens on the tab its status names.
  }
}

// The tab a goal opens on when its address names none: the one it was left on, else the one its status names, chosen
// once per goal. picked: the tab the address names, which is the one kept. byStatus: undefined until the goal arrives.
// has: whether the page shows this tab. Each entry in the browser's history keeps the tab it opened on, so Back to an
// address with no tab does not show the one picked after it.
export function useOpeningTab(goalId: string, picked: string | null, byStatus: string | undefined, has: (tab: string) => boolean): string | undefined {
  const { key } = useLocation();
  const opened = useRef(new Map<string, string>());
  const [first] = useChosenOnce(goalId, byStatus);
  const arrived = byStatus !== undefined;
  useEffect(() => {
    if (arrived && picked) keepTab(goalId, picked);
  }, [goalId, picked, arrived]);
  if (!picked && first !== undefined && !opened.current.has(key)) {
    const last = lastTab(goalId);
    opened.current.set(key, last && has(last) ? last : first);
  }
  return opened.current.get(key) ?? first;
}
