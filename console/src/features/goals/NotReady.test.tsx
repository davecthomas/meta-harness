import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, type IssueProgress } from "../../api";
import { changed, useData } from "../../data";
import { theme } from "../../theme";
import { NeedButton } from "./needActions";
import { NotReadyIssues } from "./NotReady";

afterEach(() => vi.unstubAllGlobals());

const issue = (ref: string, title: string, waits: boolean): IssueProgress =>
  ({ ref, title, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null,
    tracker_status: waits ? "Draft" : "Ready for Development", awaits_status: waits ? "Ready for Development" : null, waits_for_status: waits }) as IssueProgress;
const ISSUES = [issue("jira:X-1", "Ready one", false), issue("jira:X-2", "Draft two", true), issue("jira:X-3", "Draft three", true)];

function serve(planned = true) {
  const sent: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push({ url, body: JSON.parse(String(init.body)) });
    const body = url.endsWith("/issues/statuses") ? { planned } : url.endsWith("/issues") ? { issues: ISSUES } : { needs: [], goals: [], tasks: [], items: [] };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return sent;
}

const wrap = (ui: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);

test("the dialog lists only the issues that aren't ready, and sends the checked ones as included and the rest as left out", async () => {
  const sent = serve();
  const done = vi.fn();
  wrap(<NeedButton need={{ what: "2 issues aren't in Ready for Development.", ref: "", action: "choose_issues" }} planning goalId="g-1" label={null} onDone={done} />);

  fireEvent.click(screen.getByRole("button", { name: "Choose issues" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect(await dialog.findByText("These aren't in Ready for Development. Check the ones to include anyway.")).toBeTruthy();
  expect(dialog.getAllByRole("checkbox").length).toBe(2);
  expect(dialog.queryByText(/Ready one/)).toBeNull();
  expect(dialog.getByRole("button", { name: "Leave out all 2" })).toBeTruthy();

  fireEvent.click(dialog.getByRole("checkbox", { name: /Draft two/ }));
  fireEvent.click(dialog.getByRole("button", { name: "Include 1 of 2" }));

  await vi.waitFor(() => expect(done).toHaveBeenCalled());
  expect(sent).toEqual([{ url: "/v1/goals/g-1/issues/statuses", body: { include: ["jira:X-2"], leave_out: ["jira:X-3"] } }]);
});

test("when leaving them all out leaves nothing to plan, the dialog says the goal hasn't started and what to do", async () => {
  serve(false);
  wrap(<NeedButton need={{ what: "", ref: "", action: "choose_issues" }} planning goalId="g-1" label={null} onDone={() => undefined} />);
  fireEvent.click(screen.getByRole("button", { name: "Choose issues" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave out all 2" }));
  expect(await screen.findByText(/The goal has no issues left to plan, so it hasn't started\. Add issues to it, then start it\./)).toBeTruthy();
});

// The goal's page, which keeps the list of issues current while it shows: a dialog opened on it starts from the
// copy the page already holds.
function Page() {
  const read = useData(api.goalIssuesChecked("g-1"));
  return read.data ? <NotReadyIssues goalId="g-1" issues={read.data.issues} readOnly={false} onChanged={() => undefined} /> : null;
}

// Serves the goal's issues as `now()` says, null for a failure, and counts each read of them.
function serveIssues(now: () => IssueProgress[] | null | Promise<IssueProgress[]>) {
  const reads: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/issues")) reads.push(url);
    const issues = url.endsWith("/issues") ? await now() : [];
    const answer = issues === null ? { status: 503, body: { detail: "The planner is restarting. Try again." } } : { status: 200, body: url.endsWith("/issues") ? { issues } : { needs: [], goals: [], tasks: [], items: [] } };
    return new Response(JSON.stringify(answer.body), { status: answer.status, headers: { "Content-Type": "application/json" } });
  });
  return reads;
}

// Draft three moved to Ready for Development in the tracker, which sends no event.
const MOVED = [ISSUES[0], ISSUES[1], issue("jira:X-3", "Draft three", false)];

test("opening the dialog reads the issues again, and offers none that became ready since the page read them", async () => {
  let now: () => IssueProgress[] | Promise<IssueProgress[]> = () => ISSUES;
  const reads = serveIssues(() => now());
  wrap(<Page />);
  await screen.findByTestId("not-ready");
  expect(reads.length).toBe(1);

  // The dialog's read waits until the test lets it answer.
  let answer!: () => void;
  now = () => new Promise((resolve) => (answer = () => resolve(MOVED)));
  fireEvent.click(screen.getByRole("button", { name: "Choose issues" }));
  const dialog = within(await screen.findByRole("dialog"));
  await vi.waitFor(() => expect(reads.length).toBe(2));
  // The copy the page held is not offered while the new read is under way.
  expect(dialog.getByLabelText("Loading the issues")).toBeTruthy();
  expect(dialog.queryAllByRole("checkbox")).toEqual([]);
  answer();
  expect(await dialog.findByRole("button", { name: "Leave it out" })).toBeTruthy();
  expect(dialog.getAllByRole("checkbox").length).toBe(1);
  expect(dialog.queryByText(/Draft three/)).toBeNull();
  expect(reads.length).toBe(2);
});

test("when the dialog's own read fails it says why and offers nothing, and the store's next read shows the list", async () => {
  let now: IssueProgress[] | null = ISSUES;
  serveIssues(() => now);
  wrap(<Page />);
  await screen.findByTestId("not-ready");

  now = null;
  fireEvent.click(screen.getByRole("button", { name: "Choose issues" }));
  const dialog = within(await screen.findByRole("dialog"));
  expect((await dialog.findByTestId("read-failed")).textContent).toContain("The planner is restarting");
  expect(dialog.queryAllByRole("checkbox")).toEqual([]);

  now = MOVED;
  await act(() => changed({ kinds: ["issue"], goal: "g-1" }));
  expect(await dialog.findByRole("button", { name: "Leave it out" })).toBeTruthy();
  expect(dialog.queryByTestId("read-failed")).toBeNull();
});

test("the goal's page lists the issues that aren't ready, and nothing when every issue is ready", () => {
  serve();
  const { unmount } = wrap(<NotReadyIssues goalId="g-1" issues={ISSUES} readOnly={false} onChanged={() => undefined} />);
  const box = within(screen.getByTestId("not-ready"));
  expect(box.getByText("Issues that aren't ready (2)")).toBeTruthy();
  expect(box.getByText(/Draft two/)).toBeTruthy();
  expect(box.queryByText(/Ready one/)).toBeNull();
  unmount();
  wrap(<NotReadyIssues goalId="g-1" issues={[ISSUES[0]]} readOnly={false} onChanged={() => undefined} />);
  expect(screen.queryByTestId("not-ready")).toBeNull();
});
