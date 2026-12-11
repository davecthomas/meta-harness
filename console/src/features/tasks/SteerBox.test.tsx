import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { afterEach, expect, test, vi } from "vitest";
import { theme } from "../../theme";
import type { MhEvent } from "../../api";
import { SteerBox, steerable } from "./SteerBox";

afterEach(() => vi.unstubAllGlobals());

// An event of run `run`. A run's prompt names its kind: task (coding), fix or review.
const ev = (position: number, event_type: string, payload: object = {}, run = "r"): MhEvent => ({ position, event_id: `e${position}`, event_type, time_utc: "2026-11-26T09:00:00Z", source: "s", actor: null, run_id: run, task_id: "t-1", payload });
const prompt = (position: number, kind: string, run = "r") => ev(position, "run_prompt", { kind, run_id: run }, run);
// A coding run going: the box steers it.
const CODING = [prompt(1, "task")];

test("a message is offered while a coding or fix run is going, each run told apart by its id", () => {
  expect(steerable([])).toBe(false);
  expect(steerable([prompt(1, "task")])).toBe(true);
  expect(steerable([prompt(1, "fix")])).toBe(true);
  expect(steerable([prompt(1, "task"), ev(2, "attempt_finished")])).toBe(false);
  expect(steerable([prompt(1, "task", "r1"), ev(2, "attempt_finished", {}, "r1"), prompt(3, "fix", "r2")])).toBe(true);
  // The harness's own end ends the run too, before its attempt is recorded.
  expect(steerable([prompt(1, "task"), ev(2, "run_finished")])).toBe(false);
});

const box = (events: MhEvent[]) =>
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={events} />
    </MantineProvider>,
  );

test("a review run in progress after a finished coding run gives no Steer box: the reviewer is not the agent doing the work", () => {
  const events = [prompt(1, "task", "r1"), ev(2, "attempt_finished", {}, "r1"), prompt(3, "review", "r2")];
  expect(steerable(events)).toBe(false);
  box(events);
  expect(screen.queryByLabelText("Message to the agent")).toBeNull();
  expect(screen.getByLabelText("Question about the task")).toBeTruthy();
});

test("with two attempts in parallel, one finished, the other still gets the Steer box", () => {
  const events = [prompt(1, "task", "r1"), prompt(2, "task", "r2"), ev(3, "attempt_finished", {}, "r1")];
  expect(steerable(events)).toBe(true);
  box(events);
  expect(screen.getByLabelText("Message to the agent")).toBeTruthy();
});

test("Send, Send after and Stop after this turn post the operator's word to the task", async () => {
  const posted: unknown[] = [];
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
    posted.push(JSON.parse(String(init?.body)));
    return Promise.resolve(new Response(JSON.stringify({ message_id: posted.length }), { status: 202, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={CODING} />
    </MantineProvider>,
  );
  fireEvent.change(screen.getByLabelText("Message to the agent"), { target: { value: "Use the helper." } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(posted).toHaveLength(1));
  fireEvent.click(screen.getByRole("button", { name: "Stop after this turn" }));
  await waitFor(() => expect(posted).toEqual([{ text: "Use the helper.", when: "next_turn" }, { text: "", when: "stop" }]));
});

test("Send shows the message under the typing marker, then the agent's answer", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ message_id: 1 }), { status: 202, headers: { "Content-Type": "application/json" } })));
  const ui = (events: MhEvent[]) => (
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={events} />
    </MantineProvider>
  );
  const base = CODING;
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

test("a question asked between runs shows the typing marker, then Muxxy's answer", async () => {
  let reply: (r: Response) => void = () => {};
  const posted: { url: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    posted.push({ url, body: JSON.parse(String(init?.body)) });
    return new Promise<Response>((resolve) => (reply = resolve));
  });
  const done = [prompt(1, "task"), ev(2, "attempt_finished")];
  render(
    <MantineProvider theme={theme}>
      <Notifications />
      <SteerBox taskId="t-1" events={done} />
    </MantineProvider>,
  );
  fireEvent.change(screen.getByLabelText("Question about the task"), { target: { value: "What is it waiting for?" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByTestId("ai-typing");
  expect(screen.getByTestId("ask-asked").textContent).toContain("What is it waiting for?");
  expect(screen.queryByTestId("ask-answer")).toBeNull();
  expect(posted).toHaveLength(1);
  expect(posted[0].url).toContain("/v1/tasks/t-1/questions");
  expect(posted[0].body).toEqual({ question: "What is it waiting for?" });
  reply(new Response(JSON.stringify({ question: "What is it waiting for?", answer: "The checks on its pull request.", in_record: true }), { status: 200, headers: { "Content-Type": "application/json" } }));
  await waitFor(() => expect(screen.getByTestId("ask-answer").textContent).toBe("The checks on its pull request."));
  expect(screen.queryByTestId("ai-typing")).toBeNull();
});

// Holds every send until the test refuses it.
function refusing(detail: string): () => void {
  let refuse!: () => void;
  vi.stubGlobal("fetch", () => new Promise<Response>((done) => (refuse = () => done(new Response(JSON.stringify({ detail }), { status: 409 })))));
  return () => refuse();
}

test("each steering button is busy from the press, and a refusal shows beside it", async () => {
  for (const [name, doing] of [["Send", "Sending…"], ["Send when the agent stops", "Sending…"], ["Stop after this turn", "Stopping…"]]) {
    const refuse = refusing("The run has ended.");
    const page = render(
      <MantineProvider theme={theme}>
        <SteerBox taskId="t-1" events={CODING} />
      </MantineProvider>,
    );
    fireEvent.change(screen.getByLabelText("Message to the agent"), { target: { value: "Use the helper." } });
    const button = screen.getByRole("button", { name });
    fireEvent.click(button);
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.textContent).toBe(doing);
    refuse();
    const failed = await screen.findByTestId("action-failed");
    expect(failed.textContent).toContain("The run has ended. Nothing changed.");
    expect(button.parentElement?.contains(failed)).toBe(true);
    // The message stays, to send again.
    expect((screen.getByLabelText("Message to the agent") as HTMLTextAreaElement).value).toBe("Use the helper.");
    page.unmount();
  }
});

test("Ask is busy from the press, and a refusal shows beside it with the question back in the box", async () => {
  const refuse = refusing("Muxxy cannot answer now.");
  render(
    <MantineProvider theme={theme}>
      <SteerBox taskId="t-1" events={[]} />
    </MantineProvider>,
  );
  fireEvent.change(screen.getByLabelText("Question about the task"), { target: { value: "What is it waiting for?" } });
  const ask = screen.getByRole("button", { name: "Ask" });
  fireEvent.click(ask);
  expect(ask.getAttribute("aria-busy")).toBe("true");
  expect(ask.textContent).toBe("Asking…");
  refuse();
  const failed = await screen.findByTestId("action-failed");
  expect(failed.textContent).toContain("Muxxy cannot answer now. Nothing changed.");
  expect(ask.parentElement?.contains(failed)).toBe(true);
  expect((screen.getByLabelText("Question about the task") as HTMLTextAreaElement).value).toBe("What is it waiting for?");
  expect(screen.queryByTestId("ask-asked")).toBeNull();
});
