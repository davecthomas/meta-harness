import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { ReviewRound, Task } from "../../api";
import { theme } from "../../theme";
import { Reviews } from "./Reviews";

afterEach(() => vi.unstubAllGlobals());

const TASK = {
  id: "t-1", title: "Fix", status: "running", waiting_on: "review", pr_url: "https://github.com/o/r/pull/9",
  status_reason: "review round 1 asked for changes (2 findings); waiting 30 minutes for an operator",
} as Task;
const ROUND: ReviewRound = {
  round: 1, verdict: "changes", reviewer: "harness:pi-review/x:y", head_sha: "abc1234ff", summary: "Two things.",
  findings: [
    { n: 1, path: "pyproject.toml", line: 3, body: "Revert the version bump.", dismissed: null },
    { n: 2, path: "app.py", line: 9, body: "Off by one.", dismissed: { by: "dave", reason: "Fixed already." } },
  ],
  review_url: null, reviewed_at: null, run_id: "t-1:run-2", next: { kind: "under_way" },
};

// The task as the Task API serves it: its moves offer the fix run while it waits on its review (moves.served).
const asServed = (task: Task): Task => ({ ...task, standing: { owner: "operator", situation: "review_hold", moves: task.waiting_on === "review" ? ["proceed_review", "cancel"] : ["cancel"], recommended: task.waiting_on === "review" ? "proceed_review" : null } as Task["standing"] });

function show(task: Task) {
  const asked: { url: string; body: any }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    asked.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    return Promise.resolve(new Response(JSON.stringify(task), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={asServed(task)} rounds={[ROUND]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return { asked };
}

test("a held review says it waits, and a finding is dismissed with a reason", async () => {
  const { asked } = show(TASK);
  expect(screen.getByText("Round 1 is waiting for you before its fix run starts")).toBeTruthy();
  // A finding already dismissed says who and why, and offers no Dismiss.
  const second = screen.getByTestId("finding-1-2");
  expect(second.textContent).toContain("dismissed by dave: Fixed already.");
  expect(within(second).queryByRole("button")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Dismiss finding 1" }));
  const dialog = await screen.findByRole("dialog", { name: "Dismiss finding 1" });
  expect(dialog.textContent).toContain("Revert the version bump.");
  const confirm = within(dialog).getByRole("button", { name: "Dismiss the finding" }) as HTMLButtonElement;
  expect(confirm.disabled).toBe(true);
  fireEvent.change(within(dialog).getByLabelText(/Why/), { target: { value: "AGENTS.md requires the bump." } });
  fireEvent.click(confirm);

  // The dialog closes once the page shows the answer.
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(asked[0]).toEqual({ url: "/v1/tasks/t-1/reviews/1/findings/1/dismiss", body: { reason: "AGENTS.md requires the bump." } });
});

test("the dialog names a finding by its problem in plain words", async () => {
  const plain = { ...ROUND, findings: [{ ...ROUND.findings[0], purpose: "A file.", problem: "The change sets a version.", fix: "Leave it.", plain_ok: true }] };
  render(<MantineProvider theme={theme}><MemoryRouter><Reviews task={asServed(TASK)} rounds={[plain]} /></MemoryRouter></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Dismiss finding 1" }));
  const dialog = await screen.findByRole("dialog", { name: "Dismiss finding 1" });
  expect(dialog.textContent).toContain("The change sets a version.");
  expect(dialog.textContent).not.toContain("Revert the version bump.");
});

test("Send to fix now ends the wait", async () => {
  const { asked } = show(TASK);
  fireEvent.click(screen.getByRole("button", { name: "Send to fix now" }));
  await waitFor(() => expect(asked).toHaveLength(1));
  expect(asked[0].url).toBe("/v1/tasks/t-1/reviews/1/proceed");
});

test("a review that is not held offers nothing to dismiss, and still shows what was dismissed", () => {
  show({ ...TASK, waiting_on: null });
  expect(screen.queryByText(/waits on you/)).toBeNull();
  expect(screen.queryByRole("button", { name: /Dismiss finding/ })).toBeNull();
  expect(screen.getByTestId("finding-1-2").textContent).toContain("dismissed by dave");
});

// Holds every send until the test refuses it.
function refusing(detail: string): () => void {
  let refuse!: () => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail }), { status: 409 })))));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Reviews task={asServed(TASK)} rounds={[ROUND]} />
      </MemoryRouter>
    </MantineProvider>,
  );
  return () => refuse();
}

test("Send to fix now is busy from the press, and a refusal shows beside it", async () => {
  const refuse = refusing("The round no longer waits.");
  const send = screen.getByRole("button", { name: "Send to fix now" });
  fireEvent.click(send);
  expect(send.getAttribute("aria-busy")).toBe("true");
  expect(send.textContent).toBe("Sending…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The round no longer waits. Nothing changed.");
  expect(send.parentElement?.contains(failed)).toBe(true);
});

test("Dismiss the finding is busy from the press, and a refusal shows beside it in its dialog", async () => {
  const refuse = refusing("The finding is already dismissed.");
  fireEvent.click(screen.getByRole("button", { name: "Dismiss finding 1" }));
  const dialog = await screen.findByRole("dialog", { name: "Dismiss finding 1" });
  fireEvent.change(within(dialog).getByLabelText(/Why/), { target: { value: "Not a problem." } });
  const confirm = within(dialog).getByRole("button", { name: "Dismiss the finding" });
  fireEvent.click(confirm);
  expect(confirm.getAttribute("aria-busy")).toBe("true");
  expect(confirm.textContent).toBe("Dismissing…");
  refuse();
  const failed = await within(dialog).findByTestId("action-failed");
  expect(failed.textContent).toContain("The finding is already dismissed.");
  expect(confirm.parentElement?.contains(failed)).toBe(true);
});
