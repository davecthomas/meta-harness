// Created by the meta-harness in run t-66c200a3fff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { serve } from "./world";

// What axe in jsdom cannot see: where things are drawn. Each route is opened in a real browser over the fake
// world, tabbed through, and checked for focus hidden under the header, an open menu or a dialog (WCAG 2.4.11),
// for a skip link that is first in the tab order, and for color contrast and target size in both themes. On a
// 360 px phone, with long text, no page is wider than the screen and nothing is cut off at its edge (1.4.10
// Reflow). The world answers every read a route makes, so each check runs over a page with data to draw, never
// over a loader or an error.

// Every route in the route table that draws a page, with a fixture for each parameter (the list in
// src/features/*/index.ts), and each of the goal page's tabs. The rest only send the browser to one of these.
const ROUTES = [
  "/", "/goals", "/goals/new", "/goals/g-1", "/goals/g-1?tab=overview", "/goals/g-1?tab=plan", "/goals/g-1?tab=spend",
  "/goals/g-1?tab=settings", "/goals/g-1/plan", "/goals/g-1/change", "/tasks", "/tasks?show=all", "/tasks/t-1", "/tasks/t-2?tab=checks", "/tasks/t-9",
  "/repos", "/repos?tab=activity", "/chatroom", "/performance", "/config", "/settings", "/setup", "/help",
  "/sysadmin", "/sysadmin/users", "/sysadmin/users?tab=activity", "/sysadmin/pages", "/sysadmin/deploys", "/sysadmin/health", "/sysadmin/logs",
  "/sysadmin/audit", "/sysadmin/cloud", "/sysadmin/costs", "/sysadmin/scale", "/sysadmin/reviewers", "/github/connected",
];
// Views a route shows only once a control on it is picked: the route, and the label of the control to pick.
// The goal's Graph draws each issue with a task as a link, so its tab walk and contrast cover the nodes.
const PICKED = [{ route: "/goals/g-1?tab=work", pick: "Graph" }];
const THEMES = ["light", "dark"] as const;
const MAX_TABS = 400;
// A small phone held upright. A page as wide as this screen shows at full size, with no sideways scroll.
const PHONE = { width: 360, height: 740 };

// Real text is longer than the fake world's. A title is a sentence, a reason names a file or a link, and a repo
// or an email can be long. The phone pass serves the world with such text, so a page that fits only short text
// fails. What a need asks (`asks`) stays as it is: it is a short label from a fixed table, not written text.
const LONG_REPO = "example-organization/a-rather-long-repository-name";
// An email keeps its own name first, so two people stay two: a list of them picks from distinct values.
const LONG_EMAIL = ".a-rather-long-lastname@example-company.example.com";
const LONG_TAIL = "in src/meta_harness/run_service/a_rather_long_module_name.py at https://example.com/a/rather/long/link/1234567890";
function lengthened(value: unknown, key = ""): unknown {
  if (typeof value === "string") {
    if (key === "asks" || /^\d{4}-\d\d-\d\dT/.test(value)) return value;
    if (/^[^\s@]+@[^\s@]+$/.test(value)) return `${value.split("@")[0]}${LONG_EMAIL}`;
    const named = value.replace(/(?<![\w-])o\/r(?![\w-])/g, LONG_REPO);
    return named.includes(" ") ? `${named} ${LONG_TAIL}` : named;
  }
  if (Array.isArray(value)) return value.map((item) => lengthened(item, key));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, lengthened(item, name)]));
  return value;
}

// pick: the label of a control to pick once the page is drawn, for a view no address names. Returns the requests
// the fake world had no answer for. `long` serves the world with long text.
async function open(page: Page, route: string, theme: (typeof THEMES)[number], long = false, pick?: string): Promise<Set<string>> {
  await page.emulateMedia({ colorScheme: theme });
  const { missing } = await serve(page, long ? { shape: (body) => lengthened(body) } : {});
  await page.goto(route);
  await page.locator("main").first().waitFor();
  await page.waitForLoadState("networkidle");
  if (pick) {
    await page.locator("label").filter({ hasText: new RegExp(`^${pick}$`) }).click();
    await expect(page.getByRole("radio", { name: pick })).toBeChecked();
    await page.waitForLoadState("networkidle");
    // The pick leaves the keyboard on its control. The next Tab starts from the top again, as on arrival.
    await page.evaluate(() => {
      document.body.tabIndex = -1;
      document.body.focus();
      document.body.removeAttribute("tabindex");
    });
  }
  return missing;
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

// Where a page gets wider than the screen, or cuts off what it shows at the screen's edge: each element whose box
// or own text runs past the screen's right edge while its parent's box does not, and that no box inside the
// screen holds. A box that scrolls sideways holds anything: a person scrolls to it. A box that clips holds a
// run of text, which ends in "…" by design, but not a whole element, whose end is then lost: a badge cut off by
// the alert around it. Each is named, with how far it reaches, so it can be fixed in its own component. Empty
// when nothing runs past the edge and the page does not scroll sideways.
async function widest(page: Page): Promise<string[]> {
  return page.evaluate((): string[] => {
    const edge = document.documentElement.clientWidth + 0.5;
    const boxRight = (el: Element): number => el.getBoundingClientRect().right;
    // A long word runs out of its element's box, so the element's own text is measured too.
    const reach = (el: Element): number => {
      let right = boxRight(el);
      for (const node of Array.from(el.childNodes)) {
        if (node.nodeType !== Node.TEXT_NODE) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        right = Math.max(right, range.getBoundingClientRect().right);
      }
      return right;
    };
    // A box that ends inside the screen and scrolls holds what is in it. One that clips holds only text.
    const held = (el: Element): boolean => {
      const whole = boxRight(el) > edge;
      for (let box: Element | null = el; box && box !== document.body; box = box.parentElement) {
        const overflow = getComputedStyle(box).overflowX;
        const holds = overflow === "auto" || overflow === "scroll" || (!whole && overflow !== "visible");
        if (holds && boxRight(box) <= edge) return true;
      }
      return false;
    };
    const named = (el: Element): string => {
      const id = el.getAttribute("data-testid") ?? el.id;
      // Mantine's hashed class names say nothing; its named ones (mantine-Badge-root) and ours (mh-) do.
      const classes = typeof el.className === "string" ? el.className.split(/\s+/).filter((c) => /^(mantine-[A-Z]|mh-)/.test(c)) : [];
      const text = (el.textContent ?? "").trim().replace(/\s+/g, " ").slice(0, 50);
      return `${el.tagName.toLowerCase()}${id ? `#${id}` : ""}${classes.map((c) => `.${c}`).join("")} "${text}"`;
    };
    const found = Array.from(document.body.querySelectorAll("*"))
      .filter((el) => reach(el) > edge && !(el.parentElement && el.parentElement !== document.body && boxRight(el.parentElement) > edge) && !held(el))
      .map((el) => ({ right: reach(el), line: `${named(el)} reaches ${Math.round(reach(el))} px` }))
      .sort((a, b) => b.right - a.right)
      .slice(0, 5)
      .map((f) => f.line);
    if (found.length || document.documentElement.scrollWidth <= document.documentElement.clientWidth) return found;
    return ["no element's box or text reaches past the screen, yet the page scrolls sideways"];
  });
}

// Each badge whose label is wider than the label's own box: cut short with "…", or spilling out of the badge.
// A badge shows its whole label (theme.ts), however little room it has.
async function cutBadges(page: Page): Promise<string[]> {
  return page.evaluate((): string[] =>
    Array.from(document.querySelectorAll(".mantine-Badge-label"))
      .filter((label) => label.getClientRects().length > 0 && label.scrollWidth > label.clientWidth + 1)
      .map((label) => `"${(label.textContent ?? "").trim().slice(0, 50)}" needs ${label.scrollWidth} px and has ${label.clientWidth}`),
  );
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

for (const { route, pick } of [...ROUTES.map((route) => ({ route, pick: undefined })), ...PICKED]) {
  test.describe(`the route ${route}${pick ? ` with ${pick} picked` : ""}`, () => {
    test("reads nothing the fake world has no answer for", async ({ page }) => {
      const missing = await open(page, route, "light", false, pick);
      expect([...missing], `${route} asked for these, and drew a loader or an error in their place`).toEqual([]);
    });

    test("has the skip link first in the tab order, and no focused element under the header, a menu or a dialog", async ({ page }) => {
      await open(page, route, "light", false, pick);
      await page.keyboard.press("Tab");
      const first = await page.evaluate(() => (document.activeElement as HTMLAnchorElement | null)?.getAttribute("href") ?? "");
      expect(first, `the first Tab on ${route} must reach the skip link`).toBe("#main-content");
      expect(await tabThrough(page), `focus is hidden on ${route}`).toEqual([]);
    });

    test("keeps focus in view with the account menu open", async ({ page }) => {
      await open(page, route, "light", false, pick);
      await page.getByRole("button", { name: "Your account" }).click();
      await page.getByRole("menu").first().waitFor();
      expect(await tabThrough(page), `focus is hidden under the open menu on ${route}`).toEqual([]);
    });

    test("is no wider than a 360 px phone screen, cuts nothing off at its edge, and shows each badge whole, with long titles, names and links", async ({ page }) => {
      await page.setViewportSize(PHONE);
      await open(page, route, "light", true, pick);
      const { width, screen } = await page.evaluate(() => ({ width: document.documentElement.scrollWidth, screen: document.documentElement.clientWidth }));
      expect(await widest(page), `${route} is ${width} px wide on a ${screen} px screen`).toEqual([]);
      expect(await cutBadges(page), `${route} cuts these badges short`).toEqual([]);
    });

    for (const theme of THEMES) {
      test(`passes color contrast and target size in the ${theme} theme`, async ({ page }) => {
        await open(page, route, theme, false, pick);
        const result = await new AxeBuilder({ page }).withRules(["color-contrast", "target-size"]).analyze();
        const found = result.violations.flatMap((v) => v.nodes.map((node) => `${v.id}: ${node.target.join(" ")}`));
        expect(found, `${route} in the ${theme} theme`).toEqual([]);
      });
    }
  });
}

test("a node on the goal's Graph takes the keyboard, shows its focus ring, and Enter opens its task", async ({ page }) => {
  await open(page, "/goals/g-1?tab=work", "light", false, "Graph");
  const node = page.getByTestId("node-github:o/r#1").getByRole("link");
  const ring = node.locator(".mh-graph-ring");
  await expect(ring).toBeHidden();
  for (let n = 0; n < MAX_TABS && !(await node.evaluate((el) => el === document.activeElement)); n++) await page.keyboard.press("Tab");
  await expect(node).toBeFocused();
  await expect(ring).toBeVisible();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/tasks\/t-1$/);
});

test("keeps focus in view inside the command palette dialog", async ({ page }) => {
  await open(page, "/", "light");
  await page.keyboard.press("Control+k");
  await page.getByRole("dialog").first().waitFor();
  // The palette takes focus a moment after it is drawn. A Tab pressed before that goes to the page behind it,
  // which no person can do: they see the palette, then type.
  await page.waitForFunction(() => document.querySelector("[role=dialog]")?.contains(document.activeElement) ?? false);
  expect(await tabThrough(page), "focus is hidden in the command palette").toEqual([]);
});
