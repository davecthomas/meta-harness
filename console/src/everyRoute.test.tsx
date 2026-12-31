import { cleanup } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { ROUTES, VIEWS, at, draw } from "./testWorld";

// Every route in the route table, drawn in the real shell over a fake service, three ways: with nothing to
// show, with work that needs the operator, and with the same work held by an outside system that is down.
//
// The third is the one that matters. On 2026-12-02 GitHub Actions was down and every page said something else
// about it: a red count, Retry all, "This goal needs you", "Reconnect GitHub", "Open the fix task". While a
// system is down, what it holds asks nothing: a page that shows held work shows the one notice, a page that shows
// none shows no notice, and nothing about a held item says it needs you, failed, or offers a way to retry, merge,
// fix or reconnect.
//
// A new route is in this test the moment it is in the route table. One that cannot be drawn here fails by name.

// Every string a person could read on the page: its text, and the names and hover text of its controls.
function strings(): string[] {
  const found: string[] = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = (node.textContent ?? "").trim();
    if (text && !node.parentElement?.closest("style, script")) found.push(text);
  }
  for (const el of Array.from(document.body.querySelectorAll("[aria-label], [title]"))) {
    for (const name of ["aria-label", "title"]) {
      const value = el.getAttribute(name)?.trim();
      if (value) found.push(value);
    }
  }
  return found;
}

// The alerts drawn in red or orange, by their text.
function alarms(): string[] {
  return Array.from(document.body.querySelectorAll('[class*="Alert-root"]'))
    .filter((el) => /-(red|orange)-/.test(el.getAttribute("style") ?? ""))
    .map((el) => el.textContent ?? "");
}

// The statuses that say a task or a goal failed, stopped or needs someone, as a badge or an icon marks them.
const MARKS = ["failed", "review_unresolved", "needs_you", "stalled", "ready", "refused"];
function marks(): string[] {
  return Array.from(document.body.querySelectorAll("[data-status]")).map((el) => el.getAttribute("data-status") ?? "").filter((status) => MARKS.includes(status));
}

// What no page may say about anything an outside system holds.
const MISLEADS = /needs you|retry|merge|reconnect|open the fix task|checks fail/i;

// Words the pages draw whatever the work is doing: names of things, not claims about a held item. Each is here
// with why. A string that is one of these, whole, is not weighed.
const NAMES: [RegExp, string][] = [
  [/^Merged( \d+)?$/, "the Activity tab's legend names the state Merged, with its count"],
  [/^Pull requests merged per (day|week|month) from \w+ \d+, \d{4} to \w+ \d+, \d{4}, \d+ in all$/, "the Activity tab's chart of the pull requests merged, named by its span and its count"],
  [/^Needs you$/, "the Overview's heading for its list, drawn over an empty list too"],
  [/^Clearing a task marks it done if its pull request merged, and cancels it if not\. The pull request stays on GitHub\.$/, "the Pull request open tab's own note on what Clear does, drawn whenever the tab lists a task"],
  [/^Muxxy asks you before it retries a task or sends one back\. You merge every pull request yourself\.$/, "the goal's own autonomy setting, described on its Settings tab"],
];

// The pages that show work the outage in this world affects, so the only ones that show its notice. A held task's own
// page, and a held goal's, say what the work waits on in a line of their own instead. /admin/kill-switch opens the Overview.
const SHOWS_THE_NOTICE = ["/", "/goals", "/goals?show=all", "/tasks", "/tasks?show=review", "/tasks?show=ended", "/tasks?show=all", "/tasks?show=all&view=tiles", "/repos", "/sysadmin/health", "/admin/kill-switch"];

const named = (text: string) => NAMES.some(([pattern]) => pattern.test(text));

// Whether the page's headings start at h1 and never go down more than one level at a time.
// Returns the headings as "h2 Name" lines up to the first one that skips a level, or an empty list when in order.
function skippedLevel(): string[] {
  let last = 0;
  const seen: string[] = [];
  for (const h of Array.from(document.body.querySelectorAll("h1, h2, h3, h4, h5, h6"))) {
    const level = Number(h.tagName[1]);
    seen.push(`${h.tagName.toLowerCase()} ${(h.textContent ?? "").trim().slice(0, 40)}`);
    if (level > last + 1) return seen;
    last = level;
  }
  return [];
}

afterEach(() => {
  document.title = "Muxxy";
  cleanup();
  vi.unstubAllGlobals();
});

describe.each([...ROUTES, ...VIEWS])("the route %s", (route) => {
  const path = at(route);

  test("is drawn with nothing to show and with work that needs the operator, and shows no outage notice", async () => {
    expect(path, `${route} has a parameter this test has no fixture for`).not.toMatch(/missing-/);
    for (const world of ["empty", "working"] as const) {
      await draw(world, path);
      expect(document.querySelector("main"), `${path} drew no page in the "${world}" world`).not.toBeNull();
      expect(document.querySelector('[data-testid="refused"]'), `${path} was refused in the "${world}" world`).toBeNull();
      expect(document.querySelectorAll("h1").length, `${path} must draw exactly one h1 in the "${world}" world`).toBe(1);
      expect(document.title, `${path} must set its own tab title in the "${world}" world`).not.toBe("Muxxy");
      expect(document.title).toMatch(/ \u00b7 Muxxy$/);
      expect(skippedLevel(), `${path} skips a heading level in the "${world}" world`).toEqual([]);
      expect(document.querySelector('[data-testid="condition"]'), `${path} shows the notice with nothing down`).toBeNull();
      cleanup();
    }
  }, 60_000);

  test("during an outage shows the notice only if it shows held work, and says nothing misleading about that work", async () => {
    // What the page draws whatever the work is doing: its own headings, labels and help.
    await draw("empty", path);
    const chrome = new Set(strings());
    const calmAlarms = new Set(alarms());
    cleanup();

    await draw("outage", path);
    const notices = Array.from(document.querySelectorAll('[data-testid="condition"]')).map((el) => el.textContent ?? "");
    const wanted = SHOWS_THE_NOTICE.includes(route);
    expect(notices.length, wanted ? `${path} shows held work, so it shows the notice once` : `${path} shows no held work, so the outage is not its news`).toBe(wanted ? 1 : 0);
    if (wanted) expect(notices[0]).toContain("GitHub Actions is down");

    const said = strings().filter((text) => !chrome.has(text) && !named(text));
    // Nor does a page with no notice tell of the outage in words of its own.
    if (!wanted) expect(document.querySelector("main")?.textContent, `${path} tells of an outage that is not its news`).not.toContain("GitHub Actions is down");
    const misleading = said.filter((text) => MISLEADS.test(text));
    expect(misleading, `${path} says this about work an outside system holds`).toEqual([]);
    expect(alarms().filter((text) => !calmAlarms.has(text)), `${path} draws a red or orange alert for work an outside system holds`).toEqual([]);
    expect(marks(), `${path} marks work an outside system holds as failed, stopped or needing someone`).toEqual([]);
  }, 60_000);
});

// An address that is in no route's table is drawn by the route "*". It holds to the same rules: one h1, its own
// tab title, and no skipped heading level.
test("an address that is no page's draws one h1 and sets its own tab title", async () => {
  await draw("empty", "/nowhere");
  expect(document.querySelectorAll("h1").length, "/nowhere must draw exactly one h1").toBe(1);
  expect(document.querySelector("h1")?.textContent).toBe("No such page");
  expect(document.title).toBe("No such page · Muxxy");
  expect(skippedLevel(), "/nowhere skips a heading level").toEqual([]);
}, 60_000);

// The fixtures are worth something only if, with nothing down, they do make the pages ask: the same words the
// outage test forbids are on these pages when the work is the operator's.
test.each(["/", "/goals/g-1", "/tasks/t-1", "/repos"])("with nothing down, %s does ask the operator about the same work", async (path) => {
  await draw("empty", path);
  const chrome = new Set(strings());
  cleanup();
  await draw("working", path);
  expect(strings().filter((text) => !chrome.has(text) && !named(text) && MISLEADS.test(text)).length, `${path} asks nothing in the working world, so the outage test proves nothing there`).toBeGreaterThan(0);
}, 60_000);

// The pages that show work have a fixture for every read they make: a page drawn over failed reads would pass
// the outage test by showing nothing.
test.each(["/", "/goals", "/goals/g-1", "/tasks", "/tasks?show=all", "/tasks/t-1", "/tasks/t-2?tab=checks", "/repos", "/repos?tab=activity"])("%s reads nothing this test does not serve", async (path) => {
  const { missing } = await draw("outage", path);
  expect([...missing], `${path} read these with no fixture`).toEqual([]);
}, 60_000);
