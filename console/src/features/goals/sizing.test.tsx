import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal, IssueProgress } from "../../api";
import { theme } from "../../theme";
import { GoalBoard } from "./GoalBoard";
import type { ServerNeed } from "../overview/needsYou";
import { HeldActions, MUXXY_CLAIMING, NOT_SAVED, StrictIssuesEdit, doubtText, gapText, splitDrafts } from "./sizing";
import { CHECK_FIRST, NOTHING_CHANGED } from "../../action";

afterEach(() => vi.unstubAllGlobals());

const LABEL = "meta-harness:goal-g-1";

function issue(n: number, fields: Partial<IssueProgress> = {}): IssueProgress {
  return {
    ref: `github:o/r#${n}`,
    repo: "o/r",
    state: "open",
    depends_on: [],
    refused_reason: null,
    task_id: `t-${n}`,
    task_status: "queued",
    task_status_reason: null,
    pr_url: null,
    pr_state: null,
    checks: null,
    ...fields,
  };
}

const LARGE = issue(1, {
  task_id: null,
  task_status: null,
  title: "Edit everything",
  size: "large",
  size_reasons: ["22 files"],
  split: ["Edit titles", "Edit labels"],
  paths: ["console/src/features/goals"],
  checks_named: ["npm test"],
  held_reason: "sized large: 22 files. Suggested split: Edit titles; Edit labels. Split it, or run it anyway",
  // What lifts its hold, as the planner serves it (actions.held_view).
  held_buttons: ["split", "run_anyway"],
  // The planner asks about it (HELD), so it serves it in Needs attention and names that need (planner/board.py).
  column: "attention",
  need_key: "k",
});

function renderIn(element: React.ReactElement) {
  return render(
    <MantineProvider theme={theme}>
      <MemoryRouter>{element}</MemoryRouter>
    </MantineProvider>,
  );
}

function answering(body: unknown) {
  const asked: { url: string; method: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

// The planner's need about the held issue: Run anyway or Split.
const HELD: ServerNeed = { key: "k", what: "Run anyway or split", ref: LARGE.ref, action: "split_or_run", asks: "Run anyway or split", title: "", since: "", goal_id: "g-1", goal: "", label: "" };

test("a gap is said in words", () => {
  expect(gapText(["acceptance_checks", "paths", "testable_outcome"])).toBe("Missing acceptance checks, a Paths: line and a testable outcome");
  expect(gapText([])).toBeNull();
});

test("the board shows a held issue's size and why it is held, and a gap on the card of one that runs", () => {
  const gap = issue(2, { size: "medium", missing: ["testable_outcome"], column: "queued" });
  renderIn(<GoalBoard issues={[LARGE, gap]} tasks={{}} spend={{}} needs={[HELD]} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />);

  const attention = screen.getByTestId("column-attention");
  expect(within(attention).getByText("large")).toBeTruthy();
  // Said in parts, not as one sentence: what it is, why, and the split as a list.
  const held = within(attention).getByTestId("held-reason");
  expect(held.textContent).toContain("Not started: too large for one task");
  expect(within(held).getAllByRole("listitem").map((li) => li.textContent)).toEqual(expect.arrayContaining(["Edit titles", "Edit labels"]));
  expect(held.textContent).toContain("Split creates those as separate issues, and Muxxy works on them in place of this one.");
  expect(within(attention).getByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(within(attention).getByRole("button", { name: "Split" })).toBeTruthy();
  const queued = screen.getByTestId("column-queued");
  expect(within(queued).getByTestId("issue-gap").textContent).toBe("Missing a testable outcome");
  expect(within(queued).queryByRole("button", { name: "Run anyway" })).toBeNull();
});

test("the card shows the model's doubt about the checks and paths an issue has, with its reason", () => {
  const doubted = issue(3, {
    size: "small",
    missing: [],
    doubts: [
      { part: "acceptance_checks", reason: "make test does not reach the parser." },
      { part: "paths", reason: "" },
    ],
  });
  renderIn(<GoalBoard issues={[doubted]} tasks={{}} spend={{}} />);

  const queued = screen.getByTestId("column-queued");
  const lines = within(queued).getByTestId("issue-doubts").children;
  expect([...lines].map((l) => l.textContent)).toEqual(["Its checks may not prove the fix: make test does not reach the parser", "Its paths may not cover the change"]);
  expect(within(queued).queryByTestId("issue-gap")).toBeNull();
  expect(doubtText({ part: "paths", reason: "it skips docs" })).toBe("Its paths may not cover the change: it skips docs");
});

test("Run anyway asks the planner to make the held issue a task", async () => {
  const asked = answering({ goal_id: "g-1", ref: LARGE.ref, run_anyway: true });
  const changed: number[] = [];
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={LARGE} onChanged={() => changed.push(1)} />);

  fireEvent.click(screen.getByRole("button", { name: "Run anyway" }));

  await waitFor(() => expect(changed).toEqual([1]));
  expect(asked[0].url).toContain("/v1/goals/g-1/issues/run-anyway");
  expect(asked[0]).toMatchObject({ method: "POST", body: { ref: LARGE.ref } });
});

const PART = (title: string, path: string) => ({
  title,
  body: `Do ${title}.\n\n## Outcome\n\n${title} show.\n\nPaths: ${path}\n\n## Acceptance checks\n\n- \`npm test\`\n\nSplit from #1\n`,
});

// The planner drafts the parts; the split creates them.
function splitting(drafted: { ok: boolean; drafts?: unknown[] }) {
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    if (url.endsWith("/split-drafts")) {
      return Promise.resolve(drafted.ok
        ? new Response(JSON.stringify({ ref: LARGE.ref, drafts: drafted.drafts }), { status: 200, headers: { "Content-Type": "application/json" } })
        : new Response(JSON.stringify({ detail: "the HTTP Gateway answered 503: busy. Try Split again" }), { status: 502, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(new Response(JSON.stringify({ goal_id: "g-1", ref: LARGE.ref, created: ["github:o/r#10", "github:o/r#11"] }), { status: 201, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}

test("Split opens the planner's complete drafts of each part, refuses a part that is not complete, and creates them as edited", async () => {
  const asked = splitting({ ok: true, drafts: [PART("Edit titles", "console/src/features/goals"), PART("Edit labels", "console/src/features/labels")] });
  const changed: number[] = [];
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={LARGE} onChanged={() => changed.push(1)} />);

  fireEvent.click(screen.getByRole("button", { name: "Split" }));

  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(LABEL)).toBeTruthy();
  await waitFor(() => expect((within(dialog).getByLabelText("Body of issue 2") as HTMLTextAreaElement).value).toContain("## Outcome"));
  const body = within(dialog).getByLabelText("Body of issue 2") as HTMLTextAreaElement;
  expect(body.value).toContain("Paths: console/src/features/labels");
  expect(body.value).toContain("- `npm test`");

  // A part with no acceptance check cannot be created, and says what it lacks.
  fireEvent.change(body, { target: { value: "Labels only.\n\nPaths: console/src/features/labels" } });
  expect(within(dialog).getByText("Needs an acceptance check under ## Acceptance checks")).toBeTruthy();
  expect((within(dialog).getByRole("button", { name: "Create 2 issues" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(body, { target: { value: PART("Edit labels", "console/src/features/labels").body } });
  fireEvent.change(within(dialog).getByLabelText("Issue 1"), { target: { value: "Edit the titles" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Create 2 issues" }));

  await waitFor(() => expect(changed).toEqual([1]));
  const split = asked.find((a) => a.url.endsWith("/issues/split"))!;
  expect(split.body.ref).toBe(LARGE.ref);
  expect(split.body.issues.map((i: { title: string }) => i.title)).toEqual(["Edit the titles", "Edit labels"]);
});

test("when the planner cannot draft the parts, Split says so and starts from an outline to fill in", async () => {
  splitting({ ok: false });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={LARGE} onChanged={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Split" }));
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByText(/The planner could not draft the parts: the HTTP Gateway answered 503/)).toBeTruthy();
  expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Edit titles");
  expect((within(dialog).getByLabelText("Body of issue 1") as HTMLTextAreaElement).value).toContain("## Outcome");
});

test("an issue split already offers neither action, and neither does a closed goal", () => {
  const split = { ...LARGE, held_reason: "split into #10, #11: close it once they cover it", split_into: ["github:o/r#10", "github:o/r#11"], was_split: true };
  const { unmount } = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={split} onChanged={() => {}} />);
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Split" })).toBeNull();
  unmount();
  // Recorded as split, whatever its reason says.
  const recorded = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, split_into: ["github:o/r#10"], was_split: true }} onChanged={() => {}} />);
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Split" })).toBeNull();
  recorded.unmount();
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={LARGE} readOnly onChanged={() => {}} />);
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
});

test("while Muxxy splits a held issue itself, its card hides Split and Run anyway and says so; a late split gives them back with why", () => {
  // Before: Muxxy is not splitting it (auto split off, or its tries used), so the buttons are the operator's.
  const before = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, muxxy_split: null }} onChanged={() => {}} />);
  expect(screen.getByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(screen.queryByTestId("muxxy-splitting")).toBeNull();
  before.unmount();
  // During: one line, no buttons.
  const during = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, muxxy_split: { splitting: true, says: "Muxxy is splitting this issue." } }} onChanged={() => {}} />);
  expect(screen.getByTestId("muxxy-splitting").textContent).toBe("Muxxy is splitting this issue.");
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Split" })).toBeNull();
  during.unmount();
  // Late: the buttons are back, with the planner's reason.
  const late = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, muxxy_split: { splitting: false, says: "Muxxy did not split this issue within 2 minutes, so it is up to you now." } }} onChanged={() => {}} />);
  expect(screen.getByTestId("muxxy-split-late").textContent).toBe("Muxxy did not split this issue within 2 minutes, so it is up to you now.");
  expect(screen.getByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Split" })).toBeTruthy();
  late.unmount();
  // After: split, so neither the line nor the buttons.
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, split_into: ["github:o/r#10"], was_split: true, muxxy_split: null }} onChanged={() => {}} />);
  expect(screen.queryByTestId("muxxy-splitting")).toBeNull();
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
});

test("Run anyway pressed as Muxxy takes the split says the planner's refusal and changes nothing", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ detail: `${LARGE.ref} is being split: run it anyway once the split ends` }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  const changed: number[] = [];
  // The planner serves each card's column (planner/board.py): Needs attention while the split is the owner's,
  // Queued while Muxxy splits it.
  const late = { ...LARGE, column: "attention" as const, muxxy_split: { splitting: false, says: "Muxxy did not split this issue within 2 minutes, so it is up to you now." } };
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={late} onChanged={() => changed.push(1)} />);

  fireEvent.click(screen.getByRole("button", { name: "Run anyway" }));

  expect(await screen.findByText(/is being split: run it anyway once the split ends/)).toBeTruthy();
  expect(changed).toEqual([]);
});

test("an open Split window keeps its edited drafts when a refresh says Muxxy is splitting, and says why Create cannot save them", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(url.endsWith("/split-drafts")
      ? new Response(JSON.stringify({ ref: LARGE.ref, drafts: [PART("Edit titles", "console/src/features/goals")] }), { status: 200, headers: { "Content-Type": "application/json" } })
      : new Response(JSON.stringify({ detail: `${LARGE.ref} was split already` }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  const changed: number[] = [];
  // The planner serves each card's column (planner/board.py): Needs attention while the split is the owner's,
  // Queued while Muxxy splits it.
  const late = { ...LARGE, column: "attention" as const, muxxy_split: { splitting: false, says: "Muxxy did not split this issue within 2 minutes, so it is up to you now." } };
  const card = (issue: IssueProgress) => (
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <HeldActions goalId="g-1" label={LABEL} issue={issue} onChanged={() => changed.push(1)} />
      </MemoryRouter>
    </MantineProvider>
  );
  const view = render(card(late));
  fireEvent.click(screen.getByRole("button", { name: "Split" }));
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Edit titles"));
  fireEvent.change(within(dialog).getByLabelText("Issue 1"), { target: { value: "My own title" } });

  // The page refreshes: Muxxy took another try. The card hides its buttons, and the window stays with the edit.
  view.rerender(card({ ...LARGE, muxxy_split: { splitting: true, says: "Muxxy is splitting this issue." } }));
  expect(screen.getByTestId("muxxy-splitting")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
  const still = screen.getByRole("dialog");
  expect((within(still).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("My own title");
  expect(within(still).getByTestId("muxxy-claiming").textContent).toBe(MUXXY_CLAIMING);

  // Muxxy's split went first: Create is refused, says so, and the drafts stay.
  fireEvent.click(within(still).getByRole("button", { name: "Create 1 issue" }));
  const failed = await within(still).findByTestId("split-failed");
  expect(failed.textContent).toContain(`${LARGE.ref} was split already. ${NOTHING_CHANGED}`);
  expect(failed.textContent).toContain(NOT_SAVED);
  expect((within(still).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("My own title");

  // Muxxy's split lands: the issue is split, and the window still waits for the operator to close it.
  view.rerender(card({ ...LARGE, split_into: ["github:o/r#10"], was_split: true, muxxy_split: null }));
  expect((within(screen.getByRole("dialog")).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("My own title");
  expect(changed).toEqual([]);
});

test("on the Board, an open Split window keeps its edited drafts when Muxxy's new try moves the card from Needs attention to Queued", async () => {
  vi.stubGlobal("fetch", (url: string) =>
    Promise.resolve(url.endsWith("/split-drafts")
      ? new Response(JSON.stringify({ ref: LARGE.ref, drafts: [PART("Edit titles", "console/src/features/goals")] }), { status: 200, headers: { "Content-Type": "application/json" } })
      : new Response(JSON.stringify({ detail: "not here" }), { status: 404, headers: { "Content-Type": "application/json" } })),
  );
  // The planner serves each card's column (planner/board.py): Needs attention while the split is the owner's,
  // Queued while Muxxy splits it.
  const late = { ...LARGE, column: "attention" as const, muxxy_split: { splitting: false, says: "Muxxy did not split this issue within 2 minutes, so it is up to you now." } };
  const board = (issue: IssueProgress, needs: ServerNeed[]) => (
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <GoalBoard issues={[issue]} tasks={{}} spend={{}} needs={needs} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />
      </MemoryRouter>
    </MantineProvider>
  );
  const view = render(board(late, [HELD]));
  const attention = screen.getByTestId("column-attention");
  fireEvent.click(within(attention).getAllByRole("button", { name: "Split" })[0]);
  const dialog = await screen.findByRole("dialog");
  await waitFor(() => expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Edit titles"));
  fireEvent.change(within(dialog).getByLabelText("Issue 1"), { target: { value: "My own title" } });

  // Muxxy takes another try: the need goes, and the card moves to Queued with no buttons.
  view.rerender(board({ ...LARGE, column: "queued", muxxy_split: { splitting: true, says: "Muxxy is splitting this issue." } }, []));
  expect(screen.queryByTestId("column-attention")?.querySelector("[data-testid=issue-card]") ?? null).toBeNull();
  const queued = screen.getByTestId("column-queued");
  expect(within(queued).getByTestId("muxxy-splitting")).toBeTruthy();
  expect(within(queued).queryByRole("button", { name: "Split" })).toBeNull();
  const still = screen.getByRole("dialog");
  expect((within(still).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("My own title");
  expect(within(still).getByTestId("muxxy-claiming").textContent).toBe(MUXXY_CLAIMING);

  // Closing it is the operator's choice.
  fireEvent.click(within(still).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

// The Split window over drafts the planner wrote, with Create answered as the test says.
async function createSplit(answer: () => Promise<Response>) {
  let draft: () => void = () => undefined;
  const drafted = new Promise<void>((done) => (draft = done));
  vi.stubGlobal("fetch", (url: string) =>
    url.endsWith("/split-drafts")
      ? drafted.then(() => new Response(JSON.stringify({ ref: LARGE.ref, drafts: [PART("Edit titles", "console/src/features/goals")] }), { status: 200, headers: { "Content-Type": "application/json" } }))
      : answer(),
  );
  const changed: number[] = [];
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, split: ["Edit titles"] }} onChanged={() => changed.push(1)} />);
  fireEvent.click(screen.getByRole("button", { name: "Split" }));
  const dialog = await screen.findByRole("dialog");
  // Create waits for the planner's drafts: it is never ready before them, though the outline it starts from is.
  expect(within(dialog).getByText("AI is drafting each part")).toBeTruthy();
  expect((within(dialog).getByRole("button", { name: "Create 1 issue" }) as HTMLButtonElement).disabled).toBe(true);
  draft();
  await waitFor(() => expect(within(dialog).queryByText("AI is drafting each part")).toBeNull());
  const create = within(dialog).getByRole("button", { name: "Create 1 issue" });
  await waitFor(() => expect((create as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(create);
  return { dialog, changed };
}

test("a refused split says nothing changed and keeps the drafts", async () => {
  const { dialog, changed } = await createSplit(() =>
    Promise.resolve(new Response(JSON.stringify({ detail: "the goal is met: reopen it to split its issues" }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  const failed = await within(dialog).findByTestId("split-failed");
  expect(failed.textContent).toContain(`the goal is met: reopen it to split its issues. ${NOTHING_CHANGED}`);
  expect(failed.textContent).toContain(NOT_SAVED);
  expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Edit titles");
  expect(changed).toEqual([]);
});

test("a split that gets no answer says Muxxy may have made it, with what went wrong under Details", async () => {
  const { dialog, changed } = await createSplit(() => Promise.reject(new TypeError("Failed to fetch")));
  const failed = await within(dialog).findByTestId("split-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain(NOTHING_CHANGED);
  expect(within(failed).getByTestId("said-details").textContent).toContain("Failed to fetch");
  expect(changed).toEqual([]);
});

test("Run anyway refused says nothing changed beside the button", async () => {
  vi.stubGlobal("fetch", () =>
    Promise.resolve(new Response(JSON.stringify({ detail: "the goal is met" }), { status: 409, headers: { "Content-Type": "application/json" } })),
  );
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={LARGE} onChanged={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Run anyway" }));
  expect((await screen.findByTestId("action-failed")).textContent).toBe(`the goal is met. ${NOTHING_CHANGED}`);
});

test("an issue with no suggested split starts from one draft of itself", () => {
  const drafts = splitDrafts({ ...LARGE, split: [], paths: [], checks_named: [] });
  expect(drafts).toEqual([{ title: "Edit everything", body: "What to change.\n\n## Outcome\n\nWhat a reviewer sees when it is done.\n\nPaths: \n\n## Acceptance checks\n\n- " }]);
});

test("the strict switch saves strict_issues", async () => {
  const saved: unknown[] = [];
  const goal = { id: "g-1", status: "active", strict_issues: false } as Goal & { strict_issues: boolean };
  renderIn(<StrictIssuesEdit goal={goal} readOnly={false} save={async (f) => saved.push(f)} />);

  fireEvent.click(screen.getByRole("switch"));

  await waitFor(() => expect(saved).toEqual([{ strict_issues: true }]));
});

test("a held issue's card draws each button once, though its need and its own actions both lift the hold", async () => {
  // The goal's issues as the need's button reads them: were it drawn, it would add a second Split and Run anyway.
  answering({ issues: [LARGE] });
  renderIn(<GoalBoard issues={[LARGE]} tasks={{}} spend={{}} needs={[HELD]} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />);

  const card = within(screen.getByTestId("column-attention")).getByTestId("issue-card");
  await new Promise((done) => setTimeout(done, 20));
  for (const name of ["Run anyway", "Split"]) expect(within(card).getAllByRole("button", { name })).toHaveLength(1);
});

// An issue whose task ran out of turns after Muxxy used its own split tries: it has a task and no hold, and the
// planner serves Split for its card (actions.OUTGROWN_BUTTONS). Its need is about the task.
const OUTGROWN = issue(6, {
  title: "Rework the goal page",
  task_status: "failed",
  held_reason: null,
  held_buttons: ["split"],
  paths: ["console/src/features/goals"],
  checks_named: ["npm test"],
  column: "attention",
  says: "Needs you: Edit the issue",
  need_key: "k6",
});
const OUTGROWN_NEED: ServerNeed = { key: "k6", what: "The task ran out of turns.", ref: OUTGROWN.ref, task_id: "t-6", action: "open_task", asks: "Edit the issue", title: "", since: "", goal_id: "g-1", goal: "", label: "" };

// The goal's issues, the failed task and the split drafts, as the services answer them.
function outgrown(issues: IssueProgress[]) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push(`${init?.method ?? "GET"} ${url}`);
    const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    if (url.endsWith("/split-drafts")) return answer({ ref: OUTGROWN.ref, drafts: [PART("Rework the board", "console/src/features/goals")] });
    if (url === "/v1/goals/g-1/issues") return answer({ goal_id: "g-1", goal_status: "active", issues });
    if (url === "/v1/tasks/t-6") return answer({ id: "t-6", status: "failed", max_usd: "5.00" });
    return answer({});
  });
  return asked;
}

test("a failed task too large for one run shows Split once on its card, beside its task's button, and Split opens the split window", async () => {
  const asked = outgrown([OUTGROWN]);
  renderIn(<GoalBoard issues={[OUTGROWN]} tasks={{}} spend={{}} needs={[OUTGROWN_NEED]} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />);

  const card = within(screen.getByTestId("column-attention")).getByTestId("issue-card");
  expect(await within(card).findByRole("link", { name: "Open the task" })).toBeTruthy();
  await new Promise((done) => setTimeout(done, 20));
  expect(within(card).getAllByRole("button", { name: "Split" })).toHaveLength(1);
  expect(within(card).queryByRole("button", { name: "Run anyway" })).toBeNull();

  fireEvent.click(within(card).getByRole("button", { name: "Split" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText("Split o/r#6")).toBeTruthy();
  await waitFor(() => expect((within(dialog).getByLabelText("Issue 1") as HTMLInputElement).value).toBe("Rework the board"));
  expect(asked).toContain("POST /v1/goals/g-1/issues/split-drafts");
});

test("an issue the planner serves no buttons for shows none, with or without a task", async () => {
  const none = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...OUTGROWN, held_buttons: [] }} onChanged={() => {}} />);
  expect(none.container.querySelector("button")).toBeNull();
  none.unmount();
  // A held issue whose hold no button lifts.
  const held = renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, held_buttons: [] }} onChanged={() => {}} />);
  expect(held.container.querySelector("button")).toBeNull();
  held.unmount();
  // A failed task whose issue the planner serves nothing for: its card has only its task's button.
  outgrown([{ ...OUTGROWN, held_buttons: [] }]);
  renderIn(<GoalBoard issues={[{ ...OUTGROWN, held_buttons: [] }]} tasks={{}} spend={{}} needs={[OUTGROWN_NEED]} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />);
  const card = within(screen.getByTestId("column-attention")).getByTestId("issue-card");
  expect(await within(card).findByRole("link", { name: "Open the task" })).toBeTruthy();
  await new Promise((done) => setTimeout(done, 20));
  expect(within(card).queryByRole("button", { name: "Split" })).toBeNull();
});

test("an issue held for the workflow permission offers no Split and no Run anyway, and says its hold once with the reason one click away", async () => {
  const reason = "it changes .github/workflows/ci.yml, and Muxxy may not change a workflow file: dave@example.com's GitHub connection was made without that permission";
  const text = "This issue changes a workflow file, and Muxxy may not change one in its repo. It starts once Muxxy has the GitHub permission to change workflow files.";
  const access = issue(4, {
    task_id: null,
    task_status: null,
    title: "Tidy CI",
    held_reason: reason,
    held_kind: "access",
    lifted_by: "grant_github",
    held_buttons: [],
    held_said: { text, raw: reason, kind: "held_access", wordings: { "casual.low": text }, refs: [] },
    column: "queued",
  });
  renderIn(<GoalBoard issues={[access]} tasks={{}} spend={{}} needs={[]} actions={(i) => <HeldActions goalId="g-1" label={LABEL} issue={i} onChanged={() => {}} />} />);

  const card = within(screen.getByTestId("column-queued")).getByTestId("issue-card");
  expect(within(card).queryByRole("button", { name: "Split" })).toBeNull();
  expect(within(card).queryByRole("button", { name: "Run anyway" })).toBeNull();
  const held = within(card).getByTestId("held-reason");
  expect(held.textContent).toContain(text);
  // The owner's email and the file list are only in the fold, which opens from the button after the sentence.
  expect(held.textContent).not.toContain("@");
  fireEvent.click(within(held).getByRole("button", { name: "See the text as written" }));
  expect((await screen.findByTestId("said-details")).textContent).toContain("dave@example.com");
});

test("each hold draws only the buttons the planner lists for it", () => {
  const copy = issue(5, { task_id: null, task_status: null, held_reason: "it is the same work as #3", held_kind: "copy", lifted_by: "remove_or_run", held_buttons: ["remove_issue", "run_anyway"] });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={copy} onChanged={() => {}} />);

  expect(screen.getByRole("button", { name: "Run anyway" })).toBeTruthy();
  expect(screen.getByRole("button", { name: /Remove .* from the goal/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Split" })).toBeNull();
});

// A goal took an issue whose code was in a repo it did not have. Its card offered Done, which closes the issue as
// done with nothing built. It is held for its repo, and its first button is the goal's Repos field.
test("an issue held for its repo offers the goal's Repos field first, and no Done", () => {
  const elsewhere = issue(6, {
    task_id: null,
    task_status: null,
    held_reason: "a plan found its code is not in the goal's repos (o/r). The code is in o/other.",
    held_kind: "no_repo",
    lifted_by: "choose_repo",
    held_buttons: ["goal_repos", "remove_issue", "open_issue"],
  });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={elsewhere} onChanged={() => {}} />);

  // It opens the Change goal page at its repos step, where the need for a goal with no repos opens too.
  expect(screen.getByRole("link", { name: "Change the goal's repos" }).getAttribute("href")).toBe("/goals/g-1/change?step=2");
  expect(screen.getByRole("button", { name: /Remove .* from the goal/ })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
});

test("the run button says the label the planner names for the hold", () => {
  answering({ goal_id: "g-1", ref: LARGE.ref, run_anyway: true });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={{ ...LARGE, run_label: "Run as one task" }} onChanged={() => {}} />);
  expect(screen.getByRole("button", { name: "Run as one task" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Run anyway" })).toBeNull();
});

// The plan left the issue for a person. Done closes it as done in its tracker, so it asks first, and Plan again
// frees the issue and plans the goal again.
const PERSON = issue(7, {
  task_id: null,
  task_status: null,
  held_reason: "Needs a person: grant the GitHub App the permission.",
  held_kind: "person",
  lifted_by: "do_step",
  held_buttons: ["open_fix", "step_done", "plan_again_issue", "open_issue"],
});

test("a person-held card offers Plan again, and Done asks before it closes the issue", async () => {
  const asked = answering({ ref: PERSON.ref, closed: true });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={PERSON} onChanged={() => {}} />);

  expect(screen.getByRole("button", { name: "Plan again" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Done" }));

  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(/closes the issue as done in its tracker/)).toBeTruthy();
  expect(asked).toHaveLength(0);
  fireEvent.click(within(dialog).getByRole("button", { name: "Close as done" }));
  await waitFor(() => expect(asked.map((a) => `${a.method} ${a.url}`)).toEqual(["POST /v1/goals/g-1/issues/github%3Ao/r%237/close"]));
});

test("Plan again on a person-held card sends the issue to its plan-again route", async () => {
  const asked = answering({ ref: PERSON.ref, lifted: true });
  renderIn(<HeldActions goalId="g-1" label={LABEL} issue={PERSON} onChanged={() => {}} />);

  fireEvent.click(screen.getByRole("button", { name: "Plan again" }));

  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0].method).toBe("POST");
  expect(asked[0].url).toMatch(/^\/v1\/goals\/g-1\/issues\/.+\/plan-again$/);
});
