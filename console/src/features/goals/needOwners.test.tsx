import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../../data";
import { theme } from "../../theme";
import { forgetNeeds, type ServerNeed } from "../overview/needsYou";
import { GoalPage } from "./GoalPage";
import { drawnBy, headerMoves, ownerOf } from "./needOwners";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
  forgetNeeds();
});

const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

const said = (text: string) => ({ text, raw: text, raw_by: "muxxy", kind: "goal_standing", wordings: {} });

// A goal from a document that stopped after Improve, as the planner serves it: status paused, ending improved, and a
// button for each later stop among its moves.
const STOPPED = {
  id: "g-1",
  title: "Exports",
  statement: "Let users export their data",
  repos: ["o/r"],
  label: null,
  modality: "fix",
  status: "paused",
  auto_merge: false,
  max_usd: null,
  priority: 0,
  created_by: "dave",
  created_at: "2026-12-19T08:00:00Z",
  started_at: null,
  ended: false,
  planning: false,
  issues: [],
  stages: ["review", "improve", "plan", "build"],
  stage: "improve",
  stop: "improve",
  ending: "improved",
  moves: ["plan_document", "plan_build_document", "cancel"],
  running_seconds: 600,
  running_since: null,
  running_as_of: "2026-12-19T09:00:00Z",
  standing: {
    state: "stopped",
    reason: "the goal stopped after Muxxy fixed its document and the next review found nothing that blocks",
    ask: "It goes on when you pick what comes next.",
    yours: [],
    moving: 0,
    outside: null,
    stage: "improve",
    said: said("The goal stopped after Muxxy fixed its document and the next review found nothing that blocks. It goes on when you pick what comes next."),
  },
};

const need = (action: string, more: Partial<ServerNeed> & { stops?: string[] } = {}) => ({
  key: `${action}:g-1`, what: `Why ${action} waits.`, ref: "", action, task_id: "", pr_url: "", asks: action, title: "", since: "", goal_id: "g-1", goal: "Exports", label: "", ...more,
});

// What a review of the document found: five problems, all fixed in pull request #1852, then a review that found none.
const REVIEW = {
  model: "m", rounds: 2, state: "done", standing: "passed", read_from: "o/r docs/exports.md at commit abc123", started: true, summary: "",
  says: "The review found 5 problems: 0 that block, 0 suggestions, 5 fixed.",
  findings: [1, 2, 3, 4, 5].map((n) => ({ id: `d1-${n}`, kind: "completeness", severity: "blocking", says: `Gap ${n}.`, change: "", asks: false, tasks: [], line: n, status: "fixed" })),
  groups: { blocking: [], advice: [], fixed: ["d1-1", "d1-2", "d1-3", "d1-4", "d1-5"], dismissed: [] },
  counts: { found: 5, fixed: 5, open: 0, advice: 0, dismissed: 0 },
};
const STORY = {
  says: "The first review found 5 problems. Muxxy fixed all 5 in pull request #1852. The second review found no new problems.",
  pulls: [{ number: 1852, url: "https://github.com/o/r/pull/1852" }],
};

function showPage(needs: ReturnType<typeof need>[], goal: Record<string, unknown> = STOPPED, more: Record<string, unknown> = {}) {
  vi.stubGlobal("fetch", (url: string) => {
    if (url in more) return respond(more[url]);
    if (url.startsWith("/v1/needs")) return respond({ needs, waiting: [], informs: [], tasks: [], goals: [], total: needs.length });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW, story: STORY });
    if (url === "/v1/goals/g-1/updates") {
      const update = { number: 1, headline: "The document is fixed.", body: "Muxxy fixed it.", needs_you: [], next: "", created_at: "2026-12-19T08:30:00Z" };
      return respond({ updates: [update], enabled: true, error: null, needs, paused: true, says: {} });
    }
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [] });
    return respond(goal);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("a goal stopped after Improve shows each of its buttons once, on the line at the top of its page", async () => {
  // 2026-12-19: "Plan this document" showed three times: the header, the Document review section and the planner's
  // Needs you.
  showPage([need("plan_document", { stops: ["plan", "build"] }), need("merge", { task_id: "t-1" })]);

  const line = await screen.findByTestId("goal-standing-buttons");
  await waitFor(() => expect(within(line).getAllByRole("button").map((b) => b.textContent)).toEqual(["Plan", "Plan and build"]));
  expect(screen.getAllByRole("button", { name: "Plan" })).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "Plan and build" })).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Plan this document" })).toBeNull();
  // The planner's Needs you still draws what no other part draws.
  const asked = await screen.findByTestId("planner-needs-you");
  expect(asked.textContent).toContain("Why merge waits.");
  expect(asked.textContent).not.toContain("Why plan_document waits.");
  // The line never says the goal is paused.
  expect(screen.getByTestId("goal-standing").textContent).not.toMatch(/paused|Resume/);
});

test("the Document review section heads the Overview and tells what each review found and what Muxxy did", async () => {
  showPage([need("plan_document", { stops: ["plan", "build"] })]);

  const part = await screen.findByTestId("document-review");
  await waitFor(() => expect(within(part).getByTestId("review-says").textContent).toBe(STORY.says));
  const link = within(part).getByRole("link", { name: "Open pull request #1852" });
  expect(link.getAttribute("href")).toBe("https://github.com/o/r/pull/1852");
  // No lone count of what was fixed beside the story, which already says it.
  expect(within(part).queryByTestId("review-fixed")).toBeNull();
  // It comes before About this goal.
  const about = screen.getByText("About this goal");
  expect(part.compareDocumentPosition(about) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

// The goal at a stage, its standing as the planner serves it (planner/goal_standing.py).
const atStage = (status: string, stage: string, standing: Record<string, unknown>) => ({
  ...STOPPED,
  status,
  stage,
  stop: "build",
  ending: null,
  moves: ["cancel"],
  planning: status === "planning",
  standing: { yours: [], moving: 0, outside: null, stage, need: null, ...standing },
});

test("a fix that waits for its merge names the merge at the top of the page, and only there draws its button", async () => {
  // 2026-12-20: the line said the pull request "passed checks and review" with no button, and the one Merge button
  // was on the planner's card at the bottom of Overview.
  const reason = "Muxxy's fix of the document waits for you to merge pull request #1858";
  const ask = "Once it merges, Muxxy reviews the document again.";
  const goal = atStage("reviewing", "improve", { state: "needs_you", reason, ask, need: { action: "merge", key: "merge:t-1" }, said: said(`${reason}. ${ask}`) });
  const merge = need("merge", { key: "merge:t-1", task_id: "t-1", pr_url: "https://github.com/o/r/pull/1858", what: "Improve docs/exports.md: PR #1858 passed checks and review." });

  showPage([merge], goal, { "/v1/tasks/t-1": { id: "t-1", status: "ready", pr_url: merge.pr_url } });

  const line = await screen.findByTestId("goal-standing");
  expect(line.textContent).toContain(`${reason}. ${ask}`);
  expect(await within(screen.getByTestId("goal-standing-buttons")).findByRole("button", { name: "Merge pull request #1858" })).toBeTruthy();
  await screen.findByTestId("planner-updates");
  expect(screen.getAllByRole("button", { name: /^Merge/ })).toHaveLength(1);
  expect(screen.queryByTestId("planner-needs-you")).toBeNull();
});

test("a goal being planned says at the top that Muxxy writes its plan, and what comes next", async () => {
  const goal = atStage("planning", "plan", {
    state: "held",
    reason: "Muxxy is writing the plan",
    ask: "It shows on the Plan tab when it is ready, for you to approve.",
    said: said("Muxxy is writing the plan. It shows on the Plan tab when it is ready, for you to approve."),
  });

  showPage([], goal);

  const line = await screen.findByTestId("goal-standing");
  expect(line.textContent).toContain("Muxxy is writing the plan. It shows on the Plan tab when it is ready, for you to approve.");
  expect(screen.getByText("Planning")).toBeTruthy();
});

test("a plan that waits for its owner says so in the badge and at the top, whose one button opens the Plan tab", async () => {
  const what = "The plan is ready, with 2 new tasks. None of its tasks start until you approve it.";
  const goal = atStage("planning", "plan", { state: "needs_you", reason: what, ask: "", need: { action: "approve_plan", key: "approve_plan:g-1" }, said: said(what) });

  showPage([need("approve_plan", { what })], goal);

  const line = await screen.findByTestId("goal-standing");
  expect(line.textContent).toContain(what);
  expect(screen.getByText("Plan waits for you")).toBeTruthy();
  expect(screen.queryByText("Planning")).toBeNull();
  const open = await within(screen.getByTestId("goal-standing-buttons")).findByRole("button", { name: "Open the plan" });
  expect(screen.getAllByRole("button", { name: /Open the plan|Approve the plan/ })).toHaveLength(1);
  fireEvent.click(open);
  await waitFor(() => expect(screen.getByRole("tab", { name: /Plan/ }).getAttribute("aria-selected")).toBe("true"));
});

test("the need a goal's standing names is drawn at the top of its page, and every other by its action", () => {
  const standing = { need: { action: "merge", key: "merge:t-1" } };
  expect(ownerOf({ action: "merge", key: "merge:t-1" }, standing)).toBe("standing");
  expect(ownerOf({ action: "merge", key: "merge:t-2" }, standing)).toBe("planner");
  expect(ownerOf({ action: "review_document", key: "review_document:g-1" }, standing)).toBe("document");
  expect(ownerOf({ action: "merge", key: "merge:t-1" }, null)).toBe("planner");
});

test("each need has one part of the goal's page that draws it", () => {
  expect(["improve_document", "plan_document", "build_plan"].map(drawnBy)).toEqual(["standing", "standing", "standing"]);
  expect(["review_document", "answer_document", "improve_again"].map(drawnBy)).toEqual(["document", "document", "document"]);
  expect(["merge", "approve_plan", "raise_budget", "retry", ""].map(drawnBy)).toEqual(["planner", "planner", "planner", "planner", "planner"]);
});

test("the header leaves out the moves a listed need offers, and keeps them while the needs are unread", () => {
  const moves = ["plan_document", "plan_build_document", "cancel"] as const;
  expect(headerMoves(moves, [{ action: "plan_document" }])).toEqual(["cancel"]);
  expect(headerMoves(moves, [])).toEqual([...moves]);
  expect(headerMoves(["build", "cancel"], [{ action: "build_plan" }])).toEqual(["cancel"]);
});
