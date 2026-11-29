import { expect, test } from "vitest";
import { FEATURES } from ".";

// A page an admin's menu entry leads to is an admin's page: anyone else who opens its address is told so,
// rather than shown the page and a refusal (VL-14585). This fails a page whose menu entry is marked for admins
// and whose route is not.
test("every page behind an admin menu entry is marked for admins", () => {
  const adminNav = FEATURES.flatMap((f) => f.nav ?? []).filter((n) => n.admin).map((n) => n.to.split("?")[0]);
  const routes = new Map(FEATURES.flatMap((f) => f.routes).map((r) => [r.path, r]));
  const unguarded = adminNav.filter((to) => routes.has(to) && !routes.get(to)!.admin);
  expect(unguarded).toEqual([]);
});
