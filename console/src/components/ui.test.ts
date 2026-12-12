// Created by the meta-harness in run t-72092b79b554:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { renderHook } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { usePageTitle, when } from "./ui";

afterEach(() => {
  document.title = "Muxxy";
});

test("when shows the date, the time and a time zone name", () => {
  const out = when("2026-12-03T20:56:00Z");
  expect(out).toMatch(/2026/);
  expect(out).toMatch(/\d{1,2}:\d{2}/);
  expect(out).toMatch(/[A-Z]{2,5}|GMT[+-]\d+|UTC$/);
});

const proc = (globalThis as unknown as {
  process: { env: Record<string, string | undefined> };
}).process;

test("when ends in EST or EDT in America/New_York", () => {
  const old = proc.env.TZ;
  proc.env.TZ = "America/New_York";
  try {
    expect(when("2026-12-03T20:56:00Z")).toMatch(/Dec 3, 2026.*3:56\sPM EST$/);
    expect(when("2026-07-03T20:56:00Z")).toMatch(/EDT$/);
  } finally {
    if (old === undefined) delete proc.env.TZ;
    else proc.env.TZ = old;
  }
});

// A goal or task page that is still loading, or whose read failed, has no name yet. The tab still says what the
// page is, where it once kept the title of the page before.
test.each([
  ["Goal", "Goal \u00b7 Muxxy"],
  ["Task", "Task \u00b7 Muxxy"],
] as const)("a %s page with no name yet sets its kind as the title", (kind, title) => {
  document.title = "Repos \u00b7 Muxxy";
  renderHook(() => usePageTitle(null, kind));
  expect(document.title).toBe(title);
});

test("a goal page's title is its name, then its kind", () => {
  renderHook(() => usePageTitle("Faster builds", "Goal"));
  expect(document.title).toBe("Faster builds \u00b7 Goal \u00b7 Muxxy");
});

test("with neither a name nor a kind, the title stays as it was", () => {
  document.title = "Repos \u00b7 Muxxy";
  renderHook(() => usePageTitle(""));
  expect(document.title).toBe("Repos \u00b7 Muxxy");
});
