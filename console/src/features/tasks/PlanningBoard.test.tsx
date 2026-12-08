import { cleanup, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { MhEvent } from "../../api";
import { theme } from "../../theme";
import { PlanningBoard } from "./PlanningBoard";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

let n = 0;
const ev = (event_type: string, payload: Record<string, unknown>): MhEvent => ({
  position: ++n, event_id: String(n), event_type, time_utc: "2026-12-07T20:30:00Z", source: "", actor: null, run_id: "t:run-1", task_id: "t", payload,
});
const draft = (id: string, title: string, depends_on: string[] = []) => ev("issue_drafted", { draft_id: id, title, repo: "o/web", depends_on });

const board = (events: MhEvent[]) =>
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <PlanningBoard events={events} />
      </MemoryRouter>
    </MantineProvider>,
  );

test("a planning task with three drafted tasks shows three cards, in the order the run drafted them", () => {
  board([draft("store", "Store the exports"), draft("api", "Serve the exports", ["store"]), draft("ui", "Show the exports", ["api", "o/web#12"])]);

  const cards = screen.getAllByTestId("draft-card");
  expect(cards.map((c) => c.querySelector("p")?.textContent)).toEqual(["Store the exports", "Serve the exports", "Show the exports"]);
  expect(cards[2].textContent).toContain("Waits on Serve the exports, o/web#12");
});

test("a card shows its size once Muxxy sizes the task, and the plan's link once it is saved", () => {
  const drafts = [draft("store", "Store the exports"), draft("api", "Serve the exports")];
  board([...drafts, ev("issue_sized", { ref: "draft:g-1:api", size: "large", reasons: ["It changes the API and the store."] })]);

  const [store, api] = screen.getAllByTestId("draft-card");
  expect(within(store).queryByTestId("draft-size")).toBeNull();
  expect(within(api).getByTestId("draft-size").textContent).toBe("· large");
  expect(screen.queryByRole("link", { name: "Open the plan" })).toBeNull();
});

test("once the plan is saved, a card takes the words and size it was saved with, and the board links to the plan", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ goal_id: "g-1", plan: { version: 1, drafts: [{ draft_id: "store", title: "Store each export", size: "small" }] } }), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  board([draft("store", "Store the exports"), ev("plan_saved", { goal_id: "g-1", version: 1, drafts: 1, invalid: [] }), ev("plan_summarized", { summary: "One task reaches it.", gaps: ["No UI"] })]);

  expect(await screen.findByText("Store each export")).toBeTruthy();
  // Kept from an earlier version, a task is not sized again: its size is the one the version was saved with.
  expect(screen.getByTestId("draft-size").textContent).toBe("· small");
  expect(screen.getByRole("link", { name: "Open the plan" }).getAttribute("href")).toBe("/goals/g-1?tab=plan");
  expect(screen.getByTestId("planning-summary").textContent).toContain("No UI");
});
