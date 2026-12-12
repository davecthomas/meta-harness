import { fireEvent, screen } from "@testing-library/react";
import { expect, vi } from "vitest";
import { NOTHING_CHANGED } from "./action";

// How a test shows that a control keeps the console's rule (AGENTS.md, Console): busy from the press until the
// page shows the result, and a failure beside it that says what to do next. The test draws the real control with
// data that shows it, and presses it here. A stand-in button proves nothing about the page that draws it.

// The reason a held send is refused with, unless the test gives one.
export const REFUSED = "The service refused it.";

// The sends held open, and the ways to answer them.
export interface Held {
  // Each send held so far, as "METHOD path", in the order sent.
  sent: string[];
  // Lets the oldest held send through to the fetch the test stubbed before, so its fake service answers it.
  pass: () => void;
  // Refuses every send still held, with the service's reason.
  refuse: (reason?: string) => void;
}

// Holds every send open until the test answers it. Reads still go to the fetch the test stubbed before, so a fake
// service keeps answering them while a send waits.
export function holdSends(): Held {
  const service = globalThis.fetch;
  const held: { input: RequestInfo | URL; init?: RequestInit; answer: (response: Promise<Response>) => void }[] = [];
  const sent: string[] = [];
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const method = (init?.method ?? "GET").toUpperCase();
    if (method === "GET" || method === "HEAD") return service(input, init);
    sent.push(`${method} ${String(input).split("?")[0]}`);
    return new Promise<Response>((answer) => held.push({ input, init, answer: (response) => answer(response) }));
  });
  return {
    sent,
    pass: () => {
      const oldest = held.shift();
      oldest?.answer(service(oldest.input, oldest.init));
    },
    refuse: (reason = REFUSED) => {
      for (const one of held.splice(0)) {
        one.answer(Promise.resolve(new Response(JSON.stringify({ detail: reason }), { status: 409, headers: { "Content-Type": "application/json" } })));
      }
    },
  };
}

// Whether a control shows that it is busy. ActionButton marks aria-busy. A button drawn loading, such as
// ConfirmButton's own, marks data-loading.
export function isBusy(control: HTMLElement): boolean {
  return control.getAttribute("aria-busy") === "true" || control.getAttribute("data-loading") === "true";
}

export interface Press {
  // What the control says while it is busy, when it says something (ActionButton's `doing`).
  doing?: string;
  // How the control is pressed: a click, unless it commits another way.
  press?: (control: HTMLElement) => void;
  // How many sends go through before the next one is refused, for a press that sends several.
  pass?: number;
  // The service's reason for the refusal.
  reason?: string;
  // What the failure says to do next. For a plain refusal, that nothing changed.
  next?: string;
  // Finds the failure. By default, ActionButton's failure on the page.
  failure?: () => Promise<HTMLElement>;
  // The part of the page the failure must show in. By default, the box around the control: its parent or the
  // box that holds its parent (ActionButton's wrapper, or ConfirmButton's dialog body).
  beside?: HTMLElement;
}

// Presses the control with its sends held open. The control is busy in the same frame, and stays busy while the
// send waits. The send is then refused. The reason shows beside the control, with what to do next, and nowhere
// else. Returns the failure, and each send the press made.
export async function pressRefused(control: HTMLElement, options: Press = {}): Promise<{ failure: HTMLElement; sent: string[] }> {
  const held = holdSends();
  const passed = options.pass ?? 0;
  (options.press ?? fireEvent.click)(control);
  expect(isBusy(control), "the control is busy in the same frame as the press").toBe(true);
  if (options.doing) expect(control.textContent).toContain(options.doing);
  for (let n = 0; n < passed; n++) {
    await vi.waitFor(() => expect(held.sent.length).toBeGreaterThan(n));
    held.pass();
  }
  await vi.waitFor(() => expect(held.sent.length, "the press sent something").toBeGreaterThan(passed));
  expect(isBusy(control), "the control stays busy while its send waits").toBe(true);
  held.refuse(options.reason);
  const failure = await (options.failure ?? (() => screen.findByTestId("action-failed")))();
  expect(failure.textContent).toContain(options.reason ?? REFUSED);
  expect(failure.textContent).toContain(options.next ?? NOTHING_CHANGED);
  const box = options.beside ?? control.parentElement?.parentElement ?? control;
  expect(box.contains(failure), "the failure shows beside the control").toBe(true);
  const testId = failure.getAttribute("data-testid");
  if (testId) expect(screen.getAllByTestId(testId), "the failure shows once").toHaveLength(1);
  expect(isBusy(control), "the control is free again once the failure shows").toBe(false);
  return { failure, sent: held.sent };
}
