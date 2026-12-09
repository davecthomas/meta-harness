import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { useMediaQuery } from "@mantine/hooks";
import { TasksPage } from "./TasksPage";
import { waitReason } from "./WaitingToStart";
import { theme } from "../../theme";

vi.mock("@mantine/hooks", async (orig) => ({ ...(await orig<typeof import("@mantine/hooks")>()), useMediaQuery: vi.fn(() => true) }));

function respond(body: unknown) {
  return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.mocked(useMediaQuery).mockReturnValue(true);
});

const IN_REVIEW = {
  id: "t-1",
  title: "Add a root README",
  repo: "o/r",
  status: "running",
  // What the Task API serves for a working task with a pull request open (src/meta_harness/shown.py).
  shown: "in_review",
  pr_url: "https://github.com/o/r/pull/104",
  external_ref: "github:o/r#55",
  status_reason: "its pull request is open, waiting for its checks",
  created_at: "2026-11-08T20:40:00Z",
  updated_at: "2026-11-08T20:50:00Z",
};

const UNRESOLVED = { ...IN_REVIEW, id: "t-2", title: "Fix the crash", status: "review_unresolved", shown: "review_unresolved", pr_url: "https://github.com/o/r/pull/105" };

function renderAt(path: string, asked: string[], posted: string[] = []) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(url);
    if (url.endsWith("/reviews")) return respond({ rounds: [] });
    if (init?.method === "POST") {
      posted.push(url);
      return respond({ ...UNRESOLVED, status: "canceled" });
    }
    const running = url.includes("status=running");
    const found = running ? [IN_REVIEW] : url.includes("review_unresolved") ? [UNRESOLVED] : [];
    return respond({ tasks: found, total: found.length });
  });
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("Running lists every task a workflow is working on, a running one with a pull request as in review", async () => {
  const asked: string[] = [];
  renderAt("/tasks?show=running&view=list", asked);

  expect((await screen.findAllByText("Add a root README")).length).toBeGreaterThan(0);
  expect(screen.getAllByText("In review")).toBeTruthy();
  const listed = asked.find((url) => url.includes("/v1/tasks?status="))!;
  expect(listed).toContain("status=running%2Ctaken_over");
  expect(listed).not.toContain("pr=");
  expect(screen.getAllByRole("link", { name: "#104" })[0].getAttribute("href")).toBe("https://github.com/o/r/pull/104");
});

test("Pull request open lists the tasks waiting on someone, and clears the ones picked", async () => {
  const asked: string[] = [];
  const posted: string[] = [];
  renderAt("/tasks?show=ready&view=list", asked, posted);

  expect((await screen.findAllByText("Fix the crash")).length).toBeGreaterThan(0);
  expect(asked.find((url) => url.includes("/v1/tasks?status="))).toContain("status=ready%2Creview_unresolved");
  fireEvent.click(screen.getAllByRole("checkbox", { name: "Clear Fix the crash" })[0]);
  // Clearing asks first, saying what happens to each task, and clears only from its dialog.
  fireEvent.click(screen.getByRole("button", { name: "Clear selected (1)" }));
  expect(await screen.findByText(/It marks a task done if its pull request merged, and cancels any other/)).toBeTruthy();
  expect(posted).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Clear 1" }));

  await waitFor(() => expect(posted).toEqual(["/v1/tasks/t-2/clear"]));
});

test("Auto picks 1 up for one running task, 4 up for a few and 16 up beyond", async () => {
  const { autoSize } = await import("./TasksPage");
  expect([0, 1, 2, 4, 5, 40].map(autoSize)).toEqual([1, 1, 4, 4, 16, 16]);
});

test("with one task running, the terminal view opens 1 up, shown as Auto", async () => {
  const asked: string[] = [];
  renderAt("/tasks?show=running&view=tiles", asked);
  expect(await screen.findByText("Auto (1 up)")).toBeTruthy();
  expect(document.querySelector(".tiles.up-1")).toBeTruthy();
});

test("Pull request open shows each task's latest review verdict", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/tasks/t-2/reviews") return respond({ rounds: [{ round: 1, verdict: "changes" }, { round: 2, verdict: "clean" }] });
    return respond({ tasks: url.includes("review_unresolved") ? [UNRESOLVED] : [], total: 1 });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=ready&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("Clean")).length).toBeGreaterThan(0);
});

test("at phone width, view=tiles shows the list and no tile grid or view picker", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  renderAt("/tasks?show=running&view=tiles", []);
  expect((await screen.findAllByText("Add a root README")).length).toBeGreaterThan(0);
  expect(document.querySelector(".tiles")).toBeNull();
  expect(screen.queryByText("List")).toBeNull();
});

test("at desktop width, view=tiles shows the tiles", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(true);
  renderAt("/tasks?show=running&view=tiles", []);
  expect(await screen.findByText("Auto (1 up)")).toBeTruthy();
  expect(document.querySelector(".tiles")).toBeTruthy();
});

test("at phone width, each task has a card with its status, repo, issue, pull request and updated time", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  renderAt("/tasks?show=running&view=list", []);
  const card = await screen.findByTestId("card-t-1");
  const c = within(card);
  expect(c.getByRole("link", { name: /Add a root README/ }).getAttribute("href")).toBe("/tasks/t-1");
  for (const label of ["Status", "Repo", "Pull request", "Running time", "Updated"]) expect(c.getByText(label)).toBeTruthy();
  expect(c.getByText("In review")).toBeTruthy();
  expect(c.getByText("o/r")).toBeTruthy();
  expect(c.getByRole("link", { name: "#104" }).getAttribute("href")).toBe("https://github.com/o/r/pull/104");
  expect(c.getByText(/ago|2026|Nov/)).toBeTruthy();
  expect(c.queryByText("Why it is waiting")).toBeNull();
});

test("the card keeps the clear checkbox on Pull request open", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  renderAt("/tasks?show=ready&view=list", []);
  const card = await screen.findByTestId("card-t-2");
  expect(within(card).getByRole("checkbox", { name: "Clear Fix the crash" })).toBeTruthy();
});

test("on Queued or blocked, each card shows why the task is waiting", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  const queued = { ...IN_REVIEW, status: "queued", pr_url: null, status_reason: "" };
  const blocked = { ...queued, id: "t-3", title: "Other", status: "blocked", status_reason: "waits on an open issue" };
  vi.stubGlobal("fetch", () => respond({ tasks: [queued, blocked], total: 2 }));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=waiting&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  for (const id of ["t-1", "t-3"]) {
    const card = await screen.findByTestId(`card-${id}`);
    expect(within(card).getByText("Why it is waiting")).toBeTruthy();
    expect(within(card).getByText(waitReason(id === "t-1" ? (queued as never) : (blocked as never)) ?? "")).toBeTruthy();
  }
});

function renderList(task: Record<string, unknown>, show: string) {
  vi.stubGlobal("fetch", (url: string) => (url.endsWith("/reviews") ? respond({ rounds: [] }) : respond({ tasks: [task], total: 1 })));
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[`/tasks?show=${show}&view=list`]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("A running task's time counts up each second", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    const since = new Date(Date.now() - 260_000).toISOString();
    renderList({ ...IN_REVIEW, run_seconds: 0, running_since: since }, "running");
    await screen.findAllByText("Running time");
    expect((await screen.findAllByText(/^4m 2\ds$/)).length).toBeGreaterThan(0);
    await vi.advanceTimersByTimeAsync(30_000);
    expect((await screen.findAllByText(/^4m 5\ds$/)).length).toBeGreaterThan(0);
  } finally {
    vi.useRealTimers();
  }
});

test("An ended task's time stays still", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    renderList({ ...IN_REVIEW, status: "closed", shown: "closed", run_seconds: 3900, running_since: null }, "ended");
    expect((await screen.findAllByText("1h 05m 00s")).length).toBeGreaterThan(0);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(screen.getAllByText("1h 05m 00s").length).toBeGreaterThan(0);
  } finally {
    vi.useRealTimers();
  }
});

test("A task that never ran shows a dash", async () => {
  renderList({ ...IN_REVIEW, status: "queued", shown: "queued", run_seconds: 0, running_since: null }, "waiting");
  await screen.findAllByText("Running time");
  expect((await screen.findAllByText("–")).length).toBeGreaterThan(0);
});
