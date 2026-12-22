// Created by the meta-harness in run t-c6a75019b11a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

import { LOCKED_SENTENCE } from "./steps/locked";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { ChangeGoalPage } from "./ChangeGoalPage";
import { theme } from "../../theme";
import { say } from "../../said";

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const BASE = { description: "", settings: [], credentials: [], missing_credentials: [], signed_in: true, configured: true, writes_progress: true, issue_url_prefix: null, goal_settings: [], goal_defaults: {} };
const TRACKERS = { default: "github", trackers: [{ ...BASE, scheme: "github", title: "GitHub Issues" }] };
const GOAL = {
  id: "g-1",
  title: "Speed up the export",
  statement: "Make the export faster.",
  repos: ["o/a"],
  label: "export",
  tracker: "github",
  tracker_settings: {},
  status: "active",
  ended: false,
  // What the planner serves the goal's owner (planner/goal_moves.py).
  moves: ["sweep", "pause", "cancel", "change", "follow_up"],
  autonomy: "standard",
  max_usd: "20.00",
  priority: 0,
  budget_overage_percent: 10,
  source: ["label"],
  issues: [],
};

// What saving a change would do, worked out from the query as the planner does for a goal with one task running
// in o/a and two issues not started there, one of them the goal's own.
function preview(query: URLSearchParams) {
  const repos = (query.get("repos") ?? "").split(",").filter(Boolean);
  const removed = repos.includes("o/a") ? [] : ["o/a"];
  const added = repos.filter((r) => r !== "o/a");
  const same = !removed.length && !added.length && (query.get("label") ?? "") === "export";
  const plan = same && !query.get("refs") && query.get("described") !== "true" ? "none" : "now";
  return {
    removed,
    added,
    running: removed.length ? [{ task_id: "t-1", title: "Cache the report", repo: "o/a", status: "running", pr_url: null }] : [],
    not_started: removed.length
      ? [
          { ref: "github:o/a#11", title: "Page the export", repo: "o/a", created: true },
          { ref: "github:o/a#3", title: "Export is slow", repo: "o/a", created: false },
        ]
      : [],
    plan,
    why: null,
    planning_usd: "5.00",
    refused: repos.length ? [] : ["a goal needs at least one repo: pick one"],
  };
}

// What the save answered: the request bodies it took, and the answer to give (a status of 400 or more refuses).
const saved: { bodies: Record<string, unknown>[]; answer: { status: number; body: unknown } } = { bodies: [], answer: { status: 200, body: { ...GOAL, said: ["No plan started."], done: { errors: [] } } } };

function stub(goal: Record<string, unknown> = GOAL, pick: Record<string, string> = {}, said?: string) {
  saved.bodies = [];
  saved.answer = { status: 200, body: { ...GOAL, said: ["No plan started."], done: { errors: ["Jira refused to close PROJ-4."] } } };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/g-1/change" && init?.method === "POST") {
      saved.bodies.push(JSON.parse(String(init.body)));
      return respond(saved.answer.body, saved.answer.status);
    }
    if (url === "/v1/goals/g-1/repos/pick" && init?.method === "POST") return respond(said ? { repos: pick, said } : { repos: pick });
    if (url.startsWith("/v1/goals/g-1/change")) return respond(preview(new URL(url, "http://x").searchParams));
    if (url === "/v1/needs") return respond({ needs: [], waiting: [], informs: [] });
    if (url === "/v1/goals/g-1") return respond(goal);
    if (url === "/v1/repos" || url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/a" }, { name: "o/b" }] });
    if (url === "/v1/trackers") return respond(TRACKERS);
    if (url === "/v1/limits") return respond({ max_parallel: 4, max_sandboxes: 8 });
    if (url.startsWith("/v1/labels")) return respond({ repos: ["o/a"], labels: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
}

function show(at = "/goals/g-1/change") {
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/goals/:goalId/change" element={<ChangeGoalPage />} />
          <Route path="/goals/:goalId" element={<p>Goal page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("the top of the page and every step folded, with step 1 locked", async () => {
  stub();
  show();
  expect(await screen.findByRole("heading", { name: "Speed up the export" })).toBeTruthy();
  expect(screen.getByTestId("change-trail").textContent).toContain("Goals");
  expect(screen.getByTestId("change-trail").textContent).toContain("Change");
  expect(screen.getByText("Changing this goal")).toBeTruthy();
  expect(screen.getByText("Open a step to change it. Nothing changes until you save.")).toBeTruthy();
  expect(screen.getByLabelText("Change the goal's title")).toBeTruthy();

  expect(screen.getByTestId("lock-1")).toBeTruthy();
  expect(screen.getByTestId("answer-1").textContent).toContain("Issues");
  expect(screen.getByTestId("answer-2").textContent).toContain("o/a");
  expect(screen.getByTestId("answer-3").textContent).toContain("label export");
  expect(screen.getByTestId("answer-4").textContent).toContain("budget $20");
  for (const q of ["Which repositories and issue tracker?", "Which issues?", "How should it run?"]) expect(screen.getByLabelText(`Change: ${q}`)).toBeTruthy();
  expect(screen.queryByLabelText("Change: What does the goal start from?")).toBeNull();
  expect(screen.queryByText("Changed")).toBeNull();
  expect(screen.queryByTestId("what-happens")).toBeNull();
});

test("moving the goal to another repo shows the running tasks, the issues not started and the plan", async () => {
  stub();
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  fireEvent.click(await within(step).findByRole("checkbox", { name: /o\/a/ }));
  fireEvent.click(within(step).getByRole("checkbox", { name: /o\/b/ }));
  const box = await screen.findByTestId("what-happens");
  expect(await within(box).findByText("1 task is running in o/a.")).toBeTruthy();
  expect((within(box).getByLabelText("Cancel them and close their pull requests") as HTMLInputElement).checked).toBe(false);
  expect((within(box).getByLabelText("Let them finish in o/a") as HTMLInputElement).checked).toBe(false);
  expect(within(box).getByText("2 issues in o/a have not started. They leave the goal.")).toBeTruthy();
  expect((within(box).getByLabelText("Close them in GitHub Issues as not planned") as HTMLInputElement).checked).toBe(true);
  expect(within(box).getByText("1 of them existed before the goal, so it stays open.")).toBeTruthy();
  expect(within(box).getByTestId("plan-sentence").textContent).toBe("Muxxy plans the goal again for o/b. You approve the new plan before any task runs.");
  expect(screen.queryByTestId("save-refused")).toBeNull();
});

test("at YOLO the plan sentence says Muxxy approves the new plan itself", async () => {
  stub({ ...GOAL, autonomy: "yolo" });
  show("/goals/g-1/change?step=3");
  fireEvent.change(await screen.findByLabelText("What should change"), { target: { value: "Also cover the CSV export." } });
  const box = await screen.findByTestId("what-happens");
  await waitFor(() => expect(within(box).getByTestId("plan-sentence").textContent).toBe("Muxxy plans the goal again with your change. Muxxy approves the new plan itself."));
});

test("a change to step 4 alone says Muxxy doesn't plan the goal again", async () => {
  stub();
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  fireEvent.change(within(step).getByLabelText("Priority"), { target: { value: "3" } });
  const box = await screen.findByTestId("what-happens");
  await waitFor(() => expect(within(box).getByTestId("plan-sentence").textContent).toBe("Muxxy saves the change and doesn't plan the goal again."));
  expect(within(box).queryByTestId("running-tasks")).toBeNull();
});

test("an emptied overage goes back to Default overage for a new goal", async () => {
  stub({ ...GOAL, budget_overage_percent: 15 });
  // An answer with no lines to say, so no notice stays up for the tests after this one.
  saved.answer = { status: 200, body: { ...GOAL, said: [], done: { errors: [] } } };
  const base = globalThis.fetch;
  let asked = false;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url !== "/v1/me/defaults") return base(url, init);
    asked = true;
    return respond({ default_overage_percent: 25 });
  });
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  const field = within(step).getByLabelText("Allowed overage") as HTMLInputElement;
  expect(field.value).toBe("15%");
  await waitFor(() => expect(asked).toBe(true));
  fireEvent.change(field, { target: { value: "" } });
  const save = await screen.findByRole("button", { name: "Save" });
  await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(save);
  await waitFor(() => expect(saved.bodies).toHaveLength(1));
  expect(saved.bodies[0].fields).toEqual({ budget_overage_percent: 25 });
});

test("each reason the save would be refused shows by the buttons", async () => {
  stub();
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  fireEvent.click(await within(step).findByRole("checkbox", { name: /o\/a/ }));
  const refused = await screen.findByTestId("save-refused");
  expect(refused.textContent).toContain(say("a goal needs at least one repo: pick one"));
  expect(refused.nextElementSibling?.textContent).toContain("Cancel");
});

test("step 2 keeps the repo picker open to change and locks the tracker", async () => {
  stub();
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  await waitFor(() => expect(within(step).getByText(/Repositories/)).toBeTruthy());
  expect(within(step).getByText(/Issue tracker\./)).toBeTruthy();
  expect(within(step).getByText(/GitHub Issues/)).toBeTruthy();
});

test("a step whose values differ from the goal says Changed", async () => {
  stub();
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  expect(screen.queryByTestId("changed-4")).toBeNull();
  const priority = within(step).getByLabelText("Priority");
  fireEvent.change(priority, { target: { value: "3" } });
  await waitFor(() => expect(screen.getByTestId("changed-4")).toBeTruthy());
  expect(screen.queryByTestId("changed-2")).toBeNull();
  expect(screen.queryByTestId("changed-3")).toBeNull();
});

// A sysadmin reads another user's goal: its row lists no move for them (planner/goal_moves.py), so the page says who
// may change it and draws no step.
test("a goal whose row offers no change says only its owner can change it, and draws no step", async () => {
  stub({ ...GOAL, owner: "ana@example.com", owner_name: "Ana", mine: false, moves: [] });
  show();
  expect(await screen.findByText("Only its owner, Ana, can change this")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the goal's page" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.queryByTestId("step-1")).toBeNull();
  expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
});

// A Muxxy dev reads a goal Muxxy runs on itself, which only a sysadmin changes.
test("a goal Muxxy runs on itself, offering its reader no change, says only a sysadmin can change it", async () => {
  stub({ ...GOAL, audience: "sysadmin", owner: "system", mine: false, access: "read", moves: [] });
  show();
  expect(await screen.findByText("Only an admin can change this")).toBeTruthy();
  expect(screen.queryByTestId("step-1")).toBeNull();
});

test("a goal that has ended shows the reopen line and no steps", async () => {
  stub({ ...GOAL, status: "met", ended: true });
  show();
  expect(await screen.findByText("This goal has ended. Reopen it on its page to change it.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the goal's page" }).getAttribute("href")).toBe("/goals/g-1");
  expect(screen.queryByTestId("step-1")).toBeNull();
  expect(screen.queryByTestId("step-4")).toBeNull();
});

test("Cancel goes back to the goal's page when nothing changed", async () => {
  stub();
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
});

test("Cancel with changes asks before leaving", async () => {
  stub();
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  fireEvent.change(within(step).getByLabelText("Priority"), { target: { value: "3" } });
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(await screen.findByText(/You have unsaved changes to the goal/)).toBeTruthy();
  expect(screen.queryByText("Goal page")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Discard" }));
  expect(await screen.findByText("Goal page")).toBeTruthy();
});

test("unticking a saved repo marks it removed, ticking a new one marks it added, and the step says Changed", async () => {
  stub();
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  expect(within(step).queryByText("removed")).toBeNull();
  fireEvent.click(await within(step).findByRole("checkbox", { name: /o\/a/ }));
  fireEvent.click(within(step).getByRole("checkbox", { name: /o\/b/ }));
  await waitFor(() => expect(within(step).getByText("removed")).toBeTruthy());
  expect(within(step).getByText("added")).toBeTruthy();
  expect(screen.getByTestId("changed-2").textContent).toBe("Changed");
});

test("Let Muxxy pick again ticks the picked repos and shows each reason", async () => {
  stub(GOAL, { "o/b": "It holds the export." });
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  expect(within(step).getByText("Muxxy reads the goal and picks its repos, with a reason for each.")).toBeTruthy();
  fireEvent.click(within(step).getByRole("button", { name: "Let Muxxy pick again" }));
  expect(await within(step).findByText("It holds the export.")).toBeTruthy();
  expect((within(step).getByRole("checkbox", { name: /o\/b/ }) as HTMLInputElement).checked).toBe(true);
  expect((within(step).getByRole("checkbox", { name: /o\/a/ }) as HTMLInputElement).checked).toBe(false);
  expect(within(step).getByText("added")).toBeTruthy();
  expect(within(step).getByText("removed")).toBeTruthy();
});

test("an empty pick shows the no_repo_found sentence", async () => {
  const sentence = "Muxxy found no repo for this goal among the repos you can push to. Choose its repos.";
  stub(GOAL, {}, sentence);
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  fireEvent.click(within(step).getByRole("button", { name: "Let Muxxy pick again" }));
  expect(await within(step).findByTestId("pick-none")).toBeTruthy();
  expect(within(step).getByTestId("pick-none").textContent).toContain("Muxxy found no repo for this goal among the repos you can push to.");
  expect((within(step).getByRole("checkbox", { name: /o\/a/ }) as HTMLInputElement).checked).toBe(true);
});

const SOURCES: [string, Record<string, unknown>][] = [
  ["issues", GOAL],
  ["spec", { ...GOAL, source: undefined, label: undefined, spec: { name: "plan.md" } }],
  ["describe", { ...GOAL, source: ["prompt"], label: undefined }],
];

test.each(SOURCES)("step 3 asks what should change for %s, with its help and a 4000 character limit", async (_name, goal) => {
  stub(goal);
  show("/goals/g-1/change?step=3");
  const field = (await screen.findByLabelText("What should change")) as HTMLTextAreaElement;
  expect(field.maxLength).toBe(4000);
  expect(screen.getByText("Muxxy plans again with this as its note.")).toBeTruthy();
  fireEvent.change(field, { target: { value: "Also cover the CSV export." } });
  await waitFor(() => expect(screen.getByTestId("changed-3")).toBeTruthy());
});

test("a label watch has no What should change field", async () => {
  stub({ ...GOAL, watch: { label: "export" } });
  show("/goals/g-1/change?step=3");
  await screen.findByTestId("watch-label");
  expect(screen.queryByLabelText("What should change")).toBeNull();
});

test("a folded step 3 tells how to add issues or describe a change", async () => {
  stub();
  show();
  expect((await screen.findByTestId("hint-3")).textContent).toBe("Open it to add issues or describe a change.");
});

test("picked issues are held as the change and mark step 3 Changed", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/trackers/issues/list")) {
      return respond({ issues: [{ ref: "github:o/a#7", number: 7, title: "Slow export", labels: [], status: "open", repo: "o/a", updated_at: "2026-01-01", held_by: null }], age_seconds: 0, error: "" });
    }
    if (url.startsWith("/v1/goals/g-1/change")) return respond(preview(new URL(url, "http://x").searchParams));
    if (url === "/v1/needs") return respond({ needs: [], waiting: [], informs: [] });
    if (url === "/v1/goals/g-1") return respond(GOAL);
    if (url === "/v1/repos" || url === "/v1/repos?pushable=1") return respond({ repos: [{ name: "o/a" }] });
    if (url === "/v1/trackers") return respond(TRACKERS);
    if (url === "/v1/limits") return respond({ max_parallel: 4, max_sandboxes: 8 });
    if (url.startsWith("/v1/labels")) return respond({ repos: ["o/a"], labels: [] });
    return respond({ detail: "not stubbed" }, 404);
  });
  show("/goals/g-1/change?step=3");
  const step = await screen.findByTestId("step-3");
  expect(screen.queryByTestId("changed-3")).toBeNull();
  await waitFor(() => expect((within(step).getByRole("button", { name: "Pick issues" }) as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(within(step).getByRole("button", { name: "Pick issues" }));
  const field = await screen.findByRole("combobox", { name: "Find issues by key, link or text" });
  act(() => field.focus());
  fireEvent.change(field, { target: { value: "slow" } });
  fireEvent.click(await screen.findByRole("checkbox", { name: "Select every issue on this page" }));
  fireEvent.click(screen.getByRole("button", { name: "Use these issues" }));
  await waitFor(() => expect(screen.getByTestId("changed-3")).toBeTruthy());
  expect(within(step).getByText("1 picked by hand.")).toBeTruthy();
});

test("step 3 lists the goal's issues, counts them and takes one out and offers it back", async () => {
  const issues = [
    { ref: "github:o/a#1", title: "Speed up", repo: "o/a" },
    { ref: "github:o/a#2", title: "Page it", repo: "o/a" },
  ];
  stub();
  const base = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/g-1/issues") return respond({ goal_id: "g-1", issues });
    if (url.startsWith("/v1/goals/g-1/change") && !init?.method) {
      const query = new URL(url, "http://x").searchParams;
      const answer = preview(query);
      const dropped = (query.get("drop") ?? "").split(",").filter(Boolean).map((ref) => ({ ref, title: "Page it", text: "Its task is running: the run is stopped and the task canceled.", leaves_pull_request: false }));
      return respond({ ...answer, dropped, plan: "now" });
    }
    return base(url, init);
  });
  show("/goals/g-1/change?step=3");
  const step = await screen.findByTestId("step-3");
  expect(await within(step).findByText("2 issues in the goal after you save.")).toBeTruthy();
  fireEvent.click(within(step).getByRole("button", { name: "Remove o/a#2" }));
  expect(within(step).getByText("1 issue in the goal after you save.")).toBeTruthy();
  const box = await screen.findByTestId("what-happens");
  expect((await within(box).findByTestId("dropped")).textContent).toContain("o/a#2 leaves the goal. Its task is running");
  fireEvent.click(within(step).getByRole("button", { name: "Keep o/a#2" }));
  expect(within(step).getByText("2 issues in the goal after you save.")).toBeTruthy();
});

// Takes the goal off o/a and onto o/b, which leaves one task running in o/a.
async function moveRepo() {
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  fireEvent.click(await within(step).findByRole("checkbox", { name: /o\/a/ }));
  fireEvent.click(within(step).getByRole("checkbox", { name: /o\/b/ }));
  return screen.findByTestId("what-happens");
}

test("Save stays off until the person picks what happens to the running tasks", async () => {
  stub();
  const box = await moveRepo();
  const button = await screen.findByRole("button", { name: "Save and plan again (up to $5)" });
  await within(box).findByText("1 task is running in o/a.");
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("One save, one new plan, however many steps you change.")).toBeTruthy();
  fireEvent.click(within(box).getByLabelText("Let them finish in o/a"));
  await waitFor(() => expect((screen.getByRole("button", { name: "Save and plan again (up to $5)" }) as HTMLButtonElement).disabled).toBe(false));
});

test("Save is off while nothing changed", async () => {
  stub();
  show();
  await screen.findByRole("heading", { name: "Speed up the export" });
  expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByText("One save, one new plan, however many steps you change.")).toBeNull();
});

test("a change to step 4 alone shows Save", async () => {
  stub();
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  fireEvent.change(within(step).getByLabelText("Priority"), { target: { value: "3" } });
  await screen.findByTestId("what-happens");
  const button = await screen.findByRole("button", { name: "Save" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  expect(screen.queryByText("One save, one new plan, however many steps you change.")).toBeNull();
});

test("Save sends the whole change in one request, opens the goal's page and says the answer's lines", async () => {
  stub();
  const box = await moveRepo();
  await within(box).findByText("1 task is running in o/a.");
  fireEvent.click(within(box).getByLabelText("Cancel them and close their pull requests"));
  const button = await screen.findByRole("button", { name: "Save and plan again (up to $5)" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(saved.bodies).toEqual([{ fields: { repos: ["o/b"] }, refs: [], drop: [], text: "", running: "cancel", close_not_started: true }]);
  expect(await screen.findByText("No plan started.")).toBeTruthy();
  expect(await screen.findByText("Jira refused to close PROJ-4.")).toBeTruthy();
});

test("a failed save says why beside the button and the form keeps what the person entered", async () => {
  stub();
  saved.answer = { status: 409, body: { detail: "The goal changed while you edited it." } };
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  fireEvent.click(within(step).getByTestId("more-settings"));
  const priority = within(step).getByLabelText("Priority") as HTMLInputElement;
  fireEvent.change(priority, { target: { value: "3" } });
  await screen.findByTestId("what-happens");
  const button = await screen.findByRole("button", { name: "Save" });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  const alert = await screen.findByTestId("goal-not-changed");
  expect(alert.textContent).toContain("The goal was not changed");
  expect(alert.textContent).toContain("The goal changed while you edited it.");
  expect(screen.queryByText("Goal page")).toBeNull();
  expect((within(screen.getByTestId("step-4")).getByLabelText("Priority") as HTMLInputElement).value).toBe("3");
});

test("a refused save shows its reason beside the button, keeps the form and cannot be pressed", async () => {
  stub();
  show("/goals/g-1/change?step=2");
  const step = await screen.findByTestId("step-2");
  fireEvent.click(await within(step).findByRole("checkbox", { name: /o\/a/ }));
  const refused = await screen.findByTestId("save-refused");
  expect(refused.textContent).toContain(say("a goal needs at least one repo: pick one"));
  expect((screen.getByRole("button", { name: /^Save/ }) as HTMLButtonElement).disabled).toBe(true);
  expect((within(step).getByRole("checkbox", { name: /o\/a/ }) as HTMLInputElement).checked).toBe(false);
  expect(saved.bodies).toEqual([]);
});

test("a new description saved from Improve with AI plans the goal again", async () => {
  stub({ ...GOAL, source: ["prompt"], label: undefined });
  const base = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url === "/v1/goals/enrich") return respond({ statement: "Make the export faster, and say why.", questions: [] });
    return base(url, init);
  });
  show("/goals/g-1/change?step=3");
  fireEvent.click(await screen.findByRole("button", { name: "Improve with AI" }));
  await screen.findByTestId("improve-done");
  const box = await screen.findByTestId("what-happens");
  await waitFor(() => expect(within(box).getByTestId("plan-sentence").textContent).toContain("plans the goal again"));
  const button = await screen.findByRole("button", { name: /^Save and plan again/ });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  expect(await screen.findByText("Goal page")).toBeTruthy();
  expect(saved.bodies[0].fields).toEqual({ statement: "Make the export faster, and say why." });
});

// The Self-healing system goal (planner/self_healing.py): a watch only a sysadmin sees, whose card set everything
// but its budget per month and its level. The label is the planner's to name: no file here spells System health's.
const HEALING = {
  ...GOAL,
  title: "Self-healing system",
  statement: "Fix each open issue as it appears.",
  label: "mh:health-label",
  audience: "sysadmin",
  max_usd: "50.00",
  watch: { repos: ["o/a"], since: "2026-12-16T00:00:00Z", stopped_at: null, last: null },
};

test("Change goal on the Self-healing system goal offers only its budget per month and its level", async () => {
  stub(HEALING);
  show();

  expect(await screen.findByRole("heading", { name: "Self-healing system" })).toBeTruthy();
  expect(screen.getByTestId("answer-1").textContent).toBe("Self-healing system");
  expect(screen.getByTestId("lock-1")).toBeTruthy();
  // The card set the rest: no step asks for the repos, the tracker or the label, and the title has no pencil.
  expect(screen.queryByText("Which repositories and issue tracker?")).toBeNull();
  expect(screen.queryByText("Which label?")).toBeNull();
  expect(screen.queryByTestId("step-3")).toBeNull();
  expect(screen.queryByRole("button", { name: "Change the goal's title" })).toBeNull();

  fireEvent.click(within(screen.getByTestId("step-2")).getByRole("button", { name: "Change: How should it run?" }));
  const runs = screen.getByTestId("step-2");
  expect(within(runs).getByTestId("self-healing-sets").textContent).toContain("mh:health-label");
  expect(within(runs).getByText("How much Muxxy does without asking")).toBeTruthy();
  expect(screen.queryByTestId("more-settings")).toBeNull();
  expect(screen.queryByLabelText("What should change")).toBeNull();

  fireEvent.change(within(runs).getByLabelText(/Budget per month/), { target: { value: "30" } });
  const save = await screen.findByRole("button", { name: "Save" });
  await waitFor(() => expect((save as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(save);
  await waitFor(() => expect(saved.bodies).toHaveLength(1));
  expect(saved.bodies[0]).toMatchObject({ refs: [], drop: [], text: "" });
  expect(saved.bodies[0].fields).toEqual({ max_usd: "30" });
});

// A goal from a spec or a description keeps both fields under More. Picked issues keep the budget there, not a label.
const FROM = {
  spec: { ...GOAL, label: null, spec: { name: "spec.md", chars: 10 } },
  described: { ...GOAL, label: null, source: ["prompt"] },
};

for (const [name, goal] of Object.entries(FROM)) {
  for (const [field, input] of [["budget", "Budget"], ["label", "Label"]]) {
    test(`a link to the ${field} of a goal from ${name} opens More with the field focused`, async () => {
      stub(goal);
      show(`/goals/g-1/change?step=4&field=${field}`);
      const step = await screen.findByTestId("step-4");
      expect(within(step).getByTestId("more-settings").getAttribute("aria-expanded")).toBe("true");
      await waitFor(() => expect(document.activeElement).toBe(within(step).getByLabelText(new RegExp(`^${input}`))));
    });
  }
}

test("a link to the budget of a goal from picked issues opens More with the budget focused", async () => {
  stub({ ...GOAL, label: null, source: ["issues"] });
  show("/goals/g-1/change?step=4&field=budget");
  const step = await screen.findByTestId("step-4");
  expect(within(step).getByTestId("more-settings").getAttribute("aria-expanded")).toBe("true");
  await waitFor(() => expect(document.activeElement).toBe(within(step).getByLabelText(/^Budget/)));
});

test("a link with no field leaves More closed", async () => {
  stub(FROM.spec);
  show("/goals/g-1/change?step=4");
  const step = await screen.findByTestId("step-4");
  expect(within(step).getByTestId("more-settings").getAttribute("aria-expanded")).toBe("false");
});

test("step 3 shows Stop after as a disabled slider at the saved stop, with the lock sentence, and Save sends no stop", async () => {
  stub({ ...GOAL, source: ["prompt"], label: undefined, stop: "plan" });
  show("/goals/g-1/change?step=3");
  const stop = within(await screen.findByTestId("stop-after"));
  const thumb = stop.getByRole("slider");
  expect(thumb.getAttribute("aria-disabled")).toBe("true");
  expect(thumb.getAttribute("aria-valuetext")).toBe("Plan");
  expect(stop.getByTestId("locked-value").textContent).toContain(`Stop after. ${LOCKED_SENTENCE}`);
  fireEvent.change(await screen.findByTestId("what-should-change"), { target: { value: "Also cover refunds" } });
  const button = await screen.findByRole("button", { name: /^Save/ });
  await waitFor(() => expect((button as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(button);
  await screen.findByText("Goal page");
  expect(saved.bodies[0].fields).not.toHaveProperty("stops_after");
  expect(JSON.stringify(saved.bodies)).not.toContain("stops_after");
});
