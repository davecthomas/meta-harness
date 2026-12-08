// Created by the meta-harness in run t-66c200a3fff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { answer } from "./world";

// What axe in jsdom cannot see: where things are drawn. Each route is opened in a real browser over the fake
// world, tabbed through, and checked for focus hidden under the header, an open menu or a dialog (WCAG 2.4.11),
// for a skip link that is first in the tab order, and for color contrast and target size in both themes.

// Every route in the route table, with a fixture for each parameter (the list in src/features/*/index.ts).
const ROUTES = [
  "/", "/goals", "/goals/new", "/goals/g-1", "/goals/g-1/plan", "/tasks", "/tasks?show=all", "/tasks/t-1", "/tasks/t-2?tab=checks",
  "/repos", "/repos?tab=activity", "/performance", "/config", "/settings", "/setup", "/help",
  "/sysadmin", "/sysadmin/users", "/sysadmin/pages", "/sysadmin/deploys", "/sysadmin/health", "/sysadmin/logs",
  "/sysadmin/audit", "/sysadmin/cloud", "/sysadmin/costs", "/sysadmin/reviewers", "/github/connected",
];
const THEMES = ["light", "dark"] as const;
const MAX_TABS = 400;

// Answers /v1 from the fake world, and the stream the pages open with nothing in it.
async function serve(page: Page): Promise<void> {
  await page.addInitScript(() => {
    class Quiet { close() {} addEventListener() {} removeEventListener() {} }
    (window as unknown as { EventSource: unknown }).EventSource = Quiet;
  });
  await page.route(/\/(v1|auth)\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const body = request.method() === "GET" ? answer("working", url) : url.pathname === "/auth/stream-ticket" ? { base: "", ticket: null } : undefined;
    await route.fulfill({ status: body === undefined ? 404 : 200, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not stubbed" }) });
  });
}

async function open(page: Page, route: string, theme: (typeof THEMES)[number]): Promise<void> {
  await page.emulateMedia({ colorScheme: theme });
  await serve(page);
  await page.goto(route);
  await page.locator("main").first().waitFor();
  await page.waitForLoadState("networkidle");
}

// What the focused element is under, or "" when nothing covers it. The header, an open menu, a listbox and a
// dialog are what may hide it. The check samples the corners and the center of its box inside the viewport.
async function coveredBy(page: Page): Promise<string> {
  return page.evaluate((): string => {
    const focused = document.activeElement;
    if (!focused || focused === document.body) return "";
    const box = focused.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) return "";
    const left = Math.max(box.left, 0), right = Math.min(box.right, innerWidth);
    const top = Math.max(box.top, 0), bottom = Math.min(box.bottom, innerHeight);
    // Entirely outside the viewport: the browser did not scroll it into view, which is a failure of its own.
    if (right <= left || bottom <= top) return "outside the viewport";
    const COVERS = "header, [role=dialog], [role=menu], [role=listbox], [role=alertdialog], [data-portal], .mantine-Popover-dropdown, .mantine-Modal-content, .mantine-Drawer-content, .mantine-Menu-dropdown";
    const points = [[left + 1, top + 1], [right - 1, top + 1], [left + 1, bottom - 1], [right - 1, bottom - 1], [(left + right) / 2, (top + bottom) / 2]];
    for (const [x, y] of points) {
      const top_ = document.elementFromPoint(x, y);
      if (!top_ || focused.contains(top_) || top_.contains(focused)) continue;
      const cover: Element | null = top_.closest(COVERS);
      if (cover && !cover.contains(focused)) return `${cover.tagName.toLowerCase()}${cover.getAttribute("role") ? `[role=${cover.getAttribute("role")}]` : ""}`;
    }
    return "";
  });
}

const describe = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement;
    return el ? `${el.tagName.toLowerCase()} "${(el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 40)}"` : "nothing";
  });

// Tabs through the whole page once and returns each place focus was hidden.
async function tabThrough(page: Page): Promise<string[]> {
  const hidden: string[] = [];
  const seen = new Set<string>();
  for (let n = 0; n < MAX_TABS; n++) {
    await page.keyboard.press("Tab");
    const id = await page.evaluate(() => {
      const el = document.activeElement;
      if (!el || el === document.body) return "";
      if (!el.hasAttribute("data-e2e")) el.setAttribute("data-e2e", String(Math.random()));
      return el.getAttribute("data-e2e") ?? "";
    });
    // Focus left the page or came back around to where it started.
    if (!id || seen.has(id)) break;
    seen.add(id);
    const under: string = await coveredBy(page);
    if (under) hidden.push(`${await describe(page)} is under ${under}`);
  }
  return hidden;
}

for (const route of ROUTES) {
  test.describe(`the route ${route}`, () => {
    test("has the skip link first in the tab order, and no focused element under the header, a menu or a dialog", async ({ page }) => {
      await open(page, route, "light");
      await page.keyboard.press("Tab");
      const first = await page.evaluate(() => (document.activeElement as HTMLAnchorElement | null)?.getAttribute("href") ?? "");
      expect(first, `the first Tab on ${route} must reach the skip link`).toBe("#main-content");
      expect(await tabThrough(page), `focus is hidden on ${route}`).toEqual([]);
    });

    test("keeps focus in view with the account menu open", async ({ page }) => {
      await open(page, route, "light");
      await page.getByRole("button", { name: "Your account" }).click();
      await page.getByRole("menu").first().waitFor();
      expect(await tabThrough(page), `focus is hidden under the open menu on ${route}`).toEqual([]);
    });

    for (const theme of THEMES) {
      test(`passes color contrast and target size in the ${theme} theme`, async ({ page }) => {
        await open(page, route, theme);
        const result = await new AxeBuilder({ page }).withRules(["color-contrast", "target-size"]).analyze();
        const found = result.violations.flatMap((v) => v.nodes.map((node) => `${v.id}: ${node.target.join(" ")}`));
        expect(found, `${route} in the ${theme} theme`).toEqual([]);
      });
    }
  });
}

test("keeps focus in view inside the command palette dialog", async ({ page }) => {
  await open(page, "/", "light");
  await page.keyboard.press("Control+k");
  await page.getByRole("dialog").first().waitFor();
  // The palette takes focus a moment after it is drawn. A Tab pressed before that goes to the page behind it,
  // which no person can do: they see the palette, then type.
  await page.waitForFunction(() => document.querySelector("[role=dialog]")?.contains(document.activeElement) ?? false);
  expect(await tabThrough(page), "focus is hidden in the command palette").toEqual([]);
});
