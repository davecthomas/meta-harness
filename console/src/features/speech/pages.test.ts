// Created by Muxxy in run t-2f80b4e7b193:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { accessOf } from "../../access";
import { FEATURES } from "..";
import type { Feature } from "../types";
import { addressOf, pagesOf } from "./pages";

const sysadmin = accessOf({ roles: ["admin"] });
const user = accessOf({ areas: { own_goal: "change" } });

const entries = (features: readonly Feature[] = FEATURES, who = sysadmin) => pagesOf(features, who);
const labelled = (label: string) => entries().find((p) => p.label === label);

test("every navigation entry and tab is listed, the Users tabs among them", () => {
  const labels = entries().map((p) => p.label);
  for (const wanted of ["Users: Users", "Users: Invites", "Users: User activity", "Goals", "New goal", "A goal", "A task", "Goal: Plan", "Repos: Activity", "Task: Changes", "Task: Spend"]) {
    expect(labels).toContain(wanted);
  }
  for (const n of FEATURES.flatMap((f) => f.nav)) expect(labels).toContain(n.label);
});

test("addresses keep the id's place and the tab's query", () => {
  const at = (id: string) => entries().find((p) => p.id === id)?.address;
  expect(at("goal.plan")).toBe("/goals/:goal?tab=plan");
  expect(at("task.changes")).toBe("/tasks/:task?tab=changes");
  expect(at("repos.health")).toBe("/repos");
  expect(at("repos.activity")).toBe("/repos?tab=activity");
  expect(at("users.activity")).toBe("/sysadmin/users?tab=activity");
  expect(labelled("New goal")).toMatchObject({ address: "/goals/new", takes: {}, may_open: true });
  expect(labelled("A goal")?.takes).toEqual({ goal: { kind: "goal" } });
  expect(labelled("A task")?.takes).toEqual({ task: { kind: "task" } });
});

// The planner reads these addresses both ways (src/meta_harness/planner/talk_page.py): it fills in the ids to open a page,
// and finds them in the address of the page that is open. It knows a path whose holes are `:goal` and `:task`, each a whole
// step of the path that `takes` names, with at most `?tab=` after it.
const readable = ({ address, takes }: Page): boolean => {
  const shape = /^((?:\/(?:[\w.-]+|:goal|:task))+|\/)(\?tab=[\w.-]+)?$/.exec(address);
  const holes = [...address.matchAll(/:(\w+)/g)].map((hole) => hole[1]);
  return shape !== null && holes.sort().join() === Object.keys(takes).sort().join();
};

test("every page's address is in the shape the planner reads", () => {
  expect(entries().filter((p) => !readable(p)).map((p) => p.address)).toEqual([]);
  const at = (address: string, takes: Page["takes"] = {}) => readable({ id: "p", label: "P", says: "Shows it.", phrases: [], takes, address, may_open: true });
  expect(at("/tasks/:task?tab=spend", { task: { kind: "task" } })).toBe(true);
  for (const bad of ["tasks", "/tasks/:taskId", "/tasks/:task", "/tasks?status=open", "/tasks?tab=a&b=c", "/tasks#top"]) expect(at(bad), bad).toBe(false);
});

test("the open page's address keeps its tab and nothing else of the query", () => {
  expect(addressOf("/tasks/t-1", "")).toBe("/tasks/t-1");
  expect(addressOf("/tasks/t-1", "?run=2&tab=checks")).toBe("/tasks/t-1?tab=checks");
  expect(addressOf("/goals/new", "?spec=docs%2Fa.md")).toBe("/goals/new");
});

test("a sysadmin page is listed for a regular user with may_open false", () => {
  const regular = entries(FEATURES, user);
  expect(regular.find((p) => p.label === "Logs")?.may_open).toBe(false);
  expect(regular.find((p) => p.label === "Users: Invites")?.may_open).toBe(false);
  expect(regular.find((p) => p.label === "Goals")?.may_open).toBe(true);
  expect(entries().find((p) => p.label === "Logs")?.may_open).toBe(true);
});

type Page = ReturnType<typeof pagesOf>[number];

const IDLIKE = /\/|https?:|www\.|\b[gt]-[0-9a-f]{6,}\b/;

/** The rules every page must keep, as one list of the problems found. */
const problemsOf = (pages: Page[]): string[] => {
  const found: string[] = [];
  const seen = new Map<string, string>();
  for (const p of pages) {
    if (p.says.trim() === "") found.push(`${p.id}: no says`);
    if (p.phrases.length < 3 || p.phrases.length > 6) found.push(`${p.id}: ${p.phrases.length} phrases`);
    for (const phrase of p.phrases) {
      const key = phrase.trim().toLowerCase();
      if (seen.has(key)) found.push(`${p.id}: "${phrase}" is also on ${seen.get(key)}`);
      seen.set(key, p.id);
      if (IDLIKE.test(phrase)) found.push(`${p.id}: "${phrase}" holds an id, path or link`);
    }
  }
  return found;
};

test("each entry and tab says what it shows, with three to six phrases that no other page shares", () => {
  expect(problemsOf(entries())).toEqual([]);
});

// The rules above must fail on a bad entry: build one and check the same rules report it.
test("the checks catch a missing sentence, two or seven phrases, a shared phrase and an id", () => {
  const bad = (label: string, says: string, phrases: string[]): Feature => ({ routes: [], nav: [{ section: "Operate", label, says, phrases, to: `/${label}`, icon: (() => null) as never }] });
  const problems = (...f: Feature[]) => problemsOf(pagesOf(f, sysadmin));
  expect(problems(bad("a", "Shows it.", ["x1", "x2", "x3"]))).toEqual([]);
  expect(problems(bad("a", "", ["x1", "x2", "x3"]))).toHaveLength(1);
  expect(problems(bad("a", "Shows it.", ["x1", "x2"]))).toHaveLength(1);
  expect(problems(bad("a", "Shows it.", ["x1", "x2", "x3", "x4", "x5", "x6", "x7"]))).toHaveLength(1);
  expect(problems(bad("a", "One.", ["same", "x2", "x3"]), bad("b", "Two.", ["same", "y2", "y3"]))).toHaveLength(1);
  expect(problems(bad("a", "Shows it.", ["open g-0123456789ab", "x/y", "see https://a.b"]))).toHaveLength(3);
});
