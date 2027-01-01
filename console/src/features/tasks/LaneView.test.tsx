import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { changed } from "../../data";
import { building, buildTask, ev, failing, issueLanes, laneRun, openIssue, planning, runTask, when, type World } from "./testIssue";
import { fakeTime } from "../../testClock";

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

const PLANNED = (): World => ({ tasks: { p: runTask("closed") }, lanes: issueLanes([laneRun()]), events: planning(), issue: { shown: "needs_you", says: "This issue's plan waits for your approval.", need_key: "plan:g" } });
const BUILT = (): World => ({ tasks: { p: runTask("closed"), b: buildTask("running") }, lanes: issueLanes([laneRun()], "b"), events: [...planning(), ...building()], spend: { b: "3.67" } });
const DONE = (): World => ({ ...BUILT(), tasks: { p: runTask("closed"), b: buildTask("failed") }, events: [...planning(), ...building(), ...failing()] });
// A fact of the world changed, as the console's stream of changes would say it.
const moved = (kinds: ("plan" | "task")[], task: string | null = null) => act(async () => { await changed({ kinds, task, goal: "g" }); });
const lane = (key: string) => screen.findByTestId(`lane-${key}`);
const header = async (key: string) => within(await lane(key)).getAllByRole("button")[0];

test("an issue's planning run and its build are two lanes of one page, each headed by its worker, its status, its time and its cost", async () => {
  openIssue(DONE(), "/tasks/b");
  const planner = await header("planner-0");
  await waitFor(() => expect(planner.textContent).toContain("48 s"));
  expect(planner.textContent).toMatch(/^PlannerDone48 s\$0\.64$/);
  expect((await header("builder-0")).textContent).toMatch(/^BuilderFailed9 min 12 s\$3\.67$/);
  // One control for how the steps show, over both lanes.
  expect(screen.getAllByLabelText("How the steps are shown")).toHaveLength(1);
  expect(screen.getByTestId("issue-time").textContent).toBe("Planning 48 s, waiting 5 min, building 9 min 12 s");
  expect(screen.getByTestId("issue-cost").textContent).toBe("Planning $0.64. Building $3.67.");
});

test("the Builder's header and the line above it name one cost for the build, its spend report's", async () => {
  // The report counts what no step shows, so it is more than the steps' $3.67.
  openIssue({ ...DONE(), spend: { b: "4.10" } }, "/tasks/b");
  const builder = await header("builder-0");
  await waitFor(() => expect(builder.textContent).toContain("$4.10"));
  expect(screen.getByTestId("issue-cost").textContent).toBe("Planning $0.64. Building $4.10.");
});

test("a lane's header folds and unfolds it, and is tall enough to press", async () => {
  openIssue(BUILT(), "/tasks/b");
  const planner = await header("planner-0");
  await within(await lane("planner-0")).findAllByTestId(/^list-step-/);
  expect(planner.style.minHeight).toMatch(/2\.75rem|44px/);
  expect(planner.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(planner);
  expect(planner.getAttribute("aria-expanded")).toBe("false");
  expect(within(await lane("planner-0")).queryByTestId(/^list-step-/)).toBeNull();
  fireEvent.click(planner);
  expect(planner.getAttribute("aria-expanded")).toBe("true");
});

const folded = async (key: string) => (await header(key)).getAttribute("aria-expanded") === "false";

test("on a phone the Planner's lane opens folded when there is a Builder's, and on a wider screen it stays open", async () => {
  openIssue(BUILT(), "/tasks/b", true);
  expect(await folded("planner-0")).toBe(true);
  expect(await folded("builder-0")).toBe(false);
  expect((await header("planner-0")).parentElement!.style.position).toBe("sticky");
});

test("on a wide screen both lanes open unfolded", async () => {
  openIssue(BUILT(), "/tasks/b");
  expect(await folded("planner-0")).toBe(false);
  expect((await header("planner-0")).parentElement!.style.position).toBe("");
});

// The build of an open page on a phone is queued.
async function handOver(world: World): Promise<void> {
  const built = BUILT();
  Object.assign(world, { tasks: built.tasks, lanes: built.lanes, events: [...world.events, ...building()] });
  await moved(["plan", "task"]);
  await lane("builder-0");
}

test("on a phone left open, the Planner's lane folds as the Builder's opens", async () => {
  const world = PLANNED();
  openIssue(world, "/tasks/p?issue=github:o/r%237", true);
  expect(await folded("planner-0")).toBe(false);
  await handOver(world);
  expect(await folded("planner-0")).toBe(true);
});

test("on a phone left open, the Planner's lane stays as it is for a reader who did anything on the page", async () => {
  const world = PLANNED();
  openIssue(world, "/tasks/p?issue=github:o/r%237", true);
  expect(await folded("planner-0")).toBe(false);
  fireEvent.wheel(document.body);
  await handOver(world);
  expect(await folded("planner-0")).toBe(false);
});

test("a reader's own unfold stands when the page changes, and when they leave the tab and come back", async () => {
  const world = BUILT();
  openIssue(world, "/tasks/b", true);
  fireEvent.click(await header("planner-0"));
  expect(await folded("planner-0")).toBe(false);
  world.tasks.b = buildTask("failed");
  await moved(["task"], "b");
  fireEvent.click(screen.getByRole("radio", { name: "Spend" }));
  await waitFor(() => expect(screen.queryByTestId("lane-planner-0")).toBeNull());
  fireEvent.click(screen.getByRole("radio", { name: "Timeline" }));
  expect(await folded("planner-0")).toBe(false);
});

test("the plan opens from the step that saved it, and no longer stands above the tabs", async () => {
  openIssue(BUILT(), "/tasks/b");
  const step = await within(await lane("planner-0")).findByText(/^Plan saved, version 52/);
  // The lane ends at the plan it saved: its header says the run is done, and no step says so again.
  expect(within(await lane("planner-0")).getAllByTestId(/^list-step-/).map((found) => found.textContent)).toEqual([
    expect.stringContaining("Queued"), expect.stringContaining("Planning run"), expect.stringContaining("Wrote the summary"), expect.stringMatching(/Plan saved, version 52\. Kept as one change\.?$/),
  ]);
  expect(screen.queryByText("One change does it.")).toBeNull();
  fireEvent.click(step);
  expect(within(await lane("planner-0")).getByText("One change does it.")).toBeTruthy();
  // One link to the plan, which the step that saved it has.
  expect(within(await lane("planner-0")).getByRole("link", { name: "Open the plan" }).getAttribute("href")).toBe("/goals/g?tab=plan");
});

test("a plan that waits for a person ends its lane with the row's sentence and its button", async () => {
  const world = PLANNED();
  world.others = { "/v1/needs": { needs: [{ key: "plan:g", kind: "plan", action: "approve_plan", asks: "Approve the plan", what: "The plan waits.", title: "The goal", since: when(48), goal_id: "g", goal: "The goal", label: null, ref: null, task_id: null }] } };
  openIssue(world, "/tasks/p?issue=github:o/r%237");
  const planner = within(await lane("planner-0"));
  expect((await planner.findByTestId("list-step-asks")).textContent).toContain("This issue's plan waits for your approval");
  expect(await planner.findByRole("button", { name: "Approve the plan" })).toBeTruthy();
  // The time a person took is no part of the Planner's: its header keeps the run's.
  expect((await header("planner-0")).textContent).toContain("48 s");
});

test("a run that plans several issues says its cost is shared, and keeps its own status", async () => {
  const given = [{ ref: "github:o/r#7", title: null, task_id: null }, { ref: "github:o/r#8", title: null, task_id: null }];
  openIssue({ tasks: { p: runTask("closed") }, lanes: { runs: [laneRun("p", 0, 48, { given })] }, events: planning() }, "/tasks/p");
  await waitFor(async () => expect((await header("planner-0")).textContent).toContain("$0.64, shared by 2 issues"));
  expect(screen.getByTestId("issue-cost").textContent).toBe("Planning $0.64, shared by 2 issues.");
  expect((await header("planner-0")).textContent).toContain("Done");
});

test("an issue planned again has a lane for each time the work changed hands, and the earlier build's says it failed", async () => {
  openIssue({
    tasks: { p: runTask("closed"), q: runTask("running", "q"), b: buildTask("failed") }, lanes: issueLanes([laneRun(), laneRun("q", 1000, null)], "b"),
    events: [...planning(), ...building(), ...failing(), ...planning("q", 1000).slice(0, 3)], issue: { shown: "planning" },
  }, "/tasks/b");
  await lane("planner-1");
  expect(screen.getAllByTestId(/^lane-\w+-\d$/).map((found) => found.getAttribute("data-testid"))).toEqual(["lane-planner-0", "lane-builder-0", "lane-planner-1"]);
  await waitFor(async () => expect((await header("builder-0")).textContent).toContain("Failed"));
});

// jsdom lays nothing out, so this reads the widths the page asks for: one over the screen's would scroll it sideways.
test.each([["planning", PLANNED, "/tasks/p"], ["building", BUILT, "/tasks/b"], ["done", DONE, "/tasks/b"]] as const)("at 390 px a page whose issue is %s asks for nothing wider than the screen, in either view", async (_, world, at) => {
  openIssue(world(), at, true);
  await waitFor(async () => expect((await header("planner-0")).textContent).toContain("48 s"));
  for (const view of ["Steps", "Diagram"]) {
    fireEvent.click(screen.getByRole("radio", { name: view }));
    if (await folded("planner-0")) fireEvent.click(await header("planner-0"));
    const wide = [...document.querySelectorAll<HTMLElement>("main *, [data-testid=task-path], [data-testid=task-path] *")]
      .filter((el) => [el.style.width, el.style.minWidth].some((size) => size.endsWith("px") && parseFloat(size) > 358));
    expect(wide.map((el) => el.outerHTML.slice(0, 120)), view).toEqual([]);
  }
});

test("a build's time counts on while it works", async () => {
  fakeTime(when(408));
  openIssue({ ...BUILT(), events: [...planning(), ev("b", "task_created", 348, { status: "queued" })], tasks: { p: runTask("closed"), b: buildTask("queued") } }, "/tasks/b");
  await waitFor(() => expect(screen.getByTestId("issue-time").textContent).toMatch(/^Planning 48 s, waiting 5 min, building 1 min/));
});
