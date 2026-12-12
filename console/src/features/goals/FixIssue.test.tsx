// Created by the meta-harness in run t-8dd648910614:run-1 on harness:pi-careful/claude:claude-opus-5-5.

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";
import { api, type IssueProgress } from "../../api";
import { useData } from "../../data";
import { theme } from "../../theme";
import { GoalBoard } from "./GoalBoard";
import { IssuesPicker } from "./IssuesPicker";

afterEach(() => vi.unstubAllGlobals());

const REF = "github:o/r#4";
const MARKED: IssueProgress = {
  ref: REF,
  repo: "o/r",
  title: "Fix the crash on save",
  state: "open",
  depends_on: [],
  refused_reason: null,
  task_id: null,
  task_status: null,
  task_status_reason: null,
  pr_url: null,
  pr_state: null,
  checks: null,
  size: "medium",
  missing: ["acceptance_checks"],
  doubts: [{ part: "paths", reason: "it leaves out the tests" }],
  paths: ["src/save.py"],
  checks_named: [],
  // As the planner serves it (planner/board.py): queued, and Fix with AI offered for what its sizing marks.
  column: "queued",
  fixable: true,
};
// What the planner says while the issue's task runs: its run has read the issue already.
const RUNNING_NOTE = "Its task is running and has already read the issue. If you accept a draft now, Muxxy saves it for the task's next run.";

const DRAFTS = {
  ref: REF,
  drafts: [
    { part: "acceptance_checks", heading: "Acceptance checks", doubted: false, reason: "", text: "- `pytest tests/test_save.py`" },
    { part: "paths", heading: "More paths", doubted: true, reason: "it leaves out the tests", text: "Paths: tests/test_save.py" },
  ],
};

const ACCEPTED = {
  goal_id: "g-1",
  ref: REF,
  added: ["Acceptance checks", "More paths"],
  sizing: { size: "small", reasons: ["two files"], missing: [], doubts: [], split: [], paths: ["src/save.py", "tests/test_save.py"], checks: ["pytest tests/test_save.py"] },
  sizing_error: null,
};
// The issue as the planner serves it once the accept recorded its new sizing.
const FIXED: IssueProgress = { ...MARKED, size: "small", missing: [], doubts: [], paths: ACCEPTED.sizing.paths, checks_named: ACCEPTED.sizing.checks, fixable: false };
const ISSUES_URL = "/v1/goals/g-1/issues";

type Asked = { url: string; method: string; body: any };

// fetch as the planner answers it: each route's answers in turn, the last one again after that. "lost": no answer
// comes back.
function stub(routes: Record<string, ({ status: number; body: unknown } | "lost")[]>): Asked[] {
  const asked: Asked[] = [];
  const seen: Record<string, number> = {};
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    const path = url.split("?")[0];
    const answers = routes[path];
    if (!answers) return Promise.resolve(new Response(JSON.stringify({ detail: "not stubbed" }), { status: 404 }));
    const n = seen[path] ?? 0;
    seen[path] = n + 1;
    const answer = answers[Math.min(n, answers.length - 1)];
    if (answer === "lost") return Promise.reject(new TypeError("Failed to fetch"));
    return Promise.resolve(new Response(JSON.stringify(answer.body), { status: answer.status, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

const DRAFT_URL = "/v1/goals/g-1/issues/fix-draft";
const ACCEPT_URL = "/v1/goals/g-1/issues/fix-accept";
const accepts = (asked: Asked[]) => asked.filter((a) => a.url === ACCEPT_URL);

function board(onFixed: () => void = () => {}, issue: IssueProgress = MARKED) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalBoard issues={[issue]} tasks={{}} spend={{}} goalId="g-1" onFixed={onFixed} />
      </MemoryRouter>
    </MantineProvider>,
  );
}

// The goal's board as its Work tab shows it: the issues come from the store's read of them.
function StoreBoard({ onFixed }: { onFixed: () => void }) {
  const issues = useData(api.goalIssuesChecked("g-1")).data?.issues;
  return issues ? <GoalBoard issues={issues} tasks={{}} spend={{}} goalId="g-1" onFixed={onFixed} /> : null;
}

async function openDraft() {
  fireEvent.click(screen.getByRole("button", { name: "Fix with AI" }));
  return screen.findByTestId("fix-draft");
}

test("the draft shows beside the issue's text; accept sends the edited draft once and the card shows the new sizing", async () => {
  const asked = stub({
    [ISSUES_URL]: [{ status: 200, body: { issues: [MARKED] } }, { status: 200, body: { issues: [FIXED] } }],
    [DRAFT_URL]: [{ status: 200, body: DRAFTS }],
    [ACCEPT_URL]: [{ status: 200, body: ACCEPTED }],
  });
  const fixed: number[] = [];
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <StoreBoard onFixed={() => fixed.push(1)} />
      </MemoryRouter>
    </MantineProvider>,
  );
  const card = await screen.findByTestId("column-queued");
  expect(within(card).getByText("medium")).toBeTruthy();

  const draft = await openDraft();
  expect(asked.find((a) => a.url === DRAFT_URL)?.body).toEqual({ ref: REF });
  // Each part beside what the issue has now: no checks, and the paths it names.
  expect(within(draft).getByTestId("fix-now-acceptance_checks").textContent).toBe("None found");
  expect(within(draft).getByTestId("fix-now-paths").textContent).toBe("Paths: src/save.py");
  expect(within(draft).getByText("Its paths may not cover the change: it leaves out the tests")).toBeTruthy();
  const checks = within(draft).getByRole("textbox", { name: "Draft of Acceptance checks" }) as HTMLTextAreaElement;
  expect(checks.value).toBe("- `pytest tests/test_save.py`");
  fireEvent.change(checks, { target: { value: "- `pytest tests/test_save.py -k twice`" } });

  const accept = within(draft).getByRole("button", { name: "Accept" });
  fireEvent.click(accept);
  fireEvent.click(accept);
  await waitFor(() => expect(screen.queryByTestId("fix-draft")).toBeNull());

  expect(accepts(asked)).toHaveLength(1);
  expect(accepts(asked)[0].body).toEqual({
    ref: REF,
    parts: [
      { part: "acceptance_checks", text: "- `pytest tests/test_save.py -k twice`" },
      { part: "paths", text: "Paths: tests/test_save.py" },
    ],
  });
  expect(fixed).toEqual([1]);
  // The card shows what the store read again after the accept: no copy of the answer of its own.
  expect(asked.filter((a) => a.url === ISSUES_URL)).toHaveLength(2);
  expect(within(card).getByText("small")).toBeTruthy();
  expect(within(card).queryByTestId("issue-gap")).toBeNull();
  expect(within(card).queryByTestId("issue-doubts")).toBeNull();
  expect(within(card).getByTestId("fix-done").textContent).toContain("Added Acceptance checks, More paths");
});

test("discard sends nothing and leaves the card as it was", async () => {
  const asked = stub({ [DRAFT_URL]: [{ status: 200, body: DRAFTS }], [ACCEPT_URL]: [{ status: 200, body: ACCEPTED }] });
  board();

  const draft = await openDraft();
  fireEvent.change(within(draft).getByRole("textbox", { name: "Draft of Paths" }), { target: { value: "Paths: docs" } });
  fireEvent.click(within(draft).getByRole("button", { name: "Discard" }));

  await waitFor(() => expect(screen.queryByTestId("fix-draft")).toBeNull());
  expect(accepts(asked)).toHaveLength(0);
  const card = screen.getByTestId("column-queued");
  expect(within(card).getByText("medium")).toBeTruthy();
  expect(within(card).getByTestId("issue-gap").textContent).toBe("Missing acceptance checks");
});

test("a 409 for a running task shows its message and keeps the draft, which accepts once the task ends", async () => {
  // The planner's code says the task is running (planner/fix_issue.py IssueInRun), whatever its words are.
  const running = "Task t-9 read this issue and is still going. The draft is kept: accept it once the task ends";
  const asked = stub({
    [DRAFT_URL]: [{ status: 200, body: DRAFTS }],
    [ACCEPT_URL]: [{ status: 409, body: { detail: running, kind: "yours", error: "IssueInRun" } }, { status: 200, body: ACCEPTED }],
  });
  board();

  const draft = await openDraft();
  const paths = within(draft).getByRole("textbox", { name: "Draft of Paths" }) as HTMLTextAreaElement;
  fireEvent.change(paths, { target: { value: "Paths: tests/test_save.py, docs/save.md" } });
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));

  const waiting = await within(draft).findByTestId("fix-waiting");
  expect(waiting.textContent).toContain(running);
  expect(screen.getByTestId("fix-draft")).toBeTruthy();
  expect((within(draft).getByRole("textbox", { name: "Draft of Paths" }) as HTMLTextAreaElement).value).toBe("Paths: tests/test_save.py, docs/save.md");
  expect(within(screen.getByTestId("column-queued")).getByText("medium")).toBeTruthy();

  // The task has ended: the same draft goes again.
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));
  await waitFor(() => expect(screen.queryByTestId("fix-draft")).toBeNull());
  expect(accepts(asked)).toHaveLength(2);
  expect(accepts(asked)[1].body.parts[1]).toEqual({ part: "paths", text: "Paths: tests/test_save.py, docs/save.md" });
});

test("a running task's card says so, and a draft refused while it runs shows the planner's message", async () => {
  const later = "Task t-9 read this issue and is still going. Fix with AI once the task ends";
  const asked = stub({ [DRAFT_URL]: [{ status: 409, body: { detail: later, kind: "yours", error: "IssueInRun" } }] });
  board(() => {}, { ...MARKED, task_id: "t-9", task_status: "running", column: "running", fix_note: RUNNING_NOTE });

  const card = screen.getByTestId("column-running");
  expect(within(card).getByTestId("fix-running").textContent).toContain("Its task is running");
  expect(within(card).getByTestId("fix-running").textContent).toContain("Muxxy saves it for the task's next run");

  fireEvent.click(within(card).getByRole("button", { name: "Fix with AI" }));
  const shown = await within(card).findByTestId("fix-later");
  expect(shown.textContent).toContain(later);
  expect(within(card).queryByTestId("action-failed")).toBeNull();
  expect(screen.queryByTestId("fix-draft")).toBeNull();
  expect(accepts(asked)).toHaveLength(0);
});

test("an ended task's card says nothing about a run", () => {
  stub({});
  board(() => {}, { ...MARKED, task_id: "t-9", task_status: "failed", column: "stopped" });
  expect(screen.getByRole("button", { name: "Fix with AI" })).toBeTruthy();
  expect(screen.queryByTestId("fix-running")).toBeNull();
});

test("a draft kept while the task ran is offered for the next run, and Draft again asks the model anew", async () => {
  const kept = { ...DRAFTS, kept: true, drafts: [{ ...DRAFTS.drafts[0], text: "- `pytest -k kept`" }] };
  const fresh = { ...DRAFTS, kept: false };
  const asked = stub({ [DRAFT_URL]: [{ status: 200, body: kept }, { status: 200, body: fresh }], [ACCEPT_URL]: [{ status: 200, body: ACCEPTED }] });
  board();

  const draft = await openDraft();
  expect(asked.filter((a) => a.url === DRAFT_URL)[0].body).toEqual({ ref: REF });
  expect(within(draft).getByTestId("fix-kept").textContent).toContain("Muxxy saved this draft while the task ran");
  expect((within(draft).getByRole("textbox", { name: "Draft of Acceptance checks" }) as HTMLTextAreaElement).value).toBe("- `pytest -k kept`");

  fireEvent.click(within(draft).getByRole("button", { name: "Draft again" }));
  await waitFor(() => expect(screen.queryByTestId("fix-kept")).toBeNull());
  expect(asked.filter((a) => a.url === DRAFT_URL)[1].body).toEqual({ ref: REF, fresh: true });
  const now = screen.getByTestId("fix-draft");
  expect((within(now).getByRole("textbox", { name: "Draft of Acceptance checks" }) as HTMLTextAreaElement).value).toBe("- `pytest tests/test_save.py`");
  expect(within(now).getByRole("textbox", { name: "Draft of Paths" })).toBeTruthy();
  expect(accepts(asked)).toHaveLength(0);
});

test("a failed draft says the planner's reason on the card, and the card is as it was", async () => {
  const asked = stub({ [DRAFT_URL]: [{ status: 502, body: { detail: "the model did not finish (length). Try Fix with AI again" } }] });
  board();

  fireEvent.click(screen.getByRole("button", { name: "Fix with AI" }));
  const card = screen.getByTestId("column-queued");
  const failed = await within(card).findByTestId("action-failed");
  expect(failed.textContent).toContain("the model did not finish (length)");
  expect(screen.queryByTestId("fix-draft")).toBeNull();
  expect(accepts(asked)).toHaveLength(0);
  expect(within(card).getByText("medium")).toBeTruthy();
});

test("a draft with no answer never says nothing was changed, and shows the error under Details", async () => {
  stub({ [DRAFT_URL]: ["lost"] });
  board();

  fireEvent.click(screen.getByRole("button", { name: "Fix with AI" }));
  const failed = await within(screen.getByTestId("column-queued")).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("Nothing was changed");
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
});

test("a refused draft says why on the card and that nothing changed", async () => {
  stub({ [DRAFT_URL]: [{ status: 409, body: { detail: "The goal is not open." } }] });
  board();

  fireEvent.click(screen.getByRole("button", { name: "Fix with AI" }));
  const failed = await within(screen.getByTestId("column-queued")).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The goal is not open. ${NOTHING_CHANGED}`);
});

test("a 409 in the running task's words with another code is an error, for a draft and for an accept", async () => {
  // Only the code says the task is running: words are for people, and the planner may change them.
  const words = { detail: "github:o/r#4's task t-9 is running, and its run has the issue's text already", kind: "yours", error: "NotNow" };
  const asked = stub({ [DRAFT_URL]: [{ status: 409, body: words }, { status: 200, body: DRAFTS }], [ACCEPT_URL]: [{ status: 409, body: words }] });
  board();

  fireEvent.click(screen.getByRole("button", { name: "Fix with AI" }));
  const card = screen.getByTestId("column-queued");
  expect((await within(card).findByTestId("action-failed")).textContent).toContain(NOTHING_CHANGED);
  expect(within(card).queryByTestId("fix-later")).toBeNull();

  const draft = await openDraft();
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));
  expect((await within(draft).findByTestId("action-failed")).textContent).toContain(NOTHING_CHANGED);
  expect(within(draft).queryByTestId("fix-waiting")).toBeNull();
  expect(accepts(asked)).toHaveLength(1);
});

test("a refused Draft again says why beside it, and the draft shown stays", async () => {
  const kept = { ...DRAFTS, kept: true, drafts: [{ ...DRAFTS.drafts[0], text: "- `pytest -k kept`" }] };
  stub({ [DRAFT_URL]: [{ status: 200, body: kept }, { status: 409, body: { detail: "The goal is not open." } }] });
  board();

  const draft = await openDraft();
  fireEvent.click(within(draft).getByRole("button", { name: "Draft again" }));
  const failed = await within(within(draft).getByTestId("fix-kept")).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The goal is not open. ${NOTHING_CHANGED}`);
  expect((within(draft).getByRole("textbox", { name: "Draft of Acceptance checks" }) as HTMLTextAreaElement).value).toBe("- `pytest -k kept`");
  // The card's own button pressed nothing, so it shows no failure.
  expect(within(screen.getByTestId("column-queued")).queryByTestId("action-failed")).toBeNull();
});

test("an accept with no answer says Muxxy may have added the draft, with the error under Details, and keeps the draft", async () => {
  stub({ [DRAFT_URL]: [{ status: 200, body: DRAFTS }], [ACCEPT_URL]: ["lost"], [ISSUES_URL]: [{ status: 200, body: { issues: [MARKED] } }] });
  board();

  const draft = await openDraft();
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));
  const failed = await within(draft).findByTestId("action-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  expect(screen.getByTestId("fix-draft")).toBeTruthy();
});

test("a refused accept says why and that nothing changed, and a new draft shows no failure", async () => {
  stub({ [DRAFT_URL]: [{ status: 200, body: DRAFTS }], [ACCEPT_URL]: [{ status: 409, body: { detail: "The issue is closed." } }] });
  board();

  const draft = await openDraft();
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));
  const failed = await within(draft).findByTestId("action-failed");
  expect(failed.textContent).toContain(`The issue is closed. ${NOTHING_CHANGED}`);

  fireEvent.click(within(draft).getByRole("button", { name: "Discard" }));
  await waitFor(() => expect(screen.queryByTestId("fix-draft")).toBeNull());
  const again = await openDraft();
  expect(within(again).queryByTestId("action-failed")).toBeNull();
});

test("a board with no goal named, or an issue with no marks, offers no Fix with AI", () => {
  stub({});
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalBoard issues={[MARKED, { ...MARKED, ref: "github:o/r#5", missing: [], doubts: [], fixable: false }]} tasks={{}} spend={{}} />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.queryByRole("button", { name: "Fix with AI" })).toBeNull();
});

test("on a goal's board only the marked, open issue offers Fix with AI", () => {
  stub({});
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalBoard
          issues={[MARKED, { ...MARKED, ref: "github:o/r#5", missing: [], doubts: [], fixable: false }, { ...MARKED, ref: "github:o/r#6", state: "closed", column: "done", fixable: false }]}
          tasks={{}}
          spend={{}}
          goalId="g-1"
        />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getAllByRole("button", { name: "Fix with AI" })).toHaveLength(1);
  expect(within(screen.getByTestId("column-queued")).getAllByRole("button", { name: "Fix with AI" })).toHaveLength(1);
  expect(within(screen.getByTestId("column-done")).queryByRole("button", { name: "Fix with AI" })).toBeNull();
});

test("the issue picker marks the goal's issue and offers Fix with AI on it", async () => {
  const other = { ref: "github:o/r#5", number: 5, title: "Typo", labels: [], updated_at: "2026-11-09T08:00:00Z", held_by: null, status: "", repo: "o/r" };
  const asked = stub({
    [ISSUES_URL]: [{ status: 200, body: { issues: [MARKED] } }, { status: 200, body: { issues: [FIXED] } }],
    "/v1/trackers/issues/list": [
      { status: 200, body: { issues: [{ ref: REF, number: 4, title: MARKED.title, labels: [], updated_at: "2026-11-09T10:00:00Z", held_by: "g-1", status: "", repo: "o/r" }, other], age_seconds: 0, error: "" } },
    ],
    [DRAFT_URL]: [{ status: 200, body: DRAFTS }],
    [ACCEPT_URL]: [{ status: 200, body: ACCEPTED }],
  });
  render(
    <MantineProvider theme={theme}>
      <IssuesPicker opened onClose={() => undefined} repos={["o/r"]} goalId="g-1" action="Add to goal" onPick={() => undefined} />
    </MantineProvider>,
  );

  const marks = await screen.findByTestId(`picker-marks-${REF}`);
  expect(marks.textContent).toContain("Missing acceptance checks");
  expect(screen.getAllByRole("button", { name: "Fix with AI" })).toHaveLength(1);
  fireEvent.click(within(marks).getByRole("button", { name: "Fix with AI" }));
  const draft = await screen.findByTestId("fix-draft");
  fireEvent.click(within(draft).getByRole("button", { name: "Accept" }));
  await waitFor(() => expect(screen.queryByTestId("fix-draft")).toBeNull());
  expect(accepts(asked)).toHaveLength(1);
  expect(within(screen.getByTestId(`picker-marks-${REF}`)).queryByText("Missing acceptance checks")).toBeNull();
});
