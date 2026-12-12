import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { ActionButton } from "../../components/ActionButton";
import { useData } from "../../data";
import { theme } from "../../theme";
import { goalsApi as api } from "./api";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const plan = (version: number) => ({ goal_id: "g-1", status: "planning", planning_task_id: null, plan: { version, drafts: [] } });
const goal = (statement: string) => ({ id: "g-1", title: "Exports", statement, status: "active", issues: [] });

// The Plan section's read and its Save button, as the goal's page draws them.
function SavePlan() {
  const shown = useData(api.goalPlan("g-1"));
  return (
    <MantineProvider theme={theme}>
      <p data-testid="version">{shown.data?.plan ? `Version ${shown.data.plan.version}` : "Reading"}</p>
      <ActionButton doing="Saving…" run={(run) => run(api.savePlan("g-1", []))}>Save</ActionButton>
    </MantineProvider>
  );
}

test("saving a plan shows the answer at once and makes no second read of the plan", async () => {
  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/g-1/plan" && init?.method === "PUT") return respond(plan(2));
    if (!init?.method) reads.push(url);
    if (url === "/v1/goals/g-1/plan") return respond(plan(1));
    return respond({ detail: "not stubbed" }, 404);
  });
  render(<SavePlan />);
  await waitFor(() => expect(screen.getByTestId("version").textContent).toBe("Version 1"));

  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() => expect(screen.getByTestId("version").textContent).toBe("Version 2"));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" }).getAttribute("aria-busy")).toBeNull());
  expect(reads.filter((url) => url === "/v1/goals/g-1/plan")).toHaveLength(1);
});

// The goal's own read and the list of open goals, and a field saved in place.
function SaveStatement() {
  const own = useData(api.goal("g-1"));
  const open = useData(api.openGoals());
  return (
    <MantineProvider theme={theme}>
      <p data-testid="own">{own.data?.statement ?? "Reading"}</p>
      <p data-testid="listed">{open.data?.items.map((g) => g.statement).join(", ") ?? "Reading"}</p>
      <ActionButton doing="Saving…" run={(run) => run(api.patchGoal("g-1", { statement: "Export to CSV." }))}>Save</ActionButton>
    </MantineProvider>
  );
}

test("a saved goal shows in its own read and in every list at once, though the read after the save fails", async () => {
  let saved = false;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/g-1" && init?.method === "PATCH") {
      saved = true;
      return respond(goal("Export to CSV."));
    }
    if (url === "/v1/goals/g-1") return saved ? respond({ detail: "The planner did not answer." }, 400) : respond(goal("Add exports."));
    if (url.startsWith("/v1/goals?")) return saved ? respond({ detail: "The planner did not answer." }, 400) : respond({ goals: [goal("Add exports.")], total: 1 });
    return respond({ detail: "not stubbed" }, 404);
  });
  render(<SaveStatement />);
  await waitFor(() => expect(screen.getByTestId("listed").textContent).toBe("Add exports."));
  await waitFor(() => expect(screen.getByTestId("own").textContent).toBe("Add exports."));

  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() => expect(screen.getByTestId("own").textContent).toBe("Export to CSV."));
  expect(screen.getByTestId("listed").textContent).toBe("Export to CSV.");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save" }).getAttribute("aria-busy")).toBeNull());
  // The reads after it failed, and the saved goal stays.
  expect(screen.getByTestId("own").textContent).toBe("Export to CSV.");
  expect(screen.getByTestId("listed").textContent).toBe("Export to CSV.");
});
