import { expect, test, type Locator, type Page } from "@playwright/test";
import { answer, serve } from "./world";

// Server text inside a line of the page's own words opens its text as written from a small button after its words
// (components/Said.tsx). Where its words are cut, the button stays in view, the keyboard reaches it with its focus
// ring showing, and its popover fits the screen (docs/technical-design.md, "Console rules", Text; WCAG 2.4.11 Focus
// Not Obscured). jsdom lays nothing out, so only a real browser can say where the button is drawn.

const NOW = "2026-12-02T10:00:00Z";
const MAX_TABS = 400;
const PHONE = { width: 360, height: 740 };
const VOICES = ["casual", "balanced", "formal"].flatMap((tone) => ["low", "medium", "high"].map((detail) => `${tone}.${detail}`));

// A sentence at every voice, from a record with no author mark, so its text as written is kept for the fold.
const said = (sentence: string, raw: string) => ({ text: sentence, raw, kind: null, wordings: Object.fromEntries(VOICES.map((v) => [v, sentence])), refs: [] });

// A hold whose sentence runs past the three lines a card gives it, with a reason as written that says other words.
const HOLD = "Muxxy could not start this task because the sandbox it runs in did not answer in time. It tries again by itself in a few minutes, and nothing is needed from you.";
const HOLD_RAW = "start_failed: sandbox sb-7f3a did not answer its readiness check within 120s (attempt 3 of 3); the scheduler retries at its next pass";
// An issue the planner holds, drawn inside a paragraph of the card with no cut.
const ISSUE = "Muxxy holds this issue until its goal names the files it may change.";
const ISSUE_RAW = "held: issue has no Paths line and the goal is strict";

const TASK = {
  id: "t-3", repo: "o/r", task_type: "bug", cancel_requested: false, goal_id: "g-1", acceptance_checks: ["make test"], created_at: NOW, updated_at: NOW,
  max_usd: "10.00", depends_on: [], external_ref: "github:o/r#3", title: "Held queued task", status: "queued", shown: "queued", status_reason: null, pr_url: null,
  standing: { owner: "muxxy", situation: "queued", reason: "", ask: null, since: NOW, checked_at: NOW, attempts: 0, last_error: null, moves: [], recommended: null },
  held: { reason: HOLD_RAW, kind: "start_failed", since: NOW, last_checked: NOW, detail: {}, yours: false, move: null, restarting: false, said: { ...said(HOLD, HOLD_RAW), short: "failed to start, starting again" } },
};
const card = (ref: string, title: string, more: Record<string, unknown>) => ({
  ref, title, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null,
  pr_url: null, pr_state: null, checks: null, size: null, missing: [], column: "queued", ...more,
});
const ISSUES = [
  card("github:o/r#3", TASK.title, { task_id: TASK.id, task_status: "queued", shown: "queued" }),
  card("github:o/r#4", "Held issue", { held_reason: ISSUE_RAW, held_said: said(ISSUE, ISSUE_RAW) }),
];

// Opens the goal's Board over the working world, with the held task and the held issue added to its reads.
async function open(page: Page): Promise<void> {
  await serve(page, {
    take: (route, url) => {
      if (route.request().method() !== "GET") return false;
      const found = answer("working", url) as Record<string, unknown[]> | undefined;
      let body: unknown;
      if (url.pathname === "/v1/tasks" && url.searchParams.get("goal_id") === "g-1") body = { ...found, tasks: [...(found?.tasks ?? []), TASK] };
      else if (url.pathname === `/v1/tasks/${TASK.id}`) body = TASK;
      else if (url.pathname === "/v1/goals/g-1/issues") body = { ...found, issues: [...(found?.issues ?? []), ...ISSUES] };
      else return false;
      void route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
      return true;
    },
  });
  await page.goto("/goals/g-1?tab=work");
  await page.locator("main").first().waitFor();
  await page.waitForLoadState("networkidle");
  await held(page).waitFor();
}

const held = (page: Page): Locator => page.getByTestId("issue-card").filter({ hasText: TASK.title });

async function tabTo(page: Page, target: Locator): Promise<void> {
  for (let n = 0; n < MAX_TABS && !(await target.evaluate((el) => el === document.activeElement)); n++) await page.keyboard.press("Tab");
  await expect(target).toBeFocused();
}

// What hides the element, or "" when nothing does: a box around it that clips it, the screen's edge, or something
// drawn over its middle. ring: its focus ring counts as part of it. edge: the screen's edge counts, once focus
// has scrolled it into view.
async function hiddenBy(target: Locator, ring: boolean, edge: boolean): Promise<string> {
  return target.evaluate((el, [ring, edge]) => {
    const style = getComputedStyle(el);
    const grow = ring ? (parseFloat(style.outlineWidth) || 0) + Math.max(parseFloat(style.outlineOffset) || 0, 0) : 0;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return "it has no size";
    const box = { left: r.left - grow, right: r.right + grow, top: r.top - grow, bottom: r.bottom + grow };
    const outside = (c: { left: number; right: number; top: number; bottom: number }) => box.left < c.left - 0.5 || box.right > c.right + 0.5 || box.top < c.top - 0.5 || box.bottom > c.bottom + 0.5;
    for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
      const o = getComputedStyle(up);
      if (o.overflowX === "visible" && o.overflowY === "visible") continue;
      if (outside(up.getBoundingClientRect())) return `${up.tagName.toLowerCase()}${up.getAttribute("data-testid") ? `[data-testid=${up.getAttribute("data-testid")}]` : ""} with overflow ${o.overflowY}`;
    }
    if (edge && outside({ left: 0, top: 0, right: innerWidth, bottom: innerHeight })) return "the screen's edge";
    const over = document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2);
    if (edge && over && !el.contains(over)) return `${over.tagName.toLowerCase()} drawn over it`;
    if (ring && style.outlineStyle === "none") return "no focus ring";
    return "";
  }, [ring, edge] as const);
}

// Where the button sits beside the words before it: how far right of their last character it starts, and how far
// its middle is from that character's middle, with the line's height to judge it by.
async function placed(button: Locator): Promise<{ gap: number; rise: number; line: number }> {
  return button.evaluate((el) => {
    const scope = el.closest("p, div") ?? document.body;
    const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT);
    let last: Text | null = null;
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if (el.contains(n) || !(n.textContent ?? "").trim()) continue;
      if (el.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_PRECEDING) last = n as Text;
    }
    if (!last) return { gap: NaN, rise: NaN, line: NaN };
    // The last character drawn: a cut line ends in its ellipsis, so the box of the words is used for its right edge.
    const range = document.createRange();
    const end = (last.textContent ?? "").trimEnd().length;
    range.setStart(last, end - 1);
    range.setEnd(last, end);
    const rects = Array.from(range.getClientRects());
    const words = last.parentElement!.getBoundingClientRect();
    const b = el.getBoundingClientRect();
    const cut = words.bottom < (rects.at(-1)?.bottom ?? 0) - 1;
    const line = parseFloat(getComputedStyle(last.parentElement!).lineHeight);
    const char = cut ? { right: words.right, middle: words.bottom - line / 2 } : { right: rects.at(-1)!.right, middle: (rects.at(-1)!.top + rects.at(-1)!.bottom) / 2 };
    return { gap: b.left - char.right, rise: Math.abs((b.top + b.bottom) / 2 - char.middle), line };
  });
}

test("a held task's card cuts its hold at three lines and keeps the text as written button in view, after the words", async ({ page }) => {
  await open(page);
  const buttons = held(page).getByTestId("said-fold");
  await expect(buttons.first()).toBeAttached();
  for (const button of await buttons.all()) {
    expect(await hiddenBy(button, false, false), "the button is cut off with the words").toBe("");
    const where = await placed(button);
    expect(where.gap, "the button starts after the words").toBeGreaterThanOrEqual(0);
    expect(where.gap, "the button starts after the words").toBeLessThan(12);
    expect(where.rise, "the button sits on the words' last line").toBeLessThan(where.line / 2);
    await tabTo(page, button);
    expect(await hiddenBy(button, true, true), "the focused button and its ring are in view").toBe("");
  }
  const lines = await held(page).getByTestId("said-words").evaluate((el) => Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)));
  expect(lines, "the hold is cut at three lines").toBe(3);
});

test("Enter on the button opens the text as written inside a 360 px screen", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await open(page);
  const button = held(page).getByTestId("said-fold").first();
  await tabTo(page, button);
  await page.keyboard.press("Enter");
  const details = page.getByTestId("said-details");
  await expect(details).toHaveText(HOLD_RAW);
  const pop = page.locator(".mantine-Popover-dropdown", { has: details });
  await expect(pop).toBeVisible();
  const box = (await pop.boundingBox())!;
  expect(box.x, "the popover's left edge is on the screen").toBeGreaterThanOrEqual(0);
  expect(box.x + box.width, "the popover's right edge is on the screen").toBeLessThanOrEqual(PHONE.width);
  expect(box.y, "the popover's top is on the screen").toBeGreaterThanOrEqual(0);
  expect(box.y + box.height, "the popover's bottom is on the screen").toBeLessThanOrEqual(PHONE.height);
});

test("inside a paragraph, the button sits right after the last word", async ({ page }) => {
  await open(page);
  const button = page.getByTestId("held-reason").getByTestId("said-fold");
  await expect(page.getByTestId("held-reason")).toHaveText(ISSUE);
  expect(await hiddenBy(button, false, false)).toBe("");
  const where = await placed(button);
  expect(where.gap, "the button starts after the last word").toBeGreaterThanOrEqual(0);
  expect(where.gap, "the button starts after the last word").toBeLessThan(12);
  expect(where.rise, "the button sits on the last word's line").toBeLessThan(where.line / 2);
});
