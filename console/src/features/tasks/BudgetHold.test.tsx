import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useData } from "../../data";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type Task } from "../../api";
import { theme } from "../../theme";
import { AccessProvider, accessOf, type Access } from "../../access";

// Who is looking: null shows the page as a sysadmin sees it.
let viewer: Access | null = null;
import { fakeTime, pass } from "../../testClock";
import { BudgetHold } from "./BudgetHold";
import { REREAD_MS } from "./budgetAnswer";
import { MANAGER_CLAIM_MS } from "./api";
import { TaskManagerPanel } from "./TaskManagerPanel";
import PANEL from "../../../../tests/panel_cases.json";

afterEach(() => {
  vi.unstubAllGlobals();
});

// The task as the Task API serves it: its standing's moves offer the hold's answers while it waits on budget
// (moves.served), end_task alone past the ceiling, and its budget_request says whose budget it is.
function asServed(task: Task): Task {
  const held = task.status === "running" && task.waiting_on === "budget";
  const ceiling = task.budget_request?.over_ceiling;
  const forGoal = /and goal \S+ has spent/.test(task.status_reason ?? "");
  const moves = held ? (ceiling ? ["end_task"] : ["raise_task_budget", "end_task"]) : ["cancel"];
  return {
    ...task,
    budget_request: task.budget_request ?? (held && forGoal ? ({ for: "goal" } as Task["budget_request"]) : null),
    standing: { owner: held ? "operator" : "workflow", situation: held ? "budget_hold" : "working", moves, recommended: held ? moves[0] : null } as Task["standing"],
  };
}

const HELD = { id: "t-1", title: "Fix it", status: "running", waiting_on: "budget", max_usd: "10.00", goal_id: "g-1", status_reason: "fix run 4 needs about $1.00, and the task has $0.20 left of its $10.00 spend limit.", updated_at: "2026-11-18T10:00:00Z" } as Task;
// When an answer with a new limit saved it; a later updated_at is the workflow writing the task.
const ANSWERED_AT = "2026-11-18T10:00:05Z";
const WRITTEN_AT = "2026-11-18T10:00:09Z";

function show(task: Task) {
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
    return Promise.resolve(new Response(JSON.stringify(asServed({ ...task, waiting_on: "budget" })), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <AccessProvider value={viewer ?? accessOf({ roles: ["admin"] })}>
        <MemoryRouter>
          <BudgetHold task={asServed(task)} />
        </MemoryRouter>
      </AccessProvider>
    </MantineProvider>,
  );
  return { asked };
}

test("a task held for its own limit asks for a new limit, above the old one, and sends it", async () => {
  const { asked } = show(HELD);
  expect(screen.getByRole("alert").textContent).toContain("Fix run 4 needs about $1.00");
  const input = screen.getByLabelText(/New spend limit/) as HTMLInputElement;
  expect(input.value).toBe("$15");
  fireEvent.change(input, { target: { value: "8" } });
  expect((screen.getByRole("button", { name: "Raise the limit and carry on" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(input, { target: { value: "20" } });
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit and carry on" }));
  await screen.findByRole("status");
  expect(asked[0]).toEqual({ url: "/v1/tasks/t-1/budget", body: { action: "raise", max_usd: 20 } });
});

test("a task held for its goal's budget has a field for the goal's new budget, links to the goal, and can look again or end", async () => {
  const { asked } = show({ ...HELD, status_reason: "review run 2 needs about $0.30, and goal g-1 has spent $9.95 of its $10 budget. Raise the goal's budget, or end the task" });
  expect(await screen.findByLabelText(/New goal budget/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Raise the goal's budget and carry on" })).toBeTruthy();
  asked.length = 0;
  expect(screen.getByRole("link", { name: "Open the goal" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.queryByLabelText(/New spend limit/)).toBeNull();
  // Ending a task stops its run, so it asks first: one click sends nothing.
  fireEvent.click(screen.getByRole("button", { name: "End the task" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(asked).toHaveLength(0);
  fireEvent.click(dialog.getByRole("button", { name: "End the task" }));
  await screen.findByRole("status");
  expect(asked[0].body).toEqual({ action: "end" });
});

test("a task that is not held shows nothing", () => {
  show({ ...HELD, waiting_on: null });
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a hold that says what it asks for is granted in one click, and another limit can still be set", async () => {
  const request = { for: "task" as const, what: "fix run 4", needs_usd: "1.00", left_usd: "0.20", limit_usd: "10.00", add_usd: "1", to_usd: "11.00" };
  const { asked } = show({ ...HELD, budget_request: request });
  expect(screen.getByRole("alert").textContent).toContain("this task needs $1.00 more");
  // The other limit starts at what the request asks for, not at a guess.
  expect((screen.getByLabelText(/Or set another limit/) as HTMLInputElement).value).toBe("$11");

  fireEvent.click(screen.getByRole("button", { name: "Add $1.00 (new limit $11.00)" }));
  await screen.findByRole("status");
  expect(asked[0]).toEqual({ url: "/v1/tasks/t-1/budget", body: { action: "raise", max_usd: 11 } });
});

const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// The task's page as far as the hold goes: it shows the task as the store holds it, which every answer and read
// of it reaches.
function Page({ first }: { first: Task }) {
  const task = useData(api.task(first.id)).data ?? first;
  return <BudgetHold task={task} />;
}

// Serves the answer (the task as the Task API returns it: still held, with its old reason, and any new limit,
// which moves its updated_at) and each later read of the task: the task as it was until an answer is sent, then
// the next of reads each time, the last again once they run out.
function served(task: Task, reads: Partial<Task>[], other: (url: string) => Promise<Response> | null = () => null) {
  const asked: { url: string; body: any }[] = [];
  let read = 0;
  let answered = false;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    asked.push({ url, body });
    const elsewhere = other(url);
    if (elsewhere) return elsewhere;
    if (url === "/v1/tasks/t-1/budget") {
      answered = true;
      return json(asServed({ ...task, ...(body.max_usd ? { max_usd: String(body.max_usd), updated_at: ANSWERED_AT } : {}) }), 202);
    }
    if (url === "/v1/tasks/t-1") return json(asServed(answered ? ({ ...task, ...reads[Math.min(read++, reads.length - 1)] } as Task) : task));
    return json({ detail: "not here" }, 404);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Page first={asServed(task)} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

const raised = { max_usd: "15.00", updated_at: ANSWERED_AT };
const carriedOn = { max_usd: "15.00", waiting_on: null, status_reason: "the budget was raised; carrying on with fix run 4", updated_at: WRITTEN_AT };

test("once a raised limit is accepted, the alert gives way to what was sent, which clears when the task waits no more", async () => {
  fakeTime();
  const asked = served(HELD, [raised, carriedOn]);
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit and carry on" }));
  expect((await screen.findByRole("status")).textContent).toBe("You raised the limit to $15.00. The task continues at its next step.");
  expect(screen.queryByRole("alert")).toBeNull();
  // The scheduler has yet to hand the answer over: the task still reads as held, and the line stays.
  await pass(REREAD_MS);
  expect(screen.getByRole("status")).toBeTruthy();
  // The workflow took it: the task waits no more.
  await pass(REREAD_MS);
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  expect(screen.queryByRole("alert")).toBeNull();
  // The page's own first read, and one on each pass of the pace.
  expect(asked.filter((a) => a.url === "/v1/tasks/t-1")).toHaveLength(3);
});

test("a task held for a new reason after its workflow looked again shows the alert again, with that reason", async () => {
  fakeTime();
  const again = "fix run 4 needs about $6.00, and the task has $5.20 left of its $15.00 spend limit.";
  served(HELD, [{ ...raised, status_reason: again, updated_at: WRITTEN_AT }]);
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit and carry on" }));
  await screen.findByRole("status");
  await pass(REREAD_MS);
  expect((await screen.findByRole("alert")).textContent).toContain("$5.20 left of its $15.00 spend limit");
  expect(screen.queryByRole("status")).toBeNull();
  // The field starts again above the limit now set.
  expect((screen.getByLabelText(/New spend limit/) as HTMLInputElement).value).toBe("$23");
});

test("the line stays however long the scheduler takes, and the alert comes back once the workflow holds the task again", async () => {
  fakeTime();
  // A minute of reads with the answer not yet taken, then the workflow writes the hold again, its reason unchanged.
  const waiting = Array.from({ length: 20 }, () => raised);
  served(HELD, [...waiting, { ...raised, updated_at: WRITTEN_AT }]);
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit and carry on" }));
  await screen.findByRole("status");
  await pass(20 * REREAD_MS);
  expect(screen.getByRole("status")).toBeTruthy();
  expect(screen.queryByRole("alert")).toBeNull();
  await pass(REREAD_MS);
  expect((await screen.findByRole("alert")).textContent).toContain("Fix run 4 needs about $1.00");
  expect(screen.queryByRole("status")).toBeNull();
});

test("Grant says what was sent in place of the alert", async () => {
  const request = { for: "task" as const, what: "fix run 4", needs_usd: "1.00", left_usd: "0.20", limit_usd: "10.00", add_usd: "1", to_usd: "11.00" };
  served({ ...HELD, budget_request: request }, [{}]);
  fireEvent.click(screen.getByRole("button", { name: "Add $1.00 (new limit $11.00)" }));
  expect((await screen.findByRole("status")).textContent).toBe("You raised the limit to $11.00. The task continues at its next step.");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("End the task says what was sent in place of the alert", async () => {
  served(HELD, [{}]);
  fireEvent.click(screen.getByRole("button", { name: "End the task" }));
  fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "End the task" }));
  expect((await screen.findByRole("status")).textContent).toBe("You ended the task. It stops at its next step.");
  expect(screen.queryByRole("alert")).toBeNull();
});

const FOR_GOAL = { ...HELD, status_reason: "review run 2 needs about $0.30, and goal g-1 has spent $9.95 of its $10 budget. Raise the goal's budget, or end the task" } as Task;
const GOAL = { id: "g-1", title: "Saves", status: "budget_exhausted", max_usd: "10.00", budget_mode: "block", spent_usd: "9.95", budget_resume_to: "20.00" };
const goalServed = (url: string) =>
  url === "/v1/goals/g-1"
    ? json(GOAL)
    : url === "/v1/goals/g-1/resume-budget"
      ? json({ goal: { ...GOAL, max_usd: "20.00" }, from: "10.00", to: "20.00", spent_usd: "9.95", how: "worked out", tasks_told: ["t-1"] })
      : null;

test("Look again now, on a task held for its goal's budget, says what was sent in place of the alert", async () => {
  const asked = served(FOR_GOAL, [{}], goalServed);
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Check the budget again" }));
  expect((await screen.findByRole("status")).textContent).toBe("The task is checking the goal's budget again. It continues at its next step if the budget allows it.");
  expect(asked.find((a) => a.url === "/v1/tasks/t-1/budget")!.body).toEqual({ action: "raise" });
});

test("a read of the task from before the answer, arriving after it, leaves the line in place", async () => {
  fakeTime();
  // The first read was on its way before the answer was sent: the task as it was, held, with the old limit.
  const before = { max_usd: "10.00", updated_at: HELD.updated_at };
  served(HELD, [before, raised, carriedOn]);
  fireEvent.click(screen.getByRole("button", { name: "Raise the limit and carry on" }));
  await screen.findByRole("status");
  await pass(REREAD_MS);
  expect(screen.getByRole("status").textContent).toBe("You raised the limit to $15.00. The task continues at its next step.");
  expect(screen.queryByRole("alert")).toBeNull();
  await pass(REREAD_MS);
  expect(screen.getByRole("status")).toBeTruthy();
  await pass(REREAD_MS);
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  expect(screen.queryByRole("alert")).toBeNull();
});

const goalNotTelling = (url: string) =>
  url === "/v1/goals/g-1/resume-budget"
    ? json({ goal: { ...GOAL, max_usd: "20.00" }, from: "10.00", to: "20.00", spent_usd: "9.95", how: "worked out", tasks_told: [] })
    : goalServed(url);

test("a goal raise that did not tell this task asks the task to look again itself", async () => {
  const asked = served(FOR_GOAL, [{}], goalNotTelling);
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Raise the goal's budget and carry on" }));
  expect((await screen.findByRole("status")).textContent).toBe("You raised the goal's budget to $20.00. The task continues at its next step.");
  expect(asked.find((a) => a.url === "/v1/tasks/t-1/budget")!.body).toEqual({ action: "raise" });
});

test("a goal raise that did not tell this task, and a task that could not be asked, keeps the alert and says so", async () => {
  served(FOR_GOAL, [{}], (url) => (url === "/v1/tasks/t-1/budget" ? json({ detail: "the task's workflow did not answer" }, 503) : goalNotTelling(url)));
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Raise the goal's budget and carry on" }));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("could not tell the task to check it again");
  expect(screen.queryByRole("status")).toBeNull();
});

// The goal's raise went through, so the failure never says that nothing changed, even when the task's own send was
// refused (PartlyDone, action.ts).
test("a goal raise whose task refused to check again says the raise went through, and never that nothing changed", async () => {
  served(FOR_GOAL, [{}], (url) => (url === "/v1/tasks/t-1/budget" ? json({ detail: "The task is no longer held." }, 409) : goalNotTelling(url)));
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Raise the goal's budget and carry on" }));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toBe("The task is no longer held. You raised the goal's budget to $20.00, but Muxxy could not tell the task to check it again. Press Check the budget again.");
  expect(failed.textContent).not.toContain("Nothing changed.");
});

test("a goal raise that told this task sends nothing more for it", async () => {
  const asked = served(FOR_GOAL, [{}], goalServed);
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Raise the goal's budget and carry on" }));
  await screen.findByRole("status");
  expect(asked.find((a) => a.url === "/v1/tasks/t-1/budget")).toBeUndefined();
});

test("raising the goal's budget from the task's page says what was sent in place of the alert", async () => {
  served(FOR_GOAL, [{}], goalServed);
  await screen.findByLabelText(/New goal budget/);
  fireEvent.click(screen.getByRole("button", { name: "Raise the goal's budget and carry on" }));
  expect((await screen.findByRole("status")).textContent).toBe("You raised the goal's budget to $20.00. The task continues at its next step.");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a run that needs more than one task may spend offers no raise: it says why, with End and the task policy", () => {
  const asks = { for: "task", add_usd: "1", to_usd: "9.00", limit_usd: "8.00", ceiling_usd: "8.00", over_ceiling: true };
  show({ ...HELD, max_usd: "8.00", budget_request: asks } as Task);

  expect(screen.getByTestId("over-ceiling").textContent).toContain("needs a limit of $9.00. That is more than the $8.00 a single task may spend");
  expect(screen.queryByTestId("grant-request")).toBeNull();
  expect(screen.queryByText("Raise the limit and carry on")).toBeNull();
  expect(screen.getByText("End the task")).toBeTruthy();
  expect(screen.getByText("Change what one task may spend").getAttribute("href")).toBe("/config?kind=task_policy");
});

const WITH_REQUEST = { ...HELD, budget_request: { for: "task", what: "fix run 4", needs_usd: "1.00", limit_usd: "10.00", add_usd: "1.00", to_usd: "11.00" } } as Task;

test("while the Task Manager is about to raise the limit, the raise buttons are hidden and End the task stays", () => {
  show({ ...WITH_REQUEST, budget_request: { ...WITH_REQUEST.budget_request!, manager: { raising: true, says: "The Task Manager is raising this task's limit." } } } as Task);
  expect(screen.getByTestId("manager-raising").textContent).toContain("The Task Manager is raising this task's limit.");
  expect(screen.queryByTestId("grant-request")).toBeNull();
  expect(screen.queryByLabelText(/spend limit/i)).toBeNull();
  expect(screen.queryByRole("button", { name: "Raise the limit and carry on" })).toBeNull();
  expect(screen.getByRole("button", { name: "End the task" })).toBeTruthy();
});

test("a raise that did not happen brings the buttons back, and leaves the reason to the Task Manager's panel", () => {
  show({ ...WITH_REQUEST, budget_request: { ...WITH_REQUEST.budget_request!, manager: { raising: false, says: "The Task Manager did not raise this task's limit within 2 minutes, so it is up to you now." } } } as Task);
  expect(screen.queryByText(/within 2 minutes/)).toBeNull();
  expect(screen.getByTestId("grant-request")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Raise the limit and carry on" })).toBeTruthy();
});

// The hold as the Task API serves it while the Task Manager claims the raise, and once its 2 minutes end with no
// raise. Its record still says the Task Manager has the task: during the claim only Cancel is served. After it the
// hold's answers come back from the same answer the sentence reads (moves.claim_passed), and the task is served as
// the person's, with the sentence as its panel's (moves.has_it).
const RAISING_SAYS = "The Task Manager is raising this task's limit.";
const NOT_RAISED = "The Task Manager did not raise this task's limit within 2 minutes, so it is up to you now.";
const claimed = (moves: string[]) => ({ owner: "supervisor", situation: "budget_hold_raise", moves, recommended: moves.length > 1 ? moves[0] : null }) as unknown as Task["standing"];
const said = (text: string) => ({ text, raw: "", raw_by: "muxxy", kind: null, wordings: { "casual.low": text }, until: null, refs: [] });
const passed = (moves: string[]) => ({
  owner: "operator", situation: "budget_hold_raise", reason: NOT_RAISED, ask: null, claim_passed: "raise_limit", moves, recommended: moves[0],
  since: "2026-11-18T09:58:00Z", checked_at: "2026-11-18T10:00:00Z", attempts: 0, panel: { opening: PANEL.opens.operator, said: said(NOT_RAISED) },
}) as unknown as Task["standing"];
const raisingServed = (until: string) => ({ ...WITH_REQUEST, standing: claimed(["cancel"]), budget_request: { ...WITH_REQUEST.budget_request!, manager: { raising: true, says: RAISING_SAYS, until } } }) as Task;
const lateServed = { ...WITH_REQUEST, standing: passed(["raise_task_budget", "end_task", "cancel"]), budget_request: { ...WITH_REQUEST.budget_request!, manager: { raising: false, says: NOT_RAISED } } } as Task;

function shownAsServed(task: Task) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <BudgetHold task={task} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("while the Task Manager is raising the limit and no raise is served, the hold says so, not that the limit is too high", () => {
  vi.stubGlobal("fetch", () => json(raisingServed("2026-11-18T10:02:00Z")));
  shownAsServed(raisingServed("2026-11-18T10:02:00Z"));
  expect(screen.getByTestId("manager-raising").textContent).toContain(RAISING_SAYS);
  expect(screen.queryByTestId("over-ceiling")).toBeNull();
  expect(screen.queryByText(/more than .* a single task may spend/)).toBeNull();
  expect(screen.queryByTestId("grant-request")).toBeNull();
});

test("once its 2 minutes end with no raise, the served answers show, and the Task Manager's panel says why once", () => {
  vi.stubGlobal("fetch", () => json(lateServed));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <BudgetHold task={lateServed} />
        <TaskManagerPanel task={lateServed} status="running" />
      </MemoryRouter>
    </MantineProvider>,
  );
  const panel = screen.getByTestId("task-manager-panel");
  expect(panel.textContent).toContain(PANEL.opens.operator);
  expect(panel.textContent).toContain(NOT_RAISED);
  expect(document.body.textContent?.split(NOT_RAISED).length).toBe(2);
  expect(screen.getByTestId("grant-request")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Raise the limit and carry on" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "End the task" })).toBeTruthy();
  expect(screen.queryByTestId("over-ceiling")).toBeNull();
});

test("while the Task Manager is about to raise, the store reads the task on a pace, and the buttons come back once its 2 minutes end", async () => {
  fakeTime("2026-11-18T10:00:00Z");
  const until = "2026-11-18T10:02:00Z";
  const raising = raisingServed(until);
  const later = lateServed;
  // The Task API works out on each read whether the 2 minutes have ended (raise_limit.for_page), and no event says so.
  const urls: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    urls.push(url);
    return json(Date.now() < Date.parse(until) ? raising : later);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Page first={raising} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.queryByTestId("grant-request")).toBeNull();
  await pass(119_000);
  expect(screen.queryByTestId("grant-request")).toBeNull();
  // The page's own first read, then one on each turn of the pace.
  expect(urls.length).toBe(1 + Math.floor(119_000 / MANAGER_CLAIM_MS));
  await pass(MANAGER_CLAIM_MS);
  expect(screen.getByTestId("grant-request")).toBeTruthy();
  // The buttons are back, so the pace ends with them.
  const read = urls.length;
  await pass(5 * MANAGER_CLAIM_MS);
  expect(urls.length).toBe(read);
});

// Holds the answer to the hold until the test refuses it. Each read of the task answers it as it is.
function refusing(detail: string, task: Task = HELD): () => void {
  let refuse!: () => void;
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/tasks/t-1/budget"
      ? new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail }), { status: 409 }))))
      : json(asServed(task)),
  );
  return () => refuse();
}

function drawn(task: Task) {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Page first={asServed(task)} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("Raise the limit is busy from the press, holds the other answers back, and a refusal shows beside it", async () => {
  const refuse = refusing("The task is no longer held.");
  drawn(HELD);
  const raise = await screen.findByRole("button", { name: "Raise the limit and carry on" });
  fireEvent.click(raise);
  expect(raise.getAttribute("aria-busy")).toBe("true");
  expect(raise.textContent).toBe("Raising…");
  expect((screen.getByRole("button", { name: "End the task" }) as HTMLButtonElement).disabled).toBe(true);
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The task is no longer held. Nothing changed.");
  expect(raise.parentElement?.contains(failed)).toBe(true);
});

test("Add the asked amount is busy from the press, and a refusal shows beside it", async () => {
  const asking = { ...HELD, budget_request: { for: "task", what: "fix run 4", needs_usd: "1.00", limit_usd: "10.00", add_usd: "1", to_usd: "11.00" } } as Task;
  const refuse = refusing("The task is no longer held.", asking);
  drawn(asking);
  const grant = await screen.findByTestId("grant-request");
  fireEvent.click(grant);
  expect(grant.getAttribute("aria-busy")).toBe("true");
  expect(grant.textContent).toBe("Adding…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(grant.parentElement?.contains(failed)).toBe(true);
});

test("Check the budget again is busy from the press, and a refusal shows beside it", async () => {
  const refuse = refusing("The task is no longer held.", FOR_GOAL);
  drawn(FOR_GOAL);
  const check = await screen.findByRole("button", { name: "Check the budget again" });
  fireEvent.click(check);
  expect(check.getAttribute("aria-busy")).toBe("true");
  expect(check.textContent).toBe("Checking…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(check.parentElement?.contains(failed)).toBe(true);
});

test("End the task is busy from the press, and a refusal shows in its dialog", async () => {
  const refuse = refusing("The task has already ended.");
  drawn(HELD);
  fireEvent.click(await screen.findByRole("button", { name: "End the task" }));
  const dialog = within(await screen.findByRole("dialog"));
  const end = dialog.getByRole("button", { name: "End the task" });
  fireEvent.click(end);
  expect(end.getAttribute("data-loading")).toBe("true");
  refuse();
  expect((await dialog.findByTestId("confirm-failed")).textContent).toContain("The task has already ended.");
});

test("a viewer who only reads the task policy is offered See, not Change", () => {
  viewer = accessOf({ areas: { task_policy: "read" } });
  try {
    const asks = { for: "task", add_usd: "1", to_usd: "9.00", limit_usd: "8.00", ceiling_usd: "8.00", over_ceiling: true };
    show({ ...HELD, max_usd: "8.00", budget_request: asks } as Task);
    expect(screen.getByText("See what one task may spend").getAttribute("href")).toBe("/config?kind=task_policy");
    expect(screen.queryByText("Change what one task may spend")).toBeNull();
  } finally {
    viewer = null;
  }
});
