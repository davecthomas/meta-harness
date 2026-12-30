import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { Goal, GoalPlan as Plan, PlanAsk, PlanQuestion } from "../../api";
import { readNow } from "../../data";
import { theme } from "../../theme";
import { saysOnce } from "../../saysOnce";
import { sentences } from "../../said";
import { holdSends, isBusy, pressRefused } from "../../pressTest";
import { planApi } from "./api";
import { AfterItShips, DecisionBar, Glance, History, LaterWork, ReviewPart, WaitsOutside, WhatChanged } from "./PlanPage";
import { Questions, questionsOf } from "./questions";
import { SHOWN_BEFORE_COUNTING } from "./ReviewFindings";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// A gap the planner wrote, as the service serves it: `buttons` are its answers.
const asks = (gap: string, buttons: PlanQuestion["buttons"] = [{ action: "settle_gap", label: "Fine as planned" }, { action: "write_answer", label: "Change it" }], note = ""): PlanQuestion =>
  ({ key: `gap:${gap}`, kind: "gap", says: gap, gap, links: [], buttons, send: "Send to the planner (up to $4)", note });

const shown = (ui: React.ReactNode) => render(<MantineProvider theme={theme}><MemoryRouter>{ui}</MemoryRouter></MantineProvider>);

const READY: PlanAsk = {
  state: "ready",
  says: "44 tasks in 1 repo. Running them may spend up to $62 of your $100 budget.",
  buttons: [{ action: "approve_plan", label: "Approve and start" }, { action: "replan", label: "Plan again (up to $4)" }],
  planning: true,
};

test("the decision bar says what is asked and offers its buttons, the recommended one first", () => {
  const acted: string[] = [];
  shown(<DecisionBar decision={READY} onAct={(action) => acted.push(action)} />);

  const bar = screen.getByTestId("plan-decision");
  expect(within(bar).getByTestId("plan-decision-says").textContent).toBe(READY.says);
  const buttons = within(bar).getAllByRole("button").map((b) => b.textContent);
  expect(buttons).toEqual(["Approve and start", "Plan again (up to $4)"]);
  fireEvent.click(within(bar).getByRole("button", { name: "Approve and start" }));
  expect(acted).toEqual(["approve_plan"]);
});

// Reduce decision drag: before its first button an ask is two sentences and 280 characters at most, and no list.
test("no ask is more than two sentences and 280 characters, or a list, before its first button", () => {
  const asks: PlanAsk[] = [
    READY,
    { state: "fix_waiting", says: "The planner drafted a fix for 2 gaps in this plan.", buttons: [{ action: "accept_fix", label: "Accept the fix" }, { action: "dismiss_fix", label: "Keep the plan as it is" }] },
    { state: "incomplete", says: "Planning stopped at its turns limit with 44 tasks drafted.", buttons: [{ action: "replan", label: "Carry on planning (up to $4)" }] },
    { state: "cannot_approve", says: "This plan can't be approved yet: it has 3 problems. \"Build the API\" is too big for one pull request.", buttons: [{ action: "replan", label: "Plan again (up to $4)" }] },
  ];
  for (const ask of asks) {
    const { container, unmount } = shown(<DecisionBar decision={ask} onAct={() => undefined} />);
    const first = container.querySelector("button")!;
    const bar = screen.getByTestId("plan-decision");
    // Everything in the bar that comes before its first button, as the reader meets it.
    const walker = document.createTreeWalker(bar, NodeFilter.SHOW_TEXT);
    let before = "";
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (first.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_PRECEDING) before += node.textContent;
    }
    expect(before.length, ask.state).toBeLessThanOrEqual(280);
    expect(sentences(before).length, ask.state).toBeLessThanOrEqual(2);
    expect(bar.querySelectorAll("li").length, ask.state).toBe(0);
    unmount();
  }
});

test("the review button is the one the plan's decision serves, with its label as given, and none when it serves none", () => {
  const goal = { id: "g-1", status: "planning", moves: ["cancel", "change", "follow_up"] } as unknown as Goal;
  const offered = (review_button: PlanAsk["review_button"]) =>
    ({ goal_id: "g-1", status: "planning", plan: { version: 2 }, decision: { ...READY, review_button } }) as unknown as Plan;
  const { unmount } = shown(<ReviewPart plan={offered({ action: "review_plan", label: "Review this plan (up to $4)" })} goal={goal} onChanged={() => undefined} />);
  expect(screen.getByRole("button", { name: "Review this plan (up to $4)" })).toBeTruthy();
  unmount();
  // At YOLO, while Muxxy reviews the plan itself, the decision serves no button: none is drawn.
  shown(<ReviewPart plan={offered(null)} goal={goal} onChanged={() => undefined} />);
  expect(screen.queryByRole("button", { name: /Review/ })).toBeNull();
});

test("a plan that is being written asks nothing", () => {
  shown(<DecisionBar decision={{ state: "improving", says: "The planner is revising the plan. It has 12 tasks so far.", buttons: [] }} onAct={() => undefined} />);
  expect(within(screen.getByTestId("plan-decision")).queryAllByRole("button")).toHaveLength(0);
});

test("past planning the figures say nothing of what can start", () => {
  shown(<Glance glance={{ tasks: 22, repos: ["davecthomas/meta-harness"], may_spend_usd: "520.00", budget_usd: null, can_start: null, open_questions: 0, unsized: 0 }} />);
  expect(screen.getByTestId("plan-glance").textContent).toBe("22 tasks in meta-harness · may spend up to $520");
});

test("the plan's figures are one line, with what it may spend said as an upper bound", () => {
  shown(<Glance glance={{ tasks: 44, repos: ["davecthomas/meta-harness"], may_spend_usd: "62.00", budget_usd: "100.00", can_start: 3, open_questions: 2, unsized: 1 }} />);
  expect(screen.getByTestId("plan-glance").textContent).toBe("44 tasks (1 with no size yet) in meta-harness · may spend up to $62 of your $100 budget · 3 can start right away");
});

const PLAN = {
  goal_id: "g-1", status: "planning", planning_task_id: null, approved_at: null, label: "l",
  plan: { version: 2 },
  applied_fix: { from_version: 1, fixes: [{ gap: "The api and the store edit one file.", change: "Run api after store." }], changes: ["1 task reordered", "38 tasks reworded"] },
  changes: {
    from_version: 1,
    lines: ["1 task reordered", "38 tasks reworded"],
    diff: { added: [], removed: [], reordered: [{ id: "api", title: "Build api" }], changed: [], reworded: Array.from({ length: 38 }, (_, i) => ({ id: `t${i}`, title: `Task ${i}` })) },
  },
} as unknown as Plan;

// A goal is built a few tasks at a time: the plan says what Muxxy plans once these tasks have ended.
test("the work a plan leaves for later is listed under its heading, and a plan that leaves none shows nothing", () => {
  const { unmount } = shown(<LaterWork lines={["The export API", "The console page"]} />);

  const part = screen.getByTestId("plan-later-work");
  expect(within(part).getByText("Planned after these tasks")).toBeTruthy();
  expect(part.textContent).toContain("The export API");
  expect(part.textContent).toContain("The console page");
  unmount();

  shown(<LaterWork lines={[]} />);
  expect(screen.queryByTestId("plan-later-work")).toBeNull();
});

// A point for after the release asks nothing, so it is no question and has no button.
test("the plan's notes are listed under After it ships with no buttons, and a plan with none shows nothing", () => {
  const { unmount } = shown(<AfterItShips notes={["Check the Table view in Chrome.", "Tell support about the new column."]} />);
  const part = screen.getByTestId("plan-notes");
  expect(within(part).getByText("After it ships")).toBeTruthy();
  expect(part.textContent).toContain("Check the Table view in Chrome.");
  expect(part.textContent).toContain("Tell support about the new column.");
  expect(within(part).queryAllByRole("button")).toHaveLength(0);
  unmount();
  shown(<AfterItShips notes={[]} />);
  expect(screen.queryByTestId("plan-notes")).toBeNull();
});

test("an issue another goal has is named as a wait, with a link to it and no buttons", () => {
  shown(<WaitsOutside waits={[{ ref: "github:o/r#12", says: 'Build the page waits for #12, which is in the goal "Reports".', links: [{ ref: "github:o/r#12", name: "#12" }] }]} />);
  const part = screen.getByTestId("plan-waits");
  expect(part.textContent).toContain('which is in the goal "Reports".');
  expect(within(part).getByRole("link").getAttribute("href")).toBe("https://github.com/o/r/issues/12");
  expect(within(part).queryAllByRole("button")).toHaveLength(0);
});

test("what changed leads with why, then counts each kind, and lists a kind's tasks only when its count is opened", () => {
  shown(<WhatChanged plan={PLAN} undoes />);

  const part = screen.getByTestId("plan-what-changed");
  expect(part.textContent).toContain("What changed since version 1");
  expect(within(part).getByTestId("planner-fix-reason").textContent).toBe("Run api after store. The api and the store edit one file.");
  expect(within(part).getByTestId("plan-change-counts").textContent).toBe("1 reordered38 reworded");
  // No task is named until a count is opened: thirty-eight reworded tasks are a number, not a paragraph.
  expect(within(part).queryByText("Task 7")).toBeNull();
  fireEvent.click(within(part).getByTestId("plan-change-reworded"));
  expect(within(part).getByTestId("plan-change-list").querySelectorAll("li")).toHaveLength(38);
  expect(within(part).getByRole("button", { name: "Undo the fix" })).toBeTruthy();
});

test("a plan with tasks not sized yet names no figure it would have to guess", () => {
  shown(<Glance glance={{ tasks: 60, repos: ["davecthomas/meta-harness"], may_spend_usd: null, budget_usd: "100.00", can_start: 8, open_questions: 3, unsized: 60 }} />);
  expect(screen.getByTestId("plan-glance").textContent).toBe("60 tasks (60 with no size yet) in meta-harness · the spend limit shows once every task has a size; your budget is $100 · 8 can start right away");
});

test("a fix that waits is shown by what accepting it would change, apart from older changes", () => {
  const waiting = { ...PLAN, applied_fix: null, suggestion: { for_version: 3, fixes: [{ gap: "Gap.", change: "Fix." }], changes: ["2 tasks added"], diff: { added: [{ id: "a", title: "Task a" }, { id: "b", title: "Task b" }] } } } as unknown as Plan;
  shown(<WhatChanged plan={waiting} undoes />);
  const part = screen.getByTestId("plan-what-changed");
  expect(part.textContent).toContain("What the fix would change");
  expect(part.textContent).toContain("The planner's fix would solve");
  expect(within(part).getByTestId("plan-change-counts").textContent).toBe("2 added");
  expect(within(part).queryByRole("button", { name: "Undo the fix" })).toBeNull();
});

test("a plan that changed nothing shows no such part", () => {
  shown(<WhatChanged plan={{ ...PLAN, applied_fix: null, changes: null } as unknown as Plan} undoes />);
  expect(screen.queryByTestId("plan-what-changed")).toBeNull();
});

test("open questions show a few and count the rest", () => {
  const gaps = Array.from({ length: 8 }, (_, i) => `Question ${i + 1}?`);
  shown(<Questions questions={gaps.map((gap) => asks(gap))} />);
  const part = screen.getByTestId("plan-questions");
  expect(part.textContent).toContain("Read these before you decide");
  expect(within(part).queryByText(`Question ${SHOWN_BEFORE_COUNTING + 1}?`)).toBeNull();
  fireEvent.click(within(part).getByRole("button", { name: "Show the other 3" }));
  expect(within(part).getByText("Question 8?")).toBeTruthy();
});

test("the history lists the plan's versions, newest first, and is left out for a single one", () => {
  const v = (version: number, source: string, by: string, tasks: number) => ({ version, source, created_by: by, created_at: "2026-11-25T10:00:00Z", note: null, stopped_at: version === 1 ? "turns" : null, tasks, problems: 0 });
  const { unmount } = shown(<History versions={[v(1, "planned", "planner", 44), v(2, "edited", "dave", 45), { ...v(3, "edited", "dave", 46), created_by_app: "Claude" }]} />);
  const items = screen.getByTestId("plan-history").textContent ?? "";
  expect(items.indexOf("Version 2")).toBeLessThan(items.indexOf("Version 1"));
  expect(items).toContain("Edited by dave · 45 tasks");
  expect(items).toContain("Edited by dave, using Claude · 46 tasks");
  expect(items).toContain("stopped at its turns limit");
  unmount();
  shown(<History versions={[v(1, "planned", "planner", 44)]} />);
  expect(screen.queryByTestId("plan-history")).toBeNull();
});

const GOAL = { id: "g-1", status: "planning", adversarial_review: true, moves: ["cancel", "change", "follow_up"] } as unknown as import("../../api").Goal;
const finding = (id: string, more: Partial<import("../../api").Finding> = {}) => ({ id, kind: "order", severity: "blocking", says: `Problem ${id}.`, change: `Change ${id}.`, tasks: ["api"], status: "open", ...more }) as import("../../api").Finding;
// A reviewed plan as the planner serves it: its review says what it found and groups the findings
// (planner/review_run.py current), and its decision offers the review's own button when the review of this version
// did not finish (planner/actions.py plan_decision).
const reviewed = (findings: import("../../api").Finding[], more: { state?: string; [key: string]: unknown } = {}) => ({
  ...PLAN,
  review_usd: "4.00",
  decision: {
    ...READY,
    review_button: more.state === "failed" || more.state === "canceled" ? { action: "review_plan", label: "Review again (up to $4)" } : null,
  },
  review: {
    model: "gpt-6-sol", rounds: 2, state: "done", version: 2, task_id: "t-r", summary: "", findings, says: "The review's line.",
    groups: {
      blocking: findings.filter((f) => f.status === "open" && f.severity === "blocking").map((f) => f.id),
      advice: findings.filter((f) => f.status === "open" && f.severity === "advice").map((f) => f.id),
      fixed: findings.filter((f) => f.status === "fixed" || f.status === "revised").map((f) => f.id),
      dismissed: findings.filter((f) => f.status === "dismissed").map((f) => f.id),
    },
    counts: { found: findings.length, fixed: findings.filter((f) => f.status === "fixed").length, open: findings.filter((f) => f.status === "open" && f.severity === "blocking").length, advice: 0, dismissed: 0 },
    ...more,
  },
}) as unknown as Plan;

test("the plan-review switch is busy from the press, and a refusal shows under it", async () => {
  shown(<ReviewPart plan={reviewed([])} goal={GOAL} onChanged={() => undefined} />);
  const toggle = screen.getByRole("switch", { name: "Review this goal's plans" });
  await pressRefused(toggle, { beside: screen.getByTestId("plan-review-setting") });
});

test.each([
  ["Not a problem", "Dismissing…", [finding("r2-1")], {}],
  ["Review again (up to $4)", "Asking for the review…", [], { state: "failed" }],
])("the review's %s is busy from the press, and a refusal shows beside it", async (name, doing, findings, more) => {
  shown(<ReviewPart plan={reviewed(findings, more)} goal={GOAL} onChanged={() => undefined} />);
  await pressRefused(screen.getByRole("button", { name }), { doing });
});

test("a review says what it found in one line, shows only what is open in full, and counts the rest", async () => {
  const posts: string[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method === "POST") posts.push(url);
    return Promise.resolve(new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  const { ReviewPart } = await import("./PlanPage");
  const findings = [finding("r1-1", { status: "fixed" }), finding("r1-2", { status: "fixed" }), finding("r2-1"), finding("r2-2", { severity: "advice" })];
  const says = "The plan review found 4 problems: 2 fixed, 1 open.";
  shown(<ReviewPart plan={reviewed(findings, { says })} goal={GOAL} onChanged={() => undefined} />);

  const part = screen.getByTestId("plan-review");
  expect(within(part).getByTestId("review-says").textContent).toBe(says);
  const cards = within(part).getAllByTestId("review-finding");
  expect(cards).toHaveLength(1);
  expect(cards[0].textContent).toContain("Problem r2-1.");
  expect(cards[0].textContent).toContain("To fix it: Change r2-1.");
  // What the planner fixed is a count until it is opened.
  expect(within(part).queryByText("Problem r1-1.")).toBeNull();
  fireEvent.click(within(part).getByTestId("review-fixed"));
  expect(within(part).getAllByTestId("review-finding")).toHaveLength(3);
  fireEvent.click(within(cards[0]).getByRole("button", { name: "Not a problem" }));
  await vi.waitFor(() => expect(posts).toContain("/v1/goals/g-1/plan/review/findings/r2-1/dismiss"));
});

test("a plan's finding opens in its plain lines and keeps the tasks it is about in sight", () => {
  const lines = { purpose: "The plan adds a page for exports.", problem: "Two tasks change the same page at once.", fix: "Run one after the other.", plain_ok: true };
  shown(<ReviewPart plan={reviewed([finding("r2-1", { ...lines, tasks: ["api", "page"] })])} goal={GOAL} onChanged={() => undefined} />);
  const card = within(screen.getByTestId("plan-review")).getByTestId("review-finding");
  expect(within(card).getAllByTestId("plain-line").map((line) => line.textContent)).toEqual([
    `What it is for: ${lines.purpose}`, `The problem: ${lines.problem}`, `Suggested fix: ${lines.fix}`,
  ]);
  const fold = within(card).getByText("More detail").closest("details") as HTMLDetailsElement;
  expect(fold.open).toBe(false);
  expect(fold.textContent).toContain("Problem r2-1.");
  for (const task of ["api", "page"]) expect(within(card).getByText(task).closest("details")).toBeNull();
});

test("more open findings than a person reads are grouped by kind, each with its count", async () => {
  const { ReviewPart } = await import("./PlanPage");
  const many = [...Array.from({ length: 4 }, (_, i) => finding(`o${i}`)), ...Array.from({ length: 3 }, (_, i) => finding(`c${i}`, { kind: "check" }))];
  shown(<ReviewPart plan={reviewed(many)} goal={GOAL} onChanged={() => undefined} />);

  const part = screen.getByTestId("plan-review");
  expect(within(part).queryAllByTestId("review-finding")).toHaveLength(0);
  expect(within(part).getByTestId("review-finding-kinds").textContent).toBe("Order: 4Checks: 3");
  fireEvent.click(within(part).getByText("Checks: 3"));
  expect(within(part).getAllByTestId("review-finding")).toHaveLength(3);
});

test("the review's line is the planner's, with what its fixes changed after it only once it ended", async () => {
  const { ReviewPart } = await import("./PlanPage");
  const changes = { from_version: 1, lines: [], diff: { reworded: [{ id: "a", title: "A" }] } };
  const line = (more: { state?: string }, plan: object = {}) => {
    const fixed = [finding("r1-1", { status: "fixed" })];
    const drawn = { ...reviewed(fixed, { says: "The planner's line.", counts: { found: 1, fixed: 1, open: 0, advice: 0 }, ...more }), ...plan } as unknown as Plan;
    const { unmount } = shown(<ReviewPart plan={drawn} goal={GOAL} onChanged={() => undefined} />);
    const text = screen.getByTestId("review-says").textContent;
    unmount();
    return text;
  };
  expect(line({})).toBe("The planner's line.");
  expect(line({}, { changes, suggestion: null, applied_fix: null })).toBe("The planner's line. The fix reworded 1 task.");
  expect(line({ state: "running" }, { changes, suggestion: null, applied_fix: null })).toBe("The planner's line.");
  const { unmount } = shown(<ReviewPart plan={{ ...reviewed([]), review: null } as unknown as Plan} goal={GOAL} onChanged={() => undefined} />);
  expect(screen.getByTestId("review-says").textContent).toBe("This plan has not been reviewed by a second model.");
  unmount();
});

test("what to weigh before approving is in the decision's own box, over its buttons", () => {
  shown(<DecisionBar decision={READY} onAct={() => undefined} questions={[asks("No task covers the export.")]} />);
  const bar = screen.getByTestId("plan-decision");
  const weigh = within(bar).getByTestId("plan-questions");
  const approve = within(bar).getAllByRole("button")[0];
  expect(weigh.textContent).toContain("No task covers the export.");
  // Read before the button is reached: it comes first in the box.
  expect(weigh.compareDocumentPosition(approve) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  // A box with a list in it is too tall to keep in view over the page, and its sentence takes no stretch.
  expect(bar.style.position).toBe("");
  expect((within(bar).getByTestId("plan-decision-says").closest(".mantine-Group-root") as HTMLElement).style.flex).toBe("");
});

test("a plan still being worked on shows nothing to weigh: there is nothing to press yet", () => {
  shown(<DecisionBar decision={{ state: "improving", says: "A second model is checking the plan for problems.", buttons: [] }} onAct={() => undefined} questions={[asks("No task covers the export.")]} />);
  expect(screen.queryByTestId("plan-questions")).toBeNull();
});

test("when the plan's changes are the review's own fixes, the review says them and nothing repeats it", async () => {
  const { changedByReview, reviewMadeTheChanges } = await import("./PlanPage");
  const review = { counts: { found: 1, fixed: 1, open: 0 } };
  const changes = { from_version: 1, lines: [], diff: { reworded: [{ id: "a", title: "A" }], added: [] } };
  const plan = { review, changes, suggestion: null, applied_fix: null } as never;
  expect(reviewMadeTheChanges(plan)).toBe(true);
  expect(changedByReview(plan)).toBe(" The fix reworded 1 task.");
  // A replan with no review, or a fix the planner applied itself, is not the review's: its own part says it.
  expect(reviewMadeTheChanges({ review: null, changes } as never)).toBe(false);
  expect(changedByReview({ review, changes, applied_fix: { from_version: 1, fixes: [], changes: [] } } as never)).toBe("");
});

test("a running review offers Approve now as a button like the others, and a ready or link-less decision does not", () => {
  const acted: string[] = [];
  const improving: PlanAsk = { state: "improving", says: "A second model is checking the plan for problems.", buttons: [], link: { action: "approve_plan", label: "Approve now" } };
  const first = shown(<DecisionBar decision={improving} onAct={(action) => acted.push(action)} />);
  fireEvent.click(screen.getByRole("button", { name: "Approve now" }));
  expect(acted).toEqual(["approve_plan"]);
  first.unmount();
  const second = shown(<DecisionBar decision={READY} onAct={() => undefined} />);
  expect(screen.queryByText("Approve now")).toBeNull();
  second.unmount();
  shown(<DecisionBar decision={{ ...improving, link: undefined }} onAct={() => undefined} />);
  expect(screen.queryByText("Approve now")).toBeNull();
});

test("a canceled review shows its state and the findings it recorded, and offers Review again", () => {
  const plan = reviewed([finding("r1-1")], { state: "canceled" });
  shown(<ReviewPart plan={plan} goal={GOAL} onChanged={() => undefined} />);
  const part = screen.getByTestId("plan-review");
  expect(within(part).getByTestId("plan-review-state").textContent).toBe("Canceled");
  expect(within(part).getByTestId("review-says").textContent).toBe("The review's line.");
  expect(within(part).getByText("Problem r1-1.")).toBeTruthy();
  expect(within(part).getByRole("button", { name: "Review again (up to $4)" })).toBeTruthy();
});

test("what the decision holds besides its sentence shows over the buttons even with nothing to weigh", () => {
  shown(<DecisionBar decision={READY} onAct={() => undefined} extra={<span data-testid="held">Add the 2 new tasks to Jira</span>} />);
  const bar = screen.getByTestId("plan-decision");
  const held = within(bar).getByTestId("held");
  expect(held.compareDocumentPosition(within(bar).getAllByRole("button")[0]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});

// The plan page with a fake service: the plan, the needs list, and every call it is sent.
const QUESTIONS = ["No task covers the export.", "The login flow is unclear."];
// more: the plan's other fields, such as its review.
function serve(initialGaps: string[], choices: Record<string, string[]> = {}, decision: PlanAsk = READY, more: Record<string, unknown> = {}) {
  let gaps = initialGaps;
  let need = "accept_fix";
  const posts: { url: string; body: unknown }[] = [];
  const plan = () => ({
    goal_id: "g-1", status: "planning", planning_task_id: null, approved_at: null, label: "x", planning_usd: "4.00",
    decision, glance: null,
    plan: { version: 3, drafts: [], gaps, gap_choices: choices, invalid: [], source: "planned", task_id: null, note: null, created: {}, created_by: "x", created_at: "2025-01-01T00:00:00Z" },
    ...more,
  });
  const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body ?? "{}"));
      posts.push({ url: path, body });
      if (path.endsWith("/plan/gaps/dismiss")) {
        gaps = gaps.filter((g) => g !== body.gap);
        need = "approve_plan";
      } else if (path.endsWith("/replan")) need = "approve_plan";
      return json(plan());
    }
    if (path.endsWith("/v1/needs")) return json({ needs: [{ key: "n1", action: need, asks: need, title: "G", since: "", goal_id: "g-1", goal: "G", label: "", what: "", task_id: null }] });
    if (path.endsWith("/v1/goals/g-1/plan")) return json(plan());
    if (/\/v1\/(tasks|goals)\b/.test(path)) return json({ items: [], total: 0 });
    return json({});
  });
  return posts;
}

async function openPlan(gaps: string[], choices: Record<string, string[]> = {}) {
  const posts = serve(gaps, choices);
  const { forgetNeeds, useGoalNeeds } = await import("../overview/needsYou");
  const { PlanBody } = await import("./PlanPage");
  forgetNeeds();
  const Needs = () => {
    const needs = useGoalNeeds();
    return <div data-testid="needs">{needs("g-1").map((n) => n.action).join(",")}</div>;
  };
  const goal = { id: "g-1", status: "planning", tracker: "none", moves: ["cancel", "change", "follow_up"] } as unknown as Goal;
  shown(<><PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} /><Needs /></>);
  await screen.findByTestId("plan-questions");
  return posts;
}

test("each open question is settled with one press, with no typing, and the others are kept", async () => {
  const posts = await openPlan(QUESTIONS);
  await waitFor(() => expect(screen.getByTestId("needs").textContent).toBe("accept_fix"));
  // The answer most often is yes: one button says so, and no answer field waits to be typed in.
  expect(screen.getAllByRole("button", { name: "Fine as planned" })).toHaveLength(2);
  expect(screen.getAllByRole("button", { name: "Change it" })).toHaveLength(2);
  expect(screen.queryByRole("textbox")).toBeNull();
  fireEvent.click(screen.getAllByRole("button", { name: "Fine as planned" })[0]);
  await waitFor(() => expect(screen.getAllByRole("button", { name: "Fine as planned" })).toHaveLength(1));
  expect(posts[0]).toEqual({ url: "/v1/goals/g-1/plan/gaps/dismiss", body: { version: 3, gap: QUESTIONS[0] } });
  expect(screen.getByTestId("plan-questions").textContent).not.toContain(QUESTIONS[0]);
  await waitFor(() => expect(screen.getByTestId("needs").textContent).toBe("approve_plan"));
});

test("All fine as planned settles every open question in one press", async () => {
  const posts = await openPlan(QUESTIONS);
  fireEvent.click(screen.getByRole("button", { name: "All fine as planned" }));
  await waitFor(() => expect(posts.map((p) => p.body)).toEqual([{ version: 3, gap: QUESTIONS[0] }, { version: 3, gap: QUESTIONS[1] }]));
  await waitFor(() => expect(screen.queryByTestId("plan-questions")).toBeNull());
});

test("the list goes once the last question is settled", async () => {
  await openPlan([QUESTIONS[0]]);
  fireEvent.click(screen.getByRole("button", { name: "Fine as planned" }));
  await waitFor(() => expect(screen.queryByTestId("plan-questions")).toBeNull());
});

test("Change it opens the answer field, and Send posts the note for the planner and reads the needs again", async () => {
  const posts = await openPlan([QUESTIONS[0]]);
  await waitFor(() => expect(screen.getByTestId("needs").textContent).toBe("accept_fix"));
  fireEvent.click(screen.getByRole("button", { name: "Change it" }));
  const send = screen.getByRole("button", { name: "Send to the planner (up to $4)" });
  expect((send as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByRole("textbox", { name: "What to change: " + QUESTIONS[0] }), { target: { value: "Yes, add it." } });
  expect((send as HTMLButtonElement).disabled).toBe(false);
  fireEvent.click(send);
  await waitFor(() => expect(posts.map((p) => p.url)).toEqual(["/v1/goals/g-1/replan"]));
  expect(posts[0].body).toEqual({ note: "About " + QUESTIONS[0] + ": Yes, add it." });
  await waitFor(() => expect(screen.getByTestId("needs").textContent).toBe("approve_plan"));
});

test("Cancel puts the two buttons back, and an answer typed on one question stays when another is settled", async () => {
  await openPlan(QUESTIONS);
  fireEvent.click(screen.getAllByRole("button", { name: "Change it" })[1]);
  fireEvent.change(screen.getByRole("textbox", { name: "What to change: " + QUESTIONS[1] }), { target: { value: "Email links only." } });
  fireEvent.click(screen.getByRole("button", { name: "Fine as planned" }));
  await waitFor(() => expect(screen.queryByText(QUESTIONS[0])).toBeNull());
  expect((screen.getByRole("textbox", { name: "What to change: " + QUESTIONS[1] }) as HTMLInputElement).value).toBe("Email links only.");
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.getByRole("button", { name: "Fine as planned" })).toBeTruthy();
});

test("a question the planner offered answers for is answered with one press: the first as planned, another plans again", async () => {
  const cap = "Scoring is capped at $1 a day.";
  const posts = await openPlan([cap, QUESTIONS[0]], { [cap]: ["$1 a day", "$5 a day", "No cap"] });

  const [offered, plain] = screen.getAllByTestId("question-answers");
  // Each answer is a button, the first marked as what the plan does now; and one more for what no button says.
  expect(within(offered).getAllByRole("button").map((b) => b.textContent)).toEqual(["$1 a day, as planned", "$5 a day", "No cap", "Something else"]);
  expect(screen.getByText("If you pick any answer but the first, the planner writes the plan again (up to $4).")).toBeTruthy();
  // A question with no answers offered keeps its two buttons.
  expect(within(plain).getAllByRole("button").map((b) => b.textContent)).toEqual(["Fine as planned", "Change it"]);

  fireEvent.click(within(offered).getByRole("button", { name: "$5 a day" }));
  await waitFor(() => expect(posts.map((p) => p.url)).toEqual(["/v1/goals/g-1/replan"]));
  expect(posts[0].body).toEqual({ note: "About " + cap + ": $5 a day" });
});

test("the first answer settles the question as planned, with no planning run", async () => {
  const cap = "Scoring is capped at $1 a day.";
  const posts = await openPlan([cap], { [cap]: ["$1 a day", "$5 a day"] });
  fireEvent.click(screen.getByRole("button", { name: "$1 a day, as planned" }));
  await waitFor(() => expect(screen.queryByTestId("plan-questions")).toBeNull());
  expect(posts).toEqual([{ url: "/v1/goals/g-1/plan/gaps/dismiss", body: { version: 3, gap: cap } }]);
});

// The service decides each question's buttons (planner/plan_questions.py) and the page draws what it is served.
const WAIT: PlanQuestion = {
  key: "wait:github:o/r#12",
  kind: "wait",
  says: "Build the page and #7 wait for #12, which is open and in no goal.",
  ref: "github:o/r#12",
  links: [{ ref: "github:o/r#7", name: "#7" }, { ref: "github:o/r#12", name: "#12" }],
  buttons: [{ action: "add_waited", label: "Add #12 to this goal" }, { action: "start_without", label: "Start without it" }],
};

async function openAsked(questions: PlanQuestion[], settleAll = "", more: Partial<Goal> = {}) {
  const posts = serve([], {}, { ...READY, questions, settle_all: settleAll });
  const { PlanBody } = await import("./PlanPage");
  const goal = { id: "g-1", status: "planning", tracker: "none", moves: ["cancel", "change", "follow_up"], ...more } as unknown as Goal;
  shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  await screen.findByTestId("plan-questions");
  return posts;
}

test.each([
  ["Add #12 to this goal", "/v1/goals/g-1/plan/waits/add"],
  ["Start without it", "/v1/goals/g-1/plan/waits/without"],
])("a question about an issue in no goal links the issues it names, and %s settles it with no planning run", async (label, url) => {
  const posts = await openAsked([WAIT]);
  const part = screen.getByTestId("plan-questions");
  expect(within(part).getAllByRole("link").map((a) => [a.textContent, a.getAttribute("href")])).toEqual([
    [expect.stringContaining("7"), "https://github.com/o/r/issues/7"],
    [expect.stringContaining("12"), "https://github.com/o/r/issues/12"],
  ]);
  expect(within(part).getAllByRole("button").map((b) => b.textContent)).toEqual(["Add #12 to this goal", "Start without it"]);
  fireEvent.click(within(part).getByRole("button", { name: label }));
  await waitFor(() => expect(posts).toEqual([{ url, body: { ref: "github:o/r#12" } }]));
});

test("a plan that cannot be approved is drawn with no way to say it is fine as planned", async () => {
  const gap = "Scoring is capped at $1 a day.";
  await openAsked([asks(gap, [{ action: "answer_gap", label: "$5 a day", answer: "$5 a day" }, { action: "write_answer", label: "Something else" }], "If you pick an answer, the planner writes the plan again (up to $4).")]);
  const part = screen.getByTestId("plan-questions");
  expect(within(part).getAllByRole("button").map((b) => b.textContent)).toEqual(["$5 a day", "Something else"]);
  expect(within(part).getByText("If you pick an answer, the planner writes the plan again (up to $4).")).toBeTruthy();
});

test("a reader who may not change the goal sees the question about an issue with no button", async () => {
  await openAsked([WAIT], "", { mine: false, moves: [] } as Partial<Goal>);
  expect(screen.getByTestId("plan-questions").textContent).toContain("which is open and in no goal.");
  expect(within(screen.getByTestId("plan-questions")).queryAllByRole("button")).toHaveLength(0);
});

// During a deploy the console may read a plan from a planner older than the served questions.
test("a planner that serves no questions has its plan's gaps drawn, and one that serves none asks nothing", () => {
  const plan = (decision: Partial<PlanAsk>) => ({ planning_usd: "4.00", decision: { ...READY, ...decision }, plan: { gaps: QUESTIONS, gap_choices: {} } }) as unknown as Plan;
  const old = questionsOf(plan({}));
  expect(old.questions.map((q) => [q.gap, q.buttons.map((b) => b.label)])).toEqual(QUESTIONS.map((gap) => [gap, ["Fine as planned", "Change it"]]));
  expect(old.settleAll).toBe("All fine as planned");
  expect(questionsOf(plan({ questions: [], settle_all: "" }))).toEqual({ questions: [], settleAll: "" });
});

// At YOLO Muxxy reviews, fixes and approves the plan itself: the page offered "Approve now" beside a review
// nobody had asked the owner about.
test("a yolo plan that holds nothing for its owner draws no decision box, and one that asks does", async () => {
  const { forgetNeeds } = await import("../overview/needsYou");
  const { PlanBody } = await import("./PlanPage");
  const goal = { id: "g-1", status: "planning", tracker: "none", autonomy: "yolo", moves: ["cancel", "change", "follow_up"] } as unknown as Goal;
  const waits: PlanAsk = { state: "improving", says: "A second model is checking the plan for problems.", buttons: [], planning: true, review_button: null, review_again: null };
  serve([], {}, { ...waits, quiet: true });
  forgetNeeds();
  const { unmount } = shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  await screen.findByTestId("plan-version-line");
  expect(screen.queryByTestId("plan-decision")).toBeNull();
  expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
  unmount();
  cleanup();

  serve([], {}, { state: "ready", says: "YOLO stopped at the budget: only you can raise it.", buttons: [{ action: "raise_budget", label: "Raise the budget" }], planning: true });
  forgetNeeds();
  shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  expect((await screen.findByTestId("plan-decision-says")).textContent).toContain("only you can raise it");
});

test("while a goal plans its next issues, what it planned earlier shows under the plan it is deciding", async () => {
  const { forgetNeeds } = await import("../overview/needsYou");
  const { PlanBody } = await import("./PlanPage");
  serve([]);
  const others = globalThis.fetch as unknown as (url: string, init?: RequestInit) => Promise<Response>;
  const issues = [{ ref: "jira:VL-7", decision: "keep", reason: "One fix.", depends_on: [], replaced_by: [], repo: "o/r", title: "Sort the goals table", version: 1 }];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url.endsWith("/plan/earlier") ? Promise.resolve(new Response(JSON.stringify({ goal_id: "g-1", issues }), { status: 200 })) : others(url, init),
  );
  forgetNeeds();
  shown(<PlanBody goal={GOAL} onApproved={() => undefined} onChanged={() => undefined} />);
  expect((await screen.findByTestId("planned-earlier")).textContent).toContain("Sort the goals table");
  await screen.findByTestId("plan-version-line");
});

// A goal canceled while it planned: its plan was never approved. The plan showed nothing under its decision, and
// the goal's Plan tab said the goal had no plan.
test("a plan nobody approved shows its tasks under the decision's sentence, with nothing to press", async () => {
  const { forgetNeeds } = await import("../overview/needsYou");
  const { PlanBody } = await import("./PlanPage");
  const says = "This plan was not approved: the goal was canceled.";
  const drafts = [
    { draft_id: "store", repo: "o/r", title: "Build the store", body: "", labels: [], depends_on: [] },
    { draft_id: "api", repo: "o/r", title: "Build the api", body: "", labels: [], depends_on: ["store"] },
  ];
  serve([], {}, { state: "not_approved", says, buttons: [], planning: false }, {
    status: "canceled",
    plan: { version: 8, drafts, gaps: [], gap_choices: {}, invalid: [], source: "planned", task_id: "t-plan", note: null, created: {}, created_by: "x", created_at: "2025-01-01T00:00:00Z" },
  });
  forgetNeeds();
  shown(<PlanBody goal={{ id: "g-1", status: "canceled", tracker: "github" } as unknown as Goal} onApproved={() => undefined} onChanged={() => undefined} />);
  const plan = await screen.findByTestId("approved-plan");
  expect(screen.getByTestId("plan-decision-says").textContent).toBe(says);
  expect(within(plan).getByTestId("draft-store").textContent).toContain("Build the store");
  expect(within(plan).getByTestId("draft-api").textContent).toContain("Build the api");
  // It names its version once and claims nothing approving would have done: nothing was approved.
  expect(within(plan).getByText(/^Plan version 8\./).textContent).not.toMatch(/approved|adds|issues in GitHub/);
  expect(screen.getByTestId("plan-body").textContent!.match(/not approved/gi)).toHaveLength(1);
  expect(within(screen.getByTestId("plan-decision")).queryAllByRole("button")).toHaveLength(0);
  expect(screen.queryByRole("button", { name: /Approve|Plan again/ })).toBeNull();
});

test("a decision box whose ask already says nothing needs you does not say it again", () => {
  const decision: PlanAsk = { state: "improving", says: "Nothing needs you while a second model checks the plan.", buttons: [], link: { action: "approve_plan", label: "Approve now" } };
  shown(<DecisionBar decision={decision} onAct={() => undefined} />);
  const bar = screen.getByTestId("plan-decision");
  saysOnce(bar, { facts: [/nothing (else )?needs you/i] });
  expect(within(bar).getByTestId("plan-decision-waits").textContent).toBe("Approve now skips the rest of the check.");
});

test("the decision boxes the page draws say each fact once", () => {
  for (const decision of [READY, { state: "improving", says: "The planner is revising the plan.", buttons: [] } as PlanAsk]) {
    const { container, unmount } = shown(<DecisionBar decision={decision} onAct={() => undefined} />);
    saysOnce(container);
    unmount();
  }
});

// The configuration is read again when it changes, when the tab comes back into view and when the stream of
// changes opens again. None of those undoes what the operator chose for this plan.
test("keeping the new tasks out of the tracker stays chosen when the configuration is read again", async () => {
  let limitsRead = 0;
  const plan = {
    goal_id: "g-1", status: "planning", planning_task_id: null, approved_at: null, label: "x", planning_usd: "4.00", decision: READY, glance: null,
    plan: { version: 3, drafts: [{ draft_id: "api", repo: "o/r", title: "Build api", body: "", labels: [], depends_on: [] }], gaps: [], gap_choices: {}, invalid: [], source: "planned", task_id: null, note: null, created: {}, created_by: "x", created_at: "2025-01-01T00:00:00Z" },
  };
  const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", (url: string) => {
    const path = String(url).split("?")[0];
    if (path.endsWith("/v1/limits")) {
      limitsRead += 1;
      return json({ max_parallel: null, max_sandboxes: null, track_new_tasks: true });
    }
    if (path.endsWith("/v1/goals/g-1/plan")) return json(plan);
    if (/\/v1\/(tasks|goals)\b/.test(path)) return json({ items: [], total: 0 });
    return json({});
  });
  const { PlanBody } = await import("./PlanPage");
  const goal = { id: "g-1", status: "planning", tracker: "github", moves: ["cancel", "change", "follow_up"] } as unknown as Goal;
  shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  const track = () => screen.getByTestId("approve-track") as HTMLInputElement;
  await screen.findByTestId("approve-track");
  await waitFor(() => expect(limitsRead).toBe(1));
  expect(track().checked).toBe(true);
  fireEvent.click(track());
  expect(track().checked).toBe(false);
  await act(() => readNow(planApi.limits()));
  expect(limitsRead).toBe(2);
  expect(track().checked).toBe(false);
});

// Each of the plan's controls, pressed on the part of the page that draws it, with its send held open
// (pressTest.ts): busy from the press, and a refusal beside it that says what to do next.

// The plan's body over the fake service, with the decision and the plan's other fields given.
async function drawPlan(gaps: string[], choices: Record<string, string[]> = {}, decision: PlanAsk = READY, more: Record<string, unknown> = {}) {
  const posts = serve(gaps, choices, decision, more);
  const { forgetNeeds } = await import("../overview/needsYou");
  const { PlanBody } = await import("./PlanPage");
  forgetNeeds();
  const goal = { id: "g-1", status: "planning", tracker: "none", moves: ["cancel", "change", "follow_up"] } as unknown as Goal;
  shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  await screen.findByTestId("plan-decision");
  return posts;
}

// A plan whose review left these findings open, with the decision's button that fixes them: the findings show in
// the decision's box.
const fixable = (ids: string[]): [PlanAsk, Record<string, unknown>] => [
  { ...READY, buttons: [{ action: "fix_findings", label: `Fix all ${ids.length}` }, ...READY.buttons], review_first: true },
  { review: { model: "m", rounds: 1, state: "done", version: 3, task_id: "t-r", summary: "", findings: ids.map((id) => finding(id)), groups: { blocking: ids, advice: [], fixed: [], dismissed: [] }, counts: { found: ids.length, fixed: 0, open: ids.length, advice: 0, dismissed: 0 } } },
];

test("Undo the fix is busy from the press, and a refusal shows beside it", async () => {
  shown(<WhatChanged plan={PLAN} undoes />);
  const { sent } = await pressRefused(screen.getByRole("button", { name: "Undo the fix" }), { doing: "Undoing…" });
  expect(sent).toEqual(["POST /v1/goals/g-1/plan/undo-fix"]);
});

test.each([
  ["Fine as planned", "Saving…", "POST /v1/goals/g-1/plan/gaps/dismiss"],
  ["All fine as planned", "Saving…", "POST /v1/goals/g-1/plan/gaps/dismiss"],
])("%s is busy from the press, and a refusal shows beside it", async (name, doing, send) => {
  await drawPlan(QUESTIONS);
  const { sent } = await pressRefused(screen.getAllByRole("button", { name })[0], { doing });
  expect(sent).toEqual([send]);
});

test("Send to the planner is busy from the press, and a refusal shows beside it", async () => {
  await drawPlan([QUESTIONS[0]]);
  fireEvent.click(screen.getByRole("button", { name: "Change it" }));
  fireEvent.change(screen.getByRole("textbox", { name: "What to change: " + QUESTIONS[0] }), { target: { value: "Yes, add it." } });
  const { sent } = await pressRefused(screen.getByRole("button", { name: "Send to the planner (up to $4)" }), { doing: "Sending…" });
  expect(sent).toEqual(["POST /v1/goals/g-1/replan"]);
});

test.each([
  ["$1 a day, as planned", "Saving…", "POST /v1/goals/g-1/plan/gaps/dismiss"],
  ["$5 a day", "Sending…", "POST /v1/goals/g-1/replan"],
])("the offered answer %s is busy from the press, and a refusal shows beside it", async (name, doing, send) => {
  const cap = "Scoring is capped at $1 a day.";
  await drawPlan([cap], { [cap]: ["$1 a day", "$5 a day"] });
  const { sent } = await pressRefused(screen.getByRole("button", { name }), { doing });
  expect(sent).toEqual([send]);
});

test.each([
  ["Accept the fix", "accept_fix", "Saving…", "POST /v1/goals/g-1/suggestion/accept"],
  ["Keep the plan as it is", "dismiss_fix", "Saving…", "POST /v1/goals/g-1/suggestion/dismiss"],
  ["Review this plan", "review_plan", "Asking for the review…", "POST /v1/goals/g-1/plan/review"],
  ["Fix it", "fix_findings", "Starting the fix…", "POST /v1/goals/g-1/plan/review/fix"],
] as const)("the decision's %s is busy from the press, and a refusal shows beside it", async (label, chosen, doing, send) => {
  await drawPlan([], {}, { state: "fix_waiting", says: "The planner drafted a fix for 2 gaps in this plan.", buttons: [{ action: chosen, label }], planning: true });
  const { sent } = await pressRefused(within(screen.getByTestId("plan-decision")).getByRole("button", { name: label }), { doing });
  expect(sent).toEqual([send]);
});

test("Review again in the decision's box is busy from the press, and a refusal shows beside it", async () => {
  await drawPlan([], {}, { ...READY, review_again: { says: "The plan review did not finish.", action: "review_plan", label: "Review again (up to $4)" } });
  const { sent } = await pressRefused(screen.getByRole("button", { name: "Review again (up to $4)" }), { doing: "Asking for the review…" });
  expect(sent).toEqual(["POST /v1/goals/g-1/plan/review"]);
});

test.each([
  ["Not a problem", (cards: HTMLElement[]) => within(cards[0]).getByRole("button", { name: "Not a problem" })],
  ["None of these is a problem", () => screen.getByRole("button", { name: "None of these is a problem" })],
])("%s on the decision's findings is busy from the press, and a refusal shows beside it", async (_name, control) => {
  await drawPlan([], {}, ...fixable(["r1", "r2"]));
  const cards = within(screen.getByTestId("decision-findings")).getAllByTestId("review-finding");
  const { sent } = await pressRefused(control(cards), { doing: "Dismissing…" });
  expect(sent).toEqual(["POST /v1/goals/g-1/plan/review/findings/r1/dismiss"]);
});

// One press for every open one: when the second of three fails, the failure says the first went through and what
// to press for the rest, and the third is never sent.
test.each([
  ["None of these is a problem", () => drawPlan([], {}, ...fixable(["r1", "r2", "r3"])), "/plan/review/findings/r1/dismiss"],
  ["All fine as planned", () => drawPlan(["Q1?", "Q2?", "Q3?"]), "/plan/gaps/dismiss"],
])("%s says how many went through when one of them fails", async (name, draw, first) => {
  await draw();
  const { sent } = await pressRefused(screen.getByRole("button", { name }), { pass: 1, next: `1 of 3 went through. Press ${name} again for the rest.` });
  expect(sent).toHaveLength(2);
  expect(sent[0]).toBe(`POST /v1/goals/g-1${first}`);
});

test("while one control's press runs, the plan's other controls wait, and only the one pressed says it is busy", async () => {
  await drawPlan(QUESTIONS);
  const held = holdSends();
  const [first, second] = screen.getAllByRole("button", { name: "Fine as planned" });
  fireEvent.click(first);
  expect(first.textContent).toBe("Saving…");
  expect(second.textContent).toBe("Fine as planned");
  expect(isBusy(second)).toBe(false);
  const decision = within(screen.getByTestId("plan-decision"));
  for (const other of [second, decision.getByRole("button", { name: "All fine as planned" }), decision.getByRole("button", { name: "Approve and start" })]) {
    expect((other as HTMLButtonElement).disabled, other.textContent ?? "").toBe(true);
  }
  held.refuse();
  expect(await screen.findAllByTestId("action-failed")).toHaveLength(1);
});

// A sysadmin reads another user's plan: the goal is served with no move the reader may make (planner/goal_moves.py),
// so the plan shows its decision's sentence and open questions with none of their buttons.
test("a plan whose goal is served with no move shows its decision and questions with no control", async () => {
  const review = reviewed([finding("r1-1"), finding("r1-2")]) as unknown as { review: unknown; review_usd: string };
  const draft = { draft_id: "api", repo: "o/r", title: "Build the export API", body: "Add it.", labels: [], depends_on: [] };
  const posts = serve(QUESTIONS, {}, READY, {
    review: review.review,
    review_usd: review.review_usd,
    plan: { version: 3, drafts: [draft], gaps: QUESTIONS, gap_choices: {}, invalid: [], source: "planned", task_id: null, note: null, created: {}, created_by: "x", created_at: "2025-01-01T00:00:00Z" },
  });
  const { PlanBody } = await import("./PlanPage");
  const goal = { id: "g-1", status: "planning", tracker: "none", adversarial_review: true, mine: false, moves: [] } as unknown as Goal;
  shown(<PlanBody goal={goal} onApproved={() => undefined} onChanged={() => undefined} />);
  expect((await screen.findByTestId("plan-questions")).textContent).toContain(QUESTIONS[0]);
  expect(screen.getAllByText(READY.says).length).toBeGreaterThan(0);
  for (const name of ["Approve and start", "Plan again (up to $4)", "Fine as planned", "Change it", "All fine as planned", "Add a task", "Not a problem", "None of these is a problem", "Fix it"]) {
    expect(screen.queryAllByRole("button", { name }), name).toHaveLength(0);
  }
  expect(screen.getAllByText("Build the export API").length).toBeGreaterThan(0);
  expect(screen.queryAllByRole("button", { name: /^Edit / })).toHaveLength(0);
  expect(screen.queryAllByRole("button", { name: /^Remove/ })).toHaveLength(0);
  expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
  expect(screen.queryByTestId("plan-review-setting")).toBeNull();
  expect(posts).toEqual([]);
});

test("a question that names two tickets shows two links that open in a new tab, and a button's words show none", () => {
  const question = asks("Does github:o/r#1 or o/r#2 come first?", [{ action: "settle_gap", label: "Do o/r#3 first" }, { action: "write_answer", label: "Change it" }]);
  shown(<Questions questions={[question]} answers={{ goalId: "g-1", onSettle: async () => {}, onSend: async () => {}, onSettleAll: async () => {} } as never} />);
  const list = screen.getByTestId("plan-questions");
  const links = within(list).getAllByRole("link");
  expect(links.length).toBe(2);
  expect(links.every((a) => a.getAttribute("target") === "_blank")).toBe(true);
  const button = within(list).getByRole("button", { name: "Do o/r#3 first" });
  expect(within(button).queryByRole("link")).toBeNull();
});
