import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { IssueProgress } from "../../api";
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
