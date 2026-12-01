// Created by the meta-harness in run t-a1fab43a53ef:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { Badge } from "@mantine/core";
import { useNeedsYou } from "../../overview/needsYou";
import { NEED_PARAM, OPEN_NEED, type Need } from "../needActions";
import { GOAL_TABS } from ".";
import type { GoalTab } from "./types";

// What on a goal's page needs the operator, tab by tab. The list is the planner's one list (GET /v1/needs, kept
// in needsYou.ts), so a tab's mark says what the Overview's Needs you and the inbox say about the goal. Each tab
// in the registry names the needs that belong to it by their action.

// The tab a need belongs to, by its action; none for a need no tab holds.
export function needTab(action: string | null | undefined, tabs: GoalTab[] = GOAL_TABS): GoalTab | undefined {
  if (!action) return undefined;
  return tabs.find((t) => (t.needs as string[] | undefined)?.includes(action));
}

// How many of these needs belong to each tab, by the tab's id. A tab none belongs to is not in it.
export function tabNeedCounts(needs: Pick<Need, "action">[], tabs: GoalTab[] = GOAL_TABS): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const need of needs) {
    const tab = needTab(need.action, tabs);
    if (tab) counts[tab.id] = (counts[tab.id] ?? 0) + 1;
  }
  return counts;
}

// The words a mark is read as.
export function markName(count: number): string {
  return `${count} ${count === 1 ? "needs" : "need"} you`;
}

// The mark beside a tab's name: how many of the goal's needs are in it. Nothing when none is.
export function NeedMark({ count }: { count: number | undefined }) {
  if (!count) return null;
  const name = markName(count);
  return (
    <Badge size="sm" circle color="red" aria-label={name} title={name} data-testid="tab-need-mark">
      {count}
    </Badge>
  );
}

// Scrolls to what the tab holds for a need, once its tab has shown.
function scrollSoon(tab: GoalTab | undefined): ReturnType<typeof setTimeout> | undefined {
  if (!tab?.needAt) return undefined;
  const id = tab.needAt;
  return setTimeout(() => document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
}

// For the goal's page: how many of the goal's needs are in each tab, read again with the page's live updates
// (a change to the goal reads the list again, goalSync.ts). It also opens a need where it is: a button on the
// page sends OPEN_NEED, and a link from another page has `?need=<action>`, which is taken off the address once
// the tab is open, as `?do=` is. goTab: shows a tab. arrived: the goal is shown.
export function useTabNeeds(goalId: string, goTab: (id: string) => void, arrived: boolean): Record<string, number> {
  const { items } = useNeedsYou();
  const counts = useMemo(() => tabNeedCounts((items ?? []).filter((i) => i.need.goal_id === goalId).map((i) => i.need)), [items, goalId]);

  useEffect(() => {
    let scrolling: ReturnType<typeof setTimeout> | undefined;
    const open = (event: Event) => {
      const detail = (event as CustomEvent<{ goalId?: string; action?: string }>).detail ?? {};
      if (detail.goalId && detail.goalId !== goalId) return;
      const tab = needTab(detail.action);
      if (!tab) return;
      goTab(tab.id);
      clearTimeout(scrolling);
      scrolling = scrollSoon(tab);
    };
    window.addEventListener(OPEN_NEED, open);
    return () => {
      window.removeEventListener(OPEN_NEED, open);
      clearTimeout(scrolling);
    };
  }, [goalId, goTab]);

  const [search, setSearch] = useSearchParams();
  const setSearchRef = useRef(setSearch);
  setSearchRef.current = setSearch;
  // The scroll outlives the address's change that ends the wait for it, and is cleared only if the page goes.
  const arriving = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(arriving.current), []);
  const asked = search.get(NEED_PARAM);
  useEffect(() => {
    if (!asked || !arrived) return;
    const tab = needTab(asked);
    // After this render's tab has mounted.
    const timer = setTimeout(() => {
      setSearchRef.current((now) => {
        const next = new URLSearchParams(now);
        next.delete(NEED_PARAM);
        if (tab) next.set("tab", tab.id);
        return next;
      }, { replace: true });
      clearTimeout(arriving.current);
      arriving.current = scrollSoon(tab);
    }, 300);
    return () => clearTimeout(timer);
  }, [asked, arrived]);

  return counts;
}
