// Created by the meta-harness in run t-71dd36beaf38:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { expect, test } from "vitest";
import { BOX_BORDER_WIDTH, BOX_EDGE_WIDTH, boxBackgrounds, boxBorderColors, contrast } from "./boxBorder";

for (const scheme of ["light", "dark"] as const) {
  test(`${scheme}: every box border meets 3:1 against the page and a card`, () => {
    const { ring, ...borders } = boxBorderColors[scheme];
    for (const [name, color] of Object.entries(borders)) {
      for (const bg of boxBackgrounds[scheme]) expect(contrast(color, bg), `${name} on ${bg}`).toBeGreaterThanOrEqual(3);
    }
    // A step going now wears a ring outside its blue border: the border meets 3:1 on that side too.
    expect(contrast(borders.blue, ring)).toBeGreaterThanOrEqual(3);
  });
}

test("a border is at least 2 pixels wide, and the edge that shows a state is no thinner", () => {
  expect(BOX_BORDER_WIDTH).toBeGreaterThan(2);
  expect(BOX_EDGE_WIDTH).toBeGreaterThanOrEqual(BOX_BORDER_WIDTH);
});

test("contrast reads a color as a browser reports it", () => {
  expect(contrast("#000000", "#ffffff")).toBeCloseTo(21);
  expect(contrast("rgb(255, 255, 255)", "#ffffff")).toBe(1);
});
