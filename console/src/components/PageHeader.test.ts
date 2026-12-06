// Created by the meta-harness in run t-e6f6784bf39c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";

const files = import.meta.glob(["../**/*.tsx", "!../**/*.test.tsx"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

test("no page passes a description to PageHeader", () => {
  const found = Object.entries(files)
    .filter(([, text]) => [...text.matchAll(/<PageHeader\b(?:[^\n]*\/>|\s*\n[\s\S]*?\n\s*\/>)/g)].some((m) => /\bdescription\s*=/.test(m[0])))
    .map(([path]) => path);
  expect(found).toEqual([]);
});

test("PageHeader takes no description prop", () => {
  expect(files["./ui.tsx"]).not.toMatch(/function PageHeader\([^)]*description/);
});
