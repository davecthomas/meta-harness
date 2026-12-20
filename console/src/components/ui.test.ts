// Created by the meta-harness in run t-72092b79b554:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { renderHook } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { usePageTitle } from "./ui";

afterEach(() => {
  document.title = "Muxxy";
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
