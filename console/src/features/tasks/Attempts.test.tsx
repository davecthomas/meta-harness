import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import { CompareAttempts, RunAttempts } from "./Attempts";

afterEach(() => vi.unstubAllGlobals());

test("attempts show side by side, and Pick this one sends the operator's choice", async () => {
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      posted.push(JSON.parse(String(init.body)));
      return Promise.resolve(new Response(JSON.stringify({ message_id: 1 }), { status: 202, headers: { "Content-Type": "application/json" } }));
    }
    return Promise.resolve(
      new Response(
        JSON.stringify({
          task_id: "t-1",
          waiting: true,
          attempts: [
            { attempt: 1, run_id: "t-1:run-1", candidate: "harness:pi-lean/claude:sonnet", decision: "finished", detail: "", spent_usd: "1.20", files: [{ path: "a.py", additions: 3, deletions: 1 }], patch: "+x" },
            { attempt: 2, run_id: "t-1:run-2", candidate: "harness:pi-lean/openai-responses:luna", decision: "final", detail: "max_turns", spent_usd: "2", files: [], patch: "" },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <CompareAttempts taskId="t-1" />
    </MantineProvider>,
  );
  const first = await screen.findByTestId("attempt-1");
  // How it ended, who ran it and what it changed read in words, not as the service names them.
  expect(within(first).getByText("Finished")).toBeTruthy();
  expect(within(first).getByTestId("candidate-name").textContent).toBe("sonnet");
  expect(first.innerHTML).not.toContain("pi-lean");
  expect(within(first).getByText("$1.20 spent · 1 file changed · 3 lines added, 1 removed")).toBeTruthy();
  const second = screen.getByTestId("attempt-2");
  expect(within(second).getByText("Did not finish (last try)")).toBeTruthy();
  expect(within(second).getByTestId("attempt-why").textContent).toContain("Recorded: max_turns");
  expect(within(screen.getByTestId("attempt-2")).queryByRole("button")).toBeNull();
  fireEvent.click(within(first).getByRole("button", { name: "Pick this one" }));
  await waitFor(() => expect(posted).toEqual([{ text: "1", when: "choose" }]));
});

const WAITING = {
  task_id: "t-1",
  waiting: true,
  attempts: [{ attempt: 1, run_id: "t-1:run-1", candidate: "harness:pi-lean/claude:sonnet", decision: "finished", detail: "", spent_usd: "1.20", files: [], patch: "" }],
};

// Answers every read with the attempts, and holds every send until the test refuses it.
function refusing(detail: string): () => void {
  let refuse!: () => void;
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail }), { status: 409 }))))
      : Promise.resolve(new Response(JSON.stringify(WAITING), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  return () => refuse();
}

test("Pick this one is busy from the press, and a refusal shows beside it", async () => {
  const refuse = refusing("The task no longer waits for a pick.");
  render(
    <MantineProvider theme={theme}>
      <CompareAttempts taskId="t-1" />
    </MantineProvider>,
  );
  const pick = await screen.findByRole("button", { name: "Pick this one" });
  fireEvent.click(pick);
  expect(pick.getAttribute("aria-busy")).toBe("true");
  expect(pick.textContent).toBe("Picking…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The task no longer waits for a pick. Nothing changed.");
  expect(pick.parentElement?.contains(failed)).toBe(true);
  // The attempts stay shown.
  expect(screen.getByTestId("attempt-1")).toBeTruthy();
});

test("Run attempts is busy from the press, and a refusal shows beside it", async () => {
  const refuse = refusing("The task has started.");
  render(
    <MantineProvider theme={theme}>
      <RunAttempts taskId="t-1" attempts={1} />
    </MantineProvider>,
  );
  const runIt = screen.getByRole("button", { name: "Run attempts" });
  fireEvent.click(runIt);
  expect(runIt.getAttribute("aria-busy")).toBe("true");
  expect(runIt.textContent).toBe("Setting…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("The task has started. Nothing changed.");
  expect(runIt.parentElement?.contains(failed)).toBe(true);
});
