// Created by the meta-harness in run t-eca64466f9af:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { expect, test } from "vitest";
import { LOCKED_SENTENCE } from "./locked";

const sources = import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// The files that write the locked sentence out.
function writing(files: Record<string, string>): string[] {
  return Object.entries(files)
    .filter(([file, text]) => !file.endsWith("/locked.tsx") && text.includes(LOCKED_SENTENCE))
    .map(([file]) => file);
}

test("only the constant's file writes the locked sentence", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(20);
  expect(writing(sources)).toEqual([]);
});

test("a second copy of the sentence is caught", () => {
  expect(writing({ "../Other.tsx": `<Text>${LOCKED_SENTENCE}</Text>` })).toEqual(["../Other.tsx"]);
});
