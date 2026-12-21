import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import SAYS from "../../../../tests/updates_cases.json";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { AccessProvider, accessOf, type Access } from "../../access";

// Who is looking: null shows the page as a sysadmin sees it.
let viewer: Access | null = null;
import { PlannerUpdates, since } from "./PlannerUpdates";
import { CHECK_FIRST } from "../../action";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => vi.unstubAllGlobals());

const NOW = "2026-11-19T12:00:00Z";
const LATEST = {
  number: 2,
  headline: "Two of three tasks are in review.",
  body: "The store and API tasks opened pull requests. The UI task waits on the API.",
  needs_you: [{ what: "Review the API pull request.", ref: "github:o/r#12" }],
  next: "The UI task starts when the API merges.",
  created_at: NOW,
};
const pr = (n: number) => `https://github.com/o/r/pull/${n}`;
const TASKS: Record<string, unknown> = {
  "t-1": { id: "t-1", title: "CLI", status: "ready", pr_url: pr(9), max_usd: "5" },
  "t-2": { id: "t-2", title: "Export", status: "review_unresolved", pr_url: pr(10), max_usd: "5" },
  "t-3": { id: "t-3", title: "Question", status: "running", pr_url: null, max_usd: "5" },
  "t-4": { id: "t-4", title: "Broken", status: "failed", pr_url: null, max_usd: "5" },
};
const ISSUES = [{ ref: "jira:VL-9", repo: "o/r", state: "open", depends_on: [], refused_reason: null, held_reason: "it is large: 5 areas", held_buttons: ["split", "run_anyway"], task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, split: [] }, { ref: "jira:VL-8", repo: "o/r", state: "open", depends_on: [], refused_reason: null, held_reason: "it is large: 4 areas", held_buttons: ["split", "run_anyway"], task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, split: [] }];
const FIRST = { number: 1, headline: "The plan is ready for you.", body: "Three tasks, in order.", needs_you: [], next: "", created_at: "2026-11-19T11:00:00Z" };

// The panel over a fake API. reads: what each GET answers, the last one repeating. Returns the POSTs made.
// Where the page is, so a button that takes the operator elsewhere can be seen to.
function Where() {
  const at = useLocation();
  return <span data-testid="where">{at.pathname + at.search}</span>;
}

function show(reads: unknown[], open = true, ask: () => Promise<Response> = () => respond({ update: LATEST }), planning = false) {
  const posts: string[] = [];
  let read = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posts.push(url);
      return ask();
    }
    // Each need's task, read for its state now, and the goal's issues, read for a held one's choices.
    const task = String(url).match(/^\/v1\/tasks\/(t-[\w-]+)$/);
    if (task) return respond(TASKS[task[1]] ?? { detail: "no such task" }, TASKS[task[1]] ? 200 : 404);
    if (String(url).startsWith("/v1/goals/g-1/issues")) return respond({ issues: ISSUES });
    // The one list of what needs the operator, and the tasks and goals its rows name, are read beside the panel.
    // They are served apart, so only the panel's own reads take the next answer from reads.
    if (url === "/v1/needs") return respond({ needs: [], waiting: [], informs: [] });
    if (/^\/v1\/(tasks|goals)\?/.test(url)) return respond({ tasks: [], goals: [], total: 0 });
    // Every read carries the panel's sentences, as the planner serves them (tests/updates_cases.json).
    return respond({ says: SAYS, ...(reads[Math.min(read++, reads.length - 1)] as object) });
  });
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={viewer ?? accessOf({ roles: ["admin"] })}>
        <MemoryRouter>
          <PlannerUpdates goalId="g-1" open={open} changes={open} planning={planning} />
          <Where />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  return posts;
}

test("the latest update leads with its headline, what needs the operator and what is next", async () => {
  show([{ updates: [LATEST, FIRST], enabled: true, error: null }]);

  expect((await screen.findByTestId("planner-headline")).textContent).toBe("Two of three tasks are in review.");
  expect(screen.getByText(/The store and API tasks opened pull requests/)).toBeTruthy();
  const needs = screen.getByTestId("planner-needs-you");
  expect(needs.textContent).toContain("Needs you");
  expect(needs.textContent).toContain("Review the API pull request.");
  expect(needs.querySelector("a")?.getAttribute("href")).toBe("https://github.com/o/r/issues/12");
  expect(screen.getByText("The UI task starts when the API merges.")).toBeTruthy();

  expect(screen.getByRole("button", { name: "Ask for an update" }).style.flexShrink).toBe("0");

  // The ones before it are a click away.
  fireEvent.click(screen.getByRole("button", { name: "1 earlier update" }));
  expect(await screen.findByText("The plan is ready for you.")).toBeTruthy();
});

test("an open goal with no update yet says one is coming, and asking writes one now", async () => {
  const posts = show([{ updates: [], enabled: true, error: null }, { updates: [LATEST], enabled: true, error: null }]);

  expect(await screen.findByText(/Its first update comes once it has read the goal/)).toBeTruthy();
  const button = screen.getByRole("button", { name: "Ask for an update" });
  fireEvent.click(button);
  // Busy from the press, in the same frame, until the panel shows the new update.
  expect(button.hasAttribute("data-loading")).toBe(true);

  await waitFor(() => expect(posts).toEqual(["/v1/goals/g-1/updates"]));
  expect((await screen.findByTestId("planner-headline")).textContent).toBe("Two of three tasks are in review.");
});

test("an update that could not be written says why and what to do, and keeps the last one", async () => {
  show([{ updates: [LATEST], enabled: true, error: "UpdateError: the HTTP Gateway answered 503" }], true, () =>
    respond({ detail: "the update could not be written: the HTTP Gateway answered 503. Ask again in a moment" }, 502),
  );

  expect(await screen.findByText(/could not write its latest update\. It tries again every minute/)).toBeTruthy();
  expect(screen.getByTestId("planner-headline")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Ask for an update" }));
  const refused = await screen.findByTestId("planner-update-refused", {}, { timeout: 60000 });
  expect(refused.textContent).toContain("Ask again in a moment");
  // A gateway's 502 may come after the work was done: the next step is to check, not to press again.
  expect(refused.textContent).toContain(CHECK_FIRST);
}, 70000);

test("an action taken from the panel says the new update is on its way until the planner has the ask", async () => {
  let release: () => void = () => undefined;
  const held = new Promise<void>((done) => (release = done));
  let sends = 0;
  show([{ updates: [{ ...LATEST, needs_you: [{ what: "Start the goal now.", ref: "", action: "resume" }] }], enabled: true, error: null }], true, () =>
    sends++ === 0 ? respond({}) : held.then(() => respond({ update: LATEST })),
  );

  fireEvent.click(await screen.findByRole("button", { name: "Start now" }));
  expect(await screen.findByTestId("planner-acted")).toBeTruthy();
  // The panel's own button waits, and does not say it is the one asking.
  const ask = screen.getByRole("button", { name: "Ask for an update" }) as HTMLButtonElement;
  expect(ask.disabled).toBe(true);
  expect(ask.hasAttribute("data-loading")).toBe(false);
  release();
  await waitFor(() => expect(screen.queryByTestId("planner-acted")).toBeNull());
  expect(ask.disabled).toBe(false);
});

test("every need comes with the button that resolves it, from the action it carries", async () => {
  const needs = [
    { what: "Approve the plan.", ref: "", action: "approve_plan" },
    { what: "Merge the CLI change.", ref: "mh:i-1", action: "merge", task_id: "t-1", pr_url: pr(9) },
    // The planner's records say the task's review ended with findings no fix settled: settle it here.
    { what: "Look at the export change.", ref: "mh:i-2", action: "settle_review", task_id: "t-2", pr_url: pr(8) },
    { what: "Answer the agent's question.", ref: "mh:i-3", action: "open_task", task_id: "t-3" },
    { what: "Raise the budget.", ref: "", action: "raise_budget" },
    { what: "Decide on the held issue.", ref: "github:o/r#7", action: "open_issue" },
    { what: "The broken task failed.", ref: "mh:i-4", action: "retry", task_id: "t-4" },
    { what: "Split the big issue or run it as one.", ref: "jira:VL-8", action: "split_or_run" },
  ];
  const seen: string[] = [];
  const approve = () => seen.push("approve");
  const settings = (event: Event) => seen.push((event as CustomEvent<{ action: string }>).detail.action);
  window.addEventListener("mh:approve-plan", approve);
  window.addEventListener("mh:open-need", settings);
  const posts = show([{ updates: [{ ...LATEST, needs_you: needs }], enabled: true, error: null }]);

  const rows = await screen.findAllByTestId("planner-need");
  expect(rows).toHaveLength(8);
  for (const row of rows) expect(row.querySelectorAll("a, button").length).toBeGreaterThan(0);

  // The budget's need opens its tab, Spend, at the budget.
  fireEvent.click(within(rows[4]).getByRole("button", { name: "Raise the budget" }));
  expect(seen).toEqual(["raise_budget"]);
  // On the goal's page the plan is read before it is approved: the button opens its Plan tab.
  fireEvent.click(within(rows[0]).getByRole("button", { name: "Open the plan" }));
  expect(seen).toEqual(["raise_budget", "approve_plan"]);
  expect((await within(rows[1]).findByRole("link", { name: "See the changes" })).getAttribute("href")).toBe("/tasks/t-1?tab=changes");
  expect(await within(rows[2]).findByRole("button", { name: "Merge as is" })).toBeTruthy();
  expect(within(rows[2]).getByRole("link", { name: "See the findings" }).getAttribute("href")).toBe("/tasks/t-2?tab=reviews");
  expect(within(rows[3]).getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-3");
  expect(within(rows[5]).getByRole("link", { name: "Open the issue" }).getAttribute("href")).toBe("https://github.com/o/r/issues/7");
  expect(within(rows[5]).queryByRole("button", { name: "Show the goal's issues" })).toBeNull();
  expect(await within(rows[7]).findByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(within(rows[7]).getByRole("button", { name: "Split" })).toBeTruthy();

  // Each resolves it on the spot, and the planner is asked for a fresh update at once.
  fireEvent.click(within(rows[2]).getByRole("button", { name: "Try another fix" }));
  await waitFor(() => expect(posts).toContain("/v1/tasks/t-2/retry"));
  // The rows are drawn again once the new update is in: each press is on the rows as they are then.
  const again = async () => {
    await waitFor(() => expect(screen.getAllByTestId("planner-need")).toHaveLength(8));
    return screen.getAllByTestId("planner-need");
  };
  fireEvent.click(await within((await again())[6]).findByRole("button", { name: "Retry" }));
  await waitFor(() => expect(posts).toContain("/v1/tasks/t-4/retry"));
  fireEvent.click(await within((await again())[1]).findByRole("button", { name: "Merge pull request #9" }));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Merge" }));
  await waitFor(() => expect(posts).toContain("/v1/tasks/t-1/merge"));
  expect(posts).toContain("/v1/goals/g-1/updates");

  // An update written before needs carried state-based actions still offers the choice for a held issue.
  cleanup();
  show([{ updates: [{ ...LATEST, needs_you: [{ what: "Say whether to split VL-9.", ref: "jira:VL-9", action: "open_issue" }] }], enabled: true, error: null }]);
  const [old] = await screen.findAllByTestId("planner-need");
  expect(await within(old).findByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(within(old).getByRole("button", { name: "Split" })).toBeTruthy();
  window.removeEventListener("mh:approve-plan", approve);
  window.removeEventListener("mh:open-need", settings);
});

test("nothing is shown with updates off, or on a closed goal that never had one", async () => {
  show([{ updates: [LATEST], enabled: false, error: null }]);
  await waitFor(() => expect(screen.queryByTestId("planner-updates")).toBeNull());
});

test("a need about a task kept in Muxxy shows no ref beside it", async () => {
  show([{ updates: [{ ...LATEST, needs_you: [{ what: "Merge pull request #382.", ref: "mh:i-abdbf8c1cc27" }] }], enabled: true, error: null }]);

  const needs = await screen.findByTestId("planner-needs-you");
  expect(needs.textContent).toContain("Merge pull request #382.");
  expect(needs.textContent).not.toContain("Muxxy task");
});

test("a closed goal keeps its last update and offers no new one", async () => {
  show([{ updates: [LATEST], enabled: true, error: null }], false);

  expect(await screen.findByTestId("planner-headline")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Ask for an update" })).toBeNull();
});

test("an update's age reads as a person would say it", () => {
  const now = Date.parse(NOW);
  expect(since(NOW, now)).toBe("just now");
  expect(since("2026-11-19T11:59:00Z", now)).toBe("1 minute ago");
  expect(since("2026-11-19T11:15:00Z", now)).toBe("45 minutes ago");
  expect(since("2026-11-19T09:00:00Z", now)).toBe("3 hours ago");
});

test("an ended goal's last update asks for nothing: no need, no button, no next step", async () => {
  const need = { what: "Retry or drop the failed deploy check task.", ref: "", action: "retry", task_id: "t-1" };
  show([{ updates: [{ ...LATEST, needs_you: [need], next: "It will merge once its checks pass." }], enabled: true, error: null }], false);

  expect((await screen.findByTestId("planner-goal-over")).textContent).toContain("Nothing here needs you now");
  expect(screen.queryByTestId("planner-need")).toBeNull();
  expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  expect(screen.queryByText(/It will merge once its checks pass/)).toBeNull();
});

test("an update written before the goal moved is not shown as how things stand", async () => {
  // The operator has just approved the plan: the update still says it waits for approval.
  const old = { ...LATEST, headline: "Plan ready, waiting for you to approve.", body: "Approve the plan so work can start.", next: "Both tasks will start running once you approve." };
  show([{ updates: [old], stale: true, needs: [] }]);
  expect((await screen.findByTestId("planner-headline")).textContent).toBe("This goal just changed. I'm writing what changed.");
  const panel = screen.getByTestId("planner-updates").textContent ?? "";
  expect(panel).not.toContain("waiting for you to approve");
  expect(panel).not.toContain("Approve the plan so work can start");
  expect(panel).not.toContain("once you approve");
});

test("the panel reads again the moment its goal changes, a new update included", async () => {
  const { changed } = await import("../../data");
  const fresh = { ...LATEST, headline: "Both tasks are running." };
  show([{ updates: [LATEST], stale: true }, { updates: [fresh], stale: false }]);
  await screen.findByTestId("planner-moved");
  // What the stream says for goal_update_written (changes.ts).
  void changed({ kinds: ["goal"], goal: "g-1" });
  await waitFor(() => expect(screen.getByTestId("planner-headline").textContent).toBe("Both tasks are running."));
});

test("a goal that has had all its updates says so, with where to raise the limit, and never that one is being written", async () => {
  show([{ updates: [LATEST], stale: true, capped: true, needs: [] }]);
  const capped = await screen.findByTestId("planner-capped");
  expect(capped.textContent).toContain("This goal has had its 60 updates, so I write no more for it.");
  expect(screen.getByRole("link", { name: "Change the planning configuration" }).getAttribute("href")).toBe("/config?kind=planning");
  // The last update stays, as written, and nothing says another is on its way.
  expect(screen.getByTestId("planner-headline").textContent).toBe(LATEST.headline);
  expect(screen.queryByTestId("planner-moved")).toBeNull();
  expect(screen.getByTestId("planner-updates").textContent).not.toMatch(/writing what changed/);
});

test("a paused goal's panel says its latest update is from before the pause", async () => {
  show([{ updates: [LATEST], stale: false, paused: true, needs: [] }]);
  expect((await screen.findByTestId("planner-paused")).textContent).toBe(SAYS.paused.wordings["casual.low"]);
  expect(screen.getByTestId("planner-headline").textContent).toBe(LATEST.headline);
  expect(screen.queryByTestId("planner-notes")).toBeNull();
});

test("a viewer who only reads the planning configuration is offered See, not Change", async () => {
  viewer = accessOf({ areas: { planning: "read" } });
  try {
    show([{ updates: [LATEST], stale: true, capped: true, needs: [] }]);
    await screen.findByTestId("planner-capped");
    expect(screen.getByRole("link", { name: "See the planning configuration" }).getAttribute("href")).toBe("/config?kind=planning");
    expect(screen.queryByRole("link", { name: "Change the planning configuration" })).toBeNull();
  } finally {
    viewer = null;
  }
});
