import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { MhEvent } from "../../api";
import { SteerBox, runInProgress } from "./SteerBox";

afterEach(() => vi.unstubAllGlobals());

test("Send, Send after and Stop after this turn post the operator's word to the task", async () => {
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    posted.push(JSON.parse(String(init?.body)));
    return Promise.resolve(new Response(JSON.stringify({ message_id: posted.length }), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={[]} />
    </MantineProvider>,
  );
  fireEvent.change(screen.getByLabelText("Message to the agent"), { target: { value: "Use the helper." } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  fireEvent.click(screen.getByRole("button", { name: "Stop after this turn" }));
  await waitFor(() => expect(posted).toEqual([{ text: "Use the helper.", when: "next_turn" }, { text: "", when: "stop" }]));
});

const ev = (position: number, event_type: string, payload: object = {}): MhEvent => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: "r", task_id: "t-1", payload });

test("a run is in progress until an attempt_finished follows its prompt", () => {
  expect(runInProgress([])).toBe(false);
  expect(runInProgress([ev(1, "run_prompt")])).toBe(true);
  expect(runInProgress([ev(1, "run_prompt"), ev(2, "attempt_finished")])).toBe(false);
  expect(runInProgress([ev(1, "run_prompt"), ev(2, "attempt_finished"), ev(3, "run_prompt")])).toBe(true);
});

test("Send shows the message under the typing marker, then the agent's answer", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ message_id: 1 }), { status: 202, headers: { "Content-Type": "application/json" } })));
  const ui = (events: MhEvent[]) => (
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={events} />
    </MantineProvider>
  );
  const base = [ev(1, "run_prompt")];
  const { rerender } = render(ui(base));
  fireEvent.change(screen.getByLabelText("Message to the agent"), { target: { value: "Use the helper." } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByTestId("ai-typing");
  expect(screen.getByTestId("steer-sent").textContent).toContain("Use the helper.");
  expect(screen.getByText("The agent answers at its next turn")).toBeTruthy();
  rerender(ui([...base, ev(2, "operator_message", { text: "Use the helper.", when: "next_turn" })]));
  expect(screen.queryByTestId("steer-answer")).toBeNull();
  rerender(ui([...base, ev(2, "operator_message", { text: "Use the helper.", when: "next_turn" }), ev(3, "turn_finished", { text: "Done, I used it." })]));
  expect(screen.getByTestId("steer-answer").textContent).toBe("Done, I used it.");
  expect(screen.queryByTestId("ai-typing")).toBeNull();
  expect(screen.getByTestId("steer-sent").textContent).toContain("Use the helper.");
});
