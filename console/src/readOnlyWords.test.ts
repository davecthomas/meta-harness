// Created by Muxxy in run t-8b5ab10ef1e8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";

const files = import.meta.glob(["./**/*.{ts,tsx}", "!./**/*.test.{ts,tsx}", "!./access.ts"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// The words for who can change a page are written once, in access.ts. A page that writes its own drifts from them.
test("no page writes its own words for who can change it", () => {
  const found = Object.entries(files)
    .filter(([, text]) => /Only an admin can change|Only its owner|Only a sysadmin can change|can change this goal/.test(text))
    .map(([path]) => path);
  expect(found).toEqual([]);
});
