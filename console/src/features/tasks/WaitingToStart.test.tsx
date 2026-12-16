import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Task } from "../../api";
import { STARTS, hold } from "./holdFixture";
import { theme } from "../../theme";
import { WaitingToStart, waitReason } from "./WaitingToStart";

afterEach(() => vi.unstubAllGlobals());

const QUEUED = { id: "t-1", title: "Fix it", status: "queued", goal_id: "g-1", external_ref: "github:o/r#7" } as Task;
function show(task: Task) {
  const { container } = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <WaitingToStart task={task} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return container.querySelector('[data-testid="waiting-to-start"]');
}

test("a task queued behind its goal's budget says so in dollars and cents, with a field for the goal's new budget", async () => {
  const goal = { id: "g-1", max_usd: "10.0000", spent_usd: "26.7900", budget_block_at: "11.00", budget_resume_to: "45.0000", issues: [] };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(goal), { status: 200, headers: { "Content-Type": "application/json" } })));
  const notice = show({ ...QUEUED, held: hold("goal_budget", "goal g-1 spent $26.79 of its $10.0000 budget, and stops at $11.00", { goal_id: "g-1" }) });
  expect(notice?.textContent).toContain("Waiting to start");
  expect(notice?.textContent).toContain("Its goal is out of budget. Raise the budget to carry on.");
  expect(((await screen.findByLabelText(/New goal budget/)) as HTMLInputElement).value).toBe("$45");
  expect(notice?.textContent).toContain("Now $10.00, and the goal has spent $26.79; it stops at $11.00");
  expect(screen.getByRole("button", { name: "Raise the goal's budget and carry on" })).toBeTruthy();
});

test("a task waiting for a place says so in a sentence, with nothing for the operator to do", () => {
  const notice = show({ ...QUEUED, held: hold("goal_parallel", "goal g-1 already runs 2 tasks, its limit", { goal_id: "g-1", holders: ["t-a", "t-b"] }) });
  expect(notice?.textContent).toContain("Its goal already has as many tasks running as it allows.");
  expect(notice?.textContent).toContain("Nothing for you to do.");
  expect(notice?.textContent).not.toContain("t-a");
});

test("a task waiting on another's files names that task by its title, never by ID or path", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ id: "t-a", title: "Profile image picker" }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const notice = show({ ...QUEUED, pr_url: "https://github.com/o/r/pull/9", held: hold("repo_area", "repo area src/api/tasks.py of o/r is held by t-a", { holders: ["t-a"], paths: ["src/api/tasks.py"], held_paths: ["src/api"] }) });
  expect((await screen.findByRole("link", { name: "Profile image picker" })).getAttribute("href")).toBe("/tasks/t-a");
  expect(notice?.textContent).toContain("Waiting its turn");
  expect(notice?.textContent).toContain("Another task is changing the same files. This one starts when that task finishes.");
  expect(notice?.textContent).toContain("Nothing for you to do.");
  // The scheduler's own reason, which names the ID, is under Details alone.
  const outside = notice!.cloneNode(true) as Element;
  outside.querySelectorAll('[data-testid="said-details"]').forEach((fold) => fold.remove());
  expect(outside.textContent).not.toMatch(/t-a|scheduler/);
});

test("a task whose goal is paused links to the goal, and one stopped by the kill switch points at the banner", () => {
  show({ ...QUEUED, held: hold("goal_status", "goal g-1 is paused", { goal_id: "g-1", status: "paused" }) });
  expect(screen.getByText("Its goal is paused. Resume the goal to start it.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the goal" }).getAttribute("href")).toBe("/goals/g-1");
  show({ ...QUEUED, id: "t-2", held: hold("kill_switch", "the kill switch is on: no task may start") });
  expect(screen.getByText("All work is stopped. The banner at the top says why.")).toBeTruthy();
});

test("a queued task nothing holds is next to start, and a running task shows no notice", () => {
  expect(show({ ...QUEUED, held: null, starts: STARTS })?.textContent).toContain("This task is next to start. Nothing is needed from you.");
  expect(waitReason({ status: "queued", held: null, starts: STARTS })).toBe("next to start");
  expect(waitReason({ status: "queued", held: hold("repo_area", "x", {}) })).toBe("waiting for a task that changes the same files");
  expect(waitReason({ status: "running", held: null })).toBeNull();
});

test("a blocked task lists each issue it waits on with its state", async () => {
  const issues = [
    { ref: "github:o/r#5", repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: "t-5", task_status: "running", task_status_reason: null, pr_url: null, pr_state: null, checks: null },
    { ref: "github:o/r#6", repo: "o/r", state: "closed", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null },
  ];
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ issues }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const blocked = { ...QUEUED, status: "blocked", depends_on: ["github:o/r#5", "github:o/r#6"] } as Task;
  show(blocked);

  expect(await screen.findByRole("link", { name: "Open its task" })).toBeTruthy();
  expect(screen.getByTestId("waits-on-github:o/r#5").textContent).toContain("open");
  expect(screen.getByTestId("waits-on-github:o/r#6").textContent).toContain("closed");
  expect(waitReason(blocked)).toBe("Waiting for 2 other issues to close");
});

test("a blocked task whose goal ended asks nothing here: the Task Manager cancels it, and its panel says so", async () => {
  const issues = [
    { ref: "github:o/r#5", repo: "o/r", state: "closed", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null },
  ];
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ goal_status: "canceled", issues }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const notice = show({ ...QUEUED, status: "blocked", depends_on: ["github:o/r#5"] } as Task);

  expect(await screen.findByTestId("waits-on-github:o/r#5")).toBeTruthy();
  expect(notice?.textContent).not.toContain("Cancel the task");
});

test("waitReason counts waits_on when set, else depends_on", () => {
  const both = { status: "blocked", held: null, depends_on: ["jira:VL-1", "jira:VL-2"] } satisfies Parameters<typeof waitReason>[0];
  expect(waitReason({ ...both, waits_on: ["jira:VL-2"] })).toBe("Waiting for another issue to close");
  expect(waitReason(both)).toBe("Waiting for 2 other issues to close");
  expect(waitReason({ status: "running", held: null, depends_on: ["jira:VL-1"] })).toBeNull();
});

test("a held task whose dependencies are all closed says they are done", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ id: "t-a", title: "Picker" }), { status: 200, headers: { "Content-Type": "application/json" } })));
  const notice = show({ ...QUEUED, depends_on: ["github:o/r#3"], waits_on: [], held: hold("repo_area", "held by t-a", { holders: ["t-a"], paths: ["src/api/tasks.py"] }) });
  await screen.findByRole("link", { name: "Picker" });
  expect(notice?.textContent).toContain("The issues it depends on are done.");
});
