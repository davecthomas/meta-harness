import { act, cleanup, render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, describe, expect, test, vi } from "vitest";
import { App } from "./App";
import { FEATURES } from "./features";
import { forget as forgetKillSwitch } from "./components/KillSwitch";
import { forgetOutside } from "./components/Outside";
import { forgetNeeds } from "./features/overview/needsYou";
import { forgetRepoHealth } from "./features/repos/health";
import { theme } from "./theme";

// Every route in the route table, drawn in the real shell over a fake service, three ways: with nothing to
// show, with work that needs the operator, and with the same work held by an outside system that is down.
//
// The third is the one that matters. On 2026-12-02 GitHub Actions was down and every page said something else
// about it: a red count, Retry all, "This goal needs you", "Reconnect GitHub", "Open the fix task". While a
// system is down, what it holds asks nothing: every page shows the one notice, and nothing about a held item
// says it needs you, failed, or offers a way to retry, merge, fix or reconnect.
//
// A new route is in this test the moment it is in the route table. One that cannot be drawn here fails by name.

type World = "empty" | "working" | "outage";

const NOW = "2026-12-02T10:00:00Z";
const PR = "https://github.com/o/r/pull/7";
const SYSTEM = "actions";

const ROUTES = FEATURES.flatMap((f) => f.routes).map((r) => r.path);
// More views of those routes: the tabs and filters that list the same work another way.
const VIEWS = ["/tasks?show=ready", "/tasks?show=ended", "/tasks?show=all", "/tasks?show=all&view=tiles", "/tasks/t-2", "/tasks/t-2?tab=checks", "/goals?show=all", "/repos?tab=activity"];
// A route with a parameter is drawn for the fixture it names.
const PARAMS: Record<string, string> = { goalId: "g-1", taskId: "t-1", slug: "stuck-tasks", page: "users" };
const at = (path: string) => path.replace(/:(\w+)/g, (_, name: string) => PARAMS[name] ?? `missing-${name}`);

// What the supervisor says of a task: a person's, with moves, or an outside system's, with none.
const yours = (situation: string, moves: string[]) => ({ owner: "operator", situation, reason: "the review left findings no fix settled", ask: "Decide what happens to it.", since: NOW, checked_at: NOW, attempts: 0, last_error: null, moves, recommended: moves[0] ?? null });
const outside = { owner: "outside", system: SYSTEM, situation: "outside", reason: "GitHub Actions is having an outage, so its checks have not started.", ask: null, since: NOW, checked_at: NOW, attempts: 0, last_error: null };

function tasks(world: World) {
  if (world === "empty") return [];
  const held = world === "outage";
  const base = { repo: "o/r", task_type: "bug", cancel_requested: false, goal_id: "g-1", acceptance_checks: ["make test"], created_at: NOW, updated_at: NOW, max_usd: "10.00", depends_on: [] };
  // `shown` is what the Task API serves for each (src/meta_harness/shown.py): work an outside system holds says so.
  return [
    // A task that looks failed: its checks never ran.
    { ...base, id: "t-1", external_ref: "github:o/r#1", title: "Held failed task", status: "failed", shown: held ? "waits_outside" : "failed", status_reason: "its checks did not start", pr_url: PR, standing: held ? outside : yours("failed", ["retry", "cancel"]) },
    // A task that looks ready for a decision: its review ended, and its pull request is open.
    { ...base, id: "t-2", external_ref: "github:o/r#2", title: "Held unresolved task", status: "review_unresolved", shown: held ? "waits_outside" : "review_unresolved", status_reason: "the review loop used its 3 fix rounds", pr_url: "https://github.com/o/r/pull/8", standing: held ? outside : yours("review_unresolved", ["retry", "merge_as_is", "start_over", "cancel"]) },
  ];
}

// status: an active goal opens on its board, and a stalled one is how a goal with nothing moving is listed.
function goal(world: World, id = "g-1", status = "active") {
  const held = world === "outage";
  return {
    id, title: id === "g-1" ? "Held goal" : "Held stalled goal", statement: "Make the export faster.", repos: ["o/r"], label: "export", tracker: "github", modality: "label", status, auto_merge: false, autonomy: "ask",
    max_usd: "100.00", spent_usd: "4.00", cost_usd: "4.00", budget_state: "ok", priority: 0, created_by: "operator@example.com", created_at: NOW, started_at: NOW, closed_at: null,
    standing: {
      state: "needs_you", reason: "nothing in it is moving: 2 tasks wait on you", ask: "Each one below says what to do.", moving: 0, outside: held ? SYSTEM : null,
      yours: [{ task_id: "t-1", title: "Held failed task", reason: "the task failed", ask: "Read why it failed, then retry it.", since: NOW }],
    },
    issues: [
      { ref: "github:o/r#1", task_id: "t-1", state: "open", depends_on: [], refused_reason: null },
      { ref: "github:o/r#2", task_id: "t-2", state: "open", depends_on: [], refused_reason: null },
    ],
  };
}

function issues(world: World) {
  const all = tasks(world);
  return all.map((t, n) => ({
    ref: t.external_ref, title: t.title, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: t.id, task_status: t.status, task_status_reason: t.status_reason,
    pr_url: t.pr_url, pr_state: "open", checks: { head_sha: "abc1234", state: "failed", failed: ["ci"] }, size: null, missing: [], n,
  }));
}

// The one list, as the planner serves it. In the outage it still names the held work: the console, which also
// reads each task's standing and each repo's health, is what must keep it from being asked of anyone.
function needs(world: World) {
  if (world === "empty") return [];
  const need = (action: string, asks: string, more: Record<string, unknown>) => ({ key: `${action}-${more.task_id ?? "g-1"}`, action, asks, title: "", what: "", ref: "", since: NOW, goal_id: "g-1", goal: "Held goal", label: "export", ...more });
  return [
    need("retry", "Retry or fix", { task_id: "t-1", title: "Held failed task", what: "The task failed. Retry it, or fix what it names." }),
    need("settle_review", "Decide on the review", { task_id: "t-2", title: "Held unresolved task", what: "Its review left findings. Merge as it is, or try another fix.", pr_url: "https://github.com/o/r/pull/8" }),
    need("fix_base", "Fix the default branch", { title: "Held goal", what: "The default branch of o/r fails its checks.", rerun: true, link: "https://github.com/o/r/actions/runs/1" }),
  ];
}

function repos(world: World) {
  if (world === "empty") return { repos: [], failing: 0 };
  return {
    failing: 1,
    repos: [{
      repo: "o/r", registered: true, default_checks: ["make test"], deploy_check: "deploy",
      base: { state: "failing", commit: "abc1234def", checks: [{ command: "ci", passed: false, on: "code_host" }], failing: ["ci"], goal_id: "g-1", found_by: "Held goal" },
      held_by: world === "outage" ? SYSTEM : null,
      fix: { asked: false, goal_id: "g-1", ref: "github:o/r#9", task_id: "t-1", open: true },
      usual_seconds: 300, reruns: [{ check: "ci", times: 4 }], goals: [{ id: "g-1", title: "Held goal" }], tasks: 1, pulls: 2, live: null,
      deployed: { check: "deploy", state: "failed", at: NOW, url: "https://github.com/o/r/actions/runs/2", sha: "abc1234def", title: "Faster export" },
    }],
  };
}

const DOWN = { id: SYSTEM, name: "GitHub Actions", since: NOW, says: "GitHub Actions is down, so checks on pull requests are not starting.", url: "https://www.githubstatus.com", held: 3 };

// One GET's answer in a world; undefined for a path this test has no fixture for, which is answered 404.
function answer(world: World, url: URL): unknown {
  const path = url.pathname;
  const q = url.searchParams;
  const all = tasks(world);
  if (path === "/v1/me") return { identity: "operator@example.com", roles: ["operator", "admin"] };
  if (path === "/v1/outside") return { down: world === "outage" ? [DOWN] : [], checked_at: NOW };
  if (path === "/v1/kill-switch") return { engaged: false, draining: false, changed_by: "x", reason: null, changed_at: NOW, running: 0 };
  if (path === "/v1/version") return { version: "1.0.0", commit: "abc1234" };
  // The planner serves held work apart from what needs a person (needs.py): in an outage, every need here is
  // about held work, so it is served as waiting, with the system that holds it.
  if (path === "/v1/needs") return world === "outage" ? { needs: [], waiting: needs(world).map((n) => ({ ...n, key: `waiting:${n.key}`, asks: "", held_by: SYSTEM })) } : { needs: needs(world) };
  if (path === "/v1/me/settings") return { appearance: "light", notifications: false, planner: { repos: [], modality: "fix", latitude: null, max_usd: null, auto_merge: false }, overrides: { voice: { tone: null, detail: null }, budgets: { small: null, medium: null, large: null }, planning: { max_usd: null, max_unasked_usd: null } } };
  if (path === "/v1/me/defaults") return { voice: { tone: "casual", detail: "low" }, budgets: {}, planning: {}, max_task_usd: "100.00" };
  if (path === "/v1/me/keys") return { enabled: true, keys: [{ provider: "anthropic", name: "Anthropic", set: true, needed: true, hint: "", set_at: NOW }] };
  if (path === "/v1/github/connection") return { enabled: true, why_off: null, state: "connected", connected: true, login: "operator", scopes: "repo", workflows: true, connected_at: NOW, owners: [] };
  if (path === "/v1/repos/reachable") return { repos: [], owners: [], chosen: [], stale: false, why: null };
  if (/^\/v1\/tasks\/t-\d\/spend$/.test(path)) return { task_id: "t-1", max_usd: "10.00", runs: [], totals: { usd: "0.00", by_kind: {}, runs: 0, turns: 0, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0 } };
  if (path === "/v1/trackers") return { trackers: [] };
  if (path === "/v1/tasks") {
    const statuses = (q.get("status") ?? "").split(",").filter(Boolean);
    const has = q.get("has_it");
    const found = all.filter((t) => (!statuses.length || statuses.includes(t.status)) && (!has || t.standing.owner === has) && (!q.get("goal_id") || t.goal_id === q.get("goal_id")));
    return { tasks: found, total: found.length };
  }
  const task = /^\/v1\/tasks\/(t-\d)$/.exec(path);
  if (task) return all.find((t) => t.id === task[1]);
  if (/^\/v1\/tasks\/t-\d\/reviews$/.test(path)) return { rounds: [] };
  if (/^\/v1\/pulls\/t-\d\/checks$/.test(path)) return { repo: "o/r", number: 7, sha: "abc1234def", of: "pull_request", state: "failed", passed: 0, failed: ["ci"], total: 1, usual_seconds: 300, checks: [{ name: "ci", status: "completed", conclusion: "failure", started_at: NOW, completed_at: NOW, seconds: 5, usual_seconds: 300, url: null }] };
  if (path === "/v1/events") return { events: [], latest_position: 0, next_position: 0 };
  if (path === "/v1/goals") return world === "empty" ? { goals: [], total: 0 } : { goals: [goal(world), goal(world, "g-2", "stalled")], total: 2 };
  if (path === "/v1/goals/g-1") return world === "empty" ? undefined : goal(world);
  if (path === "/v1/goals/g-1/issues") return { issues: issues(world), states_checked_at: NOW, states_complete: true };
  if (path === "/v1/goals/g-1/spend") return { usd: "4.00", tasks: [] };
  if (path === "/v1/goals/g-1/unstick") return world === "working" ? { moves: [{ task_id: "t-1", name: "Held failed task", step: "retry", does: "retry it" }], left: [] } : { moves: [], left: [] };
  if (path === "/v1/goals/g-1/acts-as") return { acts_as: "operator@example.com", login: "operator", state: world === "empty" ? "connected" : "broken", mine: true, can_take: false };
  if (path === "/v1/goals/g-1/updates") return { enabled: true, updates: [], needs: world === "outage" ? [] : needs(world), stale: false };
  if (path === "/v1/goals/g-1/next-steps") return { steps: [], written_at: null, started: [], continues: null, budget_usd: "40.00", enabled: true, stale: false, why: "", writing: false };
  if (path === "/v1/goals/g-1/plan") return { goal_id: "g-1", status: "stalled", planning_task_id: null, approved_at: null, plan: null };
  if (path === "/v1/goals/g-1/left-out") return { issues: [] };
  if (path === "/v1/limits") return { max_parallel: 4, max_sandboxes: 8 };
  if (path === "/v1/repos/health") return repos(world);
  if (path === "/v1/repos") return { repos: world === "empty" ? [] : [{ name: "o/r" }] };
  if (path === "/v1/activity") {
    return world === "empty"
      ? { days: 91, total: 0, left_out: 0, repos: [], prs: [] }
      : { days: 91, total: 1, left_out: 0, repos: [{ repo: "o/r", contributed_at: NOW, total: 1, left_out: 0 }], prs: [{ task_id: "t-2", latest_run_id: null, title: "Held unresolved task", repo: "o/r", pr_url: "https://github.com/o/r/pull/8", opened_at: NOW, state: "blocked", state_at: NOW, fix_rounds: 3 }] };
  }
  if (path === "/v1/supervisor") return { every_seconds: 60, last_pass: { at: new Date().toISOString(), looked_at: 2, errors: [] } };
  if (path === "/v1/overview/report") {
    return world === "empty"
      ? { report: null, written: false }
      : { written: true, report: { headline: "One goal is open.", moving: [], not_moving: [], needs_you: [{ goal_id: "g-1", goal: "Held goal", what: "Retry the failed task." }], spend: "", finished: "", goals: 1, written_at: NOW } };
  }
  return undefined;
}

// The fake service for a world, and what it was asked that it had no fixture for.
function serve(world: World) {
  const missing = new Set<string>();
  // The pages' stream of events: this service sends none.
  vi.stubGlobal("EventSource", class { close() {} addEventListener() {} removeEventListener() {} });
  let inFlight = 0;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    const url = new URL(input, "http://console.test");
    // The one write a page makes by itself: the ticket for its stream of events, which this service has none of.
    const body = (init?.method ?? "GET") === "GET" ? answer(world, url) : url.pathname === "/auth/stream-ticket" ? { base: "", ticket: null } : undefined;
    if (body === undefined) missing.add(url.pathname);
    inFlight += 1;
    return Promise.resolve(new Response(JSON.stringify(body ?? { detail: "not stubbed" }), { status: body === undefined ? 404 : 200, headers: { "Content-Type": "application/json" } })).finally(() => {
      inFlight -= 1;
    });
  });
  return { missing, busy: () => inFlight > 0 };
}

// Draws a route in a world and waits until the page has stopped asking the service for anything.
async function draw(world: World, path: string): Promise<{ missing: Set<string> }> {
  forgetKillSwitch();
  forgetOutside();
  forgetNeeds();
  forgetRepoHealth();
  const service = serve(world);
  try {
    render(<MantineProvider theme={theme}><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></MantineProvider>);
    let quiet = 0;
    for (let turn = 0; turn < 200 && quiet < 4; turn++) {
      await act(async () => {
        await new Promise((done) => setTimeout(done, 15));
      });
      quiet = service.busy() ? 0 : quiet + 1;
    }
  } catch (err) {
    throw new Error(`the route ${path} could not be drawn in the "${world}" world: ${err instanceof Error ? err.message : String(err)}`);
  }
  return { missing: service.missing };
}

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
  [/^Needs you$/, "the Overview's heading for its list, drawn over an empty list too"],
  [/^Clearing a task marks it done if its pull request merged, and cancels it if not\. The pull request stays on GitHub\.$/, "the Pull request open tab's own note on what Clear does, drawn whenever the tab lists a task"],
  [/^Muxxy asks you before it retries a task or sends one back\. You merge every pull request yourself\.$/, "the goal's own autonomy setting, described on its Settings tab"],
];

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
      expect(document.querySelector('[data-testid="outside-notice"]'), `${path} shows the notice with nothing down`).toBeNull();
      cleanup();
    }
  }, 60_000);

  test("during an outage shows the notice, and says nothing misleading about what the outage holds", async () => {
    // What the page draws whatever the work is doing: its own headings, labels and help.
    await draw("empty", path);
    const chrome = new Set(strings());
    const calmAlarms = new Set(alarms());
    cleanup();

    await draw("outage", path);
    const notice = document.querySelector('[data-testid="outside-notice"]');
    expect(notice, `${path} shows no outage notice`).not.toBeNull();
    expect(notice!.textContent).toContain("GitHub Actions is down");

    const said = strings().filter((text) => !chrome.has(text) && !named(text));
    const misleading = said.filter((text) => MISLEADS.test(text));
    expect(misleading, `${path} says this about work an outside system holds`).toEqual([]);
    expect(alarms().filter((text) => !calmAlarms.has(text)), `${path} draws a red or orange alert for work an outside system holds`).toEqual([]);
    expect(marks(), `${path} marks work an outside system holds as failed, stopped or needing someone`).toEqual([]);
  }, 60_000);
});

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
