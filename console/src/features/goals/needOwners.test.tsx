import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../../data";
import { theme } from "../../theme";
import { forgetNeeds, type ServerNeed } from "../overview/needsYou";
import { GoalPage } from "./GoalPage";
import { drawnBy, headerMoves } from "./needOwners";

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

function showPage(needs: ReturnType<typeof need>[]) {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/needs")) return respond({ needs, waiting: [], informs: [], tasks: [], goals: [], total: needs.length });
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1/document-review") return respond({ review: REVIEW, story: STORY });
    if (url === "/v1/goals/g-1/updates") {
      const update = { number: 1, headline: "The document is fixed.", body: "Muxxy fixed it.", needs_you: [], next: "", created_at: "2026-12-19T08:30:00Z" };
      return respond({ updates: [update], enabled: true, error: null, needs, paused: true, says: {} });
    }
    if (url === "/v1/goals/g-1/issues") return respond({ issues: [] });
    return respond(STOPPED);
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

test("each need has one part of the goal's page that draws it", () => {
  expect(["improve_document", "plan_document", "build_plan"].map(drawnBy)).toEqual(["standing", "standing", "standing"]);
  expect(["review_document", "improve_again"].map(drawnBy)).toEqual(["document", "document"]);
  expect(["merge", "approve_plan", "raise_budget", "retry", ""].map(drawnBy)).toEqual(["planner", "planner", "planner", "planner", "planner"]);
});

test("the header leaves out the moves a listed need offers, and keeps them while the needs are unread", () => {
  const moves = ["plan_document", "plan_build_document", "cancel"] as const;
  expect(headerMoves(moves, [{ action: "plan_document" }])).toEqual(["cancel"]);
  expect(headerMoves(moves, [])).toEqual([...moves]);
  expect(headerMoves(["build", "cancel"], [{ action: "build_plan" }])).toEqual(["cancel"]);
});
