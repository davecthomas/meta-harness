import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { CancelGoal } from "./CancelGoal";
import { api } from "../../api";
import { CHECK_FIRST, type Run } from "../../action";
import { READS_AGAIN } from "../../data";

// What the planner says a cancel does (GET /v1/goals/{id}/cancel-effects, planner/goal_moves.cancel_effect).
const EFFECT = { goal_id: "g-1", canceled: ["t-queued", "t-blocked"], stopped: ["t-running", "t-published"], left: ["t-ready"] };
const NONE = { goal_id: "g-1", canceled: [], stopped: [], left: [] };

const answer = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
const serving = (effect: unknown) => vi.stubGlobal("fetch", () => answer(effect));

afterEach(() => vi.unstubAllGlobals());

test("Cancel goal asks first, says what happens to the tasks, and links those it leaves", async () => {
  const onCancel = vi.fn(() => Promise.resolve());
  // Each task left is linked by its name, read from the Task API.
  const names: Record<string, string> = { "t-published": "Profile image picker", "t-ready": "Hint text contrast" };
  vi.stubGlobal("fetch", (url: string) => {
    if (String(url).endsWith("/cancel-effects")) return answer(EFFECT);
    const id = String(url).split("/").pop()!;
    return answer({ id, title: "A long title", name: names[id] });
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" onCancel={onCancel} />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));

  const dialog = await screen.findByTestId("cancel-goal");
  expect(onCancel).not.toHaveBeenCalled();
  await waitFor(() => expect(dialog.textContent).toContain("2 tasks that have not started are canceled. 2 running tasks are stopped."));
  expect(dialog.textContent).toContain("1 task has a pull request open and is left as it is. You do not have to do anything with it");
  expect((await screen.findByRole("link", { name: "Hint text contrast" })).getAttribute("href")).toBe("/tasks/t-ready");

  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel goal" }));
  await waitFor(() => expect(onCancel).toHaveBeenCalledTimes(1));
  // No plan created issues here, so there is nothing to offer to close.
  expect(onCancel).toHaveBeenCalledWith(expect.any(Function), false);
});

test("a goal with no tasks to cancel or stop says only that it takes in no more issues", async () => {
  serving(NONE);
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" onCancel={vi.fn(() => Promise.resolve())} />
      </MemoryRouter>
    </MantineProvider>,
  );

  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));

  const dialog = await screen.findByTestId("cancel-goal");
  expect(dialog.textContent).toContain("The goal stops picking up new issues.");
  expect(dialog.textContent).not.toMatch(/\b0 tasks?\b/);
  expect(dialog.textContent).not.toContain("Reopening the goal");
});

test("a goal whose plan created issues offers to close them, on unless turned off", async () => {
  serving(NONE);
  const onCancel = vi.fn((_run: Run, _close: boolean) => Promise.resolve());
  const shown = render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" createdIssues tracker="Jira" onCancel={onCancel} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));
  const dialog = await screen.findByTestId("cancel-goal");
  const close = screen.getByRole("checkbox", { name: "Also close the open issues this goal's plan created" }) as HTMLInputElement;
  expect(close.checked).toBe(true);
  expect(dialog.textContent).toContain("closed in Jira as not planned");

  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel goal" }));
  await waitFor(() => expect(onCancel).toHaveBeenLastCalledWith(expect.any(Function), true));
  shown.unmount();

  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" createdIssues tracker="Jira" onCancel={onCancel} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: "Also close the open issues this goal's plan created" }));
  await screen.findByTestId("cancel-goal");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel goal" }));
  await waitFor(() => expect(onCancel).toHaveBeenLastCalledWith(expect.any(Function), false));
});

// What canceling stops comes back at once; the cancel itself is held until the test answers it.
function holdCancel() {
  const posted: string[] = [];
  let reply: (response: Response) => void = () => undefined;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (init?.method !== "POST") return answer(NONE);
    posted.push(String(url));
    return new Promise<Response>((done) => (reply = done));
  });
  return { posted, reply: (body: unknown, status: number) => reply(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } })) };
}

async function pressCancel() {
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" onCancel={(run, close) => run(api.cancelGoal("g-1", close))} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));
  await screen.findByTestId("cancel-goal");
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.click(dialog.getByRole("button", { name: "Cancel goal" }));
  return dialog;
}

test("the dialog's button is busy from the press until the cancel is answered, and a refusal shows in the dialog", async () => {
  const cancel = holdCancel();
  const dialog = await pressCancel();
  // Busy from the press, and a second press sends nothing more.
  await waitFor(() => expect(dialog.getByRole("button", { name: "Cancel goal" }).hasAttribute("data-loading")).toBe(true));
  expect(dialog.getByRole("button", { name: "Not now" }).hasAttribute("disabled")).toBe(true);
  fireEvent.click(dialog.getByRole("button", { name: "Cancel goal" }));
  expect(cancel.posted).toEqual(["/v1/goals/g-1/cancel"]);

  cancel.reply({ detail: "The goal is already canceled." }, 409);
  const failed = await screen.findByTestId("confirm-failed");
  expect(failed.textContent).toContain("The goal is already canceled.");
  expect(failed.textContent).toContain("Nothing changed.");
  // The dialog stays open with the reason in it, and its button is given back.
  expect(screen.getByRole("dialog")).toBeTruthy();
  await waitFor(() => expect(dialog.getByRole("button", { name: "Cancel goal" }).hasAttribute("data-loading")).toBe(false));
});

test("a cancel with no answer says to check the page before trying again, and never to reload", async () => {
  const cancel = holdCancel();
  await pressCancel();
  await waitFor(() => expect(cancel.posted).toHaveLength(1));
  cancel.reply({ detail: "The planner did not answer in time." }, 502);
  const failed = await screen.findByTestId("confirm-failed");
  expect(failed.textContent).toContain(CHECK_FIRST);
  expect(failed.textContent).not.toContain("Reload");
});

test("what canceling stops that cannot be read says the page tries again, and the goal can still be canceled", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "The planner is restarting." }), { status: 503, headers: { "Content-Type": "application/json" } })));
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <CancelGoal goalId="g-1" onCancel={vi.fn(() => Promise.resolve())} />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));
  const dialog = await screen.findByTestId("cancel-goal");
  await waitFor(() => expect(dialog.textContent).toContain("Muxxy could not read what canceling stops: The planner is restarting. You can still cancel the goal."));
  expect(dialog.textContent).toContain(READS_AGAIN);
  expect(dialog.textContent).not.toContain("..");
});
