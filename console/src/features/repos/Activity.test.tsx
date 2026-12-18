import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { ActivityDay, PullRequestCell, PullRequests, RepoActivity } from "../../api";
import { theme } from "../../theme";
import { changed, forget } from "../../data";
import { Activity } from "./Activity";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  forget();
});

const pr = (task: string, repo: string, state: PullRequestCell["state"], run: string | null = null): PullRequestCell => ({
  task_id: task, latest_run_id: run, title: `Task ${task}`, repo, pr_url: `https://github.com/${repo}/pull/${task.slice(2)}`,
  opened_at: "2026-11-09T10:00:00Z", state, state_at: "2026-11-09T11:00:00Z", fix_rounds: 1,
});
const NO_STATES: RepoActivity["states"] = { blocked: 0, waiting: 0, in_review: 0, left_open: 0, merged: 0, closed: 0, held: 0 };
const day = (date: string, counts: Partial<ActivityDay> = {}): ActivityDay => ({ date, pushes: 0, opened: 0, merged: 0, closed: 0, reviews: 0, goals_met: 0, ...counts });
const repo = (name: string, total: number, states: Partial<RepoActivity["states"]> = {}, days: ActivityDay[] = []): RepoActivity => ({
  repo: name, contributed_at: "2026-11-09T11:00:00Z", total, left_out: 0, days, states: { ...NO_STATES, ...states },
});

function Where() {
  const where = useLocation();
  return <div data-testid="where">{where.pathname + where.search}</div>;
}

const TODAY = new Date(2026, 10, 30, 12);
const WEB_DAYS = [day("2026-11-29", { pushes: 1, opened: 1 }), day("2026-11-30", { pushes: 2, opened: 1, merged: 1, reviews: 3, goals_met: 1 })];

const FOUND: PullRequests = {
  days: 334, year: 2026, first_year: 2024, total: 10, left_out: 6,
  repos: [repo("o/web", 2, { blocked: 1, waiting: 1 }, WEB_DAYS), repo("o/api", 8, { left_open: 5, merged: 3 })],
  prs: [pr("t-1", "o/api", "merged"), pr("t-2", "o/web", "blocked", "r 9")],
};
const NONE: PullRequests = { days: 334, year: 2026, first_year: 2026, total: 0, left_out: 0, repos: [], prs: [] };

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function show(answer: (url: string) => Promise<Response>, at = "/repos?tab=activity") {
  vi.useFakeTimers({ toFake: ["Date"], now: TODAY });
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    // No outside system is down (components/Outside.tsx reads it beside the pull requests).
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    asked.push(url);
    return answer(url);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/repos" element={<><Activity /><Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("each repo has its own grid and counts of states, in the planner's order", async () => {
  const asked = show(() => json(FOUND));

  const boxes = await screen.findAllByTestId(/^repo-activity-/);
  expect(asked).toEqual([`/v1/activity?year=2026&tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}`]);
  expect(screen.getByRole("heading", { level: 2, name: "GitHub activity from Muxxy" })).toBeTruthy();
  expect(boxes.map((box) => within(box).getByRole("heading").textContent)).toEqual(["o/web", "o/api"]);

  const [web, api] = boxes.map((box) => within(box));
  for (const said of ["Blocked 1", "Waiting 1", "In review 0", "Left open 0", "Merged 0", "Closed 0"]) expect(web.getByText(said)).toBeTruthy();
  for (const said of ["Blocked 0", "Waiting 0", "In review 0", "Left open 5", "Merged 3", "Closed 0"]) expect(api.getByText(said)).toBeTruthy();
  expect(web.queryByText(/Waiting on a service/)).toBeNull();
  expect(api.queryByText(/not shown/)).toBeNull();
  expect(web.getByText(/^2 pull requests · last contribution /)).toBeTruthy();
  expect(api.getByText(/^8 pull requests · last contribution /)).toBeTruthy();
  expect(web.getByRole("link", { name: "o/web" }).getAttribute("href")).toBe("https://github.com/o/web");
  expect(web.getByText("Less")).toBeTruthy();
  expect(web.getByText("More")).toBeTruthy();
});

test("the grid has a cell for each day of the window, and a busier day has a higher level", async () => {
  try {
    show(() => json(FOUND));
    const box = await screen.findByTestId("repo-activity-o/web");
    expect(within(box).getAllByTestId(/^day-\d{4}-/)).toHaveLength(334);
    expect(within(box).getByText("Mon")).toBeTruthy();
    expect(within(box).getByText("Fri")).toBeTruthy();
    // 2 actions of the busiest 8 is level 1, and the busiest day is level 4. A day with none is level 0.
    expect(within(box).getByTestId("day-2026-11-29").getAttribute("data-level")).toBe("1");
    expect(within(box).getByTestId("day-2026-11-30").getAttribute("data-level")).toBe("4");
    expect(within(box).getByTestId("day-2026-11-28").getAttribute("data-level")).toBe("0");
    expect(within(box).getByTestId("day-2026-11-30").getAttribute("aria-label")).toBe("Monday, November 30, 2026: 8 actions");
  } finally {
    vi.useRealTimers();
  }
});

test("a day's popup lists only the counts above zero, and an empty day says so", async () => {
  try {
    show(() => json(FOUND));
    const box = await screen.findByTestId("repo-activity-o/web");
    fireEvent.focus(within(box).getByTestId("day-2026-11-29"));
    expect(await screen.findByText("Pushes: 1")).toBeTruthy();
    expect(screen.getByText("Pull requests opened: 1")).toBeTruthy();
    expect(screen.queryByText(/^Merged:/)).toBeNull();
    expect(screen.queryByText(/^Code reviews:/)).toBeNull();
    expect(screen.getByText("Sunday, November 29, 2026")).toBeTruthy();

    fireEvent.focus(within(box).getByTestId("day-2026-11-28"));
    expect(await screen.findByText("No activity on Saturday, November 28, 2026")).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
});

test("it says it is loading, then that there are no pull requests and when a repo shows here", async () => {
  let answer: (response: Promise<Response>) => void = () => undefined;
  show(() => new Promise((resolve) => { answer = resolve; }));
  expect(screen.getByLabelText("Loading the pull requests")).toBeTruthy();
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();

  answer(json(NONE));
  expect((await screen.findByTestId("no-repo-activity")).textContent).toBe(
    "No pull requests in 2026A repository shows here once Muxxy opens a pull request in it.",
  );
  expect(screen.queryByLabelText("Loading the pull requests")).toBeNull();
});

test("a failed read keeps what was found and says what to do, until a read succeeds", async () => {
  let failing = false;
  // 400 is a final answer: `call` tries a transient one again first.
  show(() => (failing ? json({ detail: "the planner refused" }, 400) : json(FOUND)));
  await screen.findByTestId("repo-activity-o/web");

  failing = true;
  await act(async () => void (await changed({ kinds: ["task"] })));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read the pull requests: the planner refused. The page tries again in 30 seconds.",
  );
  expect(screen.getByTestId("repo-activity-o/web")).toBeTruthy();

  failing = false;
  await act(async () => void (await changed({ kinds: ["task"] })));
  await vi.waitFor(() => expect(screen.queryByTestId("read-failed")).toBeNull());
});

test("an answer with no repos, from a planner not yet updated, is a failed read and not an empty list", async () => {
  show(() => json({ days: 91, year: 2026, total: 1, left_out: 0, prs: [pr("t-1", "o/api", "merged")] }));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read the pull requests: Muxxy is being updated. The page tries again in 30 seconds.",
  );
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();
});

test("a task event shows a new count without a reload", async () => {
  let answer: PullRequests = FOUND;
  show(() => json(answer));
  expect((await screen.findByTestId("repo-activity-o/web")).textContent).toContain("Blocked 1");

  answer = { ...FOUND, repos: [repo("o/web", 3, { blocked: 1, in_review: 1 }, WEB_DAYS), FOUND.repos[1]] };
  await act(async () => void (await changed({ kinds: ["task"], task: "t-5" })));
  await vi.waitFor(() => expect(screen.getByText("In review 1")).toBeTruthy());
});

test("the arrows step to the year before and after, put it in the address, and keep the last grid until the new one lands", async () => {
  let release: () => void = () => undefined;
  const asked = show((url) => {
    if (!url.includes("year=2025")) return json(FOUND);
    return new Promise((resolve) => { release = () => resolve(new Response(JSON.stringify({ ...NONE, year: 2025, repos: [repo("o/api", 1)] }), { status: 200, headers: { "Content-Type": "application/json" } })); });
  });
  await screen.findByTestId("repo-activity-o/web");
  expect((screen.getByLabelText("The year after") as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByLabelText("The year before"));
  expect(screen.getByTestId("where").textContent).toBe("/repos?tab=activity&year=2025");
  await vi.waitFor(() => expect(asked.some((u) => u.includes("year=2025"))).toBe(true));
  expect(screen.getByTestId("repo-activity-o/web")).toBeTruthy();
  await act(async () => release());
  await screen.findByTestId("repo-activity-o/api");
  expect(screen.queryByTestId("repo-activity-o/web")).toBeNull();
  expect((screen.getByLabelText("The year after") as HTMLButtonElement).disabled).toBe(false);
});

test("a link opens on its year, and the arrow before is disabled on the first year with a pull request", async () => {
  const asked = show(() => json({ ...FOUND, year: 2024 }), "/repos?tab=activity&year=2024");
  await screen.findByTestId("repo-activity-o/web");
  expect(asked[0]).toContain("year=2024");
  expect((screen.getByLabelText("The year before") as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByLabelText("The year after") as HTMLButtonElement).disabled).toBe(false);
});
