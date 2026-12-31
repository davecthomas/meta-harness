import { expect, test } from "vitest";
import { place } from "./layout";

test("a box sits to the right of what it waits on, and a need reached through another need draws no line of its own", () => {
  const placed = place([
    { id: "scope", needs: [] },
    { id: "parts", needs: ["scope"] },
    { id: "tests", needs: ["scope", "parts"] },
    { id: "types", needs: ["scope"] },
  ]);
  expect(placed.columns).toEqual([["scope"], ["parts", "types"], ["tests"]]);
  expect(placed.edges).toEqual([
    { from: "scope", to: "parts" },
    { from: "parts", to: "tests" },
    { from: "scope", to: "types" },
  ]);
});

test("a need the diagram does not have is left out, and a cycle is drawn once", () => {
  expect(place([{ id: "only", needs: ["missing"] }]).columns).toEqual([["only"]]);
  const cycle = place([{ id: "a", needs: ["b"] }, { id: "b", needs: ["a"] }]);
  expect(cycle.columns.flat().sort()).toEqual(["a", "b"]);
  expect(cycle.edges).toHaveLength(2);
});
