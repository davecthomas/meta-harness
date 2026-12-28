import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { ReviewRound, Task } from "../../api";
import { theme } from "../../theme";
import { OperatorReview, TakeOverReview } from "./OperatorReview";

afterEach(() => vi.unstubAllGlobals());

const TASK = { id: "t-1", title: "Fix it", status: "running", pr_url: "https://github.com/o/r/pull/9", review_claimed_by: null } as Task;
// The task as the Task API serves it: its moves (moves.served) offer taking the review over, giving a held one
// back, and the verdict once the agent's review has finished.
function asServed(task: Task): Task {
  const moves: string[] = [];
  if (task.status === "running" && task.waiting_on === "operator_review") moves.push("give_verdict");
  if (task.status === "running" && task.pr_url && !task.review_claimed_by && !task.waiting_on) moves.push("take_over_review");
  if (task.status === "running" && task.review_claimed_by) moves.push("release_review");
  return { ...task, standing: { owner: "workflow", situation: "working", moves, recommended: null } as Task["standing"] };
}

const ROUND = {
  round: 1, verdict: "changes", reviewer: "harness:pi-review/x:y", head_sha: "abc", summary: "Two things.", review_url: null, reviewed_at: null, run_id: null,
  findings: [{ n: 1, path: "pyproject.toml", line: 3, body: "Revert the version bump." }, { n: 2, path: "app.py", line: 9, body: "Off by one." }],
  next: { kind: "waiting" },
} as ReviewRound;

const FILES = [{ path: "app.py", additions: 1, deletions: 0, patch: null }, { path: "lib/util.py", additions: 2, deletions: 1, patch: null }];

// files: what the pull request's diff lists; null makes the diff unreadable.
function served(answer: Partial<Task>, files: typeof FILES | null = FILES) {
  const asked: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (String(url).includes("/pull")) {
      if (!files) return Promise.resolve(new Response(JSON.stringify({ detail: "GitHub is down" }), { status: 502, headers: { "Content-Type": "application/json" } }));
      return Promise.resolve(new Response(JSON.stringify({ files }), { status: 200, headers: { "Content-Type": "application/json" } }));
    }
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify({ ...TASK, ...answer }), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  return asked;
}
const inPage = (ui: React.ReactNode) => render(<MantineProvider theme={theme}>{ui}</MantineProvider>);

test("a running task with a pull request offers the review to take over, and a claimed one does not", async () => {
  const asked = served({ review_claimed_by: "dave" });
  const changed = vi.fn();
  const { rerender } = inPage(<TakeOverReview task={asServed(TASK)} onChanged={changed} />);
  fireEvent.click(screen.getByRole("button", { name: "Take over this review" }));
  await waitFor(() => expect(changed).toHaveBeenCalled());
  expect(asked).toEqual([{ url: "/v1/tasks/t-1/review/claim", body: null }]);

  rerender(<MantineProvider theme={theme}><TakeOverReview task={asServed({ ...TASK, review_claimed_by: "dave" })} onChanged={changed} /></MantineProvider>);
  expect(screen.queryByRole("button", { name: "Take over this review" })).toBeNull();
});

test("while the agent's review still runs, a claimed review says it will wait, and can be given back", async () => {
  const asked = served({});
  inPage(<OperatorReview task={asServed({ ...TASK, review_claimed_by: "dave" })} rounds={[]} />);
  expect(screen.getByTestId("operator-review").textContent).toContain("dave took over this review");
  expect(screen.queryByRole("button", { name: /Submit/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Give the review back to the agent" }));
  await waitFor(() => expect(asked).toEqual([{ url: "/v1/tasks/t-1/review/release", body: null }]));
});

test("the operator keeps the agent's right findings, adds their own, and submits the verdict", async () => {
  const asked = served({});
  const waits = { ...TASK, review_claimed_by: "dave", waiting_on: "operator_review" } as Task;
  inPage(<OperatorReview task={asServed(waits)} rounds={[ROUND]} />);
  expect(screen.getByTestId("operator-review").textContent).toContain("This review is waiting for dave's verdict");
  // The agent's findings are drawn as the Reviews tab draws them.
  const cards = within(screen.getByTestId("operator-review")).getAllByTestId("review-finding");
  expect(cards.map((card) => card.textContent)).toEqual([expect.stringContaining("Revert the version bump."), expect.stringContaining("Off by one.")]);

  fireEvent.click(screen.getByRole("checkbox", { name: "Keep the agent's finding 1" }));
  fireEvent.click(screen.getByRole("button", { name: "Add a finding" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit Path of your finding 1" }));
  const path = screen.getByRole("combobox", { name: "Path of your finding 1" });
  await waitFor(() => expect(path.getAttribute("placeholder")).toBe("Pick a file"));
  fireEvent.change(path, { target: { value: "app.py" } });
  fireEvent.keyDown(path, { key: "Enter" });
  await screen.findByText("app.py", { selector: "p" });
  fireEvent.change(screen.getByLabelText("Your finding 1"), { target: { value: "This loop never ends." } });
  fireEvent.click(screen.getByRole("button", { name: "Submit: changes needed (2)" }));

  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0]).toEqual({
    url: "/v1/tasks/t-1/review/verdict",
    body: { verdict: "changes", keep: [2], findings: [{ body: "This loop never ends.", path: "app.py" }] },
  });
});

test("with every agent finding dropped and none added, the operator submits no change needed", async () => {
  const asked = served({});
  const waits = { ...TASK, review_claimed_by: "dave", waiting_on: "operator_review" } as Task;
  inPage(<OperatorReview task={asServed(waits)} rounds={[ROUND]} />);
  fireEvent.click(screen.getByRole("button", { name: "Submit: no change needed" }));
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0].body).toEqual({ verdict: "clean", keep: [], findings: [] });
});

const waiting = { ...TASK, review_claimed_by: "dave", waiting_on: "operator_review" } as Task;
async function openPath() {
  inPage(<OperatorReview task={asServed(waiting)} rounds={[ROUND]} />);
  fireEvent.click(screen.getByRole("button", { name: "Add a finding" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit Path of your finding 1" }));
  return screen.getByRole("combobox", { name: "Path of your finding 1" });
}

test("a finding's path is offered from the files the pull request changes", async () => {
  served({});
  const input = await openPath();
  await waitFor(() => expect(input.getAttribute("placeholder")).toBe("Pick a file"));
  fireEvent.focus(input);
  fireEvent.change(input, { target: { value: "lib" } });
  expect(await screen.findByText("lib/util.py")).toBeTruthy();
});

test("a path the changed files lack is refused", async () => {
  served({});
  const input = await openPath();
  await waitFor(() => expect(input.getAttribute("placeholder")).toBe("Pick a file"));
  fireEvent.change(input, { target: { value: "nope.py" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText(/The pull request has no file named nope.py/)).toBeTruthy();
});

test("when the changed files cannot be read, the reason shows and a path can still be typed", async () => {
  const asked = served({}, null);
  const input = await openPath();
  expect(await screen.findByText(/could not be listed, so type each exactly/)).toBeTruthy();
  expect(input.getAttribute("placeholder")).toBe("Type its name");
  fireEvent.change(input, { target: { value: "anything.py" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(await screen.findByText("anything.py", { selector: "p" })).toBeTruthy();
  expect(asked).toEqual([]);
});

// Holds every send until the test refuses it; the pull request's diff answers at once.
function refusing(detail: string): () => void {
  let refuse!: () => void;
  vi.stubGlobal("fetch", (url: string) =>
    String(url).includes("/pull")
      ? Promise.resolve(new Response(JSON.stringify({ files: FILES }), { status: 200, headers: { "Content-Type": "application/json" } }))
      : new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail }), { status: 409 })))),
  );
  return () => refuse();
}

test("Take over this review is busy from the press, and a refusal shows beside it", async () => {
  const refuse = refusing("Someone else holds this review.");
  inPage(<TakeOverReview task={asServed(TASK)} />);
  const take = screen.getByRole("button", { name: "Take over this review" });
  fireEvent.click(take);
  expect(take.getAttribute("aria-busy")).toBe("true");
  expect(take.textContent).toBe("Taking over…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Someone else holds this review. Nothing changed.");
  expect(take.parentElement?.contains(failed)).toBe(true);
});

test("each verdict and Give back is busy from the press, holds the others back, and a refusal shows beside it", async () => {
  const waits = asServed({ ...TASK, review_claimed_by: "dave", waiting_on: "operator_review" } as Task);
  for (const name of [/^Submit: changes needed/, "Submit: no change needed", "Give the review back to the agent"]) {
    const refuse = refusing("The review is no longer held.");
    const page = inPage(<OperatorReview task={waits} rounds={[ROUND]} />);
    const button = screen.getByRole("button", { name });
    fireEvent.click(button);
    expect(button.getAttribute("aria-busy")).toBe("true");
    const others = screen.getAllByRole("button").filter((b) => /^(Submit|Give the review)/.test(b.textContent ?? "") && b !== button);
    expect(others.every((b) => (b as HTMLButtonElement).disabled)).toBe(true);
    refuse();
    const failed = await screen.findByTestId("action-failed");
    expect(failed.textContent).toContain("The review is no longer held.");
    expect(button.parentElement?.contains(failed)).toBe(true);
    page.unmount();
  }
});
