import { expect, test } from "vitest";
import { FEATURES } from ".";

// A page a menu entry leads to reads the area the entry names: anyone who does not read it is not offered the entry,
// and opening its address tells them so rather than showing the page and a refusal (VL-14585). This fails a page
// whose menu entry names an area and whose route names another, or none.
test("every page behind a menu entry with an area names the same area", () => {
  const routes = new Map(FEATURES.flatMap((f) => f.routes).map((r) => [r.path, r]));
  const unguarded = FEATURES.flatMap((f) => f.nav ?? [])
    .filter((n) => n.area && routes.has(n.to.split("?")[0]) && routes.get(n.to.split("?")[0])!.area !== n.area)
    .map((n) => n.to);
  expect(unguarded).toEqual([]);
});
