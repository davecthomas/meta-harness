import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, expect, test, vi } from "vitest";
import { MemoryRouter } from "react-router-dom";
import { theme } from "../../theme";
import { fakeTime, pass } from "../../testClock";
import { changed } from "../../data";
import { WRITING_MS } from "./api";
import { Narrative } from "./Narrative";

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

const PERSONAS = { personas: [{ id: "product", label: "Product" }, { id: "developer", label: "Developer" }], enabled: true };

function show(answers: Record<string, unknown>) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(url);
    const body = url === "/v1/overview/personas" ? PERSONAS : answers[url];
    if (body === undefined) return Promise.resolve(new Response(JSON.stringify({ detail: "there is no narrative to show yet: open this again in a minute" }), { status: 503, headers: { "Content-Type": "application/json" } }));
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Narrative title="Narrative" goalId="g-1" />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

const read = (persona: string, text: string, more: Record<string, unknown> = {}) => ({ persona, label: persona, text, written_at: "2026-11-22T10:00:00Z", stale: false, why: "", ...more });

test("a narrative is read only when asked for, for the reader picked from the planner's list", async () => {
  const asked = show({
    "/v1/goals/g-1/narrative?persona=product": read("product", "Users can now export their data."),
    "/v1/goals/g-1/narrative?persona=developer": read("developer", "The export endpoint merged in two pull requests."),
  });
  // Folded: opening the page asks for nothing, so it writes nothing.
  expect(asked).toEqual([]);

  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));

  expect((await screen.findByTestId("narrative-text")).textContent).toBe("Users can now export their data.");
  fireEvent.click(screen.getByRole("radio", { name: "Developer" }));
  await waitFor(() => expect(screen.getByTestId("narrative-text").textContent).toBe("The export endpoint merged in two pull requests."));
  expect(asked).toEqual(["/v1/overview/personas", "/v1/goals/g-1/narrative?persona=product", "/v1/goals/g-1/narrative?persona=developer"]);
  // The reader chosen is the one offered next time.
  expect(localStorage.getItem("mh:narrative-persona")).toBe("developer");
});

test("Copy puts the narrative on the clipboard, and says so", async () => {
  const written: string[] = [];
  vi.stubGlobal("navigator", { clipboard: { writeText: (text: string) => { written.push(text); return Promise.resolve(); } } });
  show({ "/v1/goals/g-1/narrative?persona=product": read("product", "Users can now export their data.") });
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));

  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));

  expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
  expect(written).toEqual(["Users can now export their data."]);
});

test("a browser that refuses the clipboard is told apart, and the text stays to copy by hand", async () => {
  vi.stubGlobal("navigator", { clipboard: { writeText: () => Promise.reject(new DOMException("Write permission denied.", "NotAllowedError")) } });
  show({ "/v1/goals/g-1/narrative?persona=product": read("product", "Users can now export their data.") });
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));

  fireEvent.click(await screen.findByRole("button", { name: "Copy" }));

  expect(await screen.findByText("This browser would not copy it. Select the text above and copy it by hand.")).toBeTruthy();
  expect(screen.getByTestId("narrative-text").textContent).toBe("Users can now export their data.");
  expect(screen.queryByText(/could not be reached/)).toBeNull();
});

test("readers that cannot be listed say why once, with the page's next step above the alert's own", async () => {
  vi.stubGlobal("fetch", () => Promise.resolve(new Response(JSON.stringify({ detail: "The planner is restarting. Try again." }), { status: 503, headers: { "Content-Type": "application/json" } })));
  render(<MantineProvider theme={theme}><MemoryRouter><Narrative title="Narrative" goalId="g-1" /></MemoryRouter></MantineProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));

  const alert = await screen.findByTestId("error-alert");
  expect(alert.textContent).toContain("The readers could not be listed: The planner is restarting.");
  expect(alert.textContent).toContain("Close this and open it again.");
  expect(alert.textContent).not.toContain("..");
  expect(screen.getByRole("button", { name: "Reload to try again" })).toBeTruthy();
});

test("a narrative older than its goal says so, and one that cannot be read says what to do", async () => {
  const old = show({ "/v1/goals/g-1/narrative?persona=product": read("product", "An earlier state.", { stale: true, why: "it could not be written just now" }) });
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));
  await screen.findByText(/It is out of date\./);
  expect(screen.getByTestId("narrative").textContent).toContain("It is out of date. It could not be written just now");
  expect(old.length).toBe(2);
});

test("with no narrative stored and none written, the reason and what to do are shown", async () => {
  show({});
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));
  expect((await screen.findByRole("alert")).textContent).toContain("open this again in a minute");
});

// Serves the narrative from a list of answers, one per read, the last one again after that, and counts its reads.
// An Error is a read the planner refused, with its message as the reason.
function writing(...answers: unknown[]) {
  let reads = 0;
  vi.stubGlobal("fetch", (url: string) => {
    const body = url === "/v1/overview/personas" ? PERSONAS : answers[Math.min(reads++, answers.length - 1)];
    const failed = body instanceof Error;
    return Promise.resolve(new Response(JSON.stringify(failed ? { detail: body.message } : body), { status: failed ? 503 : 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter>
        <Narrative title="Narrative" goalId="g-1" />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Narrative" }));
  return () => reads;
}

test("the store reads a narrative on its pace while it is being written, and stops once it is there", async () => {
  // Only the test moves the clock, so each read takes the next answer.
  fakeTime();
  const reads = writing(
    read("product", "", { writing: true, written_at: null }),
    read("product", "", { writing: true, written_at: null }),
    read("product", "Users can now export their data.", { writing: false }),
  );

  expect((await screen.findByTestId("narrative-writing")).textContent).toContain("AI is writing it");
  expect(screen.queryByText(/No goal is running/)).toBeNull();
  expect(reads()).toBe(1);
  await pass(WRITING_MS);
  expect(reads()).toBe(2);
  expect(screen.getByTestId("narrative-writing")).toBeTruthy();
  await pass(WRITING_MS);
  expect(reads()).toBe(3);
  expect(screen.getByTestId("narrative-text").textContent).toBe("Users can now export their data.");
  expect(screen.queryByTestId("narrative-writing")).toBeNull();
  // Written: no more reads on a pace.
  await pass(WRITING_MS * 10);
  expect(reads()).toBe(3);
});

test("with no narrative stored, a write that failed says why in place of the spinner, and no read starts another write on a pace", async () => {
  fakeTime();
  const reads = writing(read("product", "", { writing: true, written_at: null }), new Error("it couldn't be written just now. Open this again in a minute"));
  await screen.findByTestId("narrative-writing");
  await pass(WRITING_MS);

  expect((await screen.findByRole("alert")).textContent).toContain("Open this again in a minute");
  expect(screen.queryByTestId("narrative-writing")).toBeNull();
  // A read on the pace would ask for a new write, a model call: the store's own read again, later, is the only one.
  const told = reads();
  await pass(WRITING_MS * 10);
  expect(reads()).toBe(told);
});

test("a narrative written shows as soon as the planner says so", async () => {
  const reads = writing(read("product", "", { writing: true, written_at: null }), read("product", "Users can now export their data.", { writing: false }));
  await screen.findByTestId("narrative-writing");

  // narrative_written is a report about the goal.
  await act(() => changed({ kinds: ["report"], goal: "g-1" }));

  expect(screen.getByTestId("narrative-text").textContent).toBe("Users can now export their data.");
  expect(reads()).toBe(2);
});

test("a change to another goal's work leaves the narrative alone", async () => {
  const reads = writing(read("product", "Users can now export their data."));
  await screen.findByTestId("narrative-text");

  await act(() => changed({ kinds: ["task"], goal: "g-2", task: "t-9" }));
  expect(reads()).toBe(1);
  // A change to this goal's work reads it again: that read is what asks the planner for a new one.
  await act(() => changed({ kinds: ["task"], goal: "g-1", task: "t-1" }));
  expect(reads()).toBe(2);
});
