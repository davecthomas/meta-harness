import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api, APPROVAL_CHECKS_MS, type ChangeApproval as Shown, type Task, type TaskApproval } from "../../api";
import { changed, forget, useData } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { theme } from "../../theme";
import { ChangeApproval } from "./ChangeApproval";
import { TaskActions } from "./TaskActions";
import { TaskManagerPanel, offeredMoves } from "./TaskManagerPanel";

// A change to Muxxy's own repo that waits for a person, on its task's page: the facts and the buttons are the Task
// API's (tasks/approval_api.py), and the page decides neither.

afterEach(() => {
  vi.unstubAllGlobals();
  forget();
});

const ALL = ["yolo", "merge", "review", "send_back"];
const HEAD = "9f3c1ab";
const waiting: TaskApproval = { waits: true, sent_back: false, needs: "trusted", why: "spot_check", yolo: false, presses: ALL, merges: false };
const task = (approval: TaskApproval | null, more: Partial<Task> = {}) =>
  ({
    id: "t-1", title: "Show the cost", status: "ready", shown: "needs_approval", waiting_on: null, updated_at: "1", pr_url: "https://github.com/o/r/pull/7", external_ref: "github:o/r#1", repo: "o/r", max_usd: "10.00", approval,
    standing: { owner: "operator", situation: "merge_needs_approval", reason: "It waits for an approval.", ask: null, since: "2026-12-02T10:00:00Z", checked_at: "2026-12-02T10:00:00Z", attempts: 0, last_error: null, moves: ["merge", "open_pull_request", "cancel"], recommended: "merge" },
    ...more,
  }) as unknown as Task;
const change: Shown = {
  task_id: "t-1", state: "waits", needs: "trusted", why: "spot_check", authors: ["ana@example.com", "bo@example.com"], pr_url: "https://github.com/o/r/pull/7", head_sha: HEAD, read_now: true,
  files: [{ path: "a.py", additions: 40, deletions: 9 }, { path: "b.py", additions: 1, deletions: 0 }], lines_added: 41, lines_removed: 9,
  protected_files: [], checks: { state: "passed", failed: [], missing: [] }, waits_since: null, approved: null, sent_back: null,
  review: { round: 2, verdict: "clean", summary: "It reads the row the board already has.", findings: [], head_sha: HEAD, created_at: "2026-12-02T09:00:00Z" } as unknown as Shown["review"],
  security_review: null, presses: ALL,
};

// The Task API: the change it answers now, and the answer to a press.
function served(first: Partial<Shown> = {}, press: () => { body: unknown; status?: number } = () => ({ body: task({ ...waiting, waits: false, presses: [] }) })) {
  const service = { now: { ...change, ...first } as Shown, row: task(waiting), sent: [] as { url: string; body: unknown }[] };
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const post = init?.method === "POST";
    if (post) service.sent.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
    const { body, status = 200 } = post ? press() : url === "/v1/tasks/t-1/approval" ? { body: service.now } : url === "/v1/tasks/t-1" ? { body: service.row } : { body: { detail: "not stubbed" }, status: 404 };
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  });
  return service;
}
// The task's row as its page reads it, beside the approval.
const Row = () => <span data-testid="row">{useData(api.task("t-1")).data?.status}</span>;
const page = (of: Task) => (
  <MantineProvider theme={theme} env="test">
    <MemoryRouter>
      <TaskActions task={of} merged={false} />
      <ChangeApproval task={of} />
      <TaskManagerPanel task={of} status={of.status} />
    </MemoryRouter>
  </MantineProvider>
);
const show = (of: Task = task(waiting)) => render(page(of));
const buttons = () => within(screen.getByTestId("approval-presses")).getAllByRole("button").map((button) => button.textContent);
const fact = (name: string) => screen.queryByText(name)?.closest("tr")?.textContent?.slice(name.length);

test("the approver reads who changed it, why it waits, its size, its checks and Muxxy's review, then has the four buttons", async () => {
  served();
  show();
  await screen.findByTestId("approval-presses");
  expect(screen.getByRole("heading", { name: "Waiting for your approval" })).toBeTruthy();
  expect(fact("Changed by")).toBe("ana@example.com, bo@example.com");
  expect(fact("Why it waits")).toBe("Spot check");
  expect(fact("Size")).toBe("2 files, 41 lines added, 9 removed");
  expect(fact("Checks")).toBe("All passed");
  expect(fact("Protected files")).toBe("None");
  expect(fact("Who can approve it"), "the approver need not read who can").toBeUndefined();
  expect(screen.getByTestId("approval").textContent).toContain("Muxxy's review passedSee the reviewIt reads the row the board already has.");
  expect(buttons()).toEqual(["YOLO", "Merge now", "Review again", "Send back"]);
});

test("a waiting change shows one set of buttons that merge it: the page's Merge and the Task Manager's are gone", async () => {
  served();
  show();
  await screen.findByTestId("approval-presses");
  expect(screen.getAllByRole("button").map((button) => button.textContent).filter((label) => /merge|yolo/i.test(label ?? ""))).toEqual(["YOLO", "Merge now"]);
  expect(offeredMoves(task(waiting))).toEqual(["open_pull_request", "cancel"]);
  expect(offeredMoves(task({ ...waiting, waits: false })), "one that does not wait keeps its moves").toEqual(["merge", "open_pull_request", "cancel"]);
});

test("the buttons are the ones the service serves, in its order", async () => {
  // A trusted Muxxy dev has no YOLO.
  served({ presses: ["merge", "review", "send_back"] });
  show();
  await screen.findByTestId("approval-presses");
  expect(buttons()).toEqual(["Merge now", "Review again", "Send back"]);
});

test("its author sees that it waits and who can approve it, and no button that approves it", async () => {
  served({ presses: [] });
  show(task({ ...waiting, presses: [] }));
  expect(await screen.findByRole("heading", { name: "Waiting for approval" })).toBeTruthy();
  await waitFor(() => expect(fact("Who can approve it")).toBe("A sysadmin or a trusted Muxxy dev"));
  expect(fact("Why it waits")).toBe("Spot check");
  expect(screen.queryByTestId("approval-presses")).toBeNull();
  for (const label of ["YOLO", "Merge now", "Merge", "Review again", "Send back"]) expect(screen.queryByRole("button", { name: label }), label).toBeNull();
});

test("a change with no one named to approve it yet, and no reason, shows neither row", async () => {
  served({ needs: "", why: "", presses: [], authors: [], files: [], review: null, checks: null });
  show(task({ ...waiting, needs: "", why: "", presses: [] }));
  await waitFor(() => expect(fact("Size")).toBe("Not read yet"));
  expect(fact("Checks")).toBe("Not read yet");
  for (const name of ["Why it waits", "Who can approve it", "Changed by"]) expect(fact(name), name).toBeUndefined();
  expect(screen.getByTestId("approval").textContent).toContain("Muxxy has not reviewed it yet");
});

test("a change that waits for a sysadmin with no reason given says only that, to its approver too", async () => {
  served({ needs: "sysadmin", why: "" });
  show(task({ ...waiting, needs: "sysadmin", why: "" }));
  await screen.findByTestId("approval-presses");
  expect(fact("Who can approve it")).toBe("A sysadmin");
  expect(fact("Why it waits")).toBeUndefined();
});

test("a change that does not wait shows nothing, and asks nothing", async () => {
  const asked = vi.fn(() => Promise.reject(new Error("nothing to read")));
  vi.stubGlobal("fetch", asked);
  for (const approval of [null, { ...waiting, waits: false }]) {
    const { unmount } = show(task(approval));
    expect(screen.queryByTestId("approval")).toBeNull();
    unmount();
  }
  expect(asked).not.toHaveBeenCalledWith("/v1/tasks/t-1/approval", expect.anything());
});

test("each finding of the review, a failed check and a refused security review are named", async () => {
  served({
    checks: { state: "failed", failed: ["python tests"], missing: [] }, protected_files: [".github/workflows/deploy.yml"],
    review: { round: 1, verdict: "changes_requested", summary: "One thing to fix.", findings: [{ index: 0, path: "a.py", line: 4, body: "It counts twice.", purpose: "It counts items.", problem: "A total would be too high.", fix: "Count each once.", plain_ok: true }, { index: 1, path: "a.py", line: 9, body: "Dismissed.", dismissed: { by: "x" } }], head_sha: "0000000", created_at: "2026-12-02T09:00:00Z" } as unknown as Shown["review"],
    security_review: { passed: false, summary: "It prints a key.", findings: [{ path: "deploy.yml", line: 12, body: "Prints the deploy key." }], reviewer: "x", reviewed_at: "2026-12-02T09:00:00Z", current: true },
    approved: { by: "dave@example.com", yolo: false, at: "2026-12-01T10:00:00Z", head_sha: "1", ended: "The change got a new commit.", changed_since: ["a.py"] },
  });
  show();
  await screen.findByTestId("approval-presses");
  const panel = screen.getByTestId("approval").textContent;
  expect(fact("Checks")).toBe("Failed: python tests");
  expect(fact("Protected files")).toBe(".github/workflows/deploy.yml");
  expect(fact("Earlier approval")).toContain("The change got a new commit.Changed since:a.py");
  expect(panel).toContain("Muxxy's review left 1 finding on an earlier commit");
  const [ours, security] = within(screen.getByTestId("approval")).getAllByTestId("review-finding");
  expect(within(ours).getAllByTestId("plain-line")[1].textContent).toContain("The problem: A total would be too high.");
  expect(ours.textContent).toContain("a.py:4");
  expect(ours.textContent).toContain("It counts twice.");
  expect(panel).not.toContain("Dismissed.");
  expect(panel).toContain("The security review refused itIt prints a key.");
  // A security review's finding has no plain lines, so its evidence is open.
  expect((within(security).getByText("More detail").closest("details") as HTMLDetailsElement).open).toBe(true);
  expect(security.textContent).toContain("deploy.yml:12");
  expect(security.textContent).toContain("Prints the deploy key.");
});

test("a security review of an earlier commit says so, and one Muxxy cannot place says only that it is the last", async () => {
  for (const [passed, current, says] of [
    [true, true, "The security review passed"],
    [true, false, "The security review passed an earlier commit"],
    [false, false, "The security review refused an earlier commit"],
    [true, null, "The last security review passed"],
    [false, null, "The last security review refused it"],
  ] as const) {
    served({ security_review: { passed, current, summary: "", findings: [], reviewer: "x", reviewed_at: "2026-12-02T09:00:00Z" } });
    const { unmount } = show();
    expect(await screen.findByText(/security review/)).toHaveProperty("textContent", says);
    unmount();
    forget();
  }
});

test("while GitHub does not answer, a change Muxxy has not read shows no button, and its approver reads why", async () => {
  fakeTime();
  const service = served({ read_now: false, head_sha: "", files: [], review: null, checks: null, presses: [] });
  show();
  expect(await screen.findByText("GitHub did not answer, so Muxxy has not read this change yet. It keeps trying, and the buttons show here once it has.")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Waiting for your approval" })).toBeTruthy();
  for (const name of ["Size", "Checks", "Protected files"]) expect(fact(name), name).toBe("Not read yet");
  expect(screen.queryByTestId("approval-presses")).toBeNull();
  // Even presses with no commit draw nothing: a press would name none.
  service.now = { ...service.now, presses: ALL };
  await pass(APPROVAL_CHECKS_MS + 1000);
  expect(screen.queryByTestId("approval-presses")).toBeNull();
  // GitHub answers, and the page reads it with no reload.
  service.now = change;
  await pass(APPROVAL_CHECKS_MS + 1000);
  expect(await screen.findByTestId("approval-presses")).toBeTruthy();
  expect(screen.queryByText(/GitHub did not answer/)).toBeNull();
});

test("a merge away from the panel that approves the change names the commit it was shown, and shows once there is one", async () => {
  // Muxxy's review is unsettled, so the change does not wait yet and the panel is not drawn, and a sysadmin's merge approves it.
  const held = task({ ...waiting, waits: false, presses: [], merges: true }, { status: "review_unresolved" });
  const service = served({ head_sha: "", read_now: false, presses: [] });
  const { unmount } = show(held);
  await waitFor(() => expect(screen.getByTestId("task-manager-panel")).toBeTruthy());
  await act(async () => undefined);
  const merges = () => screen.queryAllByRole("button", { name: /merge/i });
  expect(merges(), "no commit was shown").toEqual([]);
  unmount();
  forget();
  service.now = change;
  show(held);
  await waitFor(() => expect(merges().length).toBeGreaterThan(0));
  fireEvent.click(merges()[0]);
  const asks = await screen.findByRole("dialog");
  fireEvent.click(within(asks).getByRole("button", { name: /^Merge/ }));
  await waitFor(() => expect(service.sent).toEqual([{ url: "/v1/tasks/t-1/merge", body: { head: HEAD } }]));
});

test("YOLO says what it does and asks first, and names the commit the page shows", async () => {
  const service = served();
  show();
  fireEvent.click(await screen.findByRole("button", { name: "YOLO" }));
  const asks = await screen.findByRole("dialog", { name: "YOLO this change?" });
  expect(asks.textContent).toContain("Muxxy reviews the change once more, fixes anything it finds, then merges it. It counts as your approval. You're asked again if Muxxy can't fix what it finds, or if someone else changes it.");
  expect(service.sent).toEqual([]);
  fireEvent.click(within(asks).getByRole("button", { name: "YOLO" }));
  await waitFor(() => expect(service.sent).toEqual([{ url: "/v1/tasks/t-1/approval/yolo", body: { head: HEAD } }]));
});

test("Merge now and Review again name the commit the page shows", async () => {
  const service = served();
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Merge now" }));
  const asks = await screen.findByRole("dialog", { name: "Merge this change now?" });
  fireEvent.click(within(asks).getByRole("button", { name: "Merge now" }));
  await waitFor(() => expect(service.sent).toEqual([{ url: "/v1/tasks/t-1/merge", body: { head: HEAD } }]));
  fireEvent.click(await screen.findByRole("button", { name: "Review again" }));
  await waitFor(() => expect(service.sent[1]).toEqual({ url: "/v1/tasks/t-1/approval/review", body: { head: HEAD } }));
});

test("Send back takes a comment, and sends nothing without one", async () => {
  const service = served();
  show();
  fireEvent.click(await screen.findByRole("button", { name: "Send back" }));
  const asks = await screen.findByRole("dialog", { name: "Send this change back?" });
  fireEvent.click(within(asks).getByRole("button", { name: "Send back" }));
  expect(await within(asks).findByText(/Write the comment first\./)).toBeTruthy();
  expect(service.sent).toEqual([]);
  fireEvent.change(within(asks).getByRole("textbox", { name: /Comment/ }), { target: { value: " Count it once. " } });
  fireEvent.click(within(asks).getByRole("button", { name: "Send back" }));
  await waitFor(() => expect(service.sent).toEqual([{ url: "/v1/tasks/t-1/approval/send-back", body: { head: HEAD, comment: "Count it once." } }]));
});

test("a commit that came after the page loaded is said, and the press that met it says so and reads the change again", async () => {
  const refused = "The pull request got a new commit after this page loaded. Reload the page, read the change, then press again";
  const service = served({}, () => ({ body: { detail: refused }, status: 409 }));
  show();
  const again = await screen.findByRole("button", { name: "Review again" });
  service.now = { ...service.now, head_sha: "aaaaaaa", lines_added: 60 };
  fireEvent.click(again);
  expect(await screen.findByText("The pull request got a new commit after this page loaded. Read the change before you press.")).toBeTruthy();
  expect(fact("Size")).toBe("2 files, 60 lines added, 9 removed");
  expect(service.sent).toEqual([{ url: "/v1/tasks/t-1/approval/review", body: { head: HEAD } }]);
  fireEvent.click(screen.getByRole("button", { name: "Review again" }));
  await waitFor(() => expect(service.sent[1].body).toEqual({ head: "aaaaaaa" }));
});

test("a press on a change that waits no more is refused, and the page shows where the change stands", async () => {
  const refused = "This change does not wait for an approval any more. Reload the page to see where it stands";
  const service = served({}, () => ({ body: { detail: refused }, status: 409 }));
  render(<><Row />{page(task(waiting))}</>);
  const press = await screen.findByRole("button", { name: "Review again" });
  service.now = { ...service.now, state: "approved", presses: [] };
  service.row = task({ ...waiting, waits: false, presses: [] }, { status: "queued" });
  fireEvent.click(press);
  await waitFor(() => expect(screen.getByTestId("row").textContent).toBe("queued"));
  await waitFor(() => expect(screen.queryByTestId("approval-presses")).toBeNull());
});

test("an approval from someone else takes the buttons away with no reload", async () => {
  const service = served();
  const { rerender } = show();
  await screen.findByTestId("approval-presses");
  service.now = { ...service.now, presses: [] };
  await act(() => changed({ kinds: ["task"], task: "t-1" }));
  await waitFor(() => expect(screen.queryByTestId("approval-presses")).toBeNull());
  rerender(page(task({ ...waiting, waits: false, presses: [] })));
  expect(screen.queryByTestId("approval")).toBeNull();
});

test("a change that was sent back shows its approver the buttons that are still served, once, and no Send back", async () => {
  const left = ["yolo", "merge", "review"];
  served({ state: "sent_back", presses: left, sent_back: { by: "dave@example.com", at: "2026-12-02T10:00:00Z", comment: "Count it once." } });
  show(task({ ...waiting, waits: false, sent_back: true, presses: left }));
  expect(await screen.findByRole("heading", { name: "Sent back" })).toBeTruthy();
  await screen.findByTestId("approval-presses");
  expect(buttons()).toEqual(["YOLO", "Merge now", "Review again"]);
  expect(screen.queryByRole("button", { name: "Merge" })).toBeNull();
});

test("a change that was sent back shows its author the comment, who wrote it, and no way to approve it", async () => {
  served({ state: "sent_back", presses: [], sent_back: { by: "dave@example.com", at: "2026-12-02T10:00:00Z", comment: "Count it once." } });
  const back = task({ ...waiting, waits: false, sent_back: true, presses: [] }, {});
  back.standing = { ...back.standing!, moves: ["edit_issue", "start_over", "open_pull_request", "cancel"], recommended: "edit_issue" };
  show(back);
  expect(await screen.findByRole("heading", { name: "Sent back" })).toBeTruthy();
  expect((await screen.findByTestId("sent-back-comment")).textContent).toBe("Count it once.");
  expect(screen.getByTestId("approval").textContent).toContain("dave@example.com, ");
  expect(fact("Why it waits")).toBeUndefined();
  expect(screen.queryByTestId("approval-presses")).toBeNull();
  expect(screen.getByRole("link", { name: /Edit the issue/ }).getAttribute("href")).toBe("https://github.com/o/r/issues/1");
});

test("a workflow change that waits to be pushed says why and who can, unless its own panel offers the approval", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new Error("nothing to read")));
  const push = task({ ...waiting, needs: "sysadmin", why: "protected_file", presses: [] }, { status: "running", waiting_on: "workflow_change" });
  const { rerender } = show(push);
  expect(screen.getByTestId("approval").textContent).toBe("Waiting for approvalWhy it waitsProtected fileWho can approve itA sysadmin");
  rerender(page({ ...push, standing: { ...push.standing!, moves: ["approve_workflow_change", "cancel"] } }));
  expect(screen.queryByTestId("approval")).toBeNull();
});
