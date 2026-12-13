import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { forget } from "../data";
import { GOAL } from "../features/goals/goalCommands";
import { PLAN } from "../features/goals/planCommands";
import { theme } from "../theme";
import { CommandButton } from "./CommandButton";

// The button for a command (CommandButton.tsx): the command's label, its send through useAction, and its
// question first when the command asks.

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  forget();
});

// The sends made, each answered with `answer` once `give` is called. Reads are answered at once with nothing.
function service(answer: unknown = {}) {
  const sent: { url: string; method: string; body: string }[] = [];
  let give: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (give = resolve));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const respond = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    if (!init?.method || init.method === "GET") return respond({});
    sent.push({ url, method: init.method, body: String(init.body ?? "") });
    await held;
    return respond(answer);
  });
  return { sent, give: () => give() };
}

const draw = (button: React.ReactNode) => render(<MantineProvider theme={theme}>{button}</MantineProvider>);

test("a command that does not ask runs its send at the press, through useAction, and gives the page the answer", async () => {
  const { sent, give } = service({ id: "g-1", status: "paused" });
  const done = vi.fn();
  draw(<CommandButton command={GOAL.pause} given={{ goal: "g-1" }} doing="Pausing…" onDone={done} />);

  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  // Busy from the press until the answer, and no second send.
  const busy = await screen.findByRole("button", { name: "Pausing…" });
  expect(busy.getAttribute("aria-busy")).toBe("true");
  fireEvent.click(busy);
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/pause", method: "POST", body: "" }]));
  expect(done).not.toHaveBeenCalled();

  give();
  await waitFor(() => expect(done).toHaveBeenCalledWith({ id: "g-1", status: "paused" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Pause" }).hasAttribute("disabled")).toBe(false));
  expect(sent).toHaveLength(1);
});

test("a command that asks first shows its question, and sends only on the answer", async () => {
  const { sent, give } = service();
  give();
  const done = vi.fn();
  draw(<CommandButton command={GOAL.cancel} given={{ goal: "g-1" }} onDone={done} />);

  fireEvent.click(screen.getByRole("button", { name: "Cancel goal" }));
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByText(GOAL.cancel.asks.title)).toBeTruthy();
  expect(within(dialog).getByText(GOAL.cancel.asks.says)).toBeTruthy();
  expect(sent).toEqual([]);

  fireEvent.click(within(dialog).getByRole("button", { name: GOAL.cancel.asks.confirm }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/cancel", method: "POST", body: JSON.stringify({ close_issues: false }) }]));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
});

test("a refusal shows beside the button, with what the service said", async () => {
  vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail: "The goal is paused already." }), { status: 409, headers: { "Content-Type": "application/json" } }));
  const done = vi.fn();
  draw(<CommandButton command={GOAL.pause} given={{ goal: "g-1" }} doing="Pausing…" onDone={done} />);
  fireEvent.click(screen.getByRole("button", { name: "Pause" }));
  expect((await screen.findByTestId("action-failed")).textContent).toContain("The goal is paused already.");
  expect(done).not.toHaveBeenCalled();
});

test("a button shows its own words when its place gives it some, and still runs the command", async () => {
  const { sent, give } = service();
  give();
  draw(<CommandButton command={PLAN.review} given={{ goal: "g-1" }} label="Review again (2 left)" doing="Asking for the review…" />);
  fireEvent.click(screen.getByRole("button", { name: "Review again (2 left)" }));
  await waitFor(() => expect(sent).toEqual([{ url: "/v1/goals/g-1/plan/review", method: "POST", body: "" }]));
});
