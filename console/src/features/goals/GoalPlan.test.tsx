import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { MemoryRouter, RouterProvider, createMemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import type { Goal, GoalPlan as Plan, PlanDraft, PlanItem } from "../../api";
import { changed, forget } from "../../data";
import { dateTimeWithZone } from "../../display";
import { planSentence, tasksOf } from "./PlanReview";
import { theme } from "../../theme";
import { ApprovedPlan, GoalPlan, inOrder, splitBody, plannedIn, planningFor, stagesOf } from "./GoalPlan";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  replanSaid = undefined;
});

// What the planner says beside its answer to Plan again, when the run did not start (planner/plan_api.py replan).
let replanSaid: string[] | undefined;

const GOAL = { id: "g-1", title: "Add exports", statement: "Let users export.", repos: ["o/a"], label: "meta-harness:goal-g-1", status: "planning", moves: ["cancel", "change", "follow_up"] } as Goal;

function draft(draft_id: string, depends_on: string[] = [], body = `Build ${draft_id}.\n\n## Acceptance checks\n\n- make test`): PlanDraft {
  return { draft_id, repo: "o/a", title: `Build ${draft_id}`, body, labels: [], depends_on };
}

function planned(fields: Partial<NonNullable<Plan["plan"]>> = {}, top: Partial<Plan> = {}): Plan {
  return {
    goal_id: "g-1", status: "planning", planning_task_id: null, approved_at: null, label: "meta-harness:goal-g-1",
    plan: { version: 1, drafts: [draft("ui", ["api"]), draft("api", ["store"]), draft("store")], invalid: [], source: "planned", task_id: "t-plan", note: null, created: {}, created_by: "planner", created_at: "2026-11-10T10:00:00Z", ...fields },
    ...top,
  };
}

// The decision the planner serves with a plan (planner/actions.py plan_decision), as far as these tests need it:
// whether the plan is still decided, Approve while it can be, Plan again, and the drafting note at the goal's
// autonomy. A plan given its own decision keeps what it says.
function served(p: Plan, goal: Goal = GOAL): Plan {
  const planning = p.status === "planning";
  const drafting = !!p.planning_task_id;
  const plan = p.plan;
  const yolo = goal.autonomy === "yolo";
  const approve = planning && !!plan && !drafting && plan.invalid.length === 0 ? [{ action: "approve_plan" as const, label: "Approve and start" }] : [];
  const again = (planning && !!plan && !drafting) || (!planning && !!p.approved_at && ["active", "stalled"].includes(p.status)) ? [{ action: "replan" as const, label: "Plan again" }] : [];
  const shown = plan ? (yolo && plan.invalid.length ? `Version ${plan.version} had problems, so Muxxy is planning again. ` : `Version ${plan.version} stays below until the new one is ready. The new one then shows here by itself. `) : "";
  const next = yolo ? "Muxxy approves the plan itself and starts its tasks. It stops only at the budget, or at a serious problem it cannot fix." : plan ? "No task starts until you approve a plan." : "No task starts until you approve its plan.";
  return {
    ...p,
    decision: {
      // While the planner drafts, the server's sentence for it (planner/actions.py).
      state: planning ? (drafting ? (plan ? "improving" : "drafting") : "ready") : "approved",
      says: planning && drafting ? (plan ? `The planner is revising the plan. It has ${plan.drafts.length} ${plan.drafts.length === 1 ? "task" : "tasks"} so far.` : "The planning run is writing the plan.") : "",
      buttons: [...approve, ...again], planning,
      review_first: false, review_button: null, review_again: null,
      note: planning && drafting ? shown + next : "",
      ...p.decision,
    },
  };
}

const answer = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// A send a test makes fail: the answer to give it, or null to answer it as the planner does.
type Fail = (url: string, method: string) => Promise<Response> | null;

// Answers the page's reads and sends as the planner does, keeping each new version, and records what was asked.
function serve(first: Plan, goal: Goal = GOAL, issues?: { ref: string; title: string }[] | "fail", fail?: Fail) {
  const asked: { url: string; method: string; body: any }[] = [];
  let now = first;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    asked.push({ url, method, body });
    const failed = fail?.(url, method);
    if (failed) return failed;
    if (issues && url.includes("/issues")) {
      if (issues === "fail") return Promise.resolve(new Response(JSON.stringify({ detail: "tracker down" }), { status: 502, headers: { "Content-Type": "application/json" } }));
      const list = issues.map((i, n) => ({ ...i, number: n + 1, labels: [], updated_at: "2026-11-10T10:00:00Z", held_by: null }));
      return Promise.resolve(new Response(JSON.stringify({ issues: list, total: list.length, next_cursor: null }), { status: 200, headers: { "Content-Type": "application/json" } }));
    }
    if (method === "PUT") now = planned({ ...now.plan, version: now.plan!.version + 1, drafts: body.drafts, items: body.items ?? now.plan!.items, source: "edited", created_by: "dave" });
    if (url.endsWith("/replan")) now = { ...now, planning_task_id: "t-plan-2" };
    if (url.endsWith("/approve")) now = { ...now, status: "active", approved_at: "2026-11-10T11:00:00Z" };
    const said = url.endsWith("/replan") && replanSaid ? { said: replanSaid } : {};
    return Promise.resolve(new Response(JSON.stringify({ ...served(now, goal), ...said }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

function show(first: Plan, goal: Goal = GOAL, issues?: { ref: string; title: string }[] | "fail", fail?: Fail) {
  const asked = serve(first, goal, issues, fail);
  const approved: number[] = [];
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter>
        <GoalPlan goal={goal} onApproved={() => approved.push(1)} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return { asked, approved };
}

// The plan under a data router, as the console runs it, so leaving it with edits asks first.
function showLeaving(first: Plan, fail?: Fail) {
  const asked = serve(first, GOAL, undefined, fail);
  const router = createMemoryRouter(
    [
      { path: "/goals/g-1/plan", element: <GoalPlan goal={GOAL} onApproved={() => undefined} /> },
      { path: "/goals", element: <p>Goals list</p> },
    ],
    { initialEntries: ["/goals/g-1/plan"] },
  );
  render(
    <MantineProvider theme={theme}>
      <RouterProvider router={router} />
    </MantineProvider>,
  );
  return { asked, router };
}

// Renames the store task, which leaves the plan with an edit not saved yet.
async function editStore() {
  fireEvent.click(await screen.findByRole("button", { name: "Edit store" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit store" });
  fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Build the store, with indexes" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Keep the change" }));
  await screen.findByText("Edits not saved yet");
}

const lostPut: Fail = (_url, method) => (method === "PUT" ? Promise.reject(new TypeError("Failed to fetch")) : null);

test("while the planning task drafts, the page says so and links to its run", async () => {
  show({ ...planned(), plan: null, planning_task_id: "t-plan" });
  expect(await screen.findByText("The planning run is writing the plan.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the planning run" }).getAttribute("href")).toBe("/tasks/t-plan");
  expect(screen.queryByRole("button", { name: "Approve the plan" })).toBeNull();
});

test("the planner's time is told: how long it has planned, then how long the plan took and has waited", () => {
  const at = (minutes: number) => Date.parse("2026-11-22T10:00:00Z") + minutes * 60_000;
  expect(planningFor("2026-11-22T10:00:00Z", at(4))).toBe("Planning for 4 minutes. ");
  expect(planningFor(null, at(4))).toBe("");
  const plan = { source: "planned", created_at: "2026-11-22T10:06:00Z" };
  expect(plannedIn(plan, "2026-11-22T10:00:00Z", false, at(20))).toBe("Planned in 6 minutes, waiting 14 minutes for your approval. ");
  // A planner that does not say when it was asked, and a plan the operator edited.
  expect(plannedIn(plan, null, false, at(20))).toBe("Waiting 14 minutes for your approval. ");
  expect(plannedIn({ ...plan, source: "edited" }, "2026-11-22T10:00:00Z", false, at(20))).toBe("");
  expect(plannedIn(plan, "2026-11-22T10:00:00Z", true, at(20))).toBe("");
});

test("the plan shows each draft in the order the work can be done, with its checks set apart", async () => {
  show(planned());
  await screen.findByTestId("draft-store");
  const cards = screen.getAllByTestId(/^draft-/).map((c) => c.getAttribute("data-testid"));
  expect(cards).toEqual(["draft-store", "draft-api", "draft-ui"]);
  const api = screen.getByTestId("draft-api");
  // What the agent is asked to build stays folded until it is asked for: the plan reads as a short list.
  expect(within(api).queryByText("Acceptance checks")).toBeNull();
  fireEvent.click(within(api).getByRole("button", { name: "Show the details of api" }));
  expect(within(api).getByText("Acceptance checks")).toBeTruthy();
  expect(api.textContent).toContain("- make test");
  expect(api.textContent).toContain("Waits onstore");
  expect(screen.getByTestId("plan-order").textContent).toContain("store");
  expect(screen.getByText(/Version 1, made by the planner/)).toBeTruthy();
  // The order of work says how much can run side by side.
  expect(screen.getByTestId("plan-order").textContent).toContain("3 tasks. 1 can start at once");
  expect(screen.getByRole("link", { name: "Open the planning run" }).getAttribute("href")).toBe("/tasks/t-plan");
});

test("an invalid plan lists its reasons in plain words and can't be approved", async () => {
  show(planned({ invalid: ["api: depends on ghost, which is no draft and no issue (owner/repo#number)"], invalid_said: ['"Build api" waits on something that isn\'t in the plan.'] }));
  expect(await screen.findByText("This plan can't be approved yet")).toBeTruthy();
  expect(screen.getByText(/"Build api" waits on something that isn't in the plan/)).toBeTruthy();
  // What the planning model is told, with its draft ids, is not what a person reads.
  expect(screen.queryByText(/depends on ghost/)).toBeNull();
  // The plan's decision offers no approval for it, so none is drawn.
  expect(screen.queryByRole("button", { name: "Approve the plan" })).toBeNull();
  // Its own button opens the dialog that asks for a new one.
  fireEvent.click(within(screen.getByTestId("plan-invalid")).getByRole("button", { name: "Ask for a new plan" }));
  expect(await screen.findByRole("dialog", { name: "Ask for a new plan" })).toBeTruthy();
});

test("a task with no acceptance checks says so with the button that edits it", async () => {
  show(planned({ drafts: [{ ...draft("store"), body: "Build the store." }] }));
  const card = within(await screen.findByTestId("draft-store"));
  expect(card.getByText(/No acceptance checks: the body needs/)).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Edit store to add its checks" }));
  expect(within(await screen.findByRole("dialog", { name: "Edit store" })).getByLabelText("Body")).toBeTruthy();
});

test("while the planner writes a new version, the last version's problems are not shown", async () => {
  const invalid = { invalid: ["jira:VL-1: is replaced by gone-draft, which is no draft of the plan"], invalid_said: ["The plan splits VL-1 into tasks it doesn't have. Plan again to fix it."] };
  show(planned(invalid, { planning_task_id: "t-plan-2", planning_asked_at: "2026-11-10T10:05:00Z" } as Partial<Plan>));
  await screen.findByTestId("plan-drafting");
  expect(screen.queryByTestId("plan-invalid")).toBeNull();
  expect(screen.queryByText(/splits VL-1/)).toBeNull();
  cleanup();

  // At YOLO the drafting line says, once, that the last version had problems and Muxxy is planning again.
  show(planned(invalid, { planning_task_id: "t-plan-2", planning_asked_at: "2026-11-10T10:05:00Z" } as Partial<Plan>), { ...GOAL, autonomy: "yolo" } as Goal);
  const drafting = await screen.findByTestId("plan-drafting");
  expect(drafting.textContent).toContain("Version 1 had problems, so Muxxy is planning again.");
  expect(screen.queryByTestId("plan-invalid")).toBeNull();
});

test("at YOLO, a version Muxxy is about to plan again says so in place of asking", async () => {
  const invalid = { invalid: ["x"], invalid_said: ["The plan splits VL-1 into tasks it doesn't have. Plan again to fix it."] };
  show(planned(invalid, { decision: { state: "cannot_approve", says: "Muxxy is planning again.", buttons: [], acts: "replan" } } as Partial<Plan>), { ...GOAL, autonomy: "yolo" } as Goal);
  const box = await screen.findByTestId("plan-invalid");
  expect(within(box).getByText("This version had problems. Muxxy is planning again.")).toBeTruthy();
  expect(within(box).getByText(/splits VL-1/)).toBeTruthy();
  // It ends by itself: there is nothing to press.
  expect(within(box).queryByRole("button")).toBeNull();
});

test("an edit is held until saved as the next version, and the plan can't be approved before that", async () => {
  const { asked } = show(planned());
  fireEvent.click(await screen.findByRole("button", { name: "Edit store" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit store" });
  fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Build the store, with indexes" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Keep the change" }));

  expect(await screen.findByText("Edits not saved yet")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Approve the plan" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Remove ui" }));
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));

  await waitFor(() => expect(asked.some((a) => a.method === "PUT")).toBe(true));
  const put = asked.find((a) => a.method === "PUT")!;
  expect(put.url).toBe("/v1/goals/g-1/plan");
  expect(put.body.drafts.map((d: PlanDraft) => [d.draft_id, d.title])).toEqual([["api", "Build api"], ["store", "Build the store, with indexes"]]);
  expect(await screen.findByText(/Version 2, edited by dave/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Approve the plan" }) as HTMLButtonElement).disabled).toBe(false);
});

test("a refused save says why beside Save and that nothing changed, and keeps the edits", async () => {
  show(planned(), GOAL, undefined, (_url, method) => (method === "PUT" ? answer({ detail: "The plan changed since you opened it." }, 409) : null));
  await editStore();
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));

  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(`The plan changed since you opened it. ${NOTHING_CHANGED}`);
  expect(screen.getByRole("button", { name: "Save as version 2" }).parentElement?.contains(failed)).toBe(true);
  expect(screen.getByText("Edits not saved yet")).toBeTruthy();
  expect(screen.getAllByText("Build the store, with indexes").length).toBeGreaterThan(0);
});

test("a save with no answer says Muxxy may have saved the plan, with Details, and keeps the edits", async () => {
  show(planned(), GOAL, undefined, lostPut);
  await editStore();
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));

  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  expect(screen.getByText("Edits not saved yet")).toBeTruthy();
});

test("Save from the leave prompt when the plan's save gets no answer says Muxxy may have saved it, never that it saved nothing", async () => {
  const { router } = showLeaving(planned(), lostPut);
  await editStore();

  await act(() => router.navigate("/goals"));
  const prompt = await screen.findByRole("dialog", { name: "Save your changes?" });
  fireEvent.click(within(prompt).getByRole("button", { name: "Save" }));

  const failed = await within(prompt).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("saved nothing");
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  // The prompt stays, and the page with it: nothing left on a save that may not have happened.
  expect(screen.queryByText("Goals list")).toBeNull();
  expect(router.state.location.pathname).toBe("/goals/g-1/plan");
});

test("Save from the leave prompt saves the plan as its next version, then leaves", async () => {
  const { asked, router } = showLeaving(planned());
  await editStore();

  await act(() => router.navigate("/goals"));
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Save your changes?" })).getByRole("button", { name: "Save" }));

  expect(await screen.findByText("Goals list")).toBeTruthy();
  const put = asked.find((a) => a.method === "PUT")!;
  expect(put.body.drafts.find((d: PlanDraft) => d.draft_id === "store").title).toBe("Build the store, with indexes");
});

test("a refused Undo the fix says why beside it and that nothing changed", async () => {
  const fix = { from_version: 1, fixes: [{ gap: "The api and the store edit the same file.", change: "Run api after store." }], changes: ["1 task reordered"] };
  show(planned({ version: 2, source: "suggested" }, { applied_fix: fix }), GOAL, undefined, (url) => (url.endsWith("/undo-fix") ? answer({ detail: "The plan has a newer version." }, 409) : null));
  const said = await screen.findByTestId("plan-applied-fix");
  fireEvent.click(within(said).getByRole("button", { name: "Undo the fix" }));

  const failed = await within(said).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The plan has a newer version. ${NOTHING_CHANGED}`);
});

test("a refused Plan again says why in its dialog, which stays open with the note", async () => {
  show(planned(), GOAL, undefined, (url) => (url.endsWith("/replan") ? answer({ detail: "The goal is paused." }, 409) : null));
  fireEvent.click(await screen.findByRole("button", { name: "Plan again" }));
  const dialog = await screen.findByRole("dialog", { name: "Ask for a new plan" });
  fireEvent.change(within(dialog).getByLabelText("Note for the planner"), { target: { value: "Smaller issues." } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Plan again" }));

  const failed = await within(dialog).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The goal is paused. ${NOTHING_CHANGED}`);
  expect((within(dialog).getByLabelText("Note for the planner") as HTMLTextAreaElement).value).toBe("Smaller issues.");
});

test("a refused approval says why in the dialog and that nothing changed, and offers it again", async () => {
  const { approved } = show(planned(), GOAL, undefined, (url) => (url.endsWith("/approve") ? answer({ detail: "Only the goal's owner can approve its plan." }, 403) : null));
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Approve the plan" })).getByRole("button", { name: "Approve and start" }));

  const dialog = await screen.findByRole("dialog", { name: "The plan was not approved" });
  const failed = await within(dialog).findByTestId("action-failed");
  expect(failed.textContent).toContain(`Only the goal's owner can approve its plan. ${NOTHING_CHANGED}`);
  expect(within(dialog).getByRole("button", { name: "Approve and start" })).toBeTruthy();
  expect(screen.queryByTestId("approve-progress")).toBeNull();
  expect(approved).toEqual([]);
});

test("Approve says what it will create, creates the issues and tells the page", async () => {
  const { asked, approved } = show(planned());
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  const dialog = await screen.findByRole("dialog", { name: "Approve the plan" });
  expect(within(dialog).getByTestId("approve-says").textContent).toContain("Approving this plan adds 3 new tasks. Then the goal starts");
  // The new tasks go to the goal's tracker unless the operator says to keep them in the meta-harness.
  const toTracker = within(dialog).getByRole("switch") as HTMLInputElement;
  expect(toTracker.checked).toBe(true);
  expect(dialog.textContent).toContain("Add the 3 new tasks to GitHub as issues");
  expect(dialog.textContent).toContain("with the label meta-harness:goal-g-1");
  expect(dialog.textContent).toContain("Each one ends with a line that names this goal and you.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Approve and start" }));
  await waitFor(() => expect(approved).toHaveLength(1));
  expect(asked.filter((a) => a.method === "POST").at(-1)).toMatchObject({ url: "/v1/goals/g-1/approve", method: "POST", body: { track: true } });
});

test("a goal not yet at its Plan stage draws its steps up to its stop in place of a plan", async () => {
  const steps = [
    { stage: "review" as const, label: "Read and review the document", state: "working" as const, stop: false, task_id: null, pr_url: null },
    { stage: "improve" as const, label: "Improve the document in a pull request", state: "next" as const, stop: true, task_id: null, pr_url: null },
    { stage: "plan" as const, label: "Plan the work", state: "not_reached" as const, stop: false, task_id: null, pr_url: null },
  ];
  show({ ...planned(), plan: null, status: "reviewing", decision: { state: "none", says: "Review is under way.", buttons: [], steps } });
  const drawn = await screen.findByTestId("plan-steps");
  expect(within(drawn).getByTestId("plan-step-review").textContent).toContain("Working");
  expect(within(drawn).getByTestId("plan-step-improve").textContent).toContain("The goal stops after this");
  expect(within(drawn).getByTestId("plan-step-plan").textContent).toContain("Not reached");
});

test("asked to approve while the planner is still planning, the page says so and offers nothing to press", async () => {
  const { asked } = show({ ...planned(), plan: null, planning_task_id: "t-plan" });
  await screen.findByText("The planning run is writing the plan.");

  window.dispatchEvent(new CustomEvent("mh:approve-plan"));

  const told = await screen.findByTestId("approve-not-yet");
  expect(told.textContent).toContain("I'm still writing this plan");
  expect(screen.queryByText(/Approving this plan runs nothing/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Approve and start" })).toBeNull();
  expect(asked.filter((a) => a.url.endsWith("/approve"))).toEqual([]);
});

test("an approval shows its tasks being created, and an answer that never comes is not an error", async () => {
  // The approval outlasts the browser's wait: the first answer is a gateway timeout, a second press would be
  // told one is running, and the plan read meanwhile says how many tasks exist.
  const approved: number[] = [];
  const asks: string[] = [];
  let created: Record<string, string> = {};
  let status = "planning";
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    asks.push(`${method} ${url}`);
    if (url.endsWith("/approve")) return Promise.resolve(new Response(JSON.stringify({ detail: "upstream timed out" }), { status: 504, headers: { "Content-Type": "application/json" } }));
    const plan = planned({ created }, { status, approving: status === "planning" && asks.some((a) => a.endsWith("/approve")) });
    return Promise.resolve(new Response(JSON.stringify(served(plan)), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} onApproved={() => approved.push(1)} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  fireEvent.click(await screen.findByRole("button", { name: "Approve and start" }));

  const progress = await screen.findByTestId("approve-progress");
  expect(progress.textContent).toContain("Creating its tasks: 0 of 3 so far.");
  // It is a line in the page, never a popup over it.
  expect(progress.closest('[role="dialog"]')).toBeNull();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Approve and start" })).toBeNull());
  expect(screen.queryByTestId("approve-error")).toBeNull();

  // The planner records each task it creates (issue_added), and the page reads the plan then.
  created = { store: "o/a#1", api: "o/a#2" };
  await act(() => changed({ kinds: ["issue", "needs"], goal: "g-1" }));
  expect(screen.getByTestId("approve-progress").textContent).toContain("2 of 3 so far");
  expect(asks.filter((a) => a.endsWith("/approve")).length).toBe(1);

  status = "active";
  await act(() => changed({ kinds: ["plan", "goal", "needs"], goal: "g-1" }));
  expect(approved).toEqual([1]);
  await waitFor(() => expect(screen.queryByTestId("approve-progress")).toBeNull());
});

test("an approval refused because one is running follows that one, whatever the refusal says", async () => {
  // The planner's code says another approval holds the plan (planner/plan_api.py ApprovalRunning).
  const approved: number[] = [];
  let pressed = false;
  let status = "planning";
  vi.stubGlobal("fetch", (url: string) => {
    if (url.endsWith("/approve")) {
      pressed = true;
      return answer({ detail: "Another approval is under way.", kind: "yours", error: "ApprovalRunning" }, 409);
    }
    return answer(served(planned({ created: { store: "o/a#1" } }, { status, approving: pressed && status === "planning" })));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} onApproved={() => approved.push(1)} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  fireEvent.click(await screen.findByRole("button", { name: "Approve and start" }));

  expect((await screen.findByTestId("approve-progress")).textContent).toContain("1 of 3 so far");
  expect(screen.queryByRole("dialog", { name: "The plan was not approved" })).toBeNull();
  expect(screen.queryByTestId("action-failed")).toBeNull();

  status = "active";
  await act(() => changed({ kinds: ["plan", "goal", "needs"], goal: "g-1" }));
  expect(approved).toEqual([1]);
});

test("a 409 from the approval with another code says why in the dialog, even in a running approval's words", async () => {
  const words = { detail: "this plan is being approved already: its tasks are being created now", kind: "yours", error: "NotNow" };
  const { approved } = show(planned(), GOAL, undefined, (url) => (url.endsWith("/approve") ? answer(words, 409) : null));
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  fireEvent.click(within(await screen.findByRole("dialog", { name: "Approve the plan" })).getByRole("button", { name: "Approve and start" }));

  const dialog = await screen.findByRole("dialog", { name: "The plan was not approved" });
  expect((await within(dialog).findByTestId("action-failed")).textContent).toContain(NOTHING_CHANGED);
  expect(within(dialog).getByRole("button", { name: "Approve and start" })).toBeTruthy();
  expect(screen.queryByTestId("approve-progress")).toBeNull();
  expect(approved).toEqual([]);
});

test("an approval that stops says why in the dialog, with what approving again does", async () => {
  let failed = false;
  vi.stubGlobal("fetch", (url: string) => {
    if (url.endsWith("/approve")) {
      failed = true;
      return Promise.resolve(new Response(JSON.stringify({ detail: "the issue tracker refused after creating 1 of 3 issues: 403" }), { status: 502, headers: { "Content-Type": "application/json" } }));
    }
    const plan = planned({ created: failed ? { store: "o/a#1" } : {} }, { approving: false, approve_error: failed ? "the issue tracker refused after creating 1 of 3 issues: 403" : null });
    return Promise.resolve(new Response(JSON.stringify(served(plan)), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  fireEvent.click(await screen.findByRole("button", { name: "Approve and start" }));

  const error = await screen.findByTestId("approve-error", undefined, { timeout: 5000 });
  expect(error.textContent).toContain("the issue tracker refused after creating 1 of 3 issues: 403");
  expect(error.textContent).toContain("Approve again to continue: Muxxy skips the tasks it already created.");
  expect(screen.getByRole("button", { name: "Approve and start" })).toBeTruthy();
});

test("Replan takes a note and starts a new planning task", async () => {
  const { asked } = show(planned());
  fireEvent.click(await screen.findByRole("button", { name: "Plan again" }));
  const dialog = await screen.findByRole("dialog", { name: "Ask for a new plan" });
  fireEvent.change(within(dialog).getByLabelText("Note for the planner"), { target: { value: "Smaller issues." } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Plan again" }));
  await waitFor(() => expect(asked.some((a) => a.url.endsWith("/replan"))).toBe(true));
  expect(asked.find((a) => a.url.endsWith("/replan"))!.body).toEqual({ note: "Smaller issues." });
  expect(await screen.findByText("The planner is revising the plan. It has 3 tasks so far.")).toBeTruthy();
});

test("Plan again whose run did not start says why, and the note is kept", async () => {
  replanSaid = ["Muxxy saved the change, but no planning run started: too many runs. The next planning run includes it."];
  show(planned());
  fireEvent.click(await screen.findByRole("button", { name: "Plan again" }));
  const dialog = await screen.findByRole("dialog", { name: "Ask for a new plan" });
  fireEvent.change(within(dialog).getByLabelText("Note for the planner"), { target: { value: "Smaller issues." } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Plan again" }));
  expect(await screen.findByText(replanSaid[0])).toBeTruthy();
});

// --- A plan over the issues a goal already has ---------------------------------------------------------

const ISSUES = [
  { ref: "jira:VL-1", repo: "o/a", title: "Crash on save" },
  { ref: "jira:VL-2", repo: "o/a", title: "Too big" },
  { ref: "jira:VL-3", repo: "o/a", title: "Duplicate of the first" },
];
const item = (ref: string, decision: PlanItem["decision"], more: Partial<PlanItem> = {}): PlanItem => ({ ref, decision, reason: "Because.", depends_on: [], replaced_by: [], ...more });
const DECIDED = [
  item("jira:VL-1", "keep", { depends_on: ["api"] }),
  item("jira:VL-2", "split", { replaced_by: ["store", "api"], reason: "Two changes." }),
  item("jira:VL-3", "leave_out", { kind: "same_work", reason: "VL-1, which the plan keeps." }),
];
const OVER_ISSUES = () =>
  planned({ drafts: [draft("store"), draft("api", ["store"])], items: DECIDED, issues: ISSUES, summary: "Store first, then the API, then the crash.", gaps: ["Nothing covers export."] });
const JIRA_GOAL = { ...GOAL, tracker: "jira" } as Goal;

test("a plan leaving one issue out lists it with its reason in the approval view and the Approve dialog", async () => {
  show(OVER_ISSUES(), JIRA_GOAL);
  const list = await screen.findByTestId("plan-left-out");
  expect(list.textContent).toContain("VL-3");
  expect(list.textContent).toContain("Duplicate of the first");
  expect(list.textContent).toContain("Same work as VL-1, which the plan keeps.");
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  const dialog = await screen.findByRole("dialog", { name: "Approve the plan" });
  const inDialog = within(dialog).getByTestId("plan-left-out");
  expect(inDialog.textContent).toContain("Duplicate of the first");
  expect(inDialog.textContent).toContain("Same work as VL-1, which the plan keeps.");
});

test("a plan that finds every part already done reads as done, with no Plan again and no question to change it", async () => {
  const done = [item("jira:VL-1", "leave_out", { kind: "already_done", reason: "src/export.py has it." }), item("jira:VL-3", "leave_out", { kind: "same_work", reason: "VL-1." })];
  const plan = planned({ drafts: [], items: done, issues: ISSUES.slice(0, 2), gaps: ["Already done: the CSV writer is in src/csv.py."], invalid: ["the plan runs nothing"], invalid_said: ["The plan leaves out every issue and adds no new task, so it would do nothing."], already_done: true });
  show({ ...plan, decision: { state: "already_done", says: "Every part of this goal is already done. Finish the goal to close it as met.", buttons: [], planning: true, review_first: false, review_button: null, review_again: null, note: "" } }, JIRA_GOAL);

  expect((await screen.findByTestId("plan-already-done")).textContent).toBe("Every part of this goal is already done.");
  expect(screen.queryByRole("button", { name: /plan again/i })).toBeNull();
  expect(screen.queryByRole("button", { name: /finish/i })).toBeNull();
  expect(screen.queryByTestId("plan-invalid")).toBeNull();
  expect(screen.queryByText(/the plan has no tasks/i)).toBeNull();
});

test("a plan leaving nothing out shows no left-out list", async () => {
  show(planned({ drafts: [], items: [item("jira:VL-1", "keep"), item("jira:VL-2", "keep")], issues: ISSUES.slice(0, 2), gaps: [] }), JIRA_GOAL);
  await screen.findByRole("button", { name: "Approve the plan" });
  expect(screen.queryByTestId("plan-left-out")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Approve the plan" }));
  await screen.findByRole("dialog", { name: "Approve the plan" });
  expect(screen.queryByTestId("plan-left-out")).toBeNull();
});

test("a kept issue shows the checks and paths Muxxy added, and an issue with none shows nothing", async () => {
  const added = item("jira:VL-1", "keep", { checks: ["make test"], paths: ["src/a", "src/b"] });
  show(planned({ drafts: [], items: [added, item("jira:VL-3", "keep")], issues: ISSUES, gaps: [] }), JIRA_GOAL);

  const card = await screen.findByTestId("plan-added-jira:VL-1");
  expect(card.textContent).toContain("Muxxy added");
  expect(card.textContent).toContain("Acceptance checks: make test");
  expect(card.textContent).toContain("Paths: src/a, src/b");
  expect(screen.queryByTestId("plan-added-jira:VL-3")).toBeNull();
});

test("the plan shows the order across issues and new tasks, then each decision; the planner speaks only in its panel", async () => {
  show(OVER_ISSUES(), JIRA_GOAL);

  await screen.findByTestId("plan-order");
  // What the planner says of the plan is in its updates at the head of the page, not repeated here.
  expect(screen.queryByText("Store first, then the API, then the crash.")).toBeNull();
  // The kept issue waits on a new task: one order of work for both kinds, and only what runs is in it.
  const order = screen.getByTestId("plan-order").textContent ?? "";
  expect(order).toContain("3 tasks. 1 can start at once");
  expect(order.indexOf("store")).toBeLessThan(order.indexOf("VL-1"));
  expect(order).not.toContain("VL-2");
  expect(order).not.toContain("VL-3");
  const big = screen.getByTestId("plan-issue-jira:VL-2");
  expect(big.textContent).toContain("Too big");
  expect((within(big).getByRole("radio", { name: "Split" }) as HTMLInputElement).checked).toBe(true);
  expect((within(big).getByRole("textbox", { name: "Why, for VL-2" }) as HTMLInputElement).value).toBe("Two changes.");
  const dup = screen.getByTestId("plan-issue-jira:VL-3");
  expect((within(dup).getByRole("radio", { name: "Leave out" }) as HTMLInputElement).checked).toBe(true);
  // The reason's kind is shown before its words, which are what the operator edits.
  expect(within(dup).getByText("Same work as")).toBeTruthy();
  expect((within(dup).getByRole("textbox", { name: "Why, for VL-3" }) as HTMLInputElement).value).toBe("VL-1, which the plan keeps.");
  // The heading says what they are: no line under it explains them.
  expect(screen.queryByText("Written by the planner. Created when you approve.")).toBeNull();
});

test("Select all, then Remove selected, removes every new task as one edit that Save sends and Discard drops", async () => {
  const { asked } = show(planned());
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select all" }));
  fireEvent.click(screen.getByRole("button", { name: /^Remove selected \(3\)$/ }));
  expect(await screen.findByText("Edits not saved yet")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Discard" }));
  expect(await screen.findByRole("button", { name: "Remove ui" })).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "Select ui" }));
  fireEvent.click(screen.getByRole("button", { name: /^Remove selected \(1\)$/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));
  await waitFor(() => expect(asked.some((a) => a.method === "PUT")).toBe(true));
  expect(asked.find((a) => a.method === "PUT")!.body.drafts.map((d: PlanDraft) => d.draft_id)).toEqual(["api", "store"]);
});

test("switching a split issue to Run as it is removes its new tasks in the same edit and says how many", async () => {
  const { asked } = show(OVER_ISSUES(), JIRA_GOAL);
  const big = await screen.findByTestId("plan-issue-jira:VL-2");
  fireEvent.click(within(big).getByRole("radio", { name: "Run as it is" }));
  expect((await screen.findByTestId("plan-replaced-jira:VL-2")).textContent).toContain("Switching removes the 2 new tasks that replaced this issue.");
  expect(screen.queryByRole("button", { name: "Keep them" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /^Save as version/ }));
  await waitFor(() => expect(asked.some((a) => a.method === "PUT")).toBe(true));
  const put = asked.find((a) => a.method === "PUT")!;
  expect(put.body.drafts).toEqual([]);
  expect(put.body.items.map((i: PlanItem) => [i.ref, i.decision, i.replaced_by])).toEqual([["jira:VL-1", "keep", []], ["jira:VL-2", "keep", []], ["jira:VL-3", "leave_out", []]]);
  // Once it is saved there is no switch to undo.
  await waitFor(() => expect(screen.queryByTestId("plan-replaced-jira:VL-2")).toBeNull());
});

test("Undo puts back the new tasks and the decision a switch removed, and nothing is left to save", async () => {
  show(OVER_ISSUES(), JIRA_GOAL);
  const big = await screen.findByTestId("plan-issue-jira:VL-2");
  fireEvent.click(within(big).getByRole("radio", { name: "Run as it is" }));
  const said = await screen.findByTestId("plan-replaced-jira:VL-2");
  expect(screen.queryByTestId("draft-store")).toBeNull();
  // The button beside it does what Discard would, and leaves the other edits alone.
  expect(said.textContent).not.toContain("Discard");

  fireEvent.click(within(said).getByRole("button", { name: "Undo" }));

  expect(screen.queryByTestId("plan-replaced-jira:VL-2")).toBeNull();
  expect((within(big).getByRole("radio", { name: "Split" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByTestId("draft-store")).toBeTruthy();
  expect(screen.getByTestId("draft-api")).toBeTruthy();
  expect(screen.queryByText("Edits not saved yet")).toBeNull();
});

test("Undo of a switch keeps an edit made after it", async () => {
  const { asked } = show(OVER_ISSUES(), JIRA_GOAL);
  const big = await screen.findByTestId("plan-issue-jira:VL-2");
  fireEvent.click(within(big).getByRole("radio", { name: "Run as it is" }));
  fireEvent.change(within(big).getByRole("textbox", { name: "Why, for VL-2" }), { target: { value: "Three changes." } });
  fireEvent.click(within(await screen.findByTestId("plan-replaced-jira:VL-2")).getByRole("button", { name: "Undo" }));

  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));
  await waitFor(() => expect(asked.some((a) => a.method === "PUT")).toBe(true));
  const put = asked.find((a) => a.method === "PUT")!;
  expect(put.body.drafts).toEqual(OVER_ISSUES().plan!.drafts);
  expect(put.body.items).toEqual(DECIDED.map((i) => (i.ref === "jira:VL-2" ? { ...i, reason: "Three changes." } : i)));
});

test("an operator changes a decision, which is saved with the plan as its next version", async () => {
  const { asked } = show(OVER_ISSUES(), JIRA_GOAL);
  const dup = await screen.findByTestId("plan-issue-jira:VL-3");

  fireEvent.click(within(dup).getByRole("radio", { name: "Run as it is" }));

  expect(await screen.findByText("Edits not saved yet")).toBeTruthy();
  expect((screen.getByRole("button", { name: "Approve the plan" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByTestId("plan-order").textContent).toContain("4 tasks");
  fireEvent.click(screen.getByRole("button", { name: "Save as version 2" }));
  await waitFor(() => expect(asked.some((a) => a.method === "PUT")).toBe(true));
  const put = asked.find((a) => a.method === "PUT")!;
  expect(put.body.items.map((i: PlanItem) => [i.ref, i.decision])).toEqual([["jira:VL-1", "keep"], ["jira:VL-2", "split"], ["jira:VL-3", "keep"]]);
  // Each decision goes back with its kind, so the planner never reads the words for it.
  expect(put.body.items[2].kind).toBe("same_work");
  expect(put.body.drafts).toHaveLength(2);
});

test("approving says what the plan does in numbers, and new tasks can be kept out of the tracker", async () => {
  const { asked, approved } = show(OVER_ISSUES(), JIRA_GOAL);
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  const dialog = await screen.findByRole("dialog", { name: "Approve the plan" });
  expect(within(dialog).getByTestId("approve-says").textContent).toContain(
    "Approving this plan runs 1 of the goal's issues as it is, replaces 1 issue with new tasks, leaves 1 issue out and adds 2 new tasks.",
  );

  expect(dialog.textContent).toContain("Add the 2 new tasks to jira as issues");
  fireEvent.click(within(dialog).getByRole("switch"));
  expect(dialog.textContent).toContain("exist only in Muxxy");
  fireEvent.click(within(dialog).getByRole("button", { name: "Approve and start" }));

  await waitFor(() => expect(approved).toHaveLength(1));
  expect(asked.filter((a) => a.method === "POST").at(-1)).toMatchObject({ url: "/v1/goals/g-1/approve", body: { track: false } });
});

test("a goal with no tracker is told its tasks stay in Muxxy, with no choice to make", async () => {
  const { asked, approved } = show(planned(), { ...GOAL, tracker: "mh" } as Goal);
  fireEvent.click(await screen.findByRole("button", { name: "Approve the plan" }));
  const dialog = await screen.findByRole("dialog", { name: "Approve the plan" });

  expect(within(dialog).queryByRole("switch")).toBeNull();
  expect(dialog.textContent).toContain("This goal has no issue tracker, so its tasks exist only in Muxxy.");
  fireEvent.click(within(dialog).getByRole("button", { name: "Approve and start" }));
  await waitFor(() => expect(approved).toHaveLength(1));
  expect(asked.filter((a) => a.method === "POST").at(-1)!.body).toEqual({ track: false });
});

test("a plan's tasks are the issues it keeps and its new tasks, and its sentence counts each decision", () => {
  const tasks = tasksOf([draft("store"), draft("api", ["store"])], DECIDED, ISSUES);
  expect(tasks.map((t) => [t.key, t.kind])).toEqual([["store", "new"], ["api", "new"], ["jira:VL-1", "issue"]]);
  expect(planSentence([], [item("jira:VL-1", "keep"), item("jira:VL-2", "keep")])).toBe("Approving this plan runs 2 of the goal's issues as they are.");
  expect(planSentence([], [])).toBe("Approving this plan runs nothing.");
});

test("drafts are ordered after what they wait on, and a body splits at its acceptance checks", () => {
  expect(inOrder([draft("ui", ["api"]), draft("api", ["store", "o/b#12"]), draft("docs"), draft("store")]).map((d) => d.draft_id)).toEqual(["store", "api", "ui", "docs"]);
  expect(inOrder([draft("a", ["b"]), draft("b", ["a"])]).map((d) => d.draft_id)).toEqual(["b", "a"]);
  expect(splitBody("Build it.\n\n## Acceptance checks\n\n- make test\n")).toEqual({ text: "Build it.", checks: "- make test" });
  expect(splitBody("No checks here.")).toEqual({ text: "No checks here.", checks: null });
});

test("an approved plan stays readable on the goal's page: what the planner said, and the plan when asked for", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  approved.plan = { ...approved.plan!, tracked: false, created: { store: "mh:i-000000000001", api: "mh:i-000000000002" } };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(served(approved)), { status: 200 })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} />
      </MemoryRouter>
    </MantineProvider>,
  );

  const section = await screen.findByTestId("approved-plan");
  expect(section.textContent).toContain("Plan version 1, approved");
  expect(section.textContent).toContain("It runs 1 of the goal's issues as it is, replaces 1 issue with new tasks, leaves 1 issue out and adds 2 new tasks.");
  expect(section.textContent).toContain("The new tasks exist only in Muxxy.");
  expect(screen.queryByRole("button", { name: "Show the plan" })).toBeNull();

  // Read only: a decision shows as what was decided, with no way to change it.
  const big = screen.getByTestId("plan-issue-jira:VL-2");
  expect(big.textContent).toContain("Split");
  expect(within(big).queryByRole("radio")).toBeNull();
  expect(screen.queryByRole("button", { name: "Approve the plan" })).toBeNull();

  fireEvent.click(within(section).getByRole("button", { name: "Hide the plan" }));
  expect(screen.queryByTestId("plan-issue-jira:VL-2")).toBeNull();
});

test("a Plan again that a listed need offers is not drawn again by the plan section", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  const need = { key: "fix_plan:g-1", what: "The plan needs fixing.", ref: "", action: "fix_plan", task_id: "", pr_url: "", asks: "Plan again", title: "", since: "", goal_id: "g-1", goal: "Add exports", label: "" };
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/needs")) return Promise.resolve(new Response(JSON.stringify({ needs: [need], waiting: [], informs: [], tasks: [], goals: [], total: 1 }), { status: 200 }));
    return Promise.resolve(new Response(JSON.stringify(served(approved)), { status: 200 }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} onPlanAgain={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByTestId("approved-plan");
  await waitFor(() => expect(screen.queryByRole("button", { name: "Plan again" })).toBeNull());
});

test("a goal under way is planned again from its page, with a note, and a goal that has ended is not", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify(served(approved)), { status: 200 }));
  });
  const again: number[] = [];
  const view = (onPlanAgain?: () => void) => (
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} onPlanAgain={onPlanAgain} />
      </MemoryRouter>
    </MantineProvider>
  );
  const { rerender } = render(view(() => again.push(1)));

  fireEvent.click(await screen.findByRole("button", { name: "Plan again" }));
  const dialog = await screen.findByRole("dialog", { name: "Plan the goal again" });
  expect(dialog.textContent).toContain("Running tasks carry on.");
  fireEvent.change(within(dialog).getByLabelText("Note for the planner"), { target: { value: "Fit the new issue in." } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Plan again" }));

  await waitFor(() => expect(again).toHaveLength(1));
  expect(asked.find((a) => a.url.endsWith("/replan"))).toEqual({ url: "/v1/goals/g-1/replan", body: { note: "Fit the new issue in." } });

  rerender(view(undefined));
  await screen.findByTestId("approved-plan");
  // The dialog's own button goes as it closes; the page's is not offered at all.
  await waitFor(() => expect(screen.queryByRole("button", { name: "Plan again" })).toBeNull());
});

test("a refused Plan again on an approved plan says why in its dialog and that nothing changed", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  vi.stubGlobal("fetch", (url: string) =>
    url.endsWith("/replan") ? answer({ detail: "The goal's budget is spent." }, 409) : answer(served(approved)),
  );
  const again: number[] = [];
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} onPlanAgain={() => again.push(1)} />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(await screen.findByRole("button", { name: "Plan again" }));
  const dialog = await screen.findByRole("dialog", { name: "Plan the goal again" });
  fireEvent.click(within(dialog).getByRole("button", { name: "Plan again" }));

  const failed = await within(dialog).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The goal's budget is spent. ${NOTHING_CHANGED}`);
  expect(again).toEqual([]);
});

test("an approved plan links the planning run that wrote it", async () => {
  // 2026-12-08: approval ends the goal's link to its planning task, and the plan's page showed none.
  const approved = { ...OVER_ISSUES(), status: "paused", approved_at: "2026-11-19T10:00:00Z" };
  approved.plan = { ...approved.plan!, task_id: "t-plan" };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(served(approved)), { status: 200 })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "paused" } as Goal} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const section = await screen.findByTestId("approved-plan");
  expect(within(section).getByRole("link", { name: "Open the planning run" }).getAttribute("href")).toBe("/tasks/t-plan");
});

test("an approved plan offers Plan again only when its decision does: a met goal's offers none", async () => {
  const met = { ...OVER_ISSUES(), status: "met", approved_at: "2026-11-19T10:00:00Z" };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(served(met)), { status: 200 })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <ApprovedPlan goal={{ ...JIRA_GOAL, status: "met" } as Goal} onPlanAgain={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByTestId("approved-plan");
  expect(screen.queryByRole("button", { name: "Plan again" })).toBeNull();
});

async function openWaitsOn(issues: { ref: string; title: string }[] | "fail") {
  show(planned(), GOAL, issues);
  fireEvent.click(await screen.findByRole("button", { name: "Edit store" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit store" });
  return { dialog, input: within(dialog).getByLabelText("Waits on") };
}

// The field is looked up again at each entry: it is drawn anew when the issues arrive.
function enter(_old: HTMLElement, value: string) {
  const input = within(screen.getByRole("dialog")).getByLabelText("Waits on");
  input.focus();
  fireEvent.change(input, { target: { value } });
  fireEvent.keyDown(input, { key: "Enter", code: "Enter" });
}

test("Waits on offers the goal tracker's open issues beside the other drafts", async () => {
  const { dialog, input } = await openWaitsOn([{ ref: "github:o/a#12", title: "Fix the cache" }]);
  await waitFor(() => expect(within(dialog).getByText(/one of the goal's open issues/)).toBeTruthy());
  fireEvent.focus(input);
  fireEvent.click(input);
  expect(await screen.findByText("o/a#12 Fix the cache")).toBeTruthy();
  expect(screen.getAllByText("api").length).toBeGreaterThan(0);
});

test("Waits on refuses an entry that is neither a draft id nor a listed issue, and takes a listed one", async () => {
  const { dialog, input } = await openWaitsOn([{ ref: "github:o/a#12", title: "Fix the cache" }]);
  await waitFor(() => expect(within(dialog).getByText(/one of the goal's open issues/)).toBeTruthy());
  enter(input, "o/a#99");
  expect(await within(dialog).findByText(/Not a task id or an open issue of the goal: o\/a#99/)).toBeTruthy();
  enter(input, "o/a#12");
  await waitFor(() => expect(within(dialog).queryByText(/Not a task id/)).toBeNull());
  expect(within(dialog).getByText("github:o/a#12")).toBeTruthy();
});

test("when the issues cannot be read, Waits on says why and still takes a typed ref", async () => {
  const { dialog, input } = await openWaitsOn("fail");
  expect(await within(dialog).findByText(/could not be read/)).toBeTruthy();
  enter(input, "o/a#99");
  enter(input, "VL-7");
  enter(input, "nonsense");
  expect(await within(dialog).findByText(/Not a task id or an open issue of the goal: nonsense/)).toBeTruthy();
  expect(within(dialog).getByText("o/a#99")).toBeTruthy();
  expect(within(dialog).getByText("VL-7")).toBeTruthy();
  expect(within(dialog).queryByText("nonsense")).toBeNull();
});

test("a saved entry written as owner/repo#n shows no mark when that issue is listed", async () => {
  show(planned({ drafts: [draft("store", ["o/a#12"]), draft("api"), draft("ui")] }), GOAL, [{ ref: "github:o/a#12", title: "Fix the cache" }]);
  fireEvent.click(await screen.findByRole("button", { name: "Edit store" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit store" });
  await waitFor(() => expect(within(dialog).getByText(/one of the goal's open issues/)).toBeTruthy());
  expect(within(dialog).queryByText(/No longer a task or open issue/)).toBeNull();
});

test("until the plan is read, its section says so under its title, not a spinner alone", async () => {
  vi.stubGlobal("fetch", () => new Promise(() => undefined));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(screen.getByText("The plan")).toBeTruthy();
  expect(screen.getByTestId("plan-reading").textContent).toBe("Reading the plan.");
});

test("while the planner writes a new version, the section says so as the server does, and keeps the version it has", async () => {
  show(planned({}, { planning_task_id: "t-plan-2", planning_asked_at: "2026-11-10T10:05:00Z" } as Partial<Plan>));

  const drafting = await screen.findByTestId("plan-drafting");
  expect(within(drafting).getByText("The planner is revising the plan. It has 3 tasks so far.")).toBeTruthy();
  expect(drafting.textContent).toContain("Version 1 stays below until the new one is ready. The new one then shows here by itself.");
  expect(drafting.textContent).toMatch(/Planning for /);
  expect(screen.getAllByText("Build store").length).toBeGreaterThan(0);
});

test("a goal waits for its plan's approval, and a YOLO goal says it approves the plan itself", async () => {
  const writing = planned({}, { planning_task_id: "t-plan-2", planning_asked_at: "2026-11-10T10:05:00Z" } as Partial<Plan>);
  show(writing);
  expect((await screen.findByTestId("plan-drafting")).textContent).toContain("No task starts until you approve a plan.");
  cleanup();

  show(writing, { ...GOAL, autonomy: "yolo" } as Goal);
  const drafting = await screen.findByTestId("plan-drafting");
  expect(drafting.textContent).toContain("Muxxy approves the plan itself and starts its tasks.");
  expect(drafting.textContent).not.toContain("until you approve");
});

test("a fix the planner applied itself is said in a few lines, with a way to undo it", async () => {
  const fix = { from_version: 1, fixes: [{ gap: "The api and the store edit the same file.", change: "Run api after store." }], changes: ["1 task reordered"] };
  const { asked } = show(planned({ version: 2, source: "suggested" }, { applied_fix: fix }));

  const said = await screen.findByTestId("plan-applied-fix");
  expect(said.textContent).toContain("The planner fixed a gap in its plan");
  expect(within(said).getByTestId("planner-fix-reason").textContent).toBe("Run api after store. The api and the store edit the same file.");
  expect(within(said).getByTestId("planner-fix-counts").textContent).toBe("1 task reordered");
  fireEvent.click(within(said).getByRole("button", { name: "Undo the fix" }));
  await waitFor(() => expect(asked.some((a) => a.url.endsWith("/plan/undo-fix") && a.method === "POST")).toBe(true));
});

test("a plan the planner did not fix says nothing of a fix", async () => {
  show(planned());
  await screen.findByTestId("draft-store");
  expect(screen.queryByTestId("plan-applied-fix")).toBeNull();
});

test("the first stage says when it starts as the plan's decision gives it", async () => {
  const many = [draft("store"), draft("cache"), draft("api", ["store"]), draft("jobs", ["store"]), draft("ui", ["api"]), draft("docs", ["ui"])];
  const plan = served(planned({ drafts: many }));
  plan.decision = { ...plan.decision!, starts: "starts once Muxxy has approved the plan" };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(plan), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={{ ...GOAL, autonomy: "yolo" } as Goal} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );

  const first = await screen.findByTestId("plan-stage-1");
  expect(first.textContent).toContain("starts once Muxxy has approved the plan");
  expect(first.textContent).not.toContain("as soon as you approve");
});

test("on the Plan tab an approval's count of its tasks is said once, by the decision bar above", async () => {
  // 2026-12-20: "Creating its tasks: 0 of 2" showed twice, in the decision bar and in this section under it.
  const approving = served(planned({}, { approving: true }));
  const says = "Starting the goal. Creating its tasks: 0 of 3 so far.";
  const body = { ...approving, decision: { ...approving.decision!, state: "approving", says, buttons: [] } };
  vi.stubGlobal("fetch", () => answer(body));
  const { unmount } = render(<MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={GOAL} embedded onApproved={() => undefined} /></MemoryRouter></MantineProvider>);

  await screen.findByText("Tasks");
  expect(screen.queryByTestId("approve-progress")).toBeNull();
  unmount();

  // On the plan's own page, with no decision bar above, the section says it.
  render(<MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={GOAL} onApproved={() => undefined} /></MemoryRouter></MantineProvider>);
  expect((await screen.findByTestId("approve-progress")).textContent).toContain("Creating its tasks: 0 of 3 so far.");
});

test("a plan's tasks fall into stages by what each waits for", () => {
  const stages = stagesOf([draft("ui", ["api"]), draft("api", ["store"]), draft("store"), draft("docs"), draft("e2e", ["ui", "docs"]), draft("late", ["o/a#9"])]);
  expect(stages.map((stage) => stage.map((d) => d.draft_id))).toEqual([["store", "docs", "late"], ["api"], ["ui"], ["e2e"]]);
  // Two tasks that wait on each other still land somewhere: the plan says elsewhere why it cannot be approved.
  expect(stagesOf([draft("a", ["b"]), draft("b", ["a"])]).flat()).toHaveLength(2);
});

test("on its own page a long plan shows stages with counts, and a stage opens to its tasks", async () => {
  const many = [draft("store"), draft("cache"), draft("api", ["store"]), draft("jobs", ["store"]), draft("ui", ["api"]), draft("docs", ["ui"]), draft("e2e", ["ui"])];
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(served(planned({ drafts: many }))), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );

  const stages = await screen.findByTestId("plan-stages");
  expect(within(stages).getByTestId("plan-stage-1").textContent).toContain("Stage 12 taskscan start as soon as you approve");
  expect(within(stages).getByTestId("plan-stage-2").textContent).toContain("Stage 22 tasksafter stage 1");
  // Seven tasks are four lines until a stage is opened: no task is named before then.
  expect(screen.queryByTestId("draft-store")).toBeNull();
  expect(screen.queryByText("The order of work")).toBeNull();
  expect(screen.queryByRole("button", { name: "Approve the plan" })).toBeNull();
  fireEvent.click(within(stages).getByText("Stage 1"));
  expect(await screen.findByTestId("draft-store")).toBeTruthy();
  expect(screen.queryByTestId("draft-api")).toBeNull();
});

test("a plan of a few tasks shows them all on its page", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(served(planned())), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(await screen.findByTestId("draft-store")).toBeTruthy();
  expect(screen.getByTestId("draft-ui")).toBeTruthy();
});

test("a planning goal the server says waits for its planning task shows that AI is planning", async () => {
  const p = served({ ...planned(), plan: null, planning_task_id: null });
  show({ ...p, decision: { ...p.decision!, state: "waiting" } as any });
  expect(await screen.findByText("AI is planning this goal")).toBeTruthy();
  expect(screen.getByTestId("plan-waiting")).toBeTruthy();
  expect(screen.queryByTestId("plan-drafting")).toBeNull();
});

test("a plan YOLO stopped at says why once, never that AI is planning", async () => {
  const yolo = { ...GOAL, autonomy: "yolo" } as Goal;
  const says = "YOLO stopped: planning has spent $5.00 of the $5 it may spend on this goal without asking.";
  const p = served(planned({ invalid: ["too big"] }), yolo);
  show({ ...p, decision: { ...p.decision!, state: "stopped", says, buttons: [{ action: "replan", label: "Plan again" }] } }, yolo);
  expect((await screen.findByTestId("plan-stopped")).textContent).toBe(says);
  expect(screen.getAllByText(says)).toHaveLength(1);
  expect(screen.queryByText("AI is planning this goal")).toBeNull();
  expect(screen.queryByTestId("plan-waiting")).toBeNull();
});

test("on the Plan tab a plan YOLO stopped at leaves why to the decision bar above", async () => {
  const yolo = { ...GOAL, autonomy: "yolo" } as Goal;
  const says = "YOLO stopped: planning has spent $5.00 of the $5 it may spend on this goal without asking.";
  const p = served(planned({ invalid: ["too big"] }), yolo);
  serve({ ...p, decision: { ...p.decision!, state: "stopped", says, buttons: [{ action: "replan", label: "Plan again" }] } }, yolo);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={yolo} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );
  await screen.findByTestId("draft-store");
  expect(screen.queryByTestId("plan-stopped")).toBeNull();
  expect(screen.queryByText("AI is planning this goal")).toBeNull();
});

test.each([
  ["whose planning run waits its turn", { planning_task_id: null }, { state: "waiting" }],
  ["the planner is writing", { planning_task_id: "t-plan" }, { state: "drafting" }],
  ["whose approval creates its tasks", { approving: true }, { state: "approving" }],
])("a plan %s is read again only when the planner says it moved", async (_, over, decision) => {
  vi.useFakeTimers();
  const p = served({ ...planned({}, over as Partial<Plan>), ...(decision.state === "approving" ? {} : { plan: null }) });
  const { asked } = show({ ...p, decision: { ...p.decision!, ...decision } as any });
  const reads = () => asked.filter((a) => a.url === "/v1/goals/g-1/plan").length;
  await act(() => vi.advanceTimersByTimeAsync(3_600_000));
  expect(reads()).toBe(1);
  await act(() => changed({ kinds: ["plan"], goal: "g-1" }));
  expect(reads()).toBe(2);
});

test("a goal that waits for the choice of unready issues does not say AI is planning", async () => {
  const p = served({ ...planned(), plan: null, planning_task_id: null });
  show({ ...p, decision: { ...p.decision!, state: "choosing" } as any });
  await screen.findByText("The plan");
  expect(screen.queryByText("AI is planning this goal")).toBeNull();
  expect(screen.queryByTestId("plan-waiting")).toBeNull();
});

test("on the Plan tab the drafting note has no title of its own: the decision bar above says what the planner is doing", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify(served({ ...planned(), plan: null, planning_task_id: "t-plan" })), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );

  const drafting = await screen.findByTestId("plan-drafting");
  expect(drafting.textContent).not.toContain("The planning run is writing the plan.");
  expect(within(drafting).getByRole("link", { name: "Open the planning run" })).toBeTruthy();
});

test("a YOLO goal's quiet plan has no decision bar, so its drafting note on the Plan tab says what Muxxy is doing", async () => {
  const said = "The new version is written. Muxxy has checked the size of 1 of its 3 tasks.";
  vi.stubGlobal("fetch", () => {
    const shown = served(planned({}, { planning_task_id: "t-plan-2" } as Partial<Plan>));
    return Promise.resolve(new Response(JSON.stringify({ ...shown, decision: { ...shown.decision!, says: said, quiet: true } }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalPlan goal={GOAL} embedded onApproved={() => undefined} />
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(within(await screen.findByTestId("plan-drafting")).getByText(said)).toBeTruthy();
});

// The planner's answers for an approved plan, and the goal's issues as the goal page reads them.
function approvedServing(top: Partial<Plan>, issues: object[]) {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z", ...top };
  vi.stubGlobal("fetch", (url: string) => {
    const body = url.endsWith("/issues") ? { goal_id: "g-1", issues } : served(approved);
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
  return approved;
}

const MERGED = { ref: "jira:VL-1", repo: "o/a", state: "closed", depends_on: [], refused_reason: null, task_id: "t-9", task_status: "closed", shown: "closed", task_status_reason: null, pr_url: "https://github.com/o/a/pull/1822", pr_state: "merged" };

const PROVENANCE = { model_version: "claude-opus-5-5-20260115", model: "claude-opus-5-5", provider: "anthropic", at: "2026-12-26T15:04:05Z", request_id: "0b3f8c1d2e4a", fell_back: false };

test("an approved version's line says who approved it and when, and a version not approved keeps its line", async () => {
  approvedServing({ approved_by: "Muxxy", approved_version: 1 }, []);
  const { unmount } = render(
    <MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} onApproved={() => undefined} embedded /></MemoryRouter></MantineProvider>,
  );
  const line = await screen.findByTestId("plan-version-line");
  expect(line.textContent).toMatch(/Version 1 · Approved by Muxxy, \w{3} \d{1,2}, 2026, .*\d:\d\d [AP]M/);
  unmount();

  approvedServing({ approved_at: null, approved_by: null, approved_version: null, status: "planning" }, []);
  render(
    <MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={JIRA_GOAL} onApproved={() => undefined} embedded /></MemoryRouter></MantineProvider>,
  );
  const kept = await screen.findByTestId("plan-version-line");
  expect(kept.textContent).toMatch(/^Version 1 · \w{3} \d{1,2}, 2026/);
  expect(kept.textContent).not.toContain("Approved");
});

test.each([
  ["planned", "Version 1Open the planning run"],
  // The planner's fix is saved when a person accepts it, which can be long after the call that wrote it.
  ["suggested", `Version 1 · ${dateTimeWithZone("2026-11-10T10:00:00Z")}Open the planning run`],
] as const)("a %s version not approved shows its own time only when the call's time below does not stand for it", async (source, line) => {
  const plan = { ...OVER_ISSUES().plan!, source, task_id: "t-plan", created_at: "2026-11-10T10:00:00Z", provenance: PROVENANCE };
  approvedServing({ approved_at: null, approved_by: null, approved_version: null, status: "planning", plan }, []);
  render(
    <MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={JIRA_GOAL} onApproved={() => undefined} embedded /></MemoryRouter></MantineProvider>,
  );
  expect((await screen.findByTestId("plan-version-line")).textContent).toBe(line);
  expect(screen.getByTestId("model-call").textContent).toContain(dateTimeWithZone(PROVENANCE.at));
});

test.each([
  ["on the Plan tab", (goal: Goal) => <GoalPlan goal={goal} onApproved={() => undefined} embedded />, "plan-version-line"],
  ["on a page of its own", (goal: Goal) => <GoalPlan goal={goal} onApproved={() => undefined} />, "goal-plan"],
  ["once approved", (goal: Goal) => <ApprovedPlan goal={goal} />, "approved-plan"],
])("a plan names the exact model version that wrote it, when, and the request ID %s, and nothing when that is not known", async (where, drawn, part) => {
  const goal = { ...JIRA_GOAL, status: "active" } as Goal;
  const plan = OVER_ISSUES().plan!;
  for (const provenance of [PROVENANCE, null]) {
    approvedServing({ approved_by: "Muxxy", approved_version: 1, plan: { ...plan, provenance } }, []);
    const { unmount } = render(<MantineProvider theme={theme}><MemoryRouter>{drawn(goal)}</MemoryRouter></MantineProvider>);
    if (part === "goal-plan") await screen.findAllByText(/Version 1/);
    else await screen.findByTestId(part);
    const calls = screen.queryAllByTestId("model-call").map((call) => call.textContent);
    expect(calls, where).toEqual(provenance ? [`claude-opus-5-5-20260115${dateTimeWithZone(PROVENANCE.at)}Request ID 0b3f8c1d2e4a`] : []);
    unmount();
    forget();
  }
});

test("the approved plan view names who approved it", async () => {
  approvedServing({ approved_by: "dave", approved_version: 1 }, []);
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  const section = await screen.findByTestId("approved-plan");
  expect(section.textContent).toContain("Plan version 1, approved by dave, ");
});

test("the approved plan view names the connected app it was approved through", async () => {
  approvedServing({ approved_by: "dave", approved_by_app: "Claude", approved_version: 1 }, []);
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  expect((await screen.findByTestId("approved-plan")).textContent).toContain("Plan version 1, approved by dave, using Claude, ");
});

test("a kept issue whose task merged shows its state now and links to its task and pull request, with the reason under Details", async () => {
  approvedServing({ approved_by: "Muxxy", approved_version: 1 }, [MERGED]);
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  const now = await screen.findByTestId("plan-now-jira:VL-1");
  expect(within(now).getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-9");
  expect(within(now).getByRole("link", { name: "#1822" }).getAttribute("href")).toBe("https://github.com/o/a/pull/1822");
  expect(now.textContent).toContain("merged");
  const card = screen.getByTestId("plan-issue-jira:VL-1");
  const details = within(card).getByTestId("plan-details-jira:VL-1");
  expect(details.querySelector("summary")?.textContent).toBe("Details");
  expect(details.textContent).toContain(DECIDED.find((i) => i.ref === "jira:VL-1")!.reason);
  // The decision to run it is behind it: its status stands where that was. One not started keeps its decision.
  expect(within(now).getByText("Done")).toBeTruthy();
  expect(card.textContent).not.toContain("Run as it is");
  expect(screen.getByTestId("plan-issue-jira:VL-2").textContent).toContain("Split");
  // Outside Details, the card shows the reason nowhere.
  expect(card.textContent!.replace(details.textContent!, "")).not.toContain(DECIDED.find((i) => i.ref === "jira:VL-1")!.reason);
});

test("an issue with no task shows its reason as before", async () => {
  approvedServing({ approved_by: "Muxxy", approved_version: 1 }, [{ ...MERGED, task_id: null, task_status: null, shown: null, pr_url: null, pr_state: null }]);
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  await screen.findByTestId("approved-plan");
  await waitFor(() => expect(screen.getByTestId("plan-issue-jira:VL-1").textContent).toContain(DECIDED.find((i) => i.ref === "jira:VL-1")!.reason));
  expect(screen.queryByTestId("plan-now-jira:VL-1")).toBeNull();
  expect(screen.queryByText("Details")).toBeNull();
  expect(screen.getByTestId("plan-issue-jira:VL-1").textContent).toContain("Run as it is");
});

test("an issue closed with no task shows that it is done, and no longer that it is to run", async () => {
  approvedServing({ approved_by: "Muxxy", approved_version: 1 }, [{ ...MERGED, task_id: null, task_status: null, shown: "closed", pr_url: null, pr_state: null }]);
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  const now = await screen.findByTestId("plan-now-jira:VL-1");
  expect(within(now).queryByRole("link", { name: "Open the task" })).toBeNull();
  expect(within(now).getByText("Done")).toBeTruthy();
  expect(screen.getByTestId("plan-issue-jira:VL-1").textContent).not.toContain("Run as it is");
});

// 2026-12-23: a goal that watched a label had planned 83 issues, and its Plan tab listed one, the last batch's.
test("the plan lists every issue the goal planned earlier, in the order served, each with where it stands now", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  const older = [
    { ...item("jira:VL-9", "keep", { depends_on: ["jira:VL-7"] }), repo: "o/a", title: "Sort the goals table", version: 3 },
    { ...item("jira:VL-8", "keep"), repo: "o/a", title: "Not begun", version: 2 },
    { ...item("jira:VL-7", "split", { replaced_by: ["jira:VL-6"] }), repo: "o/a", title: "Too much for one", version: 1 },
  ];
  const now = [{ ...MERGED, ref: "jira:VL-9" }, { ...MERGED, ref: "jira:VL-8", state: "open", task_id: null, task_status: null, shown: null, pr_url: null, pr_state: null }];
  vi.stubGlobal("fetch", (url: string) => answer(url.endsWith("/plan/earlier") ? { goal_id: "g-1", issues: older } : url.endsWith("/issues") ? { goal_id: "g-1", issues: now } : served(approved)));
  render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);

  const section = await screen.findByTestId("planned-earlier");
  expect(within(section).getByRole("heading", { name: "Planned earlier (3)" })).toBeTruthy();
  expect([...section.querySelectorAll("[data-testid^='plan-issue-']")].map((card) => card.getAttribute("data-testid"))).toEqual(["plan-issue-jira:VL-9", "plan-issue-jira:VL-8", "plan-issue-jira:VL-7"]);
  const done = within(section).getByTestId("plan-issue-jira:VL-9");
  await waitFor(() => expect(within(done).getByText("Done")).toBeTruthy());
  expect(done.textContent).not.toContain("Run as it is");
  expect(within(section).getByTestId("plan-issue-jira:VL-8").textContent).toContain("Run as it is");
  // An issue named here shows its key, never the ref Muxxy keeps it by, and finished work waits on nothing now.
  expect(done.textContent).toContain("Waited onVL-7");
  expect(within(section).getByTestId("plan-issue-jira:VL-7").textContent).toContain("Replaced byVL-6");
  expect(section.textContent).not.toContain("jira:");
  // Read only: no control, and no pick box whose hint says a finished issue can start.
  expect(within(section).queryByRole("radio")).toBeNull();
  expect(section.querySelectorAll("input")).toHaveLength(0);
});

test("a goal with one plan has no list of earlier ones, and a list that could not be read says so", async () => {
  const approved = { ...OVER_ISSUES(), status: "active", approved_at: "2026-11-19T10:00:00Z" };
  const page = () => render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  let read = 0;
  vi.stubGlobal("fetch", (url: string) => {
    if (!url.endsWith("/plan/earlier")) return answer(url.endsWith("/issues") ? { goal_id: "g-1", issues: [] } : served(approved));
    read += 1;
    return answer({ goal_id: "g-1", issues: [] });
  });
  const { unmount } = page();
  await waitFor(() => expect(read).toBe(1));
  await screen.findByTestId("approved-plan");
  expect(screen.queryByText(/Planned earlier/)).toBeNull();
  unmount();

  vi.stubGlobal("fetch", (url: string) => (url.endsWith("/plan/earlier") ? answer({ detail: "Not yours." }, 403) : answer(url.endsWith("/issues") ? { goal_id: "g-1", issues: [] } : served(approved))));
  page();
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Could not read what this goal planned earlier: Not yours.");
});

// 2026-12-23: a goal had finished both new tasks of its plan, and the plan still said one of them could start at once.
describe("the new tasks of an approved plan", () => {
  const drafts = [draft("store"), draft("api", ["store"])];
  const created = { store: "jira:VL-11", api: "jira:VL-12" };
  const waiting = { ...MERGED, state: "open", task_id: null, task_status: null, shown: null, pr_url: null, pr_state: null };
  const page = (made: Record<string, string>, issues: object[]) => {
    const plan = planned({ drafts, created: made, items: [], issues: [], gaps: [] });
    vi.stubGlobal("fetch", (url: string) => answer(url.endsWith("/plan/earlier") ? { goal_id: "g-1", issues: [] } : url.endsWith("/issues") ? { goal_id: "g-1", issues } : served({ ...plan, status: "active", approved_at: "2026-11-19T10:00:00Z" })));
    render(<MantineProvider theme={theme}><MemoryRouter><ApprovedPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} /></MemoryRouter></MantineProvider>);
  };
  const order = () => screen.getByTestId("plan-order").textContent ?? "";

  test("each finished one says it is done, with its issue, task and pull request, and the order says what is past", async () => {
    page(created, [{ ...MERGED, ref: "jira:VL-11" }, { ...MERGED, ref: "jira:VL-12", task_id: "t-10" }]);
    const now = await screen.findByTestId("plan-now-jira:VL-12");
    expect(within(now).getByText("Done")).toBeTruthy();
    expect(within(now).getByText("VL-12")).toBeTruthy();
    expect(within(now).getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-10");
    expect(within(now).getByRole("link", { name: "#1822" })).toBeTruthy();
    expect(order()).toContain("2 tasks. All are done. An arrow points to the task that waited.");
    expect(order()).not.toContain("can start");
    const card = screen.getByTestId("draft-api");
    expect(card.textContent).toContain("Waited onstore");
    expect(within(card).queryByText("new")).toBeNull();
  });

  test("with one done and one to come, the order counts the done one, and the other still reads as new", async () => {
    page(created, [{ ...MERGED, ref: "jira:VL-11" }, { ...waiting, ref: "jira:VL-12" }]);
    await screen.findByTestId("plan-now-jira:VL-11");
    expect(order()).toContain("2 tasks. 1 done. An arrow points to the task that waits.");
    const card = screen.getByTestId("draft-api");
    expect(within(card).getByText("new")).toBeTruthy();
    expect(card.textContent).toContain("Waits onstore");
    expect(within(card).queryByText("Done")).toBeNull();
  });

  test("before any starts, the order says how many can start at once", async () => {
    page(created, [{ ...waiting, ref: "jira:VL-11" }, { ...waiting, ref: "jira:VL-12" }]);
    await screen.findByTestId("plan-now-jira:VL-11");
    expect(order()).toContain("2 tasks. 1 can start at once.");
  });

  test("one split into parts is done only once every part is", async () => {
    const parts = { "store:part 1": "jira:VL-11", "store:part 2": "jira:VL-13", store: "jira:VL-13", api: "jira:VL-12" };
    page(parts, [{ ...MERGED, ref: "jira:VL-11" }, { ...MERGED, ref: "jira:VL-13", state: "open", task_status: "running", shown: "running", pr_url: null, pr_state: null }, { ...waiting, ref: "jira:VL-12" }]);
    const card = await screen.findByTestId("draft-store");
    await waitFor(() => expect(within(card).getByTestId("plan-now-jira:VL-11").textContent).toContain("Done"));
    expect(within(card).getByTestId("plan-now-jira:VL-13").textContent).not.toContain("Done");
    expect(order()).toContain("2 tasks. None is done yet.");
  });
});

test("the plan shown while the planner drafts the next version shows each issue's state now", async () => {
  approvedServing({ approved_by: "Muxxy", approved_version: 1, planning_task_id: "t-plan-2" }, [MERGED]);
  render(<MantineProvider theme={theme}><MemoryRouter><GoalPlan goal={{ ...JIRA_GOAL, status: "active" } as Goal} onApproved={() => undefined} embedded /></MemoryRouter></MantineProvider>);
  const now = await screen.findByTestId("plan-now-jira:VL-1");
  expect(within(now).getByRole("link", { name: "Open the task" }).getAttribute("href")).toBe("/tasks/t-9");
  expect(within(now).getByRole("link", { name: "#1822" }).getAttribute("href")).toBe("https://github.com/o/a/pull/1822");
  expect(within(screen.getByTestId("plan-issue-jira:VL-1")).getByTestId("plan-details-jira:VL-1")).toBeTruthy();
});
