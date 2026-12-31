import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { retries } from "../../client";
import { theme } from "../../theme";
import { Overview } from "./Overview";
import { forgetNeeds } from "./needsYou";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const goal = { goal_id: "g-2", goal: "Keep tasks through compaction", label: "mh:g-2", ref: "", task_id: "", pr_url: "", title: "", since: "" };
const approve = { ...goal, key: "approve_plan:g-2", asks: "Approve the plan", action: "approve_plan", what: "The plan is ready, with 16 new tasks." };
const base = { ...goal, key: "fix_base:g-2", action: "fix_base", asks: "Fix the default branch", what: "The default branch fails one check." };

function Arrived() {
  const at = useLocation();
  return <div data-testid="arrived">{at.pathname + at.search}</div>;
}

beforeEach(() => { window.localStorage.clear(); retries.baseMs = 0; });
afterEach(() => { vi.unstubAllGlobals(); retries.baseMs = 400; forgetNeeds(); });

function draw(needs: unknown[], answer: () => Response = () => json({}), tasks: unknown[] = []) {
  const sends = vi.fn((_url: string, _init: RequestInit) => answer());
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST") return sends(url, init);
    if (url === "/v1/needs") return json({ needs });
    if (url.startsWith("/v1/goals?")) return json({ goals: [], total: 0 });
    if (url.startsWith("/v1/tasks?")) return json({ tasks, total: tasks.length });
    if (url.startsWith("/v1/tasks/t-1")) return json({ id: "t-1", title: "Imports", external_ref: "github:o/r#1", status: "ready", pr_url: "https://github.com/o/r/pull/9", max_usd: "5" });
    return json({}, 404);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter><Routes>
        <Route path="/" element={<Overview />} />
        <Route path="/goals/:id/plan" element={<Arrived />} />
      </Routes></MemoryRouter>
    </MantineProvider>,
  );
  return sends;
}

async function ask(question: string) {
  fireEvent.click(screen.getByRole("button", { name: "Ask about work" }));
  const box = await screen.findByLabelText("Ask a question about the goals and tasks");
  fireEvent.change(box, { target: { value: question } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  return box;
}

test("a question shows its answer, and a 429 shows its message beside Ask", async () => {
  let asked = 0;
  const sends = draw([], () => ++asked === 1
    ? json({ answer: "Exports merged today.", in_record: true, actions: [] })
    : json({ detail: "No more questions until the limit resets at 2026-11-10T00:00:00+00:00 (midnight UTC)." }, 429));
  const box = await ask("What merged today?");
  expect(await screen.findByText("Exports merged today.")).toBeTruthy();
  expect(screen.queryByTestId("answer-actions")).toBeNull();
  expect(sends).toHaveBeenCalledWith("/v1/overview/ask", expect.objectContaining({ body: JSON.stringify({ question: "What merged today?" }) }));
  fireEvent.change(box, { target: { value: "And yesterday?" } });
  const button = screen.getByRole("button", { name: "Ask" });
  fireEvent.click(button);
  expect(button.getAttribute("aria-busy")).toBe("true");
  expect(button.textContent).toBe("Asking…");
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("limit resets at 2026-11-10");
  expect(button.parentElement?.contains(failed)).toBe(true);
  expect(screen.queryByText("Exports merged today.")).toBeNull();
});

test("an answer carries the buttons for what it suggests, each beside its goal", async () => {
  draw([], () => json({ answer: "Check the plan, then approve it.", in_record: true, actions: [{ ...goal, action: "open_goal", says: "plan" }, approve] }));
  await ask("What should I follow up on?");
  const [open, step] = await screen.findAllByTestId("answer-action");
  expect(open.textContent).toContain(goal.goal);
  expect(within(open).getByRole("link", { name: "Open the plan" }).getAttribute("href")).toBe("/goals/g-2");
  fireEvent.click(within(step).getByRole("button", { name: "Approve the plan" }));
  expect((await screen.findByTestId("arrived")).textContent).toBe("/goals/g-2/plan?do=approve");
});

test("Needs you groups diagnosed failures once and keeps a review without a diagnosis actionable", async () => {
  const diagnosis = { kind: "checks", summary: "Checks failed.", cause: "A test failed.", fix: "Retry it.", remedies: ["retry"] };
  draw([
    { ...goal, key: "retry:t-2", action: "retry", asks: "Retry or fix", task_id: "t-2", title: "Exports", what: "Checks failed." },
    { ...goal, key: "settle_review:t-1", action: "settle_review", asks: "Decide on the review", task_id: "t-1", title: "Imports", what: "Review findings remain." },
  ], undefined, [
    { id: "t-2", title: "Exports", external_ref: "github:o/r#2", status: "failed", standing: { diagnosis } },
    { id: "t-1", title: "Imports", external_ref: "github:o/r#1", status: "review_unresolved", standing: { diagnosis: null } },
  ]);
  const group = await screen.findByTestId("needs-you-failures");
  expect(within(group).getByRole("button", { name: "Retry" })).toBeTruthy();
  expect(screen.queryByTestId("needs-you-task-t-2")).toBeNull();
  const row = screen.getByTestId("needs-you-task-t-1");
  expect(within(row).getByRole("button", { name: "Try another fix" })).toBeTruthy();
});

test("Needs you puts approval and merge beside the steps they resolve", async () => {
  const sends = draw([approve, { ...goal, key: "merge:t-1", asks: "Merge", action: "merge", title: "Imports", task_id: "t-1", pr_url: "https://github.com/o/r/pull/9", what: "The pull request passed checks and review." }]);
  const row = await screen.findByTestId("needs-you-approve_plan:g-2");
  expect(row.textContent).toContain(approve.what);
  expect(await within(screen.getByTestId("needs-you-task-t-1")).findByRole("button", { name: "Merge pull request #9" })).toBeTruthy();
  fireEvent.click(within(row).getByRole("button", { name: "Approve the plan" }));
  expect((await screen.findByTestId("arrived")).textContent).toBe("/goals/g-2/plan?do=approve");
  expect(sends).not.toHaveBeenCalled();
});

test("a System health problem's title and Open lead to its own card, and a row whose button opens its page has no Open", async () => {
  const none = { ...goal, goal_id: "", goal: "", label: "" };
  draw([
    { ...none, key: "send_to_self_healing:s-1", asks: "Send to the self-healing goal", action: "send_to_self_healing", signature: "s-1", title: "The sweep stopped", what: "It logged this twice." },
    { ...none, key: "send_invite:pat@example.com", asks: "Email the invite", action: "send_invite", email: "pat@example.com", title: "pat@example.com", what: "The invite has not gone out." },
  ]);
  const problem = within(await screen.findByTestId("needs-you-send_to_self_healing:s-1"));
  const card = "/sysadmin/health?q=s-1&view=all";
  expect(["The sweep stopped", "Open"].map((name) => problem.getByRole("link", { name }).getAttribute("href"))).toEqual([card, card]);
  const invite = within(screen.getByTestId("needs-you-send_invite:pat@example.com"));
  expect(invite.getByRole("link", { name: "Email invite" }).getAttribute("href")).toBe("/sysadmin/users?invite=pat%40example.com");
  expect(invite.queryByRole("link", { name: "Open" })).toBeNull();
});

test("a plan fix offers Update the plan, then Dismiss", async () => {
  draw([{ ...goal, key: "accept_fix:g-2", asks: "Update the plan", what: "The planner drafted a fix.", action: "accept_fix", changes: ["Adds: track compaction after release"] }]);
  const step = await screen.findByTestId("needs-you-accept_fix:g-2");
  expect(step.textContent).toContain("The planner drafted a fix.");
  expect(within(step).getAllByRole("button").map((b) => b.textContent)).toEqual(["Update the plan", "Dismiss"]);
});

test("Fix it starts a fix for the base branch", async () => {
  const sends = draw([base], () => json({ goal_id: "g-2", started: ["mh:1"] }));
  fireEvent.click(await screen.findByRole("button", { name: "Fix it" }));
  await waitFor(() => expect(sends).toHaveBeenCalledWith("/v1/goals/g-2/base-fix", expect.anything()));
});

test("GitHub's failed checks on the default branch can be rerun or fixed, with a link to the check", async () => {
  const link = "https://github.com/o/r/actions/runs/7";
  const sends = draw([{ ...base, rerun: true, link }], () => json({ goal_id: "g-2", rerun: { "o/r": ["tests"] } }));
  expect((await screen.findByRole("link", { name: "Open the check" })).getAttribute("href")).toBe(link);
  expect(screen.getByRole("button", { name: "Fix it" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Rerun checks" }));
  await waitFor(() => expect(sends).toHaveBeenCalledWith("/v1/goals/g-2/base-rerun", expect.anything()));
});
