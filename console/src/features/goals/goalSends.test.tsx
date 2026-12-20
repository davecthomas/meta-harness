import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../../api";
import { forget, sent, useData } from "../../data";

// Approve and start, and Cancel, change the goal, its plan and its tasks. Each send names them among what it changes
// (client.ts `about`), so every part of the goal's page that shows one of them reads it again at the answer, with no
// reload. 2026-12-20: after Approve and start the page kept saying Planning, and after Cancel the goal's issues
// still read open, until a reload.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

const respond = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));

// The reads the goal's page shows the goal by: its row, its tasks, its plan and its issues.
function Page() {
  useData(api.goal("g-1"));
  useData(api.tasks({ goalId: "g-1" }, 0, 1000));
  useData(api.goalPlan("g-1"));
  useData(api.goalIssuesChecked("g-1"));
  return null;
}

const SHOWN = ["/v1/goals/g-1", "/v1/tasks", "/v1/goals/g-1/plan", "/v1/goals/g-1/issues"];

test.each([
  ["Approve and start", api.approvePlan("g-1")],
  ["Approve, kept in Muxxy", api.approvePlan("g-1", false)],
  ["Cancel", api.cancelGoal("g-1", false)],
  ["Cancel and close its issues", api.cancelGoal("g-1", true)],
])("%s names the goal, its plan and its tasks, and every read of them is read again at its answer", async (_, described) => {
  const named = (described.about.changes ?? []).filter((change) => change.goal === "g-1").flatMap((change) => change.kinds);
  expect(named).toEqual(expect.arrayContaining(["goal", "plan", "task", "issue", "needs"]));

  const reads: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    reads.push(url.split("?")[0]);
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [] });
    if (url === "/v1/goals/g-1/plan") return respond({ goal_id: "g-1", plan: null });
    return respond({ id: "g-1", status: "active", issues: [] });
  });
  render(<Page />);
  await waitFor(() => expect(new Set(reads)).toEqual(new Set(SHOWN)));
  reads.length = 0;

  await act(() => sent(described.about, { goal_id: "g-1", plan: null }));

  // The plan's own read is shown from Approve's answer (`shows`); every other read is read again.
  const again = described.about.shows ? SHOWN.filter((path) => path !== "/v1/goals/g-1/plan") : SHOWN;
  expect(new Set(reads)).toEqual(new Set(again));
});

// The Document review's story says whether Muxxy's fix of the document runs or waits for the owner's merge, from the
// fix's task and the needs list (planner/document_story.py). So a change to either reads it again. 2026-12-20: the
// top line said the fix waited for a merge while the story under it still said Muxxy was fixing it, until a reload.
test("the Document review is read again when a task or the needs list of its goal changes", () => {
  const about = api.documentReview("g-1").about;
  expect(about.goal).toBe("g-1");
  expect(about.on).toEqual(expect.arrayContaining(["goal", "task", "needs"]));
});
