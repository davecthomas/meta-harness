import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { PlanningView } from "./PlanningView";
import { reasonTarget } from "./staging";

// The Similar goals row lists the embedding models it picks from: answered here, so no read is left retrying
// after a test ends.
beforeEach(() => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ models: [{ name: "openai:text-embedding-3-small" }] }), { status: 200, headers: { "Content-Type": "application/json" } })));
});
afterEach(() => vi.unstubAllGlobals());

const DOC = { candidate: "harness:pi-plan/claude:claude-opus-5-5", max_usd: "3.00", goals: "all", max_issues: 60, issue_chars: 4000 };

function show(document: Record<string, any> = DOC, reasons: string[] = []) {
  const staged: [string[], unknown][] = [];
  render(
    <MantineProvider theme={theme}>
      <PlanningView
        staging={{
          document,
          original: document,
          stage: (path, value) => staged.push([path as string[], value]),
          reasons: (target) => reasons.filter((r) => reasonTarget("planning", document, r) === target),
        }}
      />
    </MantineProvider>,
  );
  return staged;
}

test("the planning tab says which goals are planned and where new tasks go, and names no model", () => {
  show();
  // The planner's model is under AI models.
  expect(screen.queryByText("claude:claude-opus-5-5")).toBeNull();
  expect(screen.getByText("Every goal")).toBeTruthy();
  expect(screen.getByText(/No task starts until you approve the goal's plan/)).toBeTruthy();
  // Left out of the document, the planner is casual and shares little detail.
  expect(screen.getByText("Casual and friendly")).toBeTruthy();
  expect(screen.getByText("Low detail")).toBeTruthy();
  // Left out of the document, new tasks go to the tracker.
  expect((screen.getByRole("switch", { name: "A plan's new tasks go to the issue tracker" }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByText("Added to the goal's issue tracker")).toBeTruthy();
});

test("each setting is changed in place: where new tasks go, the spend limit", () => {
  const staged = show();

  fireEvent.click(screen.getByRole("switch", { name: "A plan's new tasks go to the issue tracker" }));
  expect(staged).toEqual([[["track_new_tasks"], false]]);

  fireEvent.click(screen.getByRole("button", { name: /^Edit a planning task's spend limit$/i }));
  const limit = screen.getByLabelText("A planning task's spend limit");
  fireEvent.change(limit, { target: { value: "5" } });
  fireEvent.keyDown(limit, { key: "Enter" });
  expect(staged.at(-1)).toEqual([["max_usd"], "5.00"]);
});

test("a refused save's reason shows on the setting it is about", () => {
  show({ ...DOC, goals: "from_description" }, ["max_usd must be an amount above 0: the most a planning task may spend"]);

  expect(screen.getByText(/max_usd must be an amount above 0/)).toBeTruthy();
  expect(screen.getByText(/runs them without a plan/)).toBeTruthy();
  expect(reasonTarget("planning", DOC, "goals must be one of all, from_description")).toBe("goals");
});

test("the Similar goals tip says what New goal shows, and does not name the planner", async () => {
  show();
  fireEvent.mouseEnter(screen.getByRole("button", { name: "What Similar goals is" }));
  const tip = (await screen.findByRole("tooltip")).textContent ?? "";
  // New goal shows the open goals while a person writes; the planner plays no part.
  expect(tip).toMatch(/New goal/);
  expect(tip).toMatch(/open goals/);
  expect(tip).not.toMatch(/planner/i);
});

test("every name on the planning tab has an info tip with text", () => {
  show();
  const names = Array.from(document.querySelectorAll("th"));
  expect(names.length).toBeGreaterThan(0);
  for (const th of names) {
    expect(th.querySelector("button[aria-label^='What ']"), th.textContent ?? "").toBeTruthy();
  }
});
