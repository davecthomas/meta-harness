import { expect, test } from "vitest";
import { parallelLabel } from "./parallel";

test("a goal's Parallel tasks reads as its own limit, or none", () => {
  expect(parallelLabel(2)).toBe("2, set for this goal");
  expect(parallelLabel(null)).toBe("No limit");
  expect(parallelLabel(undefined)).toBe("No limit");
});
