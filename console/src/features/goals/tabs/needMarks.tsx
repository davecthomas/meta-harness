// Created by the meta-harness in run t-a1fab43a53ef:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { useEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { Badge } from "@mantine/core";
import { needsOfGoal, useNeedsYou } from "../../overview/needsYou";
import { NEED_KEY_PARAM, NEED_PARAM, OPEN_NEED, type Need } from "../needActions";
import { GOAL_TABS } from ".";
import { resetCards, showAllCards } from "../boardLimit";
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

// How long a need's card may take to appear after its tab shows and still be scrolled to. The Board draws its cards
// once the goal's issues are read, which can come after the tab on a link from another page.
const CARD_WAIT_MS = 3000;

// What the person does to move on: once they scroll or press a key, a late card leaves the page where it is.
const MOVES = ["wheel", "touchmove", "keydown", "pointerdown"] as const;

// The card or line that shows the need with this key (GoalBoard.tsx marks each with data-need-key). Matched by
// value, so a key needs no escaping.
function cardOf(key: string): HTMLElement | undefined {
  return Array.from(document.querySelectorAll<HTMLElement>("[data-need-key]")).find((el) => el.dataset.needKey === key);
}

// A card is centered, so the page's fixed header never hides its title. A section starts at the top, as it always did.
function showCard(card: HTMLElement): void {
  card.scrollIntoView({ behavior: "smooth", block: "center" });
}

// Scrolls to what the tab holds for a need, once its tab has shown: the need's own card when the tab draws one with
// its key, else the top of the tab's section. A card drawn after a slow read is scrolled to when it appears, within
// CARD_WAIT_MS, unless the person moved first. Returns what stops it, for a page that goes or a newer scroll.
function scrollSoon(tab: GoalTab | undefined, key?: string | null, goalId?: string): () => void {
  if (!tab?.needAt) return () => undefined;
  const section = tab.needAt;
  let watch: MutationObserver | undefined;
  let wait: ReturnType<typeof setTimeout> | undefined;
  const stop = (): void => {
    clearTimeout(shown);
    clearTimeout(wait);
    watch?.disconnect();
    for (const move of MOVES) window.removeEventListener(move, stop);
  };
  const shown = setTimeout(() => {
    const card = key ? cardOf(key) : undefined;
    if (card) return showCard(card);
    document.getElementById(section)?.scrollIntoView({ behavior: "smooth", block: "start" });
    if (!key) return;
    // The card may be past a Board column's limit: show every card, and the watch below scrolls to it.
    if (goalId) showAllCards(goalId);
    watch = new MutationObserver(() => {
      const late = cardOf(key);
      if (!late) return;
      stop();
      showCard(late);
    });
    // A card is drawn, or is marked once the needs are read: either says it is there.
    watch.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ["data-need-key"] });
    wait = setTimeout(stop, CARD_WAIT_MS);
    for (const move of MOVES) window.addEventListener(move, stop, { passive: true });
  }, 50);
  return stop;
}

// For the goal's page: how many of the goal's needs are in each tab, read again with the page's live updates
// (a change to the needs reads the list again, data.ts). It also opens a need where it is: a button on the
// page sends OPEN_NEED, and a link from another page has `?need=<action>&key=<key>`, which is taken off the
// address once the tab is open, as `?do=` is. Either opens at the card of the need with that key, when the tab
// draws one. goTab: shows a tab. arrived: the goal is shown.
export function useTabNeeds(goalId: string, goTab: (id: string) => void, arrived: boolean): Record<string, number> {
  const { items } = useNeedsYou();
  const counts = useMemo(() => tabNeedCounts(needsOfGoal(items, goalId)), [items, goalId]);

  useEffect(() => {
    let scrolling: (() => void) | undefined;
    const open = (event: Event) => {
      const detail = (event as CustomEvent<{ goalId?: string; action?: string; key?: string }>).detail ?? {};
      if (detail.goalId && detail.goalId !== goalId) return;
      const tab = needTab(detail.action);
      if (!tab) return;
      goTab(tab.id);
      scrolling?.();
      scrolling = scrollSoon(tab, detail.key, goalId);
    };
    window.addEventListener(OPEN_NEED, open);
    return () => {
      window.removeEventListener(OPEN_NEED, open);
      scrolling?.();
    };
  }, [goalId, goTab]);

  // Show all lasts until the goal's page is left.
  useEffect(() => () => resetCards(goalId), [goalId]);

  const [search, setSearch] = useSearchParams();
  const setSearchRef = useRef(setSearch);
  setSearchRef.current = setSearch;
  // The scroll outlives the address's change that ends the wait for it, and is stopped only if the page goes.
  const arriving = useRef<(() => void) | undefined>(undefined);
  useEffect(() => () => arriving.current?.(), []);
  const asked = search.get(NEED_PARAM);
  const askedKey = search.get(NEED_KEY_PARAM);
  useEffect(() => {
    if (!asked || !arrived) return;
    const tab = needTab(asked);
    // After this render's tab has mounted.
    const timer = setTimeout(() => {
      setSearchRef.current((now) => {
        const next = new URLSearchParams(now);
        next.delete(NEED_PARAM);
        next.delete(NEED_KEY_PARAM);
        if (tab) next.set("tab", tab.id);
        return next;
      }, { replace: true });
      arriving.current?.();
      arriving.current = scrollSoon(tab, askedKey, goalId);
    }, 300);
    return () => clearTimeout(timer);
  }, [asked, askedKey, arrived]);

  return counts;
}
