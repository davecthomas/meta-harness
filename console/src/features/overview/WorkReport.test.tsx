// Created by the meta-harness in run t-33d72d7e8075:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { changed } from "../../data";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { saysOnce } from "../../saysOnce";
import { theme } from "../../theme";
import { Overview } from "./Overview";
import { forgetNeeds } from "./needsYou";
import { FIRST_LOOK_MS, WorkReport } from "./WorkReport";

const report = {
  headline: "Two goals are moving.", moving: [{ goal_id: "g-1", goal: "Add exports", what: "A pull request opened." }],
  not_moving: [], needs_you: [], spend: "Spend is within budgets.", finished: "", goals: 2, written_at: "2026-11-09T10:00:00Z",
};
// A need's sentence as the planner serves it (said.py `stated`): its raw is Muxxy's own, so a page hides it.
const stated = (text: string) => ({ text, raw: text, raw_by: "muxxy", kind: null, wordings: { "casual.low": text }, until: null, refs: [] });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

// Stands in for a goal's page: it says where the link led.
function Arrived() {
  const at = useLocation();
  return <div data-testid="arrived">{at.pathname + at.search}</div>;
}

beforeEach(() => { window.localStorage.clear(); retries.baseMs = 0; });
afterEach(() => { vi.unstubAllGlobals(); retries.baseMs = 400; forgetNeeds(); });

// What GET /v1/needs answers in a test: set before the panel is drawn.
const needs: { current: unknown[] } = { current: [] };
beforeEach(() => { needs.current = []; });

function renderPanel(handler: (url: string, init?: RequestInit) => Response) {
  const calls: { url: string; init?: RequestInit }[] = [];
  // The one list of what needs the operator, which the report's rows take their buttons from, is read beside
  // the report: a handler that does not serve it answers an empty one.
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url.startsWith("/v1/needs")) return Promise.resolve(json({ needs: needs.current, count: needs.current.length }));
    if (url.startsWith("/v1/goals?") || url.startsWith("/v1/tasks?")) return Promise.resolve(json({ goals: [], tasks: [], total: 0 }));
    calls.push({ url, init });
    return Promise.resolve(handler(url, init));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<WorkReport />} />
          <Route path="/goals/:id" element={<Arrived />} />
          <Route path="/goals/:id/plan" element={<Arrived />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return calls;
}

test("the panel shows the report and sends since from the last visit", async () => {
  window.localStorage.setItem("mh:overview:last-visit", "2026-11-08T09:00:00.000Z");
  const calls = renderPanel(() => json({ report, written: true }));
  expect(await screen.findByText("Two goals are moving.")).toBeTruthy();
  expect(screen.getByTestId("report-row").textContent).toBe("Add exports: A pull request opened.");
  saysOnce(screen.getByTestId("work-report"));
  expect(screen.getByTestId("work-report-written").textContent).toContain("Written");
  const url = new URL(calls[0].url, "http://x");
  expect(url.pathname).toBe("/v1/overview/report");
  expect(url.searchParams.get("since")).toBe("2026-11-08T09:00:00.000Z");
  expect(Date.parse(window.localStorage.getItem("mh:overview:last-visit")!)).toBeGreaterThan(Date.parse("2026-11-08T09:00:00.000Z"));
});

test("a first visit asks for a report covering the last day", async () => {
  const calls = renderPanel(() => json({ report, written: true }));
  await screen.findByText("Two goals are moving.");
  const since = new URL(calls[0].url, "http://x").searchParams.get("since");
  expect(since).toBeTruthy();
  const age = Date.now() - Date.parse(since!);
  expect(age).toBeGreaterThanOrEqual(FIRST_LOOK_MS);
  expect(age).toBeLessThan(FIRST_LOOK_MS + 60_000);
});

test("the report is the first thing on the Overview", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(url.startsWith("/v1/overview/report") ? json({ report, written: false }) : json({ detail: "not here" }, 404)));
  render(<MantineProvider theme={theme}><MemoryRouter><Overview /></MemoryRouter></MantineProvider>);
  await screen.findByText("Two goals are moving.");
  const panel = screen.getByTestId("work-report");
  const follows = (a: Node, b: Node) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
  // The page's title, then the report, then everything else.
  expect(follows(screen.getByRole("heading", { name: "Overview" }), panel)).toBe(true);
  for (const label of ["Needs you", "Running", "Open goals"]) {
    for (const el of screen.getAllByText(label)) expect(follows(panel, el)).toBe(true);
  }
});

test("a failed refresh keeps the last report and says so", async () => {
  let n = 0;
  renderPanel(() => (n++ === 0 ? json({ report, written: false }) : json({ detail: "down" }, 400)));
  await screen.findByText("Two goals are moving.");
  // A task moved: the report is read again, as the work changed.
  await act(() => changed({ kinds: ["task"] }));
  expect((await screen.findByRole("alert")).textContent).toContain("Could not refresh the report");
  expect(screen.getByText("Two goals are moving.")).toBeTruthy();
});

test("a new report written is read at once", async () => {
  let n = 0;
  renderPanel(() => json({ report: n++ === 0 ? report : { ...report, headline: "One goal needs you." }, written: true }));
  await screen.findByText("Two goals are moving.");
  await act(() => changed({ kinds: ["report"] }));
  expect(await screen.findByText("One goal needs you.")).toBeTruthy();
});

test("a question shows its answer, and a 429 shows its message", async () => {
  let asked = 0;
  const calls = renderPanel((url) => {
    if (url.startsWith("/v1/overview/report")) return json({ report, written: false });
    return ++asked === 1
      ? json({ answer: "Exports merged today.", in_record: true })
      : json({ detail: "No more questions until the limit resets at 2026-11-10T00:00:00+00:00 (midnight UTC)." }, 429);
  });
  await screen.findByText("Two goals are moving.");
  const box = screen.getByLabelText("Ask a question about the goals and tasks");
  fireEvent.change(box, { target: { value: "What merged today?" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  expect(await screen.findByText("Exports merged today.")).toBeTruthy();
  const post = calls.find((c) => c.init?.method === "POST")!;
  expect(JSON.parse(String(post.init!.body)).question).toBe("What merged today?");

  fireEvent.change(box, { target: { value: "And yesterday?" } });
  const button = screen.getByRole("button", { name: "Ask" });
  fireEvent.click(button);
  // Busy from the press: a second press sends nothing.
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Asking…");
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("limit resets at 2026-11-10");
  expect(button.parentElement?.contains(failed)).toBe(true);
  expect(screen.queryByText("Exports merged today.")).toBeNull();
});

test("a row that needs the operator says what each step is and carries the button that does it", async () => {
  const needing = {
    ...report,
    needs_you: [
      { goal_id: "g-2", goal: "Keep tasks through compaction", what: "Check the context limits in the plan.", why: "Nothing starts until you sign off." },
      { goal_id: "g-3", goal: "Add imports", what: "Its pull request is ready.", why: "" },
    ],
    not_moving: [{ goal_id: "g-2", goal: "Keep tasks through compaction", why: "Its plan waits for you." }, { goal_id: "g-4", goal: "Add search", why: "It waits its turn." }],
  };
  needs.current = [
    { key: "approve_plan:g-2", asks: "Approve the plan", title: "", since: "", goal: "Keep tasks through compaction", what: "The plan is ready, with 16 new tasks. None of its tasks start until you approve it.", ref: "", action: "approve_plan", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2" },
    { key: "merge:t-1", asks: "Merge", title: "Imports", since: "", goal: "Add imports", what: "Imports: its pull request passed checks and review.", said: stated("Imports: its pull request passed checks and review."), ref: "mh:i-1", action: "merge", task_id: "t-1", pr_url: "https://github.com/o/r/pull/9", goal_id: "g-3", label: "mh:g-3" },
  ];
  const calls = renderPanel((url) =>
    url.startsWith("/v1/tasks/t-1") ? json({ id: "t-1", title: "Imports", status: "ready", pr_url: "https://github.com/o/r/pull/9", max_usd: "5" }) : json({ report: needing, written: true }));

  // The Needs you rows join once the list of needs and the tasks it names are read.
  await waitFor(() => expect(screen.getAllByTestId("report-row")).toHaveLength(4));
  // A goal already under Needs you is not said again under Waiting: four rows, not five.
  const rows = screen.getAllByTestId("report-row");
  expect(screen.queryByText("Not moving")).toBeNull();
  expect(screen.getByText("Waiting")).toBeTruthy();
  expect(within(rows[0]).getByRole("link", { name: "Keep tasks through compaction" }).getAttribute("href")).toBe("/goals/g-2");
  // Each button sits beside the sentence that says what it is for.
  const [approve] = within(rows[0]).getAllByTestId("report-action");
  expect(approve.textContent).toContain("The plan is ready, with 16 new tasks.");
  expect(within(approve).getByRole("button", { name: "Approve the plan" })).toBeTruthy();
  expect(await within(rows[1]).findByRole("button", { name: "Merge pull request #9" })).toBeTruthy();
  expect(within(rows[1]).getByText("Imports: its pull request passed checks and review.")).toBeTruthy();
  // The need's served sentence is drawn once, and its raw text is not drawn again under Details.
  expect(within(rows[1]).queryByTestId("said-details")).toBeNull();
  saysOnce(screen.getByTestId("work-report"));
  // The moving row asks nothing; a goal that needs nothing now gets the way to its page.
  expect(within(rows[2]).queryByTestId("report-actions")).toBeNull();
  expect(within(rows[3]).getByRole("link", { name: "Open the goal" }).getAttribute("href")).toBe("/goals/g-4");

  fireEvent.click(within(approve).getByRole("button", { name: "Approve the plan" }));
  expect((await screen.findByTestId("arrived")).textContent).toBe("/goals/g-2/plan?do=approve");
  expect(calls.some((c) => c.init?.method === "POST")).toBe(false);
});

test("the planner's fix to a plan is offered as Update the plan, with what it changes, and Dismiss comes last", async () => {
  const needing = { ...report, needs_you: [{ goal_id: "g-2", goal: "Keep tasks through compaction", what: "Check the plan.", why: "" }] };
  needs.current = [
    { key: "accept_fix:g-2", asks: "Update the plan", title: "", since: "", goal: "Keep tasks through compaction", what: "The planner drafted a fix for gaps in this goal's plan. Accepting it makes a new plan version.", ref: "", action: "accept_fix", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2", changes: ["Adds: track compaction after release"] },
  ];
  renderPanel(() => json({ report: needing, written: true }));

  const [step] = await screen.findAllByTestId("report-action");
  expect(step.textContent).toContain("The planner drafted a fix for gaps in this goal's plan.");
  const buttons = within(step).getAllByRole("button").map((b) => b.textContent);
  expect(buttons).toEqual(["Update the plan", "Dismiss"]);
  expect(within(step).queryByRole("button", { name: /Accept the fix|Approve the plan/ })).toBeNull();
});

test("a base branch that fails its checks is offered as Fix it, which starts its fix task", async () => {
  const needing = { ...report, needs_you: [{ goal_id: "g-2", goal: "Keep tasks through compaction", what: "The base fails.", why: "" }] };
  const said = "meta-harness's base branch fails 3 checks in the sandbox, before any task's change. Each task is told so, and one task can fix it.";
  needs.current = [
    { key: "fix_base:g-2", asks: "Fix the default branch", title: "", since: "", goal: "Keep tasks through compaction", what: said, ref: "", action: "fix_base", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2" },
  ];
  const calls = renderPanel((url) => (url.endsWith("/base-fix") ? json({ goal_id: "g-2", started: ["mh:1"] }) : json({ report: needing, written: true })));

  const [step] = await screen.findAllByTestId("report-action");
  // The sentence starts with a capital; the words are the need's own, so no fold repeats them.
  expect(step.textContent).toContain(`M${said.slice(1)}`);
  expect(within(step).queryByTestId("said-details")).toBeNull();
  fireEvent.click(within(step).getByRole("button", { name: "Fix it" }));
  await waitFor(() => expect(calls.some((c) => c.url === "/v1/goals/g-2/base-fix" && c.init?.method === "POST")).toBe(true));
});

test("GitHub's failed checks on the default branch can be rerun or fixed, with a link to the check", async () => {
  const needing = { ...report, needs_you: [{ goal_id: "g-2", goal: "Keep tasks through compaction", what: "Main fails.", why: "" }] };
  const link = "https://github.com/o/r/actions/runs/7";
  needs.current = [
    { key: "fix_base:g-2", asks: "Fix the default branch", title: "", since: "", goal: "Keep tasks through compaction", what: "r's default branch fails 1 GitHub check (tests).", ref: "", action: "fix_base", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2", rerun: true, link },
  ];
  const calls = renderPanel((url) => (url.endsWith("/base-rerun") ? json({ goal_id: "g-2", rerun: { "o/r": ["tests"] } }) : json({ report: needing, written: true })));

  const [step] = await screen.findAllByTestId("report-action");
  expect(within(step).getByRole("link", { name: "Open the check" }).getAttribute("href")).toBe(link);
  expect(within(step).getByRole("button", { name: "Fix it" })).toBeTruthy();
  fireEvent.click(within(step).getByRole("button", { name: "Rerun checks" }));
  await waitFor(() => expect(calls.some((c) => c.url === "/v1/goals/g-2/base-rerun" && c.init?.method === "POST")).toBe(true));
});

test("an answer carries the buttons for what it suggests, each beside the goal it is about", async () => {
  const actions = [
    { what: "", ref: "", action: "open_goal", says: "plan", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2", goal: "Keep tasks through compaction" },
    { what: "", ref: "", action: "approve_plan", task_id: "", pr_url: "", goal_id: "g-2", label: "mh:g-2", goal: "Keep tasks through compaction" },
  ];
  renderPanel((_url, init) =>
    init?.method === "POST" ? json({ answer: "Check the context limits in the plan, then approve it.", in_record: true, actions }) : json({ report, written: true }));
  await screen.findByText("Two goals are moving.");
  fireEvent.change(screen.getByLabelText("Ask a question about the goals and tasks"), { target: { value: "What should I follow up on?" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));

  const [open, approve] = await screen.findAllByTestId("answer-action");
  expect(open.textContent).toContain("Keep tasks through compaction");
  expect(within(open).getByRole("link", { name: "Open the plan" }).getAttribute("href")).toBe("/goals/g-2");
  fireEvent.click(within(approve).getByRole("button", { name: "Approve the plan" }));
  expect((await screen.findByTestId("arrived")).textContent).toBe("/goals/g-2/plan?do=approve");
});

test("an answer that suggests no step has no button", async () => {
  renderPanel((_url, init) => (init?.method === "POST" ? json({ answer: "Nothing is waiting.", in_record: true, actions: [] }) : json({ report, written: true })));
  await screen.findByText("Two goals are moving.");
  fireEvent.change(screen.getByLabelText("Ask a question about the goals and tasks"), { target: { value: "Anything waiting?" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));

  await screen.findByText("Nothing is waiting.");
  expect(screen.queryByTestId("answer-actions")).toBeNull();
});

test("a report the goals have moved past is not shown as how things stand, and it reads again when the work changes", async () => {
  let stale = true;
  const report = { headline: "Review button goal plan is ready for your approval.", moving: [], not_moving: [], needs_you: [], spend: "", finished: "", written_at: "2026-11-26T12:00:00Z" };
  vi.stubGlobal("fetch", (url: string) => {
    if (String(url).includes("/v1/overview/report")) return Promise.resolve(new Response(JSON.stringify({ report: stale ? report : { ...report, headline: "Two tasks are running." }, written: !stale, stale, coming: stale, note: stale ? "The next one comes soon." : null }), { status: 200, headers: { "Content-Type": "application/json" } }));
    return Promise.resolve(new Response(JSON.stringify({ needs: [] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><WorkReport /></MemoryRouter></MantineProvider>);
  expect((await screen.findByTestId("work-report-stale")).textContent).toBe("The goals have changed since Muxxy wrote this report. Muxxy is writing a new one.");
  expect(screen.queryByText("Review button goal plan is ready for your approval.")).toBeNull();
  stale = false;
  // A task changed: the stream tells the store, which reads the report again.
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  expect(await screen.findByText("Two tasks are running.")).toBeTruthy();
  expect(screen.queryByTestId("work-report-stale")).toBeNull();
});

test("the note and the Written line hold a formatted time, not an ISO one", async () => {
  const at = "2026-12-03T15:42:07.053627+00:00";
  renderPanel(() => json({ report: { ...report, written_at: at }, written: false, stale: true, coming: true, note: "The next report comes soon." }));
  expect(await screen.findByText("The next report comes soon.")).toBeTruthy();
  const written = screen.getByTestId("work-report-written").textContent ?? "";
  expect(written).toContain("Dec 3, 2026");
  expect(document.body.textContent).not.toContain("2026-12-03T");
});

test("a report that could not be written shows its sentence once and the error under Details", async () => {
  renderPanel(() => json({ report, written: false, error: "GatewayError: 502", said: { ...stated("Muxxy could not write a new report."), raw: "GatewayError: 502", raw_by: "outside" } }));
  await screen.findByText("Muxxy could not write a new report.");
  const panel = screen.getByTestId("work-report");
  expect(within(panel).getByTestId("said-details").textContent).toContain("GatewayError: 502");
  saysOnce(panel);
});
