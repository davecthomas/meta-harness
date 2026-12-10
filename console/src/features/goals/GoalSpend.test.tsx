import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { GoalSpend } from "./GoalSpend";

afterEach(() => vi.unstubAllGlobals());

test("a goal's spend shows how much went to own runs, reviews and fixes, and each task most expensive first", async () => {
  const spend = {
    goal_id: "g-1", max_usd: "10.00", usd: "26.79", by_kind: { task: "16.00", review: "2.79", fix: "8.00" },
    tasks: [
      { task_id: "t-2", title: "Record prompts", status: "failed", usd: "10.15", by_kind: { task: "4.00", review: "1.20", fix: "4.95" }, runs: 9, turns: 240 },
      { task_id: "t-1", title: "Inline editing", status: "closed", usd: "6.50", by_kind: { task: "5.00", review: "0.50", fix: "1.00" }, runs: 4, turns: 90 },
    ],
  };
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    return Promise.resolve(new Response(JSON.stringify(spend), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalSpend goalId="g-1" />
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(await screen.findByText(/across 2 tasks/)).toBeTruthy();
  expect(asked).toEqual(["/v1/goals/g-1/spend"]);
  const kinds = screen.getByTestId("goal-spend-kinds").textContent ?? "";
  expect(kinds).toContain("Tasks' own runs: $16.00 (60%)");
  expect(kinds).toContain("Fixes: $8.00 (30%)");
  const dear = screen.getByTestId("goal-spend-t-2");
  expect(dear.textContent).toContain("$10.15");
  expect(dear.textContent).toContain("240");
  expect(screen.getByRole("link", { name: "Record prompts" }).getAttribute("href")).toBe("/tasks/t-2?tab=spend");
  // It shows in the tab with no button or dialog, and the table ends with its totals.
  expect(screen.queryByRole("button", { name: "Where the money went" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
  const totals = screen.getByTestId("goal-spend-total").textContent ?? "";
  expect(totals).toContain("Total, 2 tasks");
  expect(totals).toContain("13");
  expect(totals).toContain("330");
  expect(totals).toContain("$16.00");
  expect(totals).toContain("$26.79");
});

function show(goalId: string, answer: () => Response) {
  vi.stubGlobal("fetch", () => Promise.resolve(answer()));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalSpend goalId={goalId} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a failed read of the spend shows why", async () => {
  show("g-fail", () => new Response(JSON.stringify({ detail: "The spend is out of reach." }), { status: 502, headers: { "Content-Type": "application/json" } }));
  expect(await screen.findByText(/The spend is out of reach/)).toBeTruthy();
});

test("a goal with no task runs shows a total of $0.00 and an empty table", async () => {
  const spend = { goal_id: "g-none", max_usd: null, usd: "0", by_kind: {}, tasks: [] };
  show("g-none", () => new Response(JSON.stringify(spend), { status: 200, headers: { "Content-Type": "application/json" } }));
  expect(await screen.findByText(/across 0 tasks/)).toBeTruthy();
  expect(screen.getByText("$0.00", { selector: "span" })).toBeTruthy();
  expect(screen.getByTestId("goal-spend-total").textContent).toContain("Total, 0 tasks");
  expect(screen.queryByTestId(/^goal-spend-t-/)).toBeNull();
});

test("a watching goal's spend line says the total covers all time and the budget is per month", async () => {
  const spend = { goal_id: "g-1", max_usd: "10.00", usd: "99.00", by_kind: { task: "99.00" }, tasks: [] };
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify(spend), { status: 200, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalSpend goalId="g-1" unit=" per month" />
      </MemoryRouter>
    </MantineProvider>,
  );
  const line = await screen.findByText(/spent in all/);
  expect(line.parentElement?.textContent).toContain("$99.00 spent in all, across 0 tasks. The budget is $10.00 per month.");
});
