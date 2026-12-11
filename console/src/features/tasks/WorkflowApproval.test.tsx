import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import type { Task } from "../../api";
import { theme } from "../../theme";
import { changed } from "../../data";
import { WorkflowApproval } from "./WorkflowApproval";

afterEach(() => vi.unstubAllGlobals());

const TASK = { id: "t-1", title: "Retry the download", status: "running", waiting_on: "workflow_change", updated_at: "1" } as Task;
const D1 = "1".repeat(64);
const D2 = "2".repeat(64);
const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

// Serves the change that waits, and answers an approval; records what was posted.
function served(change: () => Promise<Response>, approve: () => Promise<Response> = () => json(TASK, 202)) {
  const posted: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method !== "POST") return change();
    posted.push({ url, body: JSON.parse(String(init.body)) });
    return approve();
  });
  return posted;
}
// The task as the Task API serves it: its moves offer the approval while it waits on one (moves.served).
const asServed = (task: Task): Task => ({ ...task, standing: { owner: "operator", situation: "workflow_change", moves: task.waiting_on === "workflow_change" ? ["approve_workflow_change", "cancel"] : ["cancel"], recommended: null } as Task["standing"] });
const page = (task: Task) => <MantineProvider theme={theme}><WorkflowApproval task={asServed(task)} /></MantineProvider>;
const shows = (digest: string, diff: string) => () => json({ digest, files: [".github/workflows/ci.yml"], diff });

test("the whole change is shown, and approving it names exactly that change", async () => {
  const posted = served(shows(D1, "-retry 3\n+retry-all-errors"));
  render(page(TASK));
  expect(screen.queryByRole("button", { name: "Approve and push" })).toBeNull();

  expect((await screen.findByTestId("workflow-diff")).textContent).toBe("-retry 3\n+retry-all-errors");
  fireEvent.click(screen.getByRole("button", { name: "Approve and push" }));

  expect((await screen.findByTestId("workflow-approved")).textContent).toContain("Muxxy is pushing it");
  expect(posted).toEqual([{ url: "/v1/tasks/t-1/workflow-change/approve", body: { digest: D1 } }]);
});

test("a change that cannot be read cannot be approved, and can be read again", async () => {
  let down = true;
  served(() => (down ? json({ detail: "the database is down" }, 500) : shows(D1, "+on: push")()));
  render(page(TASK));

  const again = await screen.findByRole("button", { name: "Read it again" }, { timeout: 15_000 });
  expect(screen.queryByRole("button", { name: "Approve and push" })).toBeNull();
  down = false;
  fireEvent.click(again);
  expect((await screen.findByTestId("workflow-diff")).textContent).toBe("+on: push");
  expect(screen.getByRole("button", { name: "Approve and push" })).toBeTruthy();
}, 20_000);

test("when the change is another one by now, the new one is shown to be read", async () => {
  let digest = D1;
  const posted = served(
    () => shows(digest, digest === D1 ? "+first" : "+second")(),
    () => {
      digest = D2;
      return json({ detail: "the change is not the one that was shown. Reload the page and read it again" }, 409);
    },
  );
  render(page(TASK));
  await screen.findByText("+first");
  fireEvent.click(screen.getByRole("button", { name: "Approve and push" }));

  expect(await screen.findByText("+second")).toBeTruthy();
  expect(posted).toHaveLength(1);
  expect(screen.queryByTestId("workflow-approved")).toBeNull();
});

test("a second change after an approval is asked about, and a task that does not wait shows nothing", async () => {
  let digest = D1;
  served(() => shows(digest, digest === D1 ? "+first" : "+second")());
  const { rerender } = render(page(TASK));
  await screen.findByText("+first");
  fireEvent.click(screen.getByRole("button", { name: "Approve and push" }));
  await screen.findByTestId("workflow-approved");

  // A fix run changed the file again: the task's change reads the change again.
  digest = D2;
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  expect(await screen.findByText("+second")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Approve and push" })).toBeTruthy();

  rerender(page({ ...TASK, waiting_on: null }));
  expect(screen.queryByTestId("workflow-approval")).toBeNull();
});

test("Approve and push is busy from the press, and a refusal shows beside it", async () => {
  let refuse!: () => void;
  served(shows(D1, "+on: push"), () => new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The task does not wait on a workflow change." }), { status: 409 })))));
  render(page(TASK));
  await screen.findByTestId("workflow-diff");
  const approve = screen.getByRole("button", { name: "Approve and push" });
  fireEvent.click(approve);
  expect(approve.getAttribute("aria-busy")).toBe("true");
  expect(approve.textContent).toBe("Approving…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The task does not wait on a workflow change. Nothing changed.");
  expect(approve.parentElement?.contains(failed)).toBe(true);
});

test("Cancel task is busy from the press, and a refusal shows in its dialog", async () => {
  let refuse!: () => void;
  served(shows(D1, "+on: push"), () => new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail: "The task has ended." }), { status: 409 })))));
  render(page(TASK));
  await screen.findByTestId("workflow-diff");
  fireEvent.click(screen.getByRole("button", { name: "Cancel task" }));
  const dialog = within(await screen.findByRole("dialog"));
  const confirm = dialog.getByRole("button", { name: "Cancel task" });
  fireEvent.click(confirm);
  expect(confirm.getAttribute("data-loading")).toBe("true");
  refuse();
  expect((await dialog.findByTestId("confirm-failed")).textContent).toContain("The task has ended.");
});
