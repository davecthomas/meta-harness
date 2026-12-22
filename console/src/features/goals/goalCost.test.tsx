import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalsPage } from "./GoalsPage";
import { budgetLine, totals, usedPercent, type CostRow } from "./goalCost";
import { theme } from "../../theme";
import { AccessProvider, accessOf } from "../../access";

// A user, who reads their own goals: the list has no User column.
const USER = accessOf({ roles: ["operator"], areas: { own_goal: "change" } });

// Issue #296: each goal's cost beside its budget on the Goals page, with how much of the budget is used.

afterEach(() => vi.unstubAllGlobals());

// A goal's cell under a heading, in the table (the phone's cards hold the same text).
function cell(id: string, heading: string): HTMLElement {
  const table = screen.getByTestId("rows-table");
  const at = within(table).getAllByRole("columnheader").findIndex((h) => h.textContent === heading);
  return within(table).getByTestId(`goal-${id}`).querySelectorAll("td")[at] as HTMLElement;
}

const row = (id: string, cost: string | null, max: string | null, more: Partial<CostRow> = {}) => ({
  id,
  statement: `Goal ${id}`,
  title: `Goal ${id}`,
  repos: ["o/r"],
  label: "meta-harness:console-ux-and-a-long-label",
  modality: "fix",
  status: "canceled",
  auto_merge: false,
  max_usd: max,
  priority: 0,
  created_by: "dave",
  created_at: "2026-11-10T13:53:00Z",
  started_at: "2026-11-10T13:54:00Z",
  cost_usd: cost,
  cost_unknown: cost === null ? "ConnectionError: the event service did not answer" : null,
  ...more,
});

test("the words under a budget say how much is used, how far over, or that it stopped", () => {
  expect(budgetLine(row("a", "3.00", "30.00"))).toBe("10% used");
  expect(budgetLine(row("b", "34.10", "30.00"))).toBe("over by $4.10");
  // Stopped by its budget, as the planner serves it (goal_moves.budget_alert).
  expect(budgetLine(row("c", "5.00", "5.00", { status: "budget_exhausted", budget_alert: { state: "blocked", words: "stopped by its budget", title: "", says: "" } }))).toBe("stopped at its budget");
  expect(budgetLine(row("d", "2.00", null))).toBe("no budget");
  expect(budgetLine(row("e", null, "10.00"))).toBe("used: unknown");
  expect(usedPercent(row("f", "15.00", "10.00"))).toBe(150);
});

test("the totals add the known costs, count the unknown, and add budgets only when every goal has one", () => {
  expect(totals([row("a", "1.50", "10.00"), row("b", "2.25", "5.00")])).toEqual({ cost: 3.75, unknown: 0, budget: 15, hidden: 0 });
  expect(totals([row("a", "1.50", "10.00"), row("b", null, null)])).toEqual({ cost: 1.5, unknown: 1, budget: null, hidden: 0 });
  // A teammate's goal whose spend fields the planner left out counts in none of them, and is counted as hidden.
  const { max_usd: _budget, cost_usd: _cost, cost_unknown: _unknown, ...hidden } = row("c", "9.00", "9.00");
  expect(totals([row("a", "1.50", "10.00"), hidden as unknown as CostRow])).toEqual({ cost: 1.5, unknown: 0, budget: 10, hidden: 1 });
});

test("the Goals page shows each goal's cost and budget used, an unknown cost with why, and a total", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(
      new Response(
        JSON.stringify({
          goals: [row("g-1", "34.10", "30.00"), row("g-2", "0.42", null), row("g-3", null, "1.00")],
          total: 3,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    ),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals?show=all"]}>
        <Routes>
          <Route path="/goals" element={<AccessProvider value={USER}><GoalsPage /></AccessProvider>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );

  expect(within((await screen.findByTestId("rows-table"), cell("g-1", "Cost"))).getByText("$34.10")).toBeTruthy();
  expect(within(cell("g-1", "Budget")).getByText("over by $4.10")).toBeTruthy();
  expect(within(cell("g-2", "Budget")).getByText("no budget")).toBeTruthy();
  expect(within(cell("g-3", "Cost")).getByText("unknown")).toBeTruthy();
  expect(screen.getByTestId("goal-totals").textContent).toBe(
    "3 goals listed: $34.52 spent. The cost of 1 could not be read. Reload to try again.",
  );
  // The full label shows: a badge grows with its text instead of cutting it off.
  expect(within(screen.getByTestId("rows-table")).getAllByText("meta-harness:console-ux-and-a-long-label").length).toBe(3);
});

test("the Goals page shows a card for each goal, hidden from sm up, beside the unchanged table", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(
      new Response(
        JSON.stringify({ goals: [row("g-1", "34.10", "30.00"), row("g-2", "0.42", null)], total: 2 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    ),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals?show=all"]}>
        <Routes>
          <Route path="/goals" element={<AccessProvider value={USER}><GoalsPage /></AccessProvider>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  const cards = await screen.findByTestId("rows-cards");
  expect(cards.className).toContain("mantine-hidden-from-sm");
  for (const id of ["g-1", "g-2"]) {
    const card = within(screen.getByTestId(`card-${id}`));
    expect(cards.contains(screen.getByTestId(`card-${id}`))).toBe(true);
    expect(card.getByRole("link", { name: `Goal ${id}` }).getAttribute("href")).toBe(`/goals/${id}`);
    for (const label of ["Status", "Cost", "Budget", "Issues come from", "Label", "Repos", "Created"]) expect(card.getByText(label)).toBeTruthy();
    expect(card.getByText("Canceled")).toBeTruthy();
    expect(card.getByText("Issues that exist")).toBeTruthy();
    expect(card.getByText("meta-harness:console-ux-and-a-long-label")).toBeTruthy();
    expect(card.getByText("o/r")).toBeTruthy();
    expect(card.getByText(/2026/)).toBeTruthy();
  }
  const g1 = within(screen.getByTestId("card-g-1"));
  expect(g1.getByText("$34.10")).toBeTruthy();
  expect(g1.getByText("$30.00")).toBeTruthy();
  expect(g1.getByText("over by $4.10")).toBeTruthy();
  expect(within(screen.getByTestId("card-g-2")).getByText("no budget")).toBeTruthy();

  const table = screen.getByTestId("rows-table");
  expect(table.className).toContain("mantine-visible-from-sm");
  const heads = within(table).getAllByRole("columnheader").map((h) => h.textContent);
  expect(heads).toEqual(["Goal", "Status", "Cost", "Budget", "Issues come from", "Label", "Repos", "Created"]);
  expect(within(table).getAllByRole("row").length).toBe(3);
});
