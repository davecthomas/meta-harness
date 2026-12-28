// Created by Muxxy in run t-2f80b4e7b193:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { accessOf } from "../../access";
import { FEATURES } from "..";
import type { Feature } from "../types";
import { pagesOf } from "./pages";

const sysadmin = accessOf({ roles: ["admin"] });
const user = accessOf({ areas: { chatroom: "read" } });

const entries = (features: readonly Feature[] = FEATURES, who = sysadmin) => pagesOf(features, who);
const labelled = (label: string) => entries().find((p) => p.label === label);

test("every navigation entry and tab is listed, Agent Chat and the Users tabs among them", () => {
  const labels = entries().map((p) => p.label);
  for (const wanted of ["Agent Chat", "Users: Users", "Users: Invites", "Users: User activity", "Goals", "A goal", "A task", "Goal: Plan", "Repos: ADR", "Task: Changes", "Task: Spend"]) {
    expect(labels).toContain(wanted);
  }
  for (const n of FEATURES.flatMap((f) => f.nav)) expect(labels).toContain(n.label);
});

test("addresses keep the id's place and the tab's query", () => {
  const at = (id: string) => entries().find((p) => p.id === id)?.address;
  expect(at("goal.plan")).toBe("/goals/:goal?tab=plan");
  expect(at("task.changes")).toBe("/tasks/:task?tab=changes");
  expect(at("repos.health")).toBe("/repos");
  expect(at("repos.adr")).toBe("/repos?tab=adr");
  expect(at("users.activity")).toBe("/sysadmin/users?tab=activity");
  expect(labelled("A goal")?.takes).toEqual({ goal: { kind: "goal" } });
  expect(labelled("A task")?.takes).toEqual({ task: { kind: "task" } });
});

test("a sysadmin page is listed for a regular user with may_open false", () => {
  const regular = entries(FEATURES, user);
  expect(regular.find((p) => p.label === "Logs")?.may_open).toBe(false);
  expect(regular.find((p) => p.label === "Users: Invites")?.may_open).toBe(false);
  expect(regular.find((p) => p.label === "Agent Chat")?.may_open).toBe(true);
  expect(regular.find((p) => p.label === "Goals")?.may_open).toBe(true);
  expect(entries().find((p) => p.label === "Logs")?.may_open).toBe(true);
});

test("each entry and tab says what it shows, with three to six phrases", () => {
  for (const p of entries()) {
    expect(p.says.trim(), p.id).not.toBe("");
    expect(p.phrases.length, p.id).toBeGreaterThanOrEqual(3);
    expect(p.phrases.length, p.id).toBeLessThanOrEqual(6);
  }
});

test("no phrase is shared by two pages", () => {
  const seen = new Map<string, string>();
  for (const p of entries()) {
    for (const phrase of p.phrases) {
      const key = phrase.trim().toLowerCase();
      expect(seen.get(key), `"${phrase}" is on ${p.id} and ${seen.get(key)}`).toBeUndefined();
      seen.set(key, p.id);
    }
  }
});

test("no phrase holds an id, a path or a link", () => {
  for (const p of entries()) {
    for (const phrase of p.phrases) {
      expect(phrase, p.id).not.toMatch(/\/|https?:|www\.|\b[gt]-[0-9a-f]{6,}\b/);
    }
  }
});

// The rules above must fail on a bad entry: build one and check it breaks them.
test("the checks catch a missing sentence, two or seven phrases, a shared phrase and an id", () => {
  const bad = (says: string, phrases: string[]): Feature => ({ routes: [], nav: [{ section: "Operate", label: "Bad", says, phrases, to: "/bad", icon: (() => null) as never }] });
  const flawed = (f: Feature) => pagesOf([f], sysadmin)[0];
  expect(flawed(bad("", ["a b", "c d", "e f"])).says).toBe("");
  expect(flawed(bad("Shows it.", ["a", "b"])).phrases).toHaveLength(2);
  expect(flawed(bad("Shows it.", ["a", "b", "c", "d", "e", "f", "g"])).phrases).toHaveLength(7);
  const twice = pagesOf([bad("One.", ["same", "x", "y"]), bad("Two.", ["same", "z", "w"])], sysadmin).flatMap((p) => p.phrases);
  expect(twice.filter((p) => p === "same")).toHaveLength(2);
  expect(flawed(bad("Shows it.", ["open g-0123456789ab", "x/y", "see https://a.b"])).phrases.filter((p) => /\/|\b[gt]-[0-9a-f]{6,}\b/.test(p))).toHaveLength(3);
});
