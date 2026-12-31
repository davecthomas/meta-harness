// Created by Muxxy in run t-2f80b4e7b193:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import type { Access, Area } from "../../access";
import { USERS_TABS } from "../admin/usersTabs";
import { GOAL_TABS } from "../goals/tabs";
import { TABS as REPO_TABS } from "../repos/tabs";
import { TASK_TABS } from "../tasks/tabs";
import type { Feature } from "../types";

// One page a conversation may open, as the planner's `pages` frame holds it (planner/talk_catalog.py `pages_sent`).
export interface PageEntry {
  id: string;
  label: string;
  says: string;
  phrases: string[];
  takes: Record<string, { kind: "goal" | "task" }>;
  // The page's real address. `:goal` or `:task` stays where the id goes, and a tab keeps its `?tab=`.
  address: string;
  may_open: boolean;
  // Whether the page has a form that voice can fill in (form.ts), which the conversation waits for once it opens it.
  form?: true;
}

type Areas = Area | readonly Area[] | undefined;

// The same check the navigation makes (App.tsx): a page with no area opens for anyone.
const opens = (access: Access, area: Areas): boolean => !area || access.reads(area);

// A page's tabs, each at the page's address with `?tab=`, and opened only by someone who may open the page and the tab.
function tabsOf(
  page: string,
  label: string,
  address: (id: string) => string,
  tabs: { id: string; label: string; says: string; phrases: string[]; area?: Areas }[],
  takes: PageEntry["takes"],
  access: Access,
  pageArea: Areas,
): PageEntry[] {
  return tabs.map((t) => ({
    id: `${page}.${t.id}`,
    label: `${label}: ${t.label}`,
    says: t.says,
    phrases: t.phrases,
    takes,
    address: address(t.id),
    may_open: opens(access, pageArea) && opens(access, t.area),
  }));
}

// The open page's address as Muxxy is told it: the path, and the open tab when the address names one. The planner reads
// it against the addresses below (planner/talk_page.py), so nothing else of the query goes.
export function addressOf(pathname: string, search: string): string {
  const tab = new URLSearchParams(search).get("tab");
  return tab ? `${pathname}?tab=${encodeURIComponent(tab)}` : pathname;
}

const GOAL = { goal: { kind: "goal" } } as const;
const TASK = { task: { kind: "task" } } as const;

// Every navigation entry, tab, and goal or task page, with whether this person may open it. A page they may not open
// is still listed, so Muxxy can say so.
export function pagesOf(features: readonly Feature[], access: Access): PageEntry[] {
  const found: PageEntry[] = [];
  for (const feature of features) {
    for (const n of feature.nav) {
      found.push({ id: `page:${n.to}`, label: n.label, says: n.says, phrases: n.phrases, takes: {}, address: n.to, may_open: opens(access, n.area) });
    }
    for (const p of feature.pages ?? []) {
      found.push({ id: `page:${p.address}`, label: p.label, says: p.says, phrases: p.phrases, takes: p.takes, address: p.address, may_open: opens(access, p.area), ...(p.form ? { form: true } : {}) });
    }
  }
  const users = features.flatMap((f) => f.routes).find((r) => r.path === "/sysadmin/users")?.area;
  return [
    ...found,
    ...tabsOf("goal", "Goal", (id) => `/goals/:goal?tab=${id}`, GOAL_TABS, GOAL, access, undefined),
    ...tabsOf("repos", "Repos", (id) => (id === "health" ? "/repos" : `/repos?tab=${id}`), REPO_TABS.map((t) => ({ ...t, id: t.value })), {}, access, undefined),
    ...tabsOf("task", "Task", (id) => `/tasks/:task?tab=${id}`, TASK_TABS, TASK, access, undefined),
    ...tabsOf("users", "Users", (id) => `/sysadmin/users?tab=${id}`, USERS_TABS.map((t) => ({ ...t, id: t.value })), {}, access, users),
  ];
}
