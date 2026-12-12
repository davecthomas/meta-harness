import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { PullRequestCell, PullRequests } from "../../api";
import { theme } from "../../theme";
import { changed, forget } from "../../data";
import { Activity } from "./Activity";

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const pr = (task: string, repo: string, state: PullRequestCell["state"], run: string | null = null): PullRequestCell => ({
  task_id: task, latest_run_id: run, title: `Task ${task}`, repo, pr_url: `https://github.com/${repo}/pull/${task.slice(2)}`,
  opened_at: "2026-11-09T10:00:00Z", state, state_at: "2026-11-09T11:00:00Z", fix_rounds: 1,
});
const repo = (name: string, total: number, left_out = 0) => ({ repo: name, contributed_at: "2026-11-09T11:00:00Z", total, left_out });

const FOUND: PullRequests = {
  days: 91, total: 10, left_out: 6,
  repos: [repo("o/web", 2), repo("o/api", 8, 6)],
  prs: [pr("t-1", "o/api", "merged"), pr("t-2", "o/web", "blocked", "r 9"), pr("t-3", "o/api", "left_open"), pr("t-4", "o/web", "waiting")],
};
const NONE: PullRequests = { days: 91, total: 0, left_out: 0, repos: [], prs: [] };

const json = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

function Where() {
  const at = useLocation();
  return <p data-testid="where">{at.pathname + at.search}</p>;
}

function show(answer: () => Promise<Response>) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    // No outside system is down (components/Outside.tsx reads it beside the pull requests).
    if (url === "/v1/outside") return Promise.resolve(new Response(JSON.stringify({ down: [], checked_at: "" }), { status: 200, headers: { "Content-Type": "application/json" } }));
    asked.push(url);
    return answer();
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/repos?tab=activity"]}>
        <Routes>
          <Route path="/repos" element={<Activity />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("each repo has its own pull requests and counts, in the planner's order", async () => {
  const asked = show(() => json(FOUND));

  const boxes = await screen.findAllByTestId(/^repo-activity-/);
  expect(asked).toEqual(["/v1/activity?days=91"]);
  expect(screen.getByRole("heading", { level: 2, name: "GitHub activity from Muxxy" })).toBeTruthy();
  expect(boxes.map((box) => within(box).getByRole("heading").textContent)).toEqual(["o/web", "o/api"]);
  expect(boxes.map((box) => within(box).getAllByTestId(/^cell-/).map((cell) => cell.getAttribute("data-state")))).toEqual([
    ["blocked", "waiting"],
    ["merged", "left_open"],
  ]);

  const [web, api] = boxes.map((box) => within(box));
  for (const said of ["Blocked 1", "Waiting 1", "In review 0", "Left open 0", "Merged 0", "Closed 0"]) expect(web.getByText(said)).toBeTruthy();
  for (const said of ["Blocked 0", "Waiting 0", "In review 0", "Left open 1", "Merged 1", "Closed 0"]) expect(api.getByText(said)).toBeTruthy();
  expect(web.queryByText(/not shown/)).toBeNull();
  expect(api.getByText("6 older not shown")).toBeTruthy();
  expect(web.getByText(/^2 pull requests · last contribution /)).toBeTruthy();
  expect(api.getByText(/^8 pull requests · last contribution /)).toBeTruthy();
  expect(web.getByRole("link", { name: "o/web" }).getAttribute("href")).toBe("https://github.com/o/web");
});

test("a cell says what its pull request is on hover", async () => {
  show(() => json(FOUND));
  fireEvent.mouseEnter(await screen.findByTestId("cell-t-2"));
  expect(await screen.findByText("o/web #2 · blocked")).toBeTruthy();
  expect(screen.getByText("Task t-2")).toBeTruthy();
  expect(screen.getByText("1 fix round")).toBeTruthy();
});

test.each([
  ["a click", "t-2", (cell: HTMLElement) => fireEvent.click(cell), "/tasks/t-2?run=r%209"],
  ["Enter", "t-4", (cell: HTMLElement) => fireEvent.keyDown(cell, { key: "Enter" }), "/tasks/t-4"],
])("%s on a cell opens its task, at its latest run when it has one", async (_, task, press, to) => {
  show(() => json(FOUND));
  press(await screen.findByTestId(`cell-${task}`));
  expect((await screen.findByTestId("where")).textContent).toBe(to);
});

test("it says it is loading, then that there are no pull requests and when a repo shows here", async () => {
  let answer: (response: Promise<Response>) => void = () => undefined;
  show(() => new Promise((resolve) => { answer = resolve; }));
  expect(screen.getByLabelText("Loading the pull requests")).toBeTruthy();
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();

  answer(json(NONE));
  expect((await screen.findByTestId("no-repo-activity")).textContent).toBe(
    "No pull requests in the last 91 daysA repository in Settings shows here once Muxxy opens a pull request in it.",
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
  show(() => json({ days: 91, total: 1, left_out: 0, prs: [pr("t-1", "o/api", "merged")] }));
  expect((await screen.findByTestId("read-failed")).textContent).toBe(
    "Could not read the pull requests: Muxxy is being updated. The page tries again in 30 seconds.",
  );
  expect(screen.queryByTestId("no-repo-activity")).toBeNull();
});

test("a task event shows a new pull request in the list without a reload", async () => {
  let answer: PullRequests = FOUND;
  show(() => json(answer));
  expect((await screen.findByTestId("repo-activity-o/web")).querySelectorAll("[data-testid^=cell-]")).toHaveLength(2);

  answer = { ...FOUND, prs: [...FOUND.prs, pr("t-5", "o/web", "in_review")], repos: [repo("o/web", 3), repo("o/api", 8, 6)] };
  await act(async () => void (await changed({ kinds: ["task"], task: "t-5" })));
  await vi.waitFor(() => expect(screen.getByTestId("cell-t-5").getAttribute("data-state")).toBe("in_review"));
});
