import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test } from "vitest";
import { theme } from "../theme";
import { Notice, type Tone } from "./Notice";
import { useClosedNotice } from "./useClosedNotice";

// One box for every notice (Notice.tsx), and one place that says which page an outage shows on (NoticesFor.tsx).

afterEach(() => {
  cleanup();
  window.localStorage.clear();
});

const sources = Object.entries(import.meta.glob("../**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<string, string>)
  .filter(([path]) => !/\.test\.tsx?$|test-setup|testWorld/.test(path))
  .map(([path, text]) => [path.replace(/^\.\.?\//, ""), text] as const);

test.each<[Tone, string]>([["info", "blue"], ["quiet", "gray"], ["warning", "yellow"], ["ask", "orange"], ["error", "red"], ["good", "teal"], ["ended", "cyan"], ["review", "violet"]])("a notice of the kind %s is %s", (tone, color) => {
  render(<MantineProvider theme={theme}><Notice tone={tone} title="A title" data-testid="notice" action={{ none: "ends" }}>Some words</Notice></MantineProvider>);
  const notice = screen.getByTestId("notice");
  expect(notice.getAttribute("style") ?? "").toContain(`-${color}-`);
  expect(notice.textContent).toBe("A titleSome words");
});

test("a notice that can be closed has an X beside its words that sends the close, and one that cannot has none", async () => {
  let closed = 0;
  const { rerender } = render(<MantineProvider theme={theme}><Notice tone="quiet" action={{ close: () => { closed += 1; } }}>Some words</Notice></MantineProvider>);
  const x = screen.getByRole("button", { name: "Close" });
  // An icon with no words: words in it are what a long notice squeezed out of sight.
  expect(x.textContent).toBe("");
  expect(x.querySelector("svg")).toBeTruthy();
  fireEvent.click(x);
  await waitFor(() => expect(closed).toBe(1));
  rerender(<MantineProvider theme={theme}><Notice tone="quiet" action={{ none: "beside" }}>Some words</Notice></MantineProvider>);
  expect(screen.queryByRole("button")).toBeNull();
});

test("a notice draws its controls under its words, in the order they are given", () => {
  render(
    <MantineProvider theme={theme}>
      <Notice tone="ask" action={<><button>Try again</button><a href="/settings">Open Settings</a></>}><p>Some words</p></Notice>
    </MantineProvider>,
  );
  const [words, first, second] = [screen.getByText("Some words"), screen.getByRole("button", { name: "Try again" }), screen.getByRole("link", { name: "Open Settings" })];
  expect(words.compareDocumentPosition(first)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(first.compareDocumentPosition(second)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(first.parentElement).toBe(second.parentElement);
  expect(words.parentElement).not.toBe(first.parentElement);
  expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
});

test("a notice the reader closed stays closed when the page is drawn again, and no other notice closes with it", () => {
  function Page({ name }: { name: string }) {
    const [closed, close] = useClosedNotice(name);
    return closed ? null : <Notice tone="info" action={{ close }}>Some words</Notice>;
  }
  const page = (name: string) => <MantineProvider theme={theme}><Page name={name} /></MantineProvider>;
  const first = render(page("one"));
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByText("Some words")).toBeNull();
  first.unmount();
  const again = render(page("one"));
  expect(screen.queryByText("Some words")).toBeNull();
  again.unmount();
  render(page("two"));
  expect(screen.getByText("Some words")).toBeTruthy();
});

// Type checked, never run: each line fails the build unless the line under its comment does not compile.
export const refusedByTheTypes = (some: boolean) => [
  // @ts-expect-error a notice says what the reader can do about it
  <Notice tone="info">Some words</Notice>,
  // @ts-expect-error false is no control: say what the reader does when there is none
  <Notice tone="info" action={false}>Some words</Notice>,
  // @ts-expect-error a control that shows only sometimes needs the same
  <Notice tone="info" action={some && <button>Try again</button>}>Some words</Notice>,
  // @ts-expect-error the reasons are these three
  <Notice tone="info" action={{ none: "later" }}>Some words</Notice>,
];

// The notices with nothing to press in them, by file and reason with their count: the reasons are Notice.tsx's, and a
// file named with no folder is in components/. This list never grows, and no count in it rises: a new notice has the
// button or link most likely to answer it, or an X when it only informs. In these the answer is beside the box, comes by
// itself, or is somewhere else.
const NOTHING_TO_PRESS = [
  "ConfirmButton.tsx: beside 1",
  "KillSwitch.tsx: elsewhere 1",
  "KillSwitch.tsx: ends 1",
  "Late.tsx: ends 1",
  "NoticesFor.tsx: ends 1",
  "features/admin/AdminPages.tsx: elsewhere 1",
  "features/auth/SignIn.tsx: beside 1",
  "features/config/ConfigPage.tsx: elsewhere 1",
  "features/config/ConfigViews.tsx: beside 1",
  "features/config/ModelWarning.tsx: elsewhere 1",
  "features/config/Offers.tsx: beside 1",
  "features/config/Offers.tsx: elsewhere 1",
  "features/config/SkillsView.tsx: beside 1",
  "features/config/StagedChanges.tsx: beside 2",
  "features/connect/ConnectPage.tsx: beside 1",
  "features/connect/ConnectPage.tsx: elsewhere 1",
  "features/github/GitHubConnect.tsx: elsewhere 1",
  "features/goals/ChangeGoalPage.tsx: beside 1",
  "features/goals/DeleteCanceled.tsx: beside 1",
  "features/goals/FixIssue.tsx: beside 1",
  "features/goals/GoalFailures.tsx: beside 1",
  "features/goals/GoalFailures.tsx: elsewhere 1",
  "features/goals/GoalPlan.tsx: beside 2",
  "features/goals/GoalPlan.tsx: elsewhere 1",
  "features/goals/GoalPlan.tsx: ends 2",
  "features/goals/GoalStanding.tsx: beside 3",
  "features/goals/GoalStanding.tsx: elsewhere 1",
  "features/goals/GoalStanding.tsx: ends 2",
  "features/goals/NewGoal.tsx: beside 1",
  "features/goals/NotReady.tsx: beside 1",
  "features/goals/PlannerUpdates.tsx: beside 1",
  "features/goals/SetAsideButton.tsx: beside 1",
  "features/goals/WhatHappens.tsx: beside 1",
  "features/goals/budget.tsx: elsewhere 1",
  "features/goals/sizing.tsx: beside 1",
  "features/overview/SupervisorHealth.tsx: elsewhere 1",
  "features/plan/questions.tsx: elsewhere 1",
  "features/setup/Setup.tsx: elsewhere 1",
  "features/tasks/TaskFailure.tsx: beside 1",
  "features/tasks/WaitingToStart.tsx: ends 1",
  "features/trackers/TrackersView.tsx: elsewhere 2",
  "ui.tsx: beside 1",
];

// Each `{ none: … }` by file and reason with its count. In a file that draws notices, one whose reason is not written there,
// such as a name that holds it, counts as unread, which the list never takes.
function nothingToPress(texts: readonly (readonly [string, string])[]): string[] {
  const found = new Map<string, number>();
  for (const [path, text] of texts) {
    if (path === "Notice.tsx") continue;
    for (const [, reason] of text.replace(/^\s*\/\/.*$/gm, "").matchAll(/\{\s*none\s*(?::\s*(?:"(beside|ends|elsewhere)"|(?=[^\s"]))|(?=\}))/g)) {
      if (!reason && !/\bNotice\b/.test(text)) continue;
      const key = `${path}: ${reason ?? "unread"}`;
      found.set(key, (found.get(key) ?? 0) + 1);
    }
  }
  return [...found].map(([key, count]) => `${key} ${count}`).sort();
}

test("every notice with nothing to press is on the list that never grows", () => {
  expect(nothingToPress(sources), "give the notice the button or link that answers it, or an X (components/Notice.tsx `action`)").toEqual(NOTHING_TO_PRESS);
});

test("a notice with nothing to press that is not on the list is found", () => {
  const text = `
import { Notice } from "../../components/Notice";
// A comment may say { none: "ends" }.
const New = ({ why, mine }) => <>
  <Notice tone="info" action={{ none: "ends" }}>One</Notice>
  <Notice tone="info" action={mine ? <Button>Try again</Button> : { none: "ends" }}>Two</Notice>
  <Notice tone="info" action={{
    none: "elsewhere",
  }}>Three</Notice>
  <Notice tone="info" action={{ none: why }}>Four</Notice>
  <Notice tone="info" action={<Button>Try again</Button>}>Five</Notice>
</>;`;
  expect(nothingToPress([["features/new/New.tsx", text]])).toEqual([
    "features/new/New.tsx: elsewhere 1", "features/new/New.tsx: ends 2", "features/new/New.tsx: unread 1",
  ]);
});

test("only the shared piece draws an Alert", () => {
  expect(sources.length).toBeGreaterThan(100);
  const own = sources.filter(([, text]) => /<Alert\b|\bAlert\b[^;]*\} from "@mantine\/core"/.test(text)).map(([path]) => path);
  expect(own, "say what the notice is with <Notice tone=…> (components/Notice.tsx)").toEqual(["Notice.tsx"]);
});

test("no page reads the conditions itself or decides which of them it shows", () => {
  const own = sources.filter(([, text]) => /api\.conditions(Everywhere)?\(|useConditions\(|"\/v1\/conditions/.test(text)).map(([path]) => path);
  expect(own.sort(), "say what the page shows with <NoticesFor …> (components/NoticesFor.tsx)").toEqual(["NoticesFor.tsx", "api.ts"]);
});
