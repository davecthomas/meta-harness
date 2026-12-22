import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { useMediaQuery } from "@mantine/hooks";
import { TasksPage } from "./TasksPage";
import { waitReason } from "./WaitingToStart";
import { theme } from "../../theme";
import { changed } from "../../data";
import { fakeTime, pass } from "../../testClock";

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
  stage: "review",
  working: false,
  clearable: false,
  pr_url: "https://github.com/o/r/pull/104",
  external_ref: "github:o/r#55",
  status_reason: "its pull request is open, waiting for its checks",
  created_at: "2026-11-08T20:40:00Z",
  updated_at: "2026-11-08T20:50:00Z",
  status_changed_at: "2026-11-08T20:50:00Z",
};

const UNRESOLVED = { ...IN_REVIEW, id: "t-2", title: "Fix the crash", status: "review_unresolved", shown: "review_unresolved", stage: "stopped", clearable: true, pr_url: "https://github.com/o/r/pull/105" };
// Its run ended at its pull request, which passed review: In review, and Clear takes it off the lists.
const READY = { ...IN_REVIEW, id: "t-4", title: "Ship the fix", status: "ready", shown: "ready", clearable: true, pr_url: "https://github.com/o/r/pull/106" };
// An agent writing the change, with no pull request yet: the only kind of task under Running.
const WRITING = { ...IN_REVIEW, id: "t-5", title: "Write the parser", shown: "running", stage: "running", working: true, pr_url: null };

function renderAt(path: string, asked: string[], posted: string[] = []) {
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(url);
    if (url.endsWith("/reviews")) return respond({ rounds: [] });
    if (init?.method === "POST") {
      posted.push(url);
      return respond({ ...UNRESOLVED, status: "canceled" });
    }
    const found = url.includes("stage=running") ? [WRITING] : url.includes("stage=review") ? [IN_REVIEW, READY] : url.includes("stage=done%2Cstopped") ? [UNRESOLVED] : [];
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

test("Running lists the tasks whose agent is writing the change, by the server's stage", async () => {
  const asked: string[] = [];
  renderAt("/tasks?show=running&view=list", asked);

  expect((await screen.findAllByText("Write the parser")).length).toBeGreaterThan(0);
  // 2026-12-09: a task with a pull request listed under Running. It is In review until it ends.
  expect(screen.queryByText("Add a root README")).toBeNull();
  const listed = asked.find((url) => url.includes("/v1/tasks?stage="))!;
  expect(listed).toContain("stage=running");
  expect(listed).not.toContain("status=");
});

test("In review lists every task with a pull request, and clears the ones whose run ended", async () => {
  const asked: string[] = [];
  const posted: string[] = [];
  renderAt("/tasks?show=review&view=list", asked, posted);

  expect((await screen.findAllByText("Ship the fix")).length).toBeGreaterThan(0);
  expect(screen.getAllByText("Add a root README").length).toBeGreaterThan(0);
  expect(asked.find((url) => url.includes("/v1/tasks?stage="))).toContain("stage=review");
  expect(screen.getAllByRole("link", { name: "#104" })[0].getAttribute("href")).toBe("https://github.com/o/r/pull/104");
  // Only a task whose run ended at its pull request can be cleared.
  expect(screen.queryAllByRole("checkbox", { name: "Clear Add a root README" })).toEqual([]);
  fireEvent.click(screen.getAllByRole("checkbox", { name: "Clear Ship the fix" })[0]);
  // Clearing asks first, saying what happens to each task, and clears only from its dialog.
  fireEvent.click(screen.getByRole("button", { name: "Clear selected (1)" }));
  expect(await screen.findByText(/It marks a task done if its pull request merged, and cancels any other/)).toBeTruthy();
  expect(posted).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Clear 1" }));

  await waitFor(() => expect(posted).toEqual(["/v1/tasks/t-4/clear"]));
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

test("In review shows each task's latest review verdict", async () => {
  vi.stubGlobal("fetch", (url: string) => {
    if (url === "/v1/tasks/t-4/reviews") return respond({ rounds: [{ round: 1, verdict: "changes" }, { round: 2, verdict: "clean" }] });
    return respond({ tasks: url.includes("stage=review") ? [READY] : [], total: 1 });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=review&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("Clean")).length).toBeGreaterThan(0);
});

test("at phone width, view=tiles shows the list and no tile grid or view picker", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  renderAt("/tasks?show=running&view=tiles", []);
  expect((await screen.findAllByText("Write the parser")).length).toBeGreaterThan(0);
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
  renderAt("/tasks?show=review&view=list", []);
  const card = await screen.findByTestId("card-t-1");
  const c = within(card);
  expect(c.getByRole("link", { name: /Add a root README/ }).getAttribute("href")).toBe("/tasks/t-1");
  for (const label of ["Status", "Repo", "Pull request", "Running time", "Last updated"]) expect(c.getByText(label)).toBeTruthy();
  expect(c.getByText("In review")).toBeTruthy();
  expect(c.getByText("o/r")).toBeTruthy();
  expect(c.getByRole("link", { name: "#104" }).getAttribute("href")).toBe("https://github.com/o/r/pull/104");
  expect(c.getByText(/ago|2026|Nov/)).toBeTruthy();
  expect(c.queryByText("Why it is waiting")).toBeNull();
});

test("the card keeps the clear checkbox on Ended, for a task whose review was left unresolved", async () => {
  vi.mocked(useMediaQuery).mockReturnValue(false);
  renderAt("/tasks?show=ended&view=list", []);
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
  fakeTime("2026-11-08T21:00:00Z");
  const since = new Date(Date.now() - 260_000).toISOString();
  renderList({ ...IN_REVIEW, run_seconds: 0, running_since: since }, "running");
  await screen.findAllByText("Running time");
  expect((await screen.findAllByText(/^4 min 2\d s$/)).length).toBeGreaterThan(0);
  await pass(30_000);
  expect((await screen.findAllByText(/^4 min 5\d s$/)).length).toBeGreaterThan(0);
});

test("An ended task's time stays still", async () => {
  fakeTime("2026-11-08T21:00:00Z");
  renderList({ ...IN_REVIEW, status: "closed", shown: "closed", run_seconds: 3900, running_since: null }, "ended");
  expect((await screen.findAllByText("1 h 05 min 00 s")).length).toBeGreaterThan(0);
  await pass(30_000);
  expect(screen.getAllByText("1 h 05 min 00 s").length).toBeGreaterThan(0);
});

test("A task that never ran shows a dash", async () => {
  renderList({ ...IN_REVIEW, status: "queued", shown: "queued", run_seconds: 0, running_since: null }, "waiting");
  await screen.findAllByText("Running time");
  expect((await screen.findAllByText("–")).length).toBeGreaterThan(0);
});

test("a change to a task reads the list again, and the list shows it in place", async () => {
  let title = "Write the parser";
  // The changed task is read alone, and its arrival shows in the list.
  vi.stubGlobal("fetch", (url: string) =>
    url === "/v1/tasks/t-5" ? respond({ ...WRITING, title }) : respond({ tasks: url.includes("stage=running") ? [{ ...WRITING, title }] : [], total: 1 }),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=running&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect((await screen.findAllByText("Write the parser")).length).toBeGreaterThan(0);
  title = "Write the parser, then test it";
  await act(() => changed({ kinds: ["task"], task: "t-5" }));
  expect((await screen.findAllByText("Write the parser, then test it")).length).toBeGreaterThan(0);
});

// Clears that went through changed things, so a refusal after them never says that nothing changed (PartlyDone,
// action.ts): it says how many went through and which task stays checked to clear again.
test("Clear that cleared one task and was refused for another says one went through, and never that nothing changed", async () => {
  const DOCS = { ...READY, id: "t-6", title: "Bump the docs", pr_url: "https://github.com/o/r/pull/107" };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url.endsWith("/reviews")) return respond({ rounds: [] });
    if (init?.method === "POST") {
      return url === "/v1/tasks/t-4/clear"
        ? respond({ ...READY, status: "done", stage: "done", clearable: false })
        : Promise.resolve(new Response(JSON.stringify({ detail: "The task is running." }), { status: 409 }));
    }
    return respond({ tasks: url.includes("stage=review") ? [IN_REVIEW, READY, DOCS] : [], total: 3 });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=review&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click((await screen.findAllByRole("checkbox", { name: "Clear Ship the fix" }))[0]);
  fireEvent.click(screen.getAllByRole("checkbox", { name: "Clear Bump the docs" })[0]);
  fireEvent.click(screen.getByRole("button", { name: "Clear selected (2)" }));
  const dialog = await screen.findByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Clear 2" }));
  const failed = await within(dialog).findByTestId("confirm-failed");
  expect(failed.textContent).toContain("Only part of it happened");
  expect(failed.textContent).toContain("The task is running.");
  expect(failed.textContent).toContain("Muxxy cleared 1 of 2 tasks. It could not clear Bump the docs, so it stays checked.");
  expect(failed.textContent).not.toContain("Nothing changed");
  expect((screen.getAllByRole("checkbox", { name: "Clear Bump the docs" })[0] as HTMLInputElement).checked).toBe(true);
});

test("Clear is busy in its dialog from the press, and a task it could not clear stays checked, with why in the dialog", async () => {
  let refuse!: () => void;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (url.endsWith("/reviews")) return respond({ rounds: [] });
    if (init?.method === "POST") {
      return new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The task is running." }), { status: 409 }))));
    }
    return respond({ tasks: url.includes("stage=review") ? [IN_REVIEW, READY] : [], total: 2 });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/tasks?show=review&view=list"]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click((await screen.findAllByRole("checkbox", { name: "Clear Ship the fix" }))[0]);
  fireEvent.click(screen.getByRole("button", { name: "Clear selected (1)" }));
  const dialog = await screen.findByRole("dialog");
  const clear = within(dialog).getByRole("button", { name: "Clear 1" });
  fireEvent.click(clear);
  expect(clear.getAttribute("data-loading")).toBe("true");
  expect((within(dialog).getByRole("button", { name: "Keep them" }) as HTMLButtonElement).disabled).toBe(true);
  refuse();
  const failed = await within(dialog).findByTestId("confirm-failed");
  // Nothing was cleared, so the refusal says that nothing changed.
  expect(failed.textContent).toContain("That did not happen");
  expect(failed.textContent).toContain("The task is running.");
  expect(failed.textContent).toContain("Nothing changed.");
  // The task stays checked, to clear again.
  expect((screen.getAllByRole("checkbox", { name: "Clear Ship the fix" })[0] as HTMLInputElement).checked).toBe(true);
});

test("the Tasks page heads its time column Last updated, and it sorts", async () => {
  renderAt("/tasks?show=review&view=list", []);
  await screen.findByTestId("rows-table");
  const heads = within(screen.getByTestId("rows-table")).getAllByRole("columnheader");
  expect(heads.map((h) => h.textContent)).toContain("Last updated");
  expect(within(screen.getByTestId("rows-table")).getByRole("button", { name: "Last updated" })).toBeTruthy();
});

// Sorting by the headings: the server sorts, so each press is a new read with sort and descending.
function sortedAt(path: string, asked: string[]) {
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    if (url.endsWith("/reviews")) return respond({ rounds: [] });
    return respond({ tasks: [IN_REVIEW, READY], total: 2 });
  });
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[path]}>
        <TasksPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}
const lastAsked = (asked: string[]) => new URL(asked.filter((u) => u.startsWith("/v1/tasks?")).at(-1)!, "http://x").searchParams;

test.each(["yours", "running", "review", "waiting", "ended", "all"])("the %s tab opens sorted by Last updated, newest first", async (tab) => {
  const asked: string[] = [];
  sortedAt(`/tasks?show=${tab}&view=list`, asked);
  await waitFor(() => expect(asked.some((u) => u.startsWith("/v1/tasks?"))).toBe(true));
  const p = lastAsked(asked);
  expect(p.get("sort")).toBe("last_updated");
  expect(p.get("descending")).toBe("true");
  expect(p.get("offset")).toBe("0");
});

test.each([
  ["Task", "title", "false"],
  ["Status", "status", "false"],
  ["Why it is waiting", "why_waiting", "false"],
  ["Repo", "repo", "false"],
  ["Pull request", "pull_request", "true"],
  ["Running time", "running_time", "true"],
])("pressing %s asks for that sort from the first row, and again for the reverse", async (name, sort, descending) => {
  const asked: string[] = [];
  sortedAt("/tasks?show=waiting&view=list", asked);
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^${name}`) }));
  await waitFor(() => expect(lastAsked(asked).get("sort")).toBe(sort));
  expect(lastAsked(asked).get("descending")).toBe(descending);
  expect(lastAsked(asked).get("offset")).toBe("0");
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(`^${name}`) }));
  await waitFor(() => expect(lastAsked(asked).get("descending")).toBe(descending === "true" ? "false" : "true"));
  expect(lastAsked(asked).get("sort")).toBe(sort);
});

test("the sort stays across tabs and a reload, and a tab without the column goes back to Last updated", async () => {
  const asked: string[] = [];
  sortedAt("/tasks?show=waiting&view=list&sort=why&dir=asc", asked);
  await waitFor(() => expect(lastAsked(asked).get("sort")).toBe("why_waiting"));
  fireEvent.click(screen.getByRole("radio", { name: "Running" }));
  await waitFor(() => expect(lastAsked(asked).get("sort")).toBe("last_updated"));
  expect(lastAsked(asked).get("descending")).toBe("true");
  fireEvent.click(screen.getByRole("radio", { name: "Queued or blocked" }));
  await waitFor(() => expect(lastAsked(asked).get("sort")).toBe("why_waiting"));
  // A column both tabs have stays.
  fireEvent.click(await screen.findByRole("button", { name: /Repo/ }));
  await waitFor(() => expect(lastAsked(asked).get("sort")).toBe("repo"));
  fireEvent.click(screen.getByRole("radio", { name: "In review" }));
  await waitFor(() => expect(lastAsked(asked).get("stage")).toBe("review"));
  expect(lastAsked(asked).get("sort")).toBe("repo");
});

test("the tile views send no sort", async () => {
  const asked: string[] = [];
  sortedAt("/tasks?show=review&view=tiles&size=4&sort=repo&dir=asc", asked);
  await waitFor(() => expect(asked.some((u) => u.startsWith("/v1/tasks?"))).toBe(true));
  expect(lastAsked(asked).has("sort")).toBe(false);
  expect(lastAsked(asked).has("descending")).toBe(false);
});
