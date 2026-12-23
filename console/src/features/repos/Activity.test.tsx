import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { ActivityDay, MergedPullRequests, PullRequests, RepoActivity } from "../../api";
import { theme } from "../../theme";
import { changed, forget } from "../../data";
import { Activity } from "./Activity";
import { AccessProvider, accessOf } from "../../access";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  forget();
});

const day = (date: string, counts: Partial<ActivityDay> = {}): ActivityDay => ({ date, pushes: 0, opened: 0, merged: 0, closed: 0, reviews: 0, goals_met: 0, ...counts });
const repo = (name: string, total: number, days: ActivityDay[] = []): RepoActivity => ({
  repo: name, contributed_at: "2026-11-09T11:00:00Z", total, days,
});

// The address, and the browser's back button.
function Where() {
  const where = useLocation();
  const navigate = useNavigate();
  return (
    <>
      <div data-testid="where">{where.pathname + where.search}</div>
      <button onClick={() => navigate(-1)}>Back</button>
    </>
  );
}

const TODAY = new Date(2026, 10, 30, 12);
const WEB_DAYS = [day("2026-11-29", { pushes: 1, opened: 1 }), day("2026-11-30", { pushes: 2, opened: 1, merged: 1, reviews: 3, goals_met: 1 })];

const FOUND: PullRequests = {
  days: 334, year: 2026, first_year: 2024, total: 10,
  repos: [repo("o/web", 2, WEB_DAYS), repo("o/api", 8)],
};
const NONE: PullRequests = { days: 334, year: 2026, first_year: 2026, total: 0, repos: [] };
const MERGED: MergedPullRequests = {
  total: 3, bucket: "day", from: "2026-11-29", to: "2026-11-30", buckets: ["2026-11-29", "2026-11-30"],
  repos: [{ repo: "o/web", total: 3, merged: [1, 2] }],
};

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// The merged reads of the last show().
const merged: string[] = [];

// asked: the year's reads only, as the tests below count them; the merged pull requests answer beside them.
function show(answer: (url: string) => Promise<Response>, at = "/repos?tab=activity", roles?: string[]) {
  vi.useFakeTimers({ toFake: ["Date"], now: TODAY });
  const asked: string[] = [];
  merged.length = 0;
  vi.stubGlobal("fetch", (url: string) => {
    // No outside system is down (components/Outside.tsx reads it beside the pull requests).
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.startsWith("/v1/activity/merged")) {
      merged.push(url);
      return json(MERGED);
    }
    asked.push(url);
    return answer(url);
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <Routes>
          <Route path="/repos" element={<>{roles ? <AccessProvider value={accessOf({ roles })}><Activity /></AccessProvider> : <Activity />}<Where /></>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("each repo has its own grid and no state labels, in the planner's order", async () => {
  const asked = show(() => json(FOUND));

  const boxes = await screen.findAllByTestId(/^repo-activity-/);
  expect(asked).toEqual([`/v1/activity?year=2026&tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone)}`]);
  // The pull requests merged over all time come first, then the year's activity.
  await screen.findByTestId("merged-chart");
  expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(["Pull requests merged", "GitHub activity from Muxxy"]);
  expect(boxes.map((box) => within(box).getByRole("heading").textContent)).toEqual(["o/web", "o/api"]);

  const [web, api] = boxes.map((box) => within(box));
  for (const said of [/Blocked/, /Waiting/, /In review/, /Left open/, /Merged \d/, /Closed \d/]) {
    expect(web.queryByText(said)).toBeNull();
    expect(api.queryByText(said)).toBeNull();
  }
  expect(web.queryByText(/Waiting on a service/)).toBeNull();
  expect(api.queryByText(/not shown/)).toBeNull();
  expect(web.getByText(/^2 pull requests · last contribution /)).toBeTruthy();
  expect(api.getByText(/^8 pull requests · last contribution /)).toBeTruthy();
  expect(web.getByRole("link", { name: "o/web" }).getAttribute("href")).toBe("https://github.com/o/web");
  expect(web.getByText("Less")).toBeTruthy();
  expect(web.getByText("More")).toBeTruthy();
});

test("the grid has a cell for each day from January 1 to December 31, and a busier day has a higher level", async () => {
  try {
    show(() => json(FOUND));
    const box = await screen.findByTestId("repo-activity-o/web");
    const cells = within(box).getAllByTestId(/^day-\d{4}-/);
    expect(cells).toHaveLength(365);
    expect(cells[0].getAttribute("data-testid")).toBe("day-2026-01-01");
    expect(cells[364].getAttribute("data-testid")).toBe("day-2026-12-31");
    // A day after today is empty: no level and no popup.
    expect(within(box).getByTestId("day-2026-12-01").hasAttribute("data-future")).toBe(true);
    expect(within(box).getByTestId("day-2026-12-01").getAttribute("data-level")).toBeNull();
    expect(within(box).getByTestId("day-2026-11-30").hasAttribute("data-future")).toBe(false);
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

test("it says it is loading, then that the year has no activity and when a repo shows here", async () => {
  let answer: (response: Promise<Response>) => void = () => undefined;
  show(() => new Promise((resolve) => { answer = resolve; }));
  expect(screen.getByLabelText("Loading the pull requests")).toBeTruthy();
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();

  answer(json(NONE));
  expect((await screen.findByTestId("no-repo-activity")).textContent).toBe(
    "No activity in 2026A repository shows here in any year Muxxy works on a pull request in it.",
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
  show(() => json({ days: 91, year: 2026, total: 1 }));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read the pull requests: Muxxy is being updated. The page tries again in 30 seconds.",
  );
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();
});

test("an answer whose repo has no days is a failed read", async () => {
  show(() => json({ ...FOUND, repos: [{ repo: "o/web", contributed_at: "2026-11-09T11:00:00Z", total: 1 }] }));
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Muxxy is being updated");
});

test("a task event shows a new count without a reload", async () => {
  let answer: PullRequests = FOUND;
  show(() => json(answer));
  expect((await screen.findByTestId("repo-activity-o/web")).textContent).toContain("2 pull requests");

  answer = { ...FOUND, repos: [repo("o/web", 3, WEB_DAYS), FOUND.repos[1]] };
  await act(async () => void (await changed({ kinds: ["task"], task: "t-5" })));
  await vi.waitFor(() => expect(screen.getByText(/^3 pull requests/)).toBeTruthy());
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

  fireEvent.click(screen.getByLabelText("The year after"));
  expect(screen.getByTestId("where").textContent).toBe("/repos?tab=activity&year=2026");
  await screen.findByTestId("repo-activity-o/web");
  fireEvent.click(screen.getByText("Back"));
  expect(screen.getByTestId("where").textContent).toBe("/repos?tab=activity&year=2025");
  await screen.findByTestId("repo-activity-o/api");
  expect(screen.queryByTestId("repo-activity-o/web")).toBeNull();
});

test("a link opens on its year, and the arrow before is disabled on the first year with a pull request", async () => {
  const asked = show(() => json({ ...FOUND, year: 2024 }), "/repos?tab=activity&year=2024");
  await screen.findByTestId("repo-activity-o/web");
  expect(asked[0]).toContain("year=2024");
  expect((screen.getByLabelText("The year before") as HTMLButtonElement).disabled).toBe(true);
  expect((screen.getByLabelText("The year after") as HTMLButtonElement).disabled).toBe(false);
  // 2024 is a leap year, all in the past: every day has its cell and none is empty.
  const cells = within(screen.getByTestId("repo-activity-o/web")).getAllByTestId(/^day-\d{4}-/);
  expect(cells).toHaveLength(366);
  expect(cells[365].getAttribute("data-testid")).toBe("day-2024-12-31");
  expect(cells.some((cell) => cell.hasAttribute("data-future"))).toBe(false);
});

test("an answer with no year, from a planner from before the year, is a failed read", async () => {
  const { year: _, ...old } = FOUND;
  show(() => json({ ...old, days: 91 }));
  expect((await screen.findByTestId("read-failed")).textContent).toContain("Muxxy is being updated");
  expect(screen.queryByTestId("repo-activity-o/web")).toBeNull();
});

const zone = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone);

test("Only mine shows for a sysadmin alone", async () => {
  show(() => json(FOUND), "/repos?tab=activity", ["user"]);
  await screen.findByTestId("repo-activity-o/web");
  expect(screen.queryByLabelText("Only mine")).toBeNull();
  forget();
  document.body.innerHTML = "";
  show(() => json(FOUND), "/repos?tab=activity", ["admin"]);
  await screen.findByTestId("repo-activity-o/web");
  expect(screen.getByLabelText("Only mine")).toBeTruthy();
});

test("Only mine sets mine=1 in the address, both reads send mine=true, and the year arrows keep it", async () => {
  const asked = show(() => json(FOUND), "/repos?tab=activity", ["admin"]);
  await screen.findByTestId("repo-activity-o/web");
  // Every user's work: no mine in either read.
  expect(asked.at(-1)).toBe(`/v1/activity?year=2026&tz=${zone}`);
  expect(merged.at(-1)).toBe(`/v1/activity/merged?tz=${zone}`);
  expect(screen.getByTestId("merged-total").textContent).toContain("All users, since Nov 29, 2026");

  fireEvent.click(screen.getByLabelText("Only mine"));
  await vi.waitFor(() => expect(screen.getByTestId("where").textContent).toContain("mine=1"));
  await vi.waitFor(() => expect(asked.at(-1)).toBe(`/v1/activity?year=2026&tz=${zone}&mine=true`));
  await vi.waitFor(() => expect(merged.at(-1)).toBe(`/v1/activity/merged?tz=${zone}&mine=true`));
  await vi.waitFor(() => expect(screen.getByTestId("merged-total").textContent).toContain("Your goals, since Nov 29, 2026"));

  fireEvent.click(screen.getByLabelText("The year before"));
  await vi.waitFor(() => expect(screen.getByTestId("where").textContent).toContain("year=2025"));
  expect(screen.getByTestId("where").textContent).toContain("mine=1");
  await vi.waitFor(() => expect(asked.at(-1)).toBe(`/v1/activity?year=2025&tz=${zone}&mine=true`));
});

test("a person who reads only their own work sends no mine, even from an address that has it", async () => {
  const asked = show(() => json(FOUND), "/repos?tab=activity&mine=1", ["user"]);
  await screen.findByTestId("repo-activity-o/web");
  expect(asked).toEqual([`/v1/activity?year=2026&tz=${zone}`]);
  expect(merged).toEqual([`/v1/activity/merged?tz=${zone}`]);
});

test("with Only mine on, an empty year says none of the goals has activity", async () => {
  show(() => json(NONE), "/repos?tab=activity&mine=1", ["admin"]);
  expect((await screen.findByTestId("no-repo-activity")).textContent).toContain("for one of your goals");
});
