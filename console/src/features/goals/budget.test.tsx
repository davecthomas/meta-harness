import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal } from "../../api";
import { theme } from "../../theme";
import { BudgetAlert, BudgetMark, BudgetRow, ResumeBudget } from "./budget";
import { GoalProgress } from "./GoalBoard";

afterEach(() => vi.unstubAllGlobals());

const goal = (fields: Partial<Goal> = {}) =>
  ({
    id: "g-1", title: "Saves", statement: "x", status: "active", max_usd: "10.0000", budget_mode: "block",
    budget_overage_percent: 10, budget_block_at: "11.00", budget_state: "ok", spent_usd: "0.0000", budget_resume_to: null,
    ...fields,
  }) as Goal;

// How the planner serves a goal over its budget, or stopped by it (planner/goal_moves.budget_alert).
const OVER = { state: "over" as const, words: "over budget, stops at $11.00", title: "Over budget", says: "$10.40 spent of $10.00: over budget, stops at $11.00. The goal keeps running until it reaches that amount." };
const BLOCKED = { state: "blocked" as const, words: "stopped by its budget", title: "Stopped by its budget", says: "$26.79 spent of $10.00: stopped by its budget. No new task starts, and running tasks pause before their next run." };

const inPage = (ui: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);

test("the spend line says where a goal past its budget stands", () => {
  const issues = [{ ref: "github:o/r#1", repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: "t-1", task_status: "running", task_status_reason: null, pr_url: null, pr_state: null, checks: null }];
  inPage(<GoalProgress issues={issues} spend={{ "t-1": 10.4 }} budget="10" goal={goal({ budget_alert: OVER })} />);
  expect(screen.getByTestId("goal-progress").textContent).toContain("$10.40 spent of $10.00: over budget, stops at $11.00");
});

test("a list marks a goal that is over its budget or stopped by it, and no other", () => {
  inPage(
    <>
      <BudgetMark goal={goal()} />
      <BudgetMark goal={goal({ budget_alert: OVER })} />
      <BudgetMark goal={goal({ status: "budget_exhausted", budget_alert: BLOCKED })} />
    </>,
  );
  expect(screen.getAllByText(/budget$/).map((e) => e.textContent)).toEqual(["over budget", "stopped by budget"]);
});

test("the alert draws the planner's words and no button its moves leave out", () => {
  inPage(<BudgetAlert goal={goal({ budget_alert: OVER, moves: ["sweep", "pause", "cancel"] })} onResumed={() => undefined} />);
  expect(screen.getByTestId("budget-alert").textContent).toContain(OVER.says);
  expect(screen.queryByRole("button", { name: "Raise budget" })).toBeNull();
});

test("a goal within its budget has no alert", () => {
  const { container } = inPage(<BudgetAlert goal={goal()} onResumed={() => undefined} />);
  expect(container.querySelector('[data-testid="budget-alert"]')).toBeNull();
});

test("a stopped goal's alert resumes it at the worked-out budget in one step", async () => {
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const answer = { goal: goal({ max_usd: "45" }), from: "10.0000", to: "45", spent_usd: "26.79", how: "worked out", tasks_told: [] };
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const resumed = vi.fn();
  const stopped = goal({ status: "budget_exhausted", budget_alert: BLOCKED, moves: ["raise_budget", "cancel"], spent_usd: "26.7900", budget_resume_to: "45.0000" });
  inPage(<BudgetAlert goal={stopped} onResumed={resumed} />);

  expect(screen.getByTestId("budget-alert").textContent).toContain("$26.79 spent of $10.00: stopped by its budget");
  fireEvent.click(screen.getByRole("button", { name: "Raise budget" }));
  fireEvent.click(await screen.findByRole("button", { name: "Raise to $45.00 and carry on" }));

  await waitFor(() => expect(resumed).toHaveBeenCalled());
  // The suggested budget left as it was: the planner works the amount out, and records how.
  expect(sent).toEqual([{ url: "/v1/goals/g-1/resume-budget", body: {} }]);
});

test("resume sends the operator's own amount when they change it, and reads the goal when given only its id", async () => {
  const sent: { url: string; body: unknown }[] = [];
  const stopped = goal({ status: "budget_exhausted", budget_state: "blocked", spent_usd: "26.7900", budget_resume_to: "45.0000" });
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    sent.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const answer = url.endsWith("/resume-budget") ? { goal: stopped, from: "10", to: "60", spent_usd: "26.79", how: "", tasks_told: [] } : { ...stopped, issues: [] };
    return Promise.resolve(new Response(JSON.stringify(answer), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  inPage(<ResumeBudget goalId="g-1" />);

  fireEvent.click(screen.getByRole("button", { name: "Raise budget" }));
  const input = await screen.findByLabelText("Raise the budget from $10.00 to");
  fireEvent.change(input, { target: { value: "60" } });
  fireEvent.click(await screen.findByRole("button", { name: "Raise to $60.00 and carry on" }));

  // The goal is read when the dialog opens, and again once the resume changed it, so every page shows its new budget.
  await waitFor(() => expect(sent.length).toBe(3));
  expect(sent).toEqual([{ url: "/v1/goals/g-1", body: null }, { url: "/v1/goals/g-1/resume-budget", body: { to_usd: "60.00" } }, { url: "/v1/goals/g-1", body: null }]);
});

test("the budget and its overage share one row, with the most one goal may spend", () => {
  const { container } = inPage(<BudgetRow goal={goal({ budget_ceiling: "100.00" })} readOnly={false} save={async () => undefined} />);
  const row = container.querySelector('[data-testid="budget-row"]')!;
  expect(row.textContent).toContain("$10.00");
  expect(row.textContent).toContain("10% over, stops at $11.00");
  expect(row.textContent).toContain("The most one goal may spend is $100.00");
  // Every goal's budget stops it: there is no choice to warn and keep going.
  expect(row.textContent).not.toContain("Warn and keep going");
});

test("under the track budget policy a goal over its budget keeps going, with nothing to resume", () => {
  const says = "$42.00 spent of $10.00: over budget, and it keeps going. The budget policy only tracks spend, so nothing is stopped.";
  // The planner offers no raise for a budget that stops nothing (goal_moves.for_goal).
  const tracked = goal({ budget_policy: "track", budget_block_at: null, moves: ["sweep", "pause", "cancel"], budget_alert: { state: "over", words: "over budget, and it keeps going", title: "Over budget", says }, spent_usd: "42" });
  const { container } = inPage(
    <>
      <BudgetAlert goal={tracked} onResumed={() => undefined} />
      <BudgetRow goal={tracked} readOnly={false} save={async () => undefined} />
    </>,
  );
  expect(container.textContent).toContain("The budget policy only tracks spend, so nothing is stopped.");
  expect(container.textContent).toContain("this budget does not stop the goal for now");
  expect(screen.queryByRole("button", { name: "Raise budget" })).toBeNull();
});

test("a watching goal's budget says per month, with the month's spend", () => {
  const issues = [{ ref: "github:o/r#1", repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: "t-1", task_status: "running", task_status_reason: null, pr_url: null, pr_state: null, checks: null }];
  inPage(<GoalProgress issues={issues} spend={{ "t-1": 99 }} budget="10" goal={goal({ budget_period: "month", spent_usd: "3.5000", cost_usd: "99.00" })} />);
  expect(screen.getByTestId("goal-progress").textContent).toContain("$3.50 spent this month of $10.00 per month");
});
