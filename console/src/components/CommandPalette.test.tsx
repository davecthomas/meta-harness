import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../data";
import { forgetNeeds } from "../features/overview/needsYou";
import { talk } from "../features/speech/talk";
import { theme } from "../theme";
import { CommandPalette } from "./CommandPalette";
import { AccessProvider, accessOf } from "../access";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  forgetNeeds();
});

function renderShell() {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(
      new Response(JSON.stringify({ goals: [{ id: "g-1", title: "Fix saves", status: "active" }], tasks: [{ id: "t-1", title: "Crash on save", status: "running", ref: "r" }] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/"]}>
        <AccessProvider value={accessOf({ roles: [] })}><CommandPalette /></AccessProvider>
        <Routes>
          <Route path="/" element={<p>home</p>} />
          <Route path="/goals" element={<p>goals page</p>} />
          <Route path="/tasks/:id" element={<p>task page</p>} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
}

test("Ctrl+K opens the palette, which finds a task and opens it", async () => {
  renderShell();
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  fireEvent.change(await screen.findByLabelText("Search the console"), { target: { value: "save" } });
  fireEvent.click(await screen.findByText("Crash on save"));
  expect(await screen.findByText("task page")).toBeTruthy();
});

test("the palette opens with an empty search, and what is typed before its field has the focus is its search", async () => {
  renderShell();
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  // "n" is New goal's shortcut on the page, and the palette is already on its way.
  fireEvent.keyDown(document.body, { key: "n" });
  fireEvent.keyDown(document.body, { key: "e" });
  const search = await screen.findByLabelText<HTMLInputElement>("Search the console");
  expect(search.value).toBe("ne");
  expect(screen.getByText("home")).toBeTruthy();
  // A key typed into the field is the field's own.
  fireEvent.keyDown(search, { key: "w" });
  expect(search.value).toBe("ne");
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  expect((await screen.findByLabelText<HTMLInputElement>("Search the console")).value).toBe("");
});

test("while a dialog is open, no key runs a shortcut of the page behind it", async () => {
  renderShell();
  fireEvent.keyDown(window, { key: "?" });
  const dialog = await screen.findByRole("dialog");
  fireEvent.keyDown(dialog, { key: "g" });
  fireEvent.keyDown(dialog, { key: "g" });
  expect(screen.getByText("home")).toBeTruthy();
  fireEvent.keyDown(dialog, { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.keyDown(window, { key: "g" });
  fireEvent.keyDown(window, { key: "g" });
  expect(await screen.findByText("goals page")).toBeTruthy();
});

test("what was last found stays while the next text is searched, until its own results land", async () => {
  let release!: () => void;
  const out = new Promise<void>((done) => (release = done));
  const asked: string[] = [];
  renderShell();
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    const crash = url.includes("crash");
    if (crash) await out;
    const tasks = [{ id: "t-1", title: crash ? "Crash on open" : "Crash on save", status: "running", ref: "r" }];
    return new Response(JSON.stringify({ goals: [], tasks }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  const search = await screen.findByLabelText("Search the console");
  fireEvent.change(search, { target: { value: "save" } });
  expect(await screen.findByText("Crash on save")).toBeTruthy();
  fireEvent.change(search, { target: { value: "crash" } });
  await waitFor(() => expect(asked.some((url) => url.includes("crash"))).toBe(true));
  expect(screen.getByText("Crash on save")).toBeTruthy();
  release();
  expect(await screen.findByText("Crash on open")).toBeTruthy();
  expect(screen.queryByText("Crash on save")).toBeNull();
});

test("g then g goes to Goals, and ? lists the shortcuts", async () => {
  renderShell();
  fireEvent.keyDown(window, { key: "g" });
  fireEvent.keyDown(window, { key: "g" });
  expect(await screen.findByText("goals page")).toBeTruthy();
  fireEvent.keyDown(window, { key: "?" });
  expect(await screen.findByText("Open the command palette")).toBeTruthy();
});

// The palette reads the registry of commands and the needs list. needs: what GET /v1/needs serves. refuse: the
// status a send is answered with. at: the page that is open. moves: what the open goal's row says the goal
// offers now. Returns every send the palette made.
function Where() {
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

function renderPalette({ admin = false, needs = [] as object[], refuse = 0, at = "/", moves = ["sweep", "pause", "cancel", "change", "follow_up"], task = null as object | null } = {}) {
  const sent: { url: string; method: string }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const respond = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
    if (init?.method && init.method !== "GET") {
      sent.push({ url, method: init.method });
      return refuse ? respond({ detail: "The goal has no approved plan." }, refuse) : respond({ id: "t-1", title: "CSV export", status: "running" });
    }
    if (url === "/v1/needs") return respond({ needs, waiting: [], informs: [] });
    if (url === "/v1/tasks/t-1" && task) return respond(task);
    if (url.startsWith("/v1/tasks")) return respond({ tasks: [], total: 0 });
    if (url === "/v1/goals/g-1") return respond({ id: "g-1", title: "Fix saves", status: "active", moves, issues: [] });
    if (url.startsWith("/v1/goals")) return respond({ goals: [], total: 0 });
    return respond({});
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <AccessProvider value={accessOf({ roles: admin ? ["admin"] : [] })}><CommandPalette /></AccessProvider>
        <Where />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  return sent;
}

const labels = async () => within(await screen.findByTestId("palette-results")).getAllByRole("button").map((row) => row.textContent ?? "");
const need = (action: string, more: object = {}) => ({ key: `${action}:g-1`, what: "It waits for you.", ref: "", action, asks: "Over budget", title: "Speed up the build", since: "", goal_id: "g-1", goal: "Speed up the build", label: "", ...more });

test("the palette lists a command for each page, and an admin's only for an admin", async () => {
  renderPalette();
  const mine = await labels();
  for (const page of ["Overview", "Goals", "Tasks", "Repos", "Performance", "Help", "Settings"]) expect(mine).toContain(`${page}Pages`);
  expect(mine).toContain("New goalActions");
  for (const page of ["Configuration", "Users", "Logs", "Repositories", "System Health Goals"]) expect(mine).not.toContain(`${page}Pages`);
});

test("an admin is offered the admin's pages too, and one opens from the palette", async () => {
  renderPalette({ admin: true });
  const mine = await labels();
  for (const page of ["Overview", "Configuration", "Users", "Logs", "Repositories", "Issue trackers", "System Health Goals", "Muxxy Health"]) expect(mine).toContain(`${page}Pages`);
  fireEvent.click(screen.getByText("Users"));
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/sysadmin/users"));
});

test("an item of the needs list is listed under its button's label and what it is about, and opens what the button opens", async () => {
  renderPalette({ needs: [need("raise_budget")] });
  // The button says Raise the budget; the list's own word for the need, Over budget, is not the label.
  fireEvent.click(await screen.findByText("Raise the budget: Speed up the build"));
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/g-1?need=raise_budget&key=raise_budget%3Ag-1"));
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
});

test("a need whose button sends is run through useAction, and the palette closes once it is answered", async () => {
  const sent = renderPalette({ needs: [need("build_plan")] });
  fireEvent.click(await screen.findByText("Build this plan: Speed up the build"));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/resume", method: "POST" }]));
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
});

test("a send the service refuses says why in the palette, which stays open", async () => {
  renderPalette({ needs: [need("build_plan")], refuse: 409 });
  fireEvent.click(await screen.findByText("Build this plan: Speed up the build"));
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The goal has no approved plan.");
  expect(failed.textContent).toContain("Nothing changed.");
  expect(screen.getByLabelText("Search the console")).toBeTruthy();
});

test("a need whose button asks first asks in the palette too, and sends only on the answer", async () => {
  const sent = renderPalette({ needs: [need("merge", { key: "merge:t-1", task_id: "t-1", title: "CSV export" })] });
  fireEvent.click(await screen.findByText("Merge: CSV export"));
  expect(await screen.findByText("Merge this pull request?")).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/tasks/t-1/merge", method: "POST" }]));
  await waitFor(() => expect(screen.queryByText("Merge this pull request?")).toBeNull());
});

test("a goal's page offers the goal's commands, and one runs through useAction for that goal", async () => {
  const sent = renderPalette({ at: "/goals/g-1" });
  await screen.findByText("Pause the goal");
  const mine = await labels();
  // Each under its own name, which says what it is about with no page around it.
  for (const label of ["Open the plan", "Pause the goal", "Approve the plan", "Cancel the goal", "Stop watching the goal's label"]) expect(mine).toContain(`${label}Actions`);
  // A command that takes more than the page gives is not offered: an issue, words, canceled goals.
  for (const label of ["Remove the issue from the goal", "Change the goal", "Delete canceled goals"]) expect(mine).not.toContain(`${label}Actions`);
  fireEvent.click(screen.getByText("Pause the goal"));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/pause", method: "POST" }]));
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
});

test("away from a goal's page no goal's command is offered", async () => {
  renderPalette();
  const mine = await labels();
  for (const label of ["Open the plan", "Pause the goal", "Approve the plan", "Cancel the goal"]) expect(mine).not.toContain(`${label}Actions`);
});

test("a goal's move is offered only when the goal's row lists it", async () => {
  renderPalette({ at: "/goals/g-1", moves: ["resume", "cancel"] });
  await screen.findByText("Resume the goal");
  const mine = await labels();
  expect(mine).toContain("Cancel the goal and close its issuesActions");
  for (const label of ["Pause the goal", "Start the goal", "Build this plan", "Reopen the goal", "Raise the goal's budget", "Check for new issues now"]) expect(mine).not.toContain(`${label}Actions`);
});

// A sysadmin reads another user's goal: its row lists no move for them, so the palette offers what opens a page and
// nothing that changes the goal.
test("a goal whose row lists no move is offered no command that changes it", async () => {
  renderPalette({ at: "/goals/g-1", moves: [] });
  await screen.findByText("Open the plan");
  const mine = await labels();
  for (const label of ["Pause the goal", "Approve the plan", "Cancel the goal and close its issues", "Stop watching the goal's label", "Plan the goal again", "Check for new issues now"]) {
    expect(mine).not.toContain(`${label}Actions`);
  }
});

test("a goal's command whose button asks first asks in the palette, and sends only on the answer", async () => {
  const sent = renderPalette({ at: "/goals/g-1" });
  fireEvent.click(await screen.findByText("Cancel the goal"));
  const dialog = await screen.findByRole("dialog", { name: "Cancel the goal" });
  expect(within(dialog).getByText(/The goal stops picking up new issues\./)).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel goal" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/cancel", method: "POST" }]));
});

test("a task's page offers the task's commands, and one runs through useAction for that task", async () => {
  const sent = renderPalette({ at: "/tasks/t-1" });
  await screen.findByText("Retry the task");
  const mine = await labels();
  // Each under its own name, which says what it is about with no page around it.
  for (const label of ["Merge the task's pull request", "Retry the task", "Start the task over", "Restart the task's checks", "Clear the task", "Cancel the task", "Review the task's changes"]) expect(mine).toContain(`${label}Actions`);
  // A command that takes more than the page gives is not offered: words, an amount, a review's round.
  for (const label of ["Tell the task's agent", "Raise the task's spend limit", "Send the review's findings to be fixed now"]) expect(mine).not.toContain(`${label}Actions`);
  expect(mine).not.toContain("Pause the goalActions");
  fireEvent.click(screen.getByText("Retry the task"));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/tasks/t-1/retry", method: "POST" }]));
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
});

test("a task its reader may not change offers none of its commands, as its page draws none", async () => {
  // A sysadmin reads another user's task: its row says they may not change it (tasks/service.py).
  renderPalette({ at: "/tasks/t-1", task: { id: "t-1", title: "CSV export", status: "running", mine: false } });
  await waitFor(async () => expect((await labels()).some((label) => label.includes("the task"))).toBe(false));
  expect(await labels()).not.toContain("Retry the taskActions");
});

test("a change that a person approves is not merged from the palette, which opens its page to approve it", async () => {
  const may = { waits: false, sent_back: false, needs: "", why: "", yolo: false, presses: [], merges: true };
  const row = { id: "t-1", title: "CSV export", status: "ready" };
  const merge = "Merge the task's pull requestActions";
  // It waits, it was sent back, a merge of it would be the approval, or only someone else may merge it.
  for (const held of [{ waits: true }, { sent_back: true }, { needs: "sysadmin" }, { merges: false }]) {
    renderPalette({ at: "/tasks/t-1", task: { ...row, approval: { ...may, ...held } } });
    await screen.findByText("Retry the task");
    const mine = await labels();
    expect(mine, JSON.stringify(held)).not.toContain(merge);
    expect(mine).toContain("Approve the task's changeActions");
    cleanup();
    forget();
  }
  renderPalette({ at: "/tasks/t-1", task: { ...row, approval: may } });
  await waitFor(async () => expect(await labels(), "approved already, so a merge approves nothing").toContain(merge));
});

test("a task's command whose button asks first asks in the palette, with its own way out, and sends only on the answer", async () => {
  const sent = renderPalette({ at: "/tasks/t-1" });
  fireEvent.click(await screen.findByText("End the task"));
  const ending = await screen.findByRole("dialog", { name: "End this task?" });
  fireEvent.click(within(ending).getByRole("button", { name: "Keep it waiting" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "End this task?" })).toBeNull());
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  fireEvent.click(await screen.findByText("Cancel the task"));
  const dialog = await screen.findByRole("dialog", { name: "Cancel the task?" });
  expect(within(dialog).getByText("The task ends and no more runs start for it. Its pull request stays open on GitHub.")).toBeTruthy();
  expect(sent).toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel the task" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/tasks/t-1/cancel", method: "POST" }]));
});

test("the shortcuts ? lists are the commands' own, and n opens a new goal", async () => {
  renderPalette();
  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  fireEvent.keyDown(window, { key: "?" });
  expect(await screen.findByText("What needs you now, what Muxxy is doing, and the kill switch")).toBeTruthy();
  expect(screen.getByText("Opens the form for a new goal")).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("dialog", { name: "Keyboard shortcuts" }), { key: "Escape" });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  fireEvent.keyDown(window, { key: "n" });
  await waitFor(() => expect(screen.getByTestId("where").textContent).toBe("/goals/new"));
});

test("⌘. or Ctrl+. presses Talk with Muxxy wherever the cursor is, the palette lists it, and ? shows its shortcut", async () => {
  const press = vi.spyOn(talk, "press").mockImplementation(() => undefined);
  renderPalette();
  // The palette is open and the cursor is in its search field: a key held with Ctrl is no text.
  fireEvent.keyDown(await screen.findByLabelText("Search the console"), { key: ".", ctrlKey: true });
  expect(press).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());
  fireEvent.keyDown(window, { key: ".", metaKey: true });
  expect(press).toHaveBeenCalledTimes(2);
  // The key alone is no shortcut.
  fireEvent.keyDown(window, { key: "." });
  expect(press).toHaveBeenCalledTimes(2);

  fireEvent.keyDown(window, { key: "k", ctrlKey: true });
  expect(await labels()).toContain("Talk with MuxxyActions");
  fireEvent.click(screen.getByText("Talk with Muxxy"));
  expect(press).toHaveBeenCalledTimes(3);
  await waitFor(() => expect(screen.queryByLabelText("Search the console")).toBeNull());

  fireEvent.keyDown(window, { key: "?" });
  const row = (await screen.findByText("⌘. / Ctrl+.")).closest("tr");
  expect(row?.textContent).toContain("Starts a spoken conversation with Muxxy, or ends the one that is on");
});
