// Created by the meta-harness in run t-72092b79b554:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { when } from "./ui";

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
