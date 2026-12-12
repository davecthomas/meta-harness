// Created by the meta-harness in run t-0faaac6507d2:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { cleanup } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { configureAxe } from "vitest-axe";
import { ROUTES, VIEWS, at, draw } from "./testWorld";

// Every route and every view, drawn in the real shell in light and in dark, checked by axe-core against WCAG
// 2.0 and 2.1 A and AA and 2.2 AA (docs/technical-design.md, "Accessibility checks and what they leave out").
//
// jsdom has no layout, so axe reports `color-contrast` and `target-size` (2.5.8) as incomplete here, not as
// passes or violations. The browser test in the focus task runs axe for those two rules.

// jsdom gives a frame no window axe can reach, so axe leaves frames out. The one frame the console draws is the
// public page's preview, which shows the sysadmin's own text.
const axe = configureAxe({
  runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] },
  rules: { "target-size": { enabled: true } },
  iframes: false,
});

// axe probes a canvas for icon fonts; jsdom has none and logs an error for each probe.
HTMLCanvasElement.prototype.getContext = () => null;

afterEach(() => {
  document.title = "Muxxy";
  cleanup();
  vi.unstubAllGlobals();
});

describe.each(["light", "dark"] as const)("in %s", (scheme) => {
  test.each([...ROUTES, ...VIEWS])("the route %s has no WCAG A or AA violation", async (route) => {
    await draw("working", at(route), scheme);
    const result = await axe(document.body);
    const found = result.violations.map((v) => `${route} (${scheme}): ${v.id}: ${v.help}: ${v.nodes.map((n) => n.target.join(" ")).join(" | ")}`);
    expect(found).toEqual([]);
  }, 60_000);
});
