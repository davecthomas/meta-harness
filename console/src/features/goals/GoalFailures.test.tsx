import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Diagnosis, Goal, IssueProgress, Task } from "../../api";
import { proseOnce } from "./proseOnce";
import { theme } from "../../theme";
import { GoalFailures, groups } from "./GoalFailures";
import { servedNeed } from "./GoalBoard";
import type { ServerNeed } from "../overview/needsYou";

afterEach(() => vi.unstubAllGlobals());

const GRANT =
  "TaskFailed: run 1 on harness:pi-careful/claude:claude-opus-5-5 ended for good: run_harness failed (HarnessConfigError): HarnessConfigError: the HTTP Gateway refused the run grant (422): [{'type': 'string_pattern_mismatch', 'loc': ['body', 'spend_limit_usd'], 'msg': \"String should match pattern '^[0-9]{1,6}'\", 'input': '1000000.00'}]";

function issue(ref: string, fields: Partial<IssueProgress>): IssueProgress {
  return { ref, repo: "o/r", state: "open", depends_on: [], refused_reason: null, task_id: null, task_status: null, task_status_reason: null, pr_url: null, pr_state: null, checks: null, ...fields };
}

// One need of the goal, as the one list serves it (GET /v1/needs): what asks, and about which task or issue.
function need(action: string, about: { task_id?: string; ref?: string }): ServerNeed {
  return { key: `${action}-${about.task_id ?? about.ref}`, asks: action, title: "", since: "", goal_id: "g-1", goal: "G", label: "", what: "", ref: about.ref ?? "", task_id: about.task_id, action } as ServerNeed;
}
// The list asks about the four that failed, ended unresolved or were refused, and not about the running one.
const NEEDS = [need("retry", { task_id: "t-1" }), need("retry", { task_id: "t-5" }), need("settle_review", { task_id: "t-2" }), need("open_issue", { ref: "github:o/r#3" })];

const GOAL: Pick<Goal, "id" | "moves" | "mine" | "ended"> = { id: "g-1", moves: [], mine: true, ended: false };

function show(issues: IssueProgress[], onChanged?: () => void, needs: ServerNeed[] = NEEDS) {
  const shown = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalFailures goal={GOAL} issues={issues} need={servedNeed(needs)} tasks={{ "t-1": { id: "t-1", title: "Record prompts", max_usd: "12" } as Task }} onChanged={onChanged} />
      </MemoryRouter>
    </MantineProvider>,
  );
  proseOnce(shown.container);
  return shown;
}

// What went wrong with each, as the server serves it (supervisor/explain.py): the browser reads no reason.
const GRANT_SAID: Diagnosis = {
  kind: "grant_spend_limit",
  summary: "The task's run could not start: the HTTP Gateway refused its spend limit",
  cause: "The run asked for a $1,000,000.00 spend limit, and the HTTP Gateway allows at most $999,999.99.",
  fix: "Retry the task. If it fails the same way, this Muxxy deployment is older than the fix.",
  remedies: ["retry"],
  detail: "the HTTP Gateway refused the run grant (422): [{'input': '1000000.00'}]",
};
const ROUNDS_SAID: Diagnosis = { kind: "fix_rounds", summary: "The review still asked for changes after 3 fix rounds", cause: "The pull request is open.", fix: "Read the last review.", remedies: ["task", "retry"], detail: "the review loop used its 3 fix rounds" };
const REFUSED_SAID: Diagnosis = { kind: "refused_no_checks", summary: "Not started: the issue names no acceptance checks", cause: "A task needs commands that prove its work.", fix: 'Add an "## Acceptance checks" section to the issue with one command per line.', remedies: ["issue", "config"], detail: "no ## Acceptance checks" };

// Each names the key of the need its card would offer, as the planner serves it (planner/board.py need_key). The
// list decides whether that need is there.
const ISSUES = [
  issue("github:o/r#1", { task_id: "t-1", need_key: "retry-t-1", task_status: "failed", task_status_reason: GRANT, diagnosis: GRANT_SAID }),
  issue("github:o/r#5", { task_id: "t-5", need_key: "retry-t-5", task_status: "failed", task_status_reason: GRANT.replace("pi-careful", "pi-lean"), diagnosis: GRANT_SAID }),
  issue("github:o/r#2", { task_id: "t-2", need_key: "settle_review-t-2", task_status: "review_unresolved", task_status_reason: "the review loop used its 3 fix rounds", diagnosis: ROUNDS_SAID }),
  issue("github:o/r#3", { need_key: "open_issue-github:o/r#3", refused_reason: "the issue has no ## Acceptance checks and the repo registry names no default checks", diagnosis: REFUSED_SAID }),
  issue("github:o/r#4", { task_id: "t-4", need_key: "merge-t-4", task_status: "running" }),
];

test("issues that failed the same way are one message: what happened, why, and what to do", () => {
  expect(groups(ISSUES, {}, servedNeed(NEEDS)).map((g) => [g.diagnosis.kind, g.items.length])).toEqual([
    ["grant_spend_limit", 2],
    ["fix_rounds", 1],
    ["refused_no_checks", 1],
  ]);
  show(ISSUES);
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toContain("4 issues need you");
  const grant = within(screen.getByTestId("failure-grant_spend_limit"));
  expect(screen.getByTestId("failure-grant_spend_limit").textContent).toContain("The task's run could not start: the HTTP Gateway refused its spend limit. (2 tasks)");
  expect(grant.getByText(/asked for a \$1,000,000.00 spend limit/)).toBeTruthy();
  expect(grant.getByText(/Retry the task\./)).toBeTruthy();
  expect(grant.getByRole("link", { name: "Record prompts" }).getAttribute("href")).toBe("/tasks/t-1");
  expect(grant.getByRole("button", { name: "Retry all 2" })).toBeTruthy();
  // The recorded error is there when asked for, without the wrappers around it.
  expect(alert.textContent).not.toContain("TaskFailed: run 1");
  fireEvent.click(grant.getByRole("button", { name: "Show the recorded error" }));
  expect(grant.getByText(/^the HTTP Gateway refused the run grant \(422\)/)).toBeTruthy();

  expect(within(screen.getByTestId("failure-fix_rounds")).getByText("The review still asked for changes after 3 fix rounds.")).toBeTruthy();
  const refused = within(screen.getByTestId("failure-refused_no_checks"));
  expect(refused.getByText(/Add an "## Acceptance checks" section/)).toBeTruthy();
  expect(refused.getByRole("link", { name: "Edit the issue in GitHub" }).getAttribute("href")).toBe("https://github.com/o/r/issues/3");
  expect(refused.queryByRole("button", { name: /Retry/ })).toBeNull();
  expect(alert.textContent).not.toContain("o/r#4");
});

test("Retry all sends each task of the group back to the queue with its own spend limit", async () => {
  const posted: [string, unknown][] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    posted.push([url, JSON.parse(String(init?.body))]);
    return Promise.resolve(new Response(JSON.stringify({ id: "t" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const onChanged = vi.fn();
  show(ISSUES.slice(0, 2), onChanged);

  fireEvent.click(screen.getByRole("button", { name: "Retry all 2" }));

  await waitFor(() => expect(onChanged).toHaveBeenCalled());
  // The page has not read t-5, so its retry sends no limit and the task keeps the one the server holds.
  expect(posted).toEqual([
    ["/v1/tasks/t-1/retry", { max_usd: 12 }],
    ["/v1/tasks/t-5/retry", {}],
  ]);
  expect(await screen.findByRole("button", { name: "Sent back to the queue" })).toBeTruthy();
});

test("the count is the list of needs': a failed issue it does not ask about is not counted, and one it does is", () => {
  // An outside system holds t-5: the list asks nothing about it. It asks to merge the running one's pull request.
  const needs = [need("retry", { task_id: "t-1" }), need("merge", { task_id: "t-4" })];
  show(ISSUES, undefined, needs);
  const alert = screen.getByRole("alert");
  expect(alert.textContent).toContain("2 issues need you");
  expect(within(screen.getByTestId("failure-grant_spend_limit")).queryByRole("button", { name: /Retry all/ })).toBeNull();
  expect(alert.textContent).not.toContain("3 fix rounds");
  // The one with nothing wrong is on the Board, with its button.
  expect(screen.getByTestId("goal-failures-rest").textContent).toBe("1 of them is on the Board under Needs attention, with its button.");
});

// VL-16366 was split, and its part VL-16367 failed. The planner names the part's need on both (need_key), and serves
// the split issue with no card (planner/board.py card): its part does its work.
const SPLIT = issue("jira:VL-16366", { split_in_place: true, card: false, split_into: ["jira:VL-16367"], need_ref: "jira:VL-16367", need_key: "retry-t-7", column: "attention", refused_reason: "too large for one task" });
const PART = issue("jira:VL-16367", { task_id: "t-7", need_key: "retry-t-7", task_status: "failed", column: "attention", diagnosis: GRANT_SAID });

test("a split issue that carries its part's need is not counted: one issue needs you, and the Board holds no more", () => {
  show([SPLIT, PART], undefined, [need("retry", { task_id: "t-7" })]);
  expect(screen.getByRole("alert").textContent).toContain("1 issue needs you");
  expect(screen.queryByText(/2 issues need you/)).toBeNull();
  expect(screen.queryByTestId("goal-failures-rest")).toBeNull();
});

test("an ended goal's split issue is not left unfinished: its part is", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalFailures goal={GOAL} issues={[SPLIT, PART]} tasks={{}} ended />
      </MemoryRouter>
    </MantineProvider>,
  );
  expect(screen.getByTestId("goal-left-unfinished").textContent).toContain("1 issue was left unfinished when the goal ended");
});

test("with no need in the list, failed issues raise no alert", () => {
  show(ISSUES, undefined, []);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a goal with nothing failed shows no alert", () => {
  show([issue("github:o/r#4", { task_id: "t-4", task_status: "running" })]);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("an ended goal's failed work says so with the button that reopens the goal, only for whoever may reopen it", async () => {
  const sent: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") sent.push(url);
    return Promise.resolve(new Response(JSON.stringify({ id: "g-1", status: "active" }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const ended = (goal: typeof GOAL) => <MantineProvider theme={theme}><MemoryRouter><GoalFailures goal={goal} issues={ISSUES} tasks={{}} ended /></MemoryRouter></MantineProvider>;
  const { rerender } = render(ended({ ...GOAL, ended: true }));
  expect(screen.getByTestId("goal-left-unfinished").textContent).toContain("reopen the goal");
  expect(screen.queryByRole("button")).toBeNull();

  rerender(ended({ ...GOAL, ended: true, moves: ["reopen"] }));
  fireEvent.click(within(screen.getByTestId("goal-left-unfinished")).getByRole("button", { name: "Reopen the goal" }));
  await waitFor(() => expect(sent).toEqual(["/v1/goals/g-1/reopen"]));
});

test("an ended goal's failed work is said as what was left, with no button to retry it", () => {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalFailures goal={GOAL} issues={ISSUES} tasks={{}} ended />
      </MemoryRouter>
    </MantineProvider>,
  );
  const left = screen.getByTestId("goal-left-unfinished");
  expect(left.textContent).toContain("4 issues were left unfinished when the goal ended");
  expect(left.textContent).toContain("Nothing here needs you");
  expect(screen.queryByRole("button", { name: /Retry/ })).toBeNull();
  expect(screen.queryByText(/issues need you/)).toBeNull();
});
