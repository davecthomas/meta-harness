import { expect, test } from "vitest";
import { markPlace } from "./SizeMarks";

test("a change falls where its time is among the chart's buckets, and nowhere outside them", () => {
  const days = ["2026-11-09", "2026-11-10", "2026-11-11"];
  expect(markPlace("2026-11-10T18:00:00Z", days, "day")).toBe(1.75);
  expect(markPlace("2026-11-09T00:00:00Z", days, "day")).toBe(0);
  expect(markPlace("2026-11-12T00:00:00Z", days, "day")).toBeNull();
  expect(markPlace("2026-11-08T23:59:00Z", days, "day")).toBeNull();
  expect(markPlace("2026-11-12T12:00:00Z", ["2026-11-02", "2026-11-09"], "week")).toBeCloseTo(1 + 3.5 / 7);
  expect(markPlace("2026-12-16T12:00:00Z", ["2026-11-01", "2026-12-01"], "month")).toBeCloseTo(1 + 15.5 / 31);
});
