// Created by the meta-harness in run t-66c200a3fff9:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { answer } from "./world";

// What axe in jsdom cannot see: where things are drawn. Each route is opened in a real browser over the fake
// world, tabbed through, and checked for focus hidden under the header, an open menu or a dialog (WCAG 2.4.11),
// for a skip link that is first in the tab order, and for color contrast and target size in both themes. On a
// 360 px phone, with long text, no page is wider than the screen.

// Every route in the route table, with a fixture for each parameter (the list in src/features/*/index.ts).
const ROUTES = [
  "/", "/goals", "/goals/new", "/goals/g-1", "/goals/g-1/plan", "/tasks", "/tasks?show=all", "/tasks/t-1", "/tasks/t-2?tab=checks",
  "/repos", "/repos?tab=activity", "/performance", "/config", "/settings", "/setup", "/help",
  "/sysadmin", "/sysadmin/users", "/sysadmin/pages", "/sysadmin/deploys", "/sysadmin/health", "/sysadmin/logs",
  "/sysadmin/audit", "/sysadmin/cloud", "/sysadmin/costs", "/sysadmin/reviewers", "/github/connected",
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
const LONG_EMAIL = "firstname.a-rather-long-lastname@example-company.example.com";
const LONG_TAIL = "in src/meta_harness/run_service/a_rather_long_module_name.py at https://example.com/a/rather/long/link/1234567890";
function lengthened(value: unknown, key = ""): unknown {
  if (typeof value === "string") {
    if (key === "asks" || /^\d{4}-\d\d-\d\dT/.test(value)) return value;
    if (/^[^\s@]+@[^\s@]+$/.test(value)) return LONG_EMAIL;
    const named = value.replace(/(?<![\w-])o\/r(?![\w-])/g, LONG_REPO);
    return named.includes(" ") ? `${named} ${LONG_TAIL}` : named;
  }
  if (Array.isArray(value)) return value.map((item) => lengthened(item, key));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, lengthened(item, name)]));
  return value;
}

// Answers /v1 from the fake world, and the stream the pages open with nothing in it. `long` serves it with long text.
async function serve(page: Page, long = false): Promise<void> {
  await page.addInitScript(() => {
    class Quiet { close() {} addEventListener() {} removeEventListener() {} }
    (window as unknown as { EventSource: unknown }).EventSource = Quiet;
  });
  await page.route(/\/(v1|auth)\//, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const found = request.method() === "GET" ? answer("working", url) : url.pathname === "/auth/stream-ticket" ? { base: "", ticket: null } : undefined;
    const body = long && request.method() === "GET" ? lengthened(found) : found;
    await route.fulfill({ status: body === undefined ? 404 : 200, contentType: "application/json", body: JSON.stringify(body ?? { detail: "not stubbed" }) });
  });
}

// pick: the label of a control to pick once the page is drawn, for a view no address names.
async function open(page: Page, route: string, theme: (typeof THEMES)[number], long = false, pick?: string): Promise<void> {
  await page.emulateMedia({ colorScheme: theme });
  await serve(page, long);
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

// Where a page gets wider than the screen: each element whose box or own text runs past the screen's right edge
// while its parent's box does not, and that no box inside the screen clips. Each is named, with how far it
// reaches, so it can be fixed in its own component.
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
    // A box that scrolls or clips, and ends inside the screen, keeps what it holds from widening the page.
    const held = (el: Element): boolean => {
      for (let box: Element | null = el; box && box !== document.body; box = box.parentElement) {
        if (getComputedStyle(box).overflowX !== "visible" && boxRight(box) <= edge) return true;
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
    return found.length ? found : ["no element's box or text reaches past the screen, yet the page scrolls sideways"];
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

for (const { route, pick } of [...ROUTES.map((route) => ({ route, pick: undefined })), ...PICKED]) {
  test.describe(`the route ${route}${pick ? ` with ${pick} picked` : ""}`, () => {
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

    test("is no wider than a 360 px phone screen, with long titles, names and links", async ({ page }) => {
      await page.setViewportSize(PHONE);
      await open(page, route, "light", true, pick);
      const { width, screen } = await page.evaluate(() => ({ width: document.documentElement.scrollWidth, screen: document.documentElement.clientWidth }));
      expect(width <= screen ? [] : await widest(page), `${route} is ${width} px wide on a ${screen} px screen`).toEqual([]);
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
