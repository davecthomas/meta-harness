import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { api, type IssueProgress } from "../api";
import { SupervisorHealth } from "../features/overview/SupervisorHealth";
import { Overview, TodaySpend } from "../features/overview/Overview";
import { Activity } from "../features/repos/Activity";
import { SimilarShown } from "../features/performance/SimilarShown";
import { WhatsLeft } from "../features/goals/WhatsLeft";
import { SetAsideIssues } from "../features/goals/SetAside";
import { Checks, useChecks } from "../features/tasks/Checks";
import { TaskPage } from "../features/tasks/TaskPage";
import { theme } from "../theme";
import { ApiError } from "../client";
import { READS_AGAIN } from "../data";
import { CommandPalette } from "./CommandPalette";
import { Inbox } from "./Inbox";
import { KillSwitchBanner } from "./KillSwitch";
import { errorText, ReadFailed, retriesOf, UNREACHED } from "./ReadFailed";
import { AccessProvider, accessOf } from "../access";

// A section that could not read what it lists says so. It never shows nothing, or its empty state, in place of
// a failure: "none" must mean there are none.

afterEach(() => vi.unstubAllGlobals());

const respond = (body: unknown, status = 200) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

test.each([
  ["the Task Manager's state", <SupervisorHealth key="s" />, /Could not read how the Task Manager is doing, so the list below may be missing something: the planner did not answer/],
  ["the pull requests", <Activity key="p" />, /Could not read the pull requests: the planner did not answer\. The page tries again in 30 seconds\./],
  ["today's spend", <TodaySpend key="t" />, /Could not read today's spend: the planner did not answer/],
])("a failed read of %s is said, with what to do", async (_, section, said) => {
  vi.stubGlobal("fetch", () => respond({ detail: "the planner did not answer" }, 502));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>{section}</MemoryRouter>
    </MantineProvider>,
  );
  // A page with more than one section that failed says so in each: the Activity tab's merges and its year.
  await vi.waitFor(() => expect(screen.getAllByTestId("read-failed").some((f) => said.test(f.textContent ?? ""))).toBe(true));
});

test("what an error said of itself shows under Details, and a read with nothing more shows no Details", () => {
  const { rerender } = render(
    <MantineProvider theme={theme}>
      <ReadFailed what="your setup" error={UNREACHED} more="socket hang up" />
    </MantineProvider>,
  );
  const failed = screen.getByTestId("read-failed");
  expect(within(failed).getByText(/Could not read your setup/).textContent).not.toContain("socket hang up");
  expect(within(failed).getByTestId("said-details").textContent).toContain("socket hang up");
  rerender(
    <MantineProvider theme={theme}>
      <ReadFailed what="your setup" error={UNREACHED} more="" />
    </MantineProvider>,
  );
  expect(screen.queryByTestId("said-details")).toBeNull();
});

test("a reason that asks the person to try again leaves that to the page, which says when it tries", () => {
  render(
    <MantineProvider theme={theme}>
      <ReadFailed what="your setup" error={UNREACHED} />
    </MantineProvider>,
  );
  expect(screen.getByTestId("read-failed").textContent).toBe(`Could not read your setup: Muxxy could not be reached. ${READS_AGAIN}`);
});

test("errorText keeps an ApiError's detail and hides any other message", () => {
  expect(errorText(new ApiError(502, "The planner did not answer. Try again."))).toBe("The planner did not answer. Try again.");
  expect(errorText(new TypeError("Failed to fetch"))).toBe("Muxxy could not be reached. Try again.");
});

// What a dropped connection says of itself: the store keeps it as the read's `more`.
const MORE = "NetworkError when attempting to fetch resource.";

// Every read fails as a dropped connection does, but those `answer` gives a body for.
function failReads(answer: (url: string) => unknown = () => undefined): void {
  vi.stubGlobal("EventSource", class { static CLOSED = 2; addEventListener() {} close() {} });
  vi.stubGlobal("fetch", (url: string) => {
    if (url.startsWith("/v1/outside")) return respond({ down: [], checked_at: "" });
    const body = answer(url);
    return body === undefined ? Promise.reject(new TypeError(MORE)) : respond(body);
  });
}

const draw = (node: ReactNode, at = "/") =>
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>{node}</MemoryRouter>
    </MantineProvider>,
  );

const taskPage = (at: string) => draw(<Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>, at);

function ChecksShown() {
  return <Checks {...useChecks("t-1", true)} />;
}

const TASK = {
  id: "t", title: "Fix it", repo: "o/r", status: "failed", pr_url: "https://github.com/o/r/pull/9", external_ref: "github:o/r#7", depends_on: [], goal_id: null,
  status_reason: "its checks failed", acceptance_checks: [], created_at: "2026-11-26T09:00:00Z", updated_at: "2026-11-26T10:00:00Z",
};
// What the task page reads beside the task: the task, an empty run log, and an empty answer for the rest.
const besideTask = (url: string): unknown =>
  url === "/v1/tasks/t" ? TASK : url.startsWith("/v1/events") ? { events: [], latest_position: 0 } : { base: "", ticket: null, rounds: [], events: [] };
const ASIDE = { ref: "github:o/r#1", title: "Stuck one", repo: "o/r", state: "open", depends_on: [], set_aside: "every try failed" } as unknown as IssueProgress;

const alertSaying = async (text: RegExp): Promise<HTMLElement> => (await screen.findByText(text)).closest<HTMLElement>("[data-testid='error-alert'], [role='alert']")!;

test.each<[string, () => Promise<HTMLElement>]>([
  ["the Task Manager's state", () => (failReads(), draw(<SupervisorHealth />), screen.findByTestId("read-failed"))],
  ["the pull requests", () => (failReads(), draw(<Activity />), screen.findByTestId("read-failed"))],
  ["today's spend", () => (failReads(), draw(<TodaySpend />), screen.findByTestId("read-failed"))],
  ["the similar goals shown", () => (failReads(), draw(<SimilarShown />), screen.findByTestId("read-failed"))],
  ["what an ended goal leaves", () => (failReads(), draw(<WhatsLeft goalId="g-1" ended followUp tracker="GitHub" />), screen.findByTestId("read-failed"))],
  ["what a goal set aside", () => (failReads(), draw(<SetAsideIssues goalId="g-1" issues={[]} readOnly={false} onChanged={() => undefined} />), screen.findByTestId("read-failed"))],
  [
    "the rest of what a goal set aside",
    async () => {
      failReads();
      draw(<SetAsideIssues goalId="g-1" issues={[ASIDE]} readOnly={false} onChanged={() => undefined} />);
      fireEvent.click(screen.getByRole("button", { name: /^Set aside/ }));
      return screen.findByTestId("read-failed");
    },
  ],
  ["a task's checks", () => (failReads(), draw(<ChecksShown />), screen.findByTestId("read-failed"))],
  ["a task's reviews", () => (failReads((url) => (url.endsWith("/reviews") ? undefined : besideTask(url))), taskPage("/tasks/t?tab=reviews"), screen.findByTestId("read-failed"))],
  ["a task", () => (failReads(), taskPage("/tasks/t"), screen.findByTestId("error-alert"))],
  ["a task's run log", () => (failReads((url) => (url.startsWith("/v1/events") ? undefined : besideTask(url))), taskPage("/tasks/t"), screen.findByTestId("error-alert"))],
  [
    "the goals and tasks that match a search",
    async () => {
      failReads();
      draw(<AccessProvider value={accessOf({ roles: [] })}><CommandPalette /></AccessProvider>);
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
      fireEvent.change(await screen.findByLabelText("Search the console"), { target: { value: "save" } });
      return screen.findByTestId("read-failed");
    },
  ],
  ["what needs you, on the Overview", () => (failReads(), draw(<Overview />), alertSaying(/^Could not read what needs you/))],
  [
    "what needs you, in the inbox",
    async () => {
      failReads();
      draw(<Inbox />);
      fireEvent.click(await screen.findByRole("button", { name: /^Needs you/ }));
      return screen.findByTestId("read-failed");
    },
  ],
  ["the kill switch", () => (failReads(), draw(<KillSwitchBanner />), alertSaying(/^Could not read the kill switch$/))],
])("a failed read of %s keeps what its error said under Details", async (_, shown) => {
  const failed = await shown();
  expect((await within(failed).findByTestId("said-details")).textContent).toContain(MORE);
});

test("a read with a pace of its own says that it tries again on it; any other says the store's time", () => {
  expect(retriesOf(api.killSwitch())).toBe("The page tries again in 15 seconds.");
  expect(retriesOf(api.pullChecks("t-1", true))).toBe("The page tries again in 5 seconds.");
  // A pace slower than the store's own retry leaves the store's.
  expect(retriesOf(api.pullChecks("t-1", false))).toBe(READS_AGAIN);
  expect(retriesOf(api.supervisor())).toBe(READS_AGAIN);
});

test("a task's checks and the kill switch say when they are read again, from the read's own pace", async () => {
  failReads();
  draw(
    <>
      <ChecksShown />
      <KillSwitchBanner />
    </>,
  );
  expect((await screen.findByTestId("read-failed")).textContent).toContain("The page tries again in 5 seconds.");
  expect((await alertSaying(/^Could not read the kill switch$/)).textContent).toContain("Muxxy could not be reached. The page tries again in 15 seconds.");
});

const sources = import.meta.glob("/src/**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const code = Object.entries(sources)
  .filter(([path]) => !/\.test\./.test(path))
  .map(([path, text]) => [path.replace("/src/", ""), text] as const);

// The store says when it reads a failed read again (READS_AGAIN in data.ts), and ReadFailed says it for a read with
// a pace of its own (retriesOf). A time written anywhere else is wrong once a pace changes, and a reload is
// never needed. The planner's updates speak of the planner's own retry, which is no read of the console's.
const SAYS_RETRY = /tries again (in|every)\b|reload to try now/i;
const SAYS_ITS_OWN = new Set(["data.ts", "components/ReadFailed.tsx", "features/goals/PlannerUpdates.tsx"]);

test("only the store and ReadFailed say when a failed read is read again", () => {
  const found = code.filter(([path, text]) => !SAYS_ITS_OWN.has(path) && SAYS_RETRY.test(text)).map(([path]) => path);
  expect(found, "say READS_AGAIN, or retriesOf(read) for a read with a pace (components/ReadFailed.tsx)").toEqual([]);
});

// Each ReadFailed shows what its read's error said of itself: pass the read's `more`. Another change fixes these, and
// the list only shrinks.
const NO_MORE_YET = new Set(["features/goals/budget.tsx", "features/goals/NotReady.tsx"]);

test("every ReadFailed passes its read's more", () => {
  const found = code
    .filter(([path]) => !NO_MORE_YET.has(path))
    .flatMap(([path, text]) => (text.match(/<ReadFailed\b[\s\S]*?\/>/g) ?? []).filter((drawn) => !/\bmore=/.test(drawn)).map(() => path));
  expect(found, "pass more={read.more} beside error").toEqual([]);
});
