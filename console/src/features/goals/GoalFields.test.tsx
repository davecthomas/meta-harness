import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { forget, READS_AGAIN } from "../../data";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { GoalPage } from "./GoalPage";
import { theme } from "../../theme";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

// What the page asked the trackers for, in the test that runs now.
const trackerAsks: string[] = [];

afterEach(() => {
  vi.unstubAllGlobals();
  trackerAsks.length = 0;
});

function goal(status = "active", more: Record<string, unknown> = {}) {
  return {
    id: "g-1",
    title: "Fix issue 55",
    statement: "Close #55.",
    repos: ["o/r"],
    label: "mh:fix",
    modality: "fix",
    status,
    auto_merge: false,
    max_usd: "10",
    max_parallel: null,
    priority: 0,
    created_by: "dave",
    created_at: "2026-11-08T20:40:00Z",
    started_at: "2026-11-08T20:41:00Z",
    closed_at: ["met", "canceled"].includes(status) ? "2026-11-09T10:00:00Z" : null,
    issues: [],
    // What the planner serves with the goal (planner/goal_moves.py).
    ended: ["met", "canceled"].includes(status),
    moves: ["met", "canceled"].includes(status) ? ["reopen", "follow_up"] : ["sweep", "pause", "cancel", "change", "follow_up"],
    ...more,
  };
}

// The goal page over a fake API that records each PATCH body. refuse: the reason a PATCH is refused, if any.
// people: what the tracker lists for the assignee setting, or the reason it cannot list them. epics: the same
// for the parent setting.
type Listed = { value: string; label: string }[] | string;
function renderGoal(start: Record<string, unknown>, refuse?: string, people?: Listed, epics?: Listed) {
  let current = start;
  const patched: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url.startsWith("/v1/trackers/")) {
      trackerAsks.push(url);
      if (url.includes("/choices/parent")) return typeof epics === "string" ? respond({ detail: epics }, 422) : respond({ choices: epics ?? [] });
      return typeof people === "string" ? respond({ detail: people }, 422) : respond({ choices: people ?? [] });
    }
    if (init?.method === "PATCH") {
      const body = JSON.parse(String(init.body));
      patched.push(body);
      if (refuse) return respond({ detail: refuse }, 409);
      current = { ...current, ...body };
      return respond(current);
    }
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/limits") return respond({ max_parallel: 4, max_sandboxes: 8 });
    if (url === "/v1/repos" || url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/r" }, { name: "o/s" }] });
    if (url.startsWith("/v1/labels")) return respond({ repos: ["o/r"], labels: [] });
    return respond(current);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/:goalId" element={<GoalPage />} />
          <Route path="/goals/:goalId/change" element={<Landed />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  // The settings are in their own tab: open it once the page has loaded.
  void screen.findByRole("tab", { name: "Settings" }).then((tab) => fireEvent.click(tab));
  return patched;
}

function Landed() {
  const at = useLocation();
  return <p data-testid="landed">{at.pathname + at.search}</p>;
}

test.each([
  ["a goal described in words", { source: ["prompt"], label: undefined }, 3],
  ["a goal made of a label", {}, 4],
])("the description of %s is read-only and its pencil and Improve with AI open Change goal at step %i", async (_name, more, step) => {
  renderGoal(goal("active", more));

  expect(await screen.findByText("Close #55.")).toBeTruthy();
  fireEvent.click(screen.getByText("Close #55."));
  expect(screen.queryByLabelText("Description")).toBeNull();
  const to = `/goals/g-1/change?step=${step}`;
  expect(screen.getByRole("link", { name: "Change description" }).getAttribute("href")).toBe(to);
  expect(screen.getByRole("link", { name: "Improve with AI" }).getAttribute("href")).toBe(to);
  fireEvent.click(screen.getByRole("link", { name: "Improve with AI" }));
  expect((await screen.findByTestId("landed")).textContent).toBe(to);
});

test("an ended goal's description has no pencil and no Improve with AI", async () => {
  renderGoal(goal("met"));

  expect(await screen.findByText("Close #55.")).toBeTruthy();
  expect(screen.queryByRole("link", { name: "Change description" })).toBeNull();
  expect(screen.queryByRole("link", { name: "Improve with AI" })).toBeNull();
});

test("a refused save keeps the input open with the API's reason under it", async () => {
  renderGoal(goal(), "a goal with no picked issues needs a label: pick its issues first");

  fireEvent.click(await screen.findByText("Fix issue 55"));
  const input = await screen.findByLabelText("Title");
  fireEvent.change(input, { target: { value: "More." } });
  fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });

  expect((await screen.findByRole("alert")).textContent).toContain("needs a label");
  expect(screen.getByLabelText("Title")).toBeTruthy();
});

test("each repo Muxxy picked shows its reason on the goal page", async () => {
  renderGoal(goal("active", { repos: ["o/r", "o/s"], repo_reasons: { "o/r": "It holds the API.", "o/s": "It holds the console." } }));

  expect(await screen.findByText("It holds the API.")).toBeTruthy();
  expect(screen.getByText("It holds the console.")).toBeTruthy();
});

test("the goal's assignee is named as the tracker lists them, from the goal's project and repos", async () => {
  const people = [{ value: "acc-alice", label: "Alice Ng (alice@example.com)" }];
  renderGoal(goal("active", { tracker: "jira", tracker_settings: { project: "VL", assignee: "acc-alice" } }), undefined, people);

  const field = await screen.findByTestId("goal-assignee");
  await waitFor(() => expect(field.textContent).toContain("Alice Ng (alice@example.com)"));
  expect(field.textContent).not.toContain("not one of the people");
  expect(trackerAsks).toEqual(["/v1/trackers/jira/choices/assignee?project=VL&repos=o%2Fr"]);
  // The tracker line no longer repeats the raw id.
  expect(screen.queryByText(/assignee acc-alice/)).toBeNull();
});

test("an assignee the tracker no longer lists is marked, and one it cannot list is still shown", async () => {
  renderGoal(goal("active", { tracker_settings: { assignee: "octocat" } }), undefined, [{ value: "zed", label: "zed" }]);
  expect((await screen.findByText(/octocat is not one of the people the tracker can assign now/)).textContent).toContain("start a new goal that names another assignee");
  cleanup();

  renderGoal(goal("active", { tracker_settings: { assignee: "octocat" } }), undefined, "GitHub could not be reached");
  const unread = await screen.findByText(/The tracker's people could not be read/);
  expect(unread.textContent).toContain("GitHub could not be reached");
  // The store reads it again by itself, so the line says when instead of asking for a reload.
  expect(unread.textContent).toContain(READS_AGAIN);
  expect(unread.textContent).not.toContain("Reload");
  expect(screen.getByTestId("goal-assignee").textContent).toContain("octocat");
  cleanup();

  // None named: no list is asked for.
  renderGoal(goal());
  expect(await screen.findByText("The goal's owner, once they connect GitHub.")).toBeTruthy();
});

test.each([
  ["jira", /^The goal's owner, once they choose their jira account in Settings\.$/i],
  ["mh", /^The goal's owner\.$/],
])("a %s goal that names no assignee says its issues go to the owner, and what that takes", async (tracker, said) => {
  renderGoal(goal("active", { tracker, tracker_settings: {} }));
  expect(await screen.findByText(said)).toBeTruthy();
});

test("a Jira goal's parent is named as the project's epics list it", async () => {
  const epics = [{ value: "jira:VL-100", label: "VL-100: Checkout" }];
  renderGoal(goal("active", { tracker: "jira", tracker_settings: { project: "VL", parent: "jira:VL-100" } }), undefined, [], epics);

  const field = await screen.findByTestId("goal-parent");
  await waitFor(() => expect(field.textContent).toContain("VL-100: Checkout"));
  expect(field.textContent).toContain("The issues its plan creates go under it.");
  expect(field.textContent).not.toContain("not one of the project's open epics");
  expect(trackerAsks).toContain("/v1/trackers/jira/choices/parent?project=VL");
  // The tracker line no longer repeats the raw ref.
  expect(screen.queryByText(/parent jira:VL-100/)).toBeNull();
});

test("a parent that is no longer an open epic is marked, one that cannot be read is still shown, and none says so", async () => {
  const jira = (settings: Record<string, string>) => goal("active", { tracker: "jira", tracker_settings: { project: "VL", ...settings } });
  renderGoal(jira({ parent: "jira:VL-9" }), undefined, [], [{ value: "jira:VL-100", label: "VL-100: Checkout" }]);
  expect((await screen.findByText(/jira:VL-9 is not one of the project's open epics now/)).textContent).toContain("set each issue's parent in Jira");
  cleanup();
  forget();

  renderGoal(jira({ parent: "jira:VL-9" }), undefined, [], "Jira could not be reached");
  const unread = await screen.findByText(/The project's epics could not be read/);
  expect(unread.textContent).toContain("Jira could not be reached");
  expect(unread.textContent).toContain(READS_AGAIN);
  expect(screen.getByTestId("goal-parent").textContent).toContain("VL-9");
  cleanup();
  forget();
  trackerAsks.length = 0;

  renderGoal(jira({}));
  expect(await screen.findByText("None: the issues its plan creates have no parent.")).toBeTruthy();
  expect(trackerAsks.filter((url) => url.includes("/choices/parent"))).toEqual([]);
});

test("a GitHub goal shows no parent setting", async () => {
  renderGoal(goal("active", { tracker: "github" }));

  expect(await screen.findByText("The goal's owner, once they connect GitHub.")).toBeTruthy();
  expect(screen.queryByText("Parent")).toBeNull();
  expect(screen.queryByTestId("goal-parent")).toBeNull();
  expect(trackerAsks.filter((url) => url.includes("/choices/parent"))).toEqual([]);
});

test.each(["met", "canceled"])("a %s goal shows its fields read-only", async (status) => {
  renderGoal(goal(status));

  expect(await screen.findByRole("button", { name: "Reopen goal" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
  expect(screen.queryByRole("switch")).toBeNull();
  expect(screen.queryByRole("radio")).toBeNull();
  expect(screen.getByText(/^Standard: Muxxy fixes merge conflicts and review findings, and retries tasks, without asking/)).toBeTruthy();
});
