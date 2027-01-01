// Created by the meta-harness in run t-62e6df5cc6d6:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { changed } from "../../data";
import { TaskPage } from "./TaskPage";
import { building, buildTask, ev, failing, issueLanes, laneRun, openIssue, planning, runTask, type World } from "./testIssue";

afterEach(() => {
  vi.unstubAllGlobals();
  // The page keeps whether its details are open, for the next task a person opens.
  window.localStorage.clear();
});

const REASON = "deploy failed on the merge commit";
const BASE = {
  id: "t", title: "Fix it", repo: "o/r", status: "failed", pr_url: null, external_ref: "github:o/r#7", depends_on: [], goal_id: null,
  status_reason: REASON, acceptance_checks: [], created_at: "2026-11-26T09:00:00Z", updated_at: "2026-11-26T10:00:00Z",
};
const standing = (over: object) => ({
  owner: "operator", situation: "failed", reason: REASON, ask: null, since: "2026-11-26T09:00:00Z", checked_at: "2026-11-26T10:00:00Z",
  attempts: 0, last_error: null, moves: ["retry", "cancel"], recommended: "retry", saw: "",
  diagnosis: { kind: "other:x", summary: "The task failed", cause: `Muxxy recorded: ${REASON}`, fix: "Retry it once the cause is fixed.", remedies: [], detail: REASON },
  ...over,
});

// task: what each read of the task answers, or a function that gives it. other: an answer of the test's own.
// links: other tasks the open page can go to.
function open(task: object | (() => object), events: object[] = [], other: (url: string) => Promise<Response> | null = () => null, links: string[] = []) {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    const own = other(url);
    if (own) return own;
    const body = url === "/v1/tasks/t" ? (typeof task === "function" ? task() : task) : url.startsWith("/v1/events") ? { events, latest_position: events.length } : { base: "", ticket: null, rounds: [], events: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks/t"]}>
        {links.map((id) => <Link key={id} to={`/tasks/${id}`}>to {id}</Link>)}
        <Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

// Opens the one checks step of the diagram, and the one workflow in it.
async function openWorkflow() {
  fireEvent.click(await screen.findByRole("button", { name: "Workflows" }));
  fireEvent.click(within(await screen.findByTestId("flow-closed-ci.yml")).getByRole("button"));
}
const retries = () => screen.queryAllByRole("button", { name: /^Retry/ });
const times = (text: string) => (document.body.textContent ?? "").split(text).length - 1;

test("a failed task's page draws its reason once, and the text as written is one click away", async () => {
  // A reason the cleaning shortens, so its text as written says more than the sentence.
  const raw = `${REASON} at 0123456789abcdef`;
  open({ ...BASE, status_reason: raw, standing: standing({ recommended: null, reason: raw, said: { raw, voices: { manager: "Its deploy failed on the merge commit." }, refs: [] } }) });
  const panel = await screen.findByTestId("task-manager-panel");
  // Only a fold holds the text as written; nothing else on the page repeats it.
  const folded = screen.queryAllByTestId("said-details");
  expect(folded.every((d) => d.textContent?.includes(raw))).toBe(true);
  expect(times(raw)).toBe(folded.length);
  expect(within(panel).getByText(/Deploy failed on the merge commit\./)).toBeTruthy();
  fireEvent.click(within(panel).getByRole("button", { name: "See the text as written" }));
  await waitFor(() => expect(screen.getAllByTestId("said-details")).toHaveLength(folded.length + 1));
  expect(times(raw)).toBe(folded.length + 1);
  expect(screen.queryByText(/What to do/)).toBeNull();
  expect(retries()).toHaveLength(1);
});

test("a set-aside task's page draws at most one Retry", async () => {
  open({ ...BASE, standing: standing({ owner: "planner", situation: "set_aside", moves: ["retry", "cancel"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(retries()).toHaveLength(1);
});

test("a canceled task offered retry shows one Retry", async () => {
  open({ ...BASE, status: "canceled", standing: standing({ situation: "canceled", moves: ["retry"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(retries()).toHaveLength(1);
});

test("what one waiting change's page showed does not stay on the next task's page", async () => {
  // One page serves every task, so going from one task to another, as a search or a link does, draws no new page.
  const approval = { waits: true, sent_back: false, needs: "sysadmin", why: "new_dev", yolo: false, presses: ["send_back"], merges: true };
  const row = (id: string) => ({ ...BASE, id, title: `Task ${id}`, status: "ready", pr_url: `https://github.com/o/r/pull/${id}`, approval, standing: standing({ situation: "merge_needs_approval", moves: ["cancel"], recommended: null }) });
  const shown = (id: string) => ({ task_id: id, state: "waits", needs: "sysadmin", why: "new_dev", authors: ["ana@example.com"], pr_url: null, head_sha: `head-of-${id}`, read_now: true, files: [], lines_added: 1, lines_removed: 0, protected_files: [], checks: null, waits_since: null, approved: null, sent_back: null, review: null, security_review: null, presses: ["send_back"] });
  const json = (body: object) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  open(row("t"), [], (url) => {
    const [, id, rest] = url.match(/^\/v1\/tasks\/([ab])(.*)$/) ?? [];
    return !id ? null : rest === "" ? json(row(id)) : rest === "/approval" ? json(shown(id)) : null;
  }, ["a", "b"]);
  // The comment as Send back's dialog opens with it, then the dialog closes with nothing sent.
  const comment = async (typed?: string) => {
    fireEvent.click(within(screen.getByTestId("approval-presses")).getByRole("button", { name: "Send back" }));
    const dialog = await screen.findByRole("dialog");
    const field = within(dialog).getByRole<HTMLTextAreaElement>("textbox");
    const { value } = field;
    if (typed) fireEvent.change(field, { target: { value: typed } });
    fireEvent.click(within(dialog).getAllByRole("button").find((button) => !/^Send back$/.test(button.textContent ?? ""))!);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    return value;
  };
  const on = async (id: string) => {
    fireEvent.click(screen.getByText(`to ${id}`));
    await screen.findByRole("heading", { name: `Task ${id}` });
    await screen.findByTestId("approval-presses");
  };
  await on("a");
  await on("b");
  await comment("Task b needs a test.");
  expect(await comment(), "the page keeps what was typed for its own task").toBe("Task b needs a test.");
  await on("a");
  expect(screen.queryByText(/got a new commit/)).toBeNull();
  expect(await comment()).toBe("");
  await on("b");
  expect(screen.queryByText(/got a new commit/)).toBeNull();
});

const cancels = () => screen.queryAllByRole("button", { name: /^Cancel (the )?task/ });

test("a task with no recommended move draws one Cancel, at the top of its page", async () => {
  open({ ...BASE, status: "running", status_reason: null, standing: standing({ owner: "workflow", situation: "working", moves: ["cancel"], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel task"]);
});

test("a task the Task Manager asks about draws its Cancel once, among the panel's moves", async () => {
  const held = { owner: "supervisor", situation: "budget_hold_raise", moves: ["raise_task_budget", "end_task", "cancel"], recommended: "raise_task_budget" };
  open({ ...BASE, status: "running", status_reason: null, standing: standing(held) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel the task"]);
});

test("a task the Task Manager owns shows its card and no failure box", async () => {
  open({ ...BASE, standing: standing({ owner: "supervisor", situation: "failure_unread", moves: [], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  await waitFor(() => expect(screen.getByTestId("task-details")).toBeTruthy());
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByText(/What to do/)).toBeNull();
  expect(retries()).toHaveLength(0);
});

test("a running task whose run has finished shows no Steer box and says what it waits for", async () => {
  const at = (position: number, event_type: string, payload: object) => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: "t:run-1", task_id: "t", payload });
  open({ ...BASE, status: "running", pr_url: "https://github.com/o/r/pull/1", status_reason: "" }, [
    at(1, "run_prompt", { kind: "task", prompt: "x" }),
    at(2, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
    at(3, "pull_request_checks", { state: "pending", failed: [] }),
  ]);
  const panel = await screen.findByTestId("between-runs");
  expect(panel.textContent).toContain("Checks running");
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
});

// An event of the task's run `run`, at a time early enough that a clock reads it as long ago.
const of = (run: string) => (position: number, event_type: string, payload: object) => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: run, task_id: "t", payload });

test("a running task whose review run is going shows no Steer box: a message would not reach the agent doing the work", async () => {
  const [one, two] = [of("t:run-1"), of("t:run-2")];
  open({ ...BASE, status: "running", pr_url: "https://github.com/o/r/pull/1", status_reason: "" }, [
    one(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" }),
    one(2, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
    two(3, "run_prompt", { kind: "review", run_id: "t:run-2", prompt: "x" }),
  ]);
  await screen.findByTestId("between-runs");
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
  expect(screen.getByLabelText("Question about the task")).toBeTruthy();
});

test("a running task with two attempts, one finished, still offers the Steer box", async () => {
  const [one, two] = [of("t:run-1"), of("t:run-2")];
  open({ ...BASE, status: "running", status_reason: "" }, [
    one(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" }),
    two(2, "run_prompt", { kind: "task", run_id: "t:run-2", prompt: "x" }),
    one(3, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
  ]);
  await screen.findByLabelText("Message to the agent");
  expect(screen.queryByTestId("between-runs")).toBeNull();
});

test("a running task the Task Manager has not looked at yet reads as going on its timeline", async () => {
  open({ ...BASE, status: "running", status_reason: "", standing: null, ended: false }, [of("t:run-1")(1, "run_prompt", { kind: "task", run_id: "t:run-1", prompt: "x" })]);
  const totals = await screen.findByTestId("path-totals");
  expect(totals.textContent).toContain("from start to now");
});

test("a named task is titled by its name, with its whole title under it", async () => {
  open({ ...BASE, name: "Fix the crash", title: "Fix the crash on save" });
  expect((await screen.findByRole("heading", { level: 1 })).textContent).toBe("Fix the crash");
  expect(screen.getByText("Fix the crash on save")).toBeTruthy();
});

test("a change to the task reads it again, and the page shows it", async () => {
  let status = "queued";
  open(() => ({ ...BASE, status, status_reason: null }));
  fireEvent.click(await screen.findByText("Show details"));
  await waitFor(() => expect(screen.getByTestId("task-details").textContent).toContain("Queued"));
  status = "running";
  await act(() => changed({ kinds: ["task"], task: "t" }));
  await waitFor(() => expect(screen.getByTestId("task-details").textContent).toContain("StatusWorking"));
});

test("Cancel task is busy from the press, and a refusal shows in its dialog", async () => {
  let refuse!: () => void;
  open({ ...BASE, status: "queued", status_reason: null, standing: standing({ situation: "queued", moves: ["cancel"], recommended: null }) }, [], (url) =>
    url === "/v1/tasks/t/cancel"
      ? new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The task has already started." }), { status: 409 }))))
      : null,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Cancel task" }));
  const dialog = await screen.findByRole("dialog");
  const confirm = within(dialog).getByRole("button", { name: "Cancel task" });
  fireEvent.click(confirm);
  // Busy in the same frame as the press: the dialog's own button spins, and its way out waits for the answer.
  expect(confirm.getAttribute("data-loading")).toBe("true");
  expect((within(dialog).getByRole("button", { name: "Keep the task" }) as HTMLButtonElement).disabled).toBe(true);
  refuse();
  const failed = await within(dialog).findByTestId("confirm-failed");
  expect(failed.textContent).toContain("The task has already started.");
  expect(failed.textContent).toContain("Nothing changed.");
});

// The server serves another user's task to a sysadmin with `mine` false and no move (tasks/service.py).
const working = { owner: "workflow", situation: "working", recommended: null };
const running = { ...BASE, status: "running", status_reason: null };

test("the owner's running task draws its Cancel and its question box", async () => {
  open({ ...running, mine: true, standing: standing({ ...working, moves: ["cancel"] }) });
  await screen.findByTestId("task-manager-panel");
  expect(cancels().map((button) => button.textContent)).toEqual(["Cancel task"]);
  expect(screen.getByLabelText("Question about the task")).toBeTruthy();
});

test("a running task its reader may not change draws none of its controls", async () => {
  open({ ...running, mine: false, standing: standing({ ...working, moves: [] }) });
  await screen.findByTestId("task-manager-panel");
  expect((await screen.findByTestId("read-only")).textContent).toMatch(/^Read only\. Only /);
  expect(cancels()).toHaveLength(0);
  expect(retries()).toHaveLength(0);
  expect(screen.queryByLabelText("Question about the task")).toBeNull();
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
});

const queued = { ...BASE, status: "queued", status_reason: null };

test("the owner's queued task offers its attempts to set", async () => {
  open({ ...queued, mine: true, standing: standing({ situation: "queued", moves: ["cancel"], recommended: null }) });
  expect((await screen.findAllByLabelText("Attempts at once")).length).toBeGreaterThan(0);
});

test("a queued task its reader may not change offers no attempts to set", async () => {
  open({ ...queued, mine: false, standing: standing({ situation: "queued", moves: [], recommended: null }) });
  await screen.findByTestId("task-manager-panel");
  expect(screen.queryAllByLabelText("Attempts at once")).toHaveLength(0);
  expect(cancels()).toHaveLength(0);
});

test("a job with no log opens its row, and the page does not then scroll the tabs to the top", async () => {
  const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
  localStorage.setItem("mh:task-steps-view", "diagram");
  const at = (position: number, event_type: string, payload: object) => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: "t:run-1", task_id: "t", payload });
  const checks = {
    repo: "o/r", number: 9, sha: "abc", of: "pull_request", state: "pending", passed: 0, failed: [], total: 2, usual_seconds: 20,
    checks: [
      { name: "tests", status: "in_progress", ended: null, started_at: "2026-11-26T09:00:00Z", completed_at: null, seconds: null, usual_seconds: 20, url: "https://github.com/o/r/runs/tests" },
      { name: "scan", status: "queued", ended: null, started_at: null, completed_at: null, seconds: null, usual_seconds: 10, url: null },
    ],
    flows: [{ name: "ci", path: "ci.yml", jobs: [{ id: "tests", needs: [], checks: ["tests"] }, { id: "scan", needs: ["tests"], checks: ["scan"] }] }],
  };
  try {
    open({ ...BASE, status: "running", pr_url: "https://github.com/o/r/pull/9", status_reason: "" }, [
      at(1, "run_prompt", { kind: "task", prompt: "x" }),
      at(2, "attempt_finished", { attempt: 1, decision: "finished", spent_usd: 0 }),
      at(3, "pull_request_opened", { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
    ], (url) => url.startsWith("/v1/pulls/t/checks")
      ? Promise.resolve(new Response(JSON.stringify(checks), { status: 200, headers: { "Content-Type": "application/json" } }))
      : null);
    await openWorkflow();
    const job = screen.getByTestId("flow-scan");
    scroll.mockClear();
    fireEvent.click(job);
    await screen.findByTestId("check-scan");
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    const blocks = scroll.mock.calls.map((call) => (call[0] as { block?: string } | undefined)?.block);
    expect(blocks).toContain("center");
    expect(blocks).not.toContain("start");
  } finally {
    scroll.mockRestore();
  }
});

test("a job with no log on an earlier commit lands on the Checks tab at that commit", async () => {
  localStorage.setItem("mh:task-steps-view", "diagram");
  const checks = (sha: string) => ({
    repo: "o/r", number: 9, sha, newest: "c2", of: "pull_request", state: "failed", passed: 0, failed: ["scan"], total: 1, usual_seconds: 20,
    checks: [{ name: "scan", status: "completed", ended: "failed", started_at: null, completed_at: null, seconds: 5, usual_seconds: 10, url: null }],
    flows: [{ name: "ci", path: "ci.yml", jobs: [{ id: "scan", needs: [], checks: ["scan"] }] }],
  });
  const at = of("t:run-1");
  const asked: string[] = [];
  open({ ...BASE, pr_url: "https://github.com/o/r/pull/9" }, [
    at(1, "pull_request_opened", { pr_url: "https://github.com/o/r/pull/9", files: ["a"] }),
    at(2, "pull_request_checks", { state: "failed", failed: ["scan"], head_sha: "c1" }),
    at(3, "run_prompt", { kind: "fix", run_id: "t:run-1", prompt: "x" }),
  ], (url) => {
    if (!url.startsWith("/v1/pulls/t/checks")) return null;
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(checks(new URL(url, "http://muxxy").searchParams.get("sha") ?? "c2")), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  await openWorkflow();
  fireEvent.click(screen.getByTestId("flow-scan"));
  await screen.findByTestId("check-scan");
  expect(screen.getByTestId("checks-summary").textContent).toContain("pull request #9's earlier commit, c1");
  expect(new Set(asked)).toEqual(new Set(["/v1/pulls/t/checks?sha=c1"]));
});

// An issue's page: its planning runs and its build, whichever of them the address names.
const spoken = (kinds: ("plan" | "task")[], task: string | null = null) => act(async () => { await changed({ kinds, task, goal: "g" }); });
const title = () => screen.findByRole("heading", { level: 1 });
const badge = () => screen.getByTestId("page-status").textContent;
const planned = (): World => ({ tasks: { p: runTask("running") }, lanes: issueLanes([laneRun("p", 0, null)]), events: planning().slice(0, 4), issue: { shown: "planning" } });

test("a planning run that ends leaves the issue's badge, its title and the build's cost alone", async () => {
  const world: World = { tasks: { p: runTask("closed"), q: runTask("running", "q"), b: buildTask("failed") }, lanes: issueLanes([laneRun(), laneRun("q", 1000, null)], "b"), events: [...planning(), ...building(), ...failing(), ...planning("q", 1000).slice(0, 3)], issue: { shown: "planning" }, spend: { b: "3.67", p: "0.64", q: "0.64" } };
  const { say } = openIssue(world, "/tasks/b");
  await waitFor(() => expect(badge()).toBe("Planning"));
  await waitFor(() => expect(screen.getByTestId("issue-cost").textContent).toBe("Planning $0.64. Building $3.67."));
  // The run's own end, as the stream tells it, before the goal says what the issue does next.
  say([ev("q", "attempt_finished", 1040, { attempt: 1, tier: "plan", candidate: "", decision: "finished", spent_usd: "0.64" }, "q:run-1"), ev("q", "task_status_changed", 1048, { from: "running", to: "closed", reason: "The planning run finished" })]);
  await waitFor(() => expect(screen.getByTestId("issue-cost").textContent).toBe("Planning $1.28. Building $3.67."));
  expect(badge()).toBe("Planning");
  expect((await title()).textContent).toBe("Add a dark mode");
});

test("a build that joins an open page shows from its first step, with no step missing, and its own later ones after it", async () => {
  const world = planned();
  const { say, streams } = openIssue(world, "/tasks/p?issue=github:o/r%237");
  await screen.findByTestId("lane-planner-0");
  const steps = building();
  const rest = planning().slice(4);
  // The plan's last events reach the page after the build's first ones happened, so they are newer than those.
  Object.assign(world, { tasks: { p: runTask("closed"), b: buildTask("running") }, lanes: issueLanes([laneRun()], "b"), events: [...world.events, ...steps] });
  say(rest);
  await spoken(["plan", "task"]);
  const lane = within(await screen.findByTestId("lane-builder-0"));
  await waitFor(() => expect(lane.getAllByTestId(/^list-step-/).map((step) => step.textContent)).toEqual([expect.stringMatching(/Queued/), expect.stringMatching(/Task run/)]));
  // The stream starts again for both, and what it sends next lands in the build's lane.
  await waitFor(() => expect(streams.filter((stream) => stream.live).map((stream) => stream.url.searchParams.get("task_id"))).toContain("b,p"));
  say([ev("b", "pull_request_opened", 700, { pr_url: "https://github.com/o/r/pull/9", files: ["a"] })]);
  await waitFor(() => expect(lane.getByText(/Pull request #9 opened/)).toBeTruthy());
  expect(within(screen.getByTestId("lane-planner-0")).queryByText(/Pull request/)).toBeNull();
});

test("every tab, and each link to a part of the page, keeps the issue its address names", async () => {
  const world: World = { tasks: { p: runTask("closed"), b: buildTask("failed", { pr_url: "https://github.com/o/r/pull/9" }) }, lanes: issueLanes([laneRun()], "b"), events: [...planning(), ...building(), ...failing()] };
  const { place } = openIssue(world, "/tasks/p?issue=github%3Ao%2Fr%237");
  await screen.findByTestId("lane-builder-0");
  const query = () => new URLSearchParams(place.now.split("?")[1]);
  for (const name of ["Changes", "Checks", "Reviews", "Spend", "Terminal", "Timeline"]) {
    fireEvent.click(screen.getByRole("radio", { name: new RegExp(`^${name}`) }));
    await waitFor(() => expect(query().get("tab")).toBe(name.toLowerCase()));
    expect(query().get("issue"), name).toBe("github:o/r#7");
  }
  // A step that opens its run's terminal.
  fireEvent.click(await within(screen.getByTestId("lane-builder-0")).findByText(/^Task run/));
  fireEvent.click(await screen.findByRole("button", { name: "Open its terminal" }));
  expect([query().get("run"), query().get("issue"), place.now.split("?")[0]]).toEqual(["b:run-1", "github:o/r#7", "/tasks/p"]);
});

test("an issue planned again after a failed build follows the new run, and offers no Retry of the build", async () => {
  const world: World = { tasks: { p: runTask("closed"), b: buildTask("failed") }, lanes: issueLanes([laneRun()], "b"), events: [...planning(), ...building(), ...failing()], issue: { shown: "planning" } };
  openIssue(world, "/tasks/b");
  await waitFor(() => expect(retries().length).toBeGreaterThan(0));
  expect(badge()).toBe("Failed");
  world.events = [...world.events, ...planning("q", 1000).slice(0, 3)];
  Object.assign(world, { tasks: { ...world.tasks, q: runTask("running", "q") }, lanes: issueLanes([laneRun(), laneRun("q", 1000, null)], "b") });
  await spoken(["plan", "task"]);
  await screen.findByTestId("lane-planner-1");
  await waitFor(() => expect(badge()).toBe("Planning"));
  expect(retries()).toHaveLength(0);
});

test("a card with no status leaves the badge out, and its sentence stands alone", async () => {
  openIssue({ ...planned(), issue: { shown: null, says: "The goal's budget is spent." } }, "/tasks/p?issue=github:o/r%237");
  await waitFor(() => expect(screen.getByTestId("issue-says").textContent).toContain("The goal's budget is spent."));
  expect(screen.queryByTestId("page-status")).toBeNull();
});

test("an issue that left its goal says why", async () => {
  openIssue({ ...planned(), lanes: issueLanes([laneRun("p", 0, null)], null, "This issue is no longer in this goal.") }, "/tasks/p?issue=github:o/r%237");
  await waitFor(() => expect(screen.getByTestId("issue-says").textContent).toContain("This issue is no longer in this goal."));
});

// A run given these issues, or none, and the issues its approved plan created.
const other = (n: number, title: string | null = null) => ({ ref: `github:o/r#${n}`, title, task_id: null });
const given = (...issues: number[]) => issues.map((n) => other(n, n === 7 ? "Add a dark mode" : null));
const links = () => within(screen.getByTestId("planned-issues")).getAllByRole("link").filter((link) => link.getAttribute("href")!.startsWith("/")).map((link) => [link.textContent, link.getAttribute("href")]);

test("the page of a run that plans one issue is that issue's: its title, and its key in the details", async () => {
  openIssue(planned(), "/tasks/p");
  expect((await title()).textContent).toBe("Add a dark mode");
  expect(screen.queryByText("Plan the goal")).toBeNull();
  expect(screen.queryByTestId("planned-issues")).toBeNull();
  fireEvent.click(screen.getByText("Show details"));
  expect(screen.getByTestId("task-details").textContent).toMatch(/Issue\s*o\/r#7/);
  expect(document.body.textContent).not.toContain("plan:g:p");
});

test("the page of a run that plans several issues is named by how many, and links each issue's page", async () => {
  const world = { ...planned(), lanes: { runs: [laneRun("p", 0, null, { given: given(7, 8) })] } };
  const { place } = openIssue(world, "/tasks/p");
  expect((await title()).textContent).toBe("Plan for 2 issues");
  expect(links()).toEqual([["Add a dark mode", "/tasks/p?issue=github%3Ao%2Fr%237"], ["o/r#8", "/tasks/p?issue=github%3Ao%2Fr%238"]]);
  // The link keeps the run's address, and its page is the issue's.
  world.lanes = issueLanes(world.lanes.runs) as typeof world.lanes;
  fireEvent.click(screen.getByRole("link", { name: "Add a dark mode" }));
  await waitFor(async () => expect((await title()).textContent).toBe("Add a dark mode"));
  expect(place.now).toBe("/tasks/p?issue=github%3Ao%2Fr%237");
});

test("the page of a run that was given no issue is named after its goal, and links each issue its plan created", async () => {
  const world = { ...planned(), lanes: { runs: [laneRun("p", 0, null, { given: [] })] } };
  openIssue(world, "/tasks/p");
  await waitFor(async () => expect((await title()).textContent).toBe("Plan for The goal"));
  expect(screen.queryByTestId("planned-issues")).toBeNull();
  world.lanes = { runs: [laneRun("p", 0, 48, { given: [], created: [other(8, "Store the theme"), other(9, "Add the switch")] })] };
  await spoken(["plan"]);
  await waitFor(() => expect(links()).toEqual([["Store the theme", "/tasks/p?issue=github%3Ao%2Fr%238"], ["Add the switch", "/tasks/p?issue=github%3Ao%2Fr%239"]]));
});

test("a planning run whose lanes cannot be read keeps its own name, and shows no ref of Muxxy's own", async () => {
  openIssue({ ...planned(), tasks: { p: runTask("running", "p", { title: "Plan: Watch a label" }) }, lanes: 404 }, "/tasks/p");
  expect((await title()).textContent).toBe("Plan: Watch a label");
  fireEvent.click(screen.getByText("Show details"));
  expect(screen.queryByText("Issue")).toBeNull();
  expect(document.body.textContent).not.toContain("plan:g:p");
});

const cancellable = { standing: standing({ owner: "workflow", situation: "working", moves: ["cancel"], recommended: null }) };

test.each([
  ["no other issue", given(7), "This stops the planning run. Muxxy keeps what the run drafted."],
  ["one other issue", given(7, 8), "This stops the planning run. It also plans o/r#8, so that stops too. Muxxy keeps what the run drafted."],
  ["two other issues", given(8, 7, 9), "This stops the planning run. It also plans o/r#8 and o/r#9, so they stop too. Muxxy keeps what the run drafted."],
])("Stop planning, on the page of an issue whose run plans %s, says what it stops and cancels the run", async (_, issues, says) => {
  const { asked } = openIssue({ ...planned(), tasks: { p: runTask("running", "p", cancellable) }, lanes: issueLanes([laneRun("p", 0, null, { given: issues })]) }, "/tasks/p?issue=github:o/r%237");
  fireEvent.click(await screen.findByRole("button", { name: "Stop planning" }));
  expect(cancels()).toHaveLength(0);
  const dialog = within(await screen.findByRole("dialog"));
  expect(dialog.getByText(says)).toBeTruthy();
  fireEvent.click(dialog.getByRole("button", { name: "Stop planning" }));
  await waitFor(() => expect(asked).toContain("/v1/tasks/p/cancel"));
});

test("while the review of a plan works, its Cancel keeps its own words", async () => {
  openIssue({
    ...planned(), tasks: { p: runTask("closed"), r: runTask("running", "r", { ...cancellable, external_ref: "plan-review:g:52" }) },
    lanes: issueLanes([laneRun(), laneRun("r", 60, null, { kind: "plan_review" })]), events: planning(),
  }, "/tasks/p");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel task" }));
  expect(within(await screen.findByRole("dialog")).getByText(/This stops the agent's run and cancels the task/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Stop planning" })).toBeNull();
});

test.each([404, 422])("a lanes read that answers %i draws the task's own page, with no lanes", async (status) => {
  openIssue({ tasks: { b: buildTask("failed") }, lanes: status, events: [...building(), ...failing()], spend: { b: "3.67" } }, "/tasks/b");
  await waitFor(() => expect(screen.getByTestId("path-totals").textContent).toMatch(/from start to end: .*1 run · \$3\.67/));
  expect(screen.queryByTestId(/^lane-/)).toBeNull();
  expect(badge()).toBe("Failed");
  expect(retries()).toHaveLength(1);
});

test("a task with no goal asks for no lanes, and draws its own page", async () => {
  const { asked } = openIssue({ tasks: { b: buildTask("failed", { goal_id: null }) }, lanes: 404, events: [...building(), ...failing()] }, "/tasks/b");
  await screen.findByTestId("path-totals");
  expect(screen.queryByTestId(/^lane-/)).toBeNull();
  expect(asked.filter((url) => url.includes("/lanes"))).toEqual([]);
});

test("the Terminal heads each task's lines with its name, the planning run first, and the Spend tab lists its report above the build's", async () => {
  openIssue({ tasks: { p: runTask("closed"), b: buildTask("failed") }, lanes: issueLanes([laneRun()], "b"), events: [...planning(), ...building(), ...failing()], spend: { p: "0.64", b: "3.67" } }, "/tasks/b?tab=terminal");
  await waitFor(() => expect(document.body.textContent).toMatch(/── Planning run ──[\s\S]*── Build ──/));
  fireEvent.click(screen.getByRole("radio", { name: "Spend" }));
  await waitFor(() => expect(screen.getAllByRole("heading", { level: 2 }).map((found) => found.textContent)).toEqual(["Planning run", "Build"]));
  await waitFor(() => expect(screen.getAllByTestId("spend-totals").map((found) => found.textContent)).toEqual([expect.stringContaining("$0.64 spent"), expect.stringContaining("$3.67 spent")]));
});
