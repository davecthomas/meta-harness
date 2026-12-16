import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { proseOnce } from "./proseOnce";
import { theme } from "../../theme";
import { NextSteps, type NextStepsRead } from "./NextSteps";
import { changed, forget } from "../../data";
import { fakeTime, pass } from "../../testClock";
import { WRITING_MS } from "../narratives/api";
import { useNeedsYou } from "../overview/needsYou";

// The console's frame shows the one list of needs on every page (the Inbox), so the store reads it again
// whenever a send changes it.
function Frame() {
  useNeedsYou();
  return null;
}

afterEach(() => vi.unstubAllGlobals());

const STEP = { id: "abc123abc123", title: "Make the header logo readable", why: "The plan listed the logo's size as a gap.", statement: "Size the header's logo so its name reads.", goal: null };
const OTHER = { id: "def456def456", title: "Rename the text the services write", why: "The specification left it out.", statement: "Rename the product in pull request text.", goal: { id: "g-9", title: "Rename service text", status: "planning" } };

function read(more: Partial<NextStepsRead> = {}): NextStepsRead {
  return { steps: [], written_at: null, started: [], continues: null, budget_usd: "40.00", enabled: true, stale: false, why: "", writing: false, ...more };
}

// The panel over a fake API. answer: what each GET answers, by its address. Returns what was asked.
function show(answer: (url: string, n: number) => unknown, props: { ended: boolean; planning?: boolean; autonomy?: "ask" | "standard" | "full" | "yolo" }) {
  const asked: { url: string; method: string }[] = [];
  let gets = 0;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    asked.push({ url, method });
    const body = method === "POST" ? { goal_id: "g-new", already: false } : url === "/v1/needs" ? { needs: [], informs: [] } : /^\/v1\/(tasks|goals)\?/.test(url) ? { tasks: [], goals: [], total: 0 } : answer(url, gets++);
    const failed = body instanceof Error;
    return Promise.resolve(new Response(JSON.stringify(failed ? { detail: body.message } : body), { status: failed ? 503 : 200, headers: { "Content-Type": "application/json" } }));
  });
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={["/goals/g-1"]}>
        <Routes>
          <Route path="/goals/g-1" element={<NextSteps goalId="g-1" {...props} />} />
          <Route path="/goals/g-new" element={<div>the new goal's page</div>} />
        </Routes>
        <Frame />
      </MemoryRouter>
    </MantineProvider>,
  );
  return asked;
}

test("an ended goal shows its next steps by itself, each one click from a new goal", async () => {
  const asked = show(() => read({ steps: [STEP, OTHER], written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  const [first, second] = await screen.findAllByTestId("next-step");
  proseOnce(document.body);
  expect(asked[0]).toEqual({ url: "/v1/goals/g-1/next-steps", method: "GET" });
  expect(within(first).getByText("Make the header logo readable")).toBeTruthy();
  expect(within(first).getByText("The plan listed the logo's size as a gap.")).toBeTruthy();
  // A step already started shows its goal, not the button.
  expect(within(second).queryByRole("button", { name: "Start a goal from this" })).toBeNull();
  expect(within(second).getByRole("link", { name: "Open the goal started from this" }).getAttribute("href")).toBe("/goals/g-9");
  // What the one click does is said before it is pressed.
  expect(screen.getByTestId("next-steps-says").textContent).toContain("with a budget of $40.00. Muxxy plans it first, which costs money. No task runs until you approve the plan.");

  const button = within(first).getByRole("button", { name: "Start a goal from this" });
  fireEvent.click(button);
  // Busy from the press, in the same frame.
  expect(button.textContent).toBe("Starting…");

  expect(await screen.findByText("the new goal's page")).toBeTruthy();
  expect(asked).toContainEqual({ url: "/v1/goals/g-1/next-steps/abc123abc123/goal", method: "POST" });
  // The new goal's plan needs the operator, so what needs them is read again at once.
  const started = asked.findIndex((a) => a.method === "POST");
  expect(asked.slice(started + 1)).toContainEqual({ url: "/v1/needs", method: "GET" });
});

test("a running goal writes none until asked, then says it is working and shows them once they are written", async () => {
  let written = false;
  const asked = show((url) => (url.endsWith("write=false") ? read() : written ? read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }) : read({ writing: true })), { ended: false });

  fireEvent.click(await screen.findByRole("button", { name: "Suggest next steps now" }));

  const steps = asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps"));
  expect(steps[0].url).toBe("/v1/goals/g-1/next-steps?write=false");
  expect((await screen.findByTestId("next-steps-writing")).textContent).toContain("which takes a few seconds");
  expect(asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps"))[1].url).toBe("/v1/goals/g-1/next-steps");
  // The planner wrote them: the stream says the goal changed (next_steps_written), and the store reads them.
  written = true;
  await act(() => changed({ kinds: ["goal"], goal: "g-1" }));
  await waitFor(() => expect(screen.getByTestId("next-step")).toBeTruthy());
});

test("a running goal asked for steps it cannot have says why, and offers no button that would ask again", async () => {
  const over = "narratives and next steps have used today's $1.00 limit. Raise it in Configuration, Planning, or look again tomorrow";
  show((url) => (url.endsWith("write=false") ? read() : read({ why: over })), { ended: false });

  fireEvent.click(await screen.findByRole("button", { name: "Suggest next steps now" }));

  expect((await screen.findByTestId("next-steps-why")).textContent).toContain("Raise it in Configuration, Planning");
  expect(screen.queryByRole("button", { name: "Suggest next steps now" })).toBeNull();
});

// A write that fails records no event, so no goal change follows it: only the next read says why.
const FAILED = "they couldn't be written just now. Open this again in a minute";
const nextStepReads = (asked: { url: string }[]) => asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps")).length;

test("steps whose write failed say why on the next read, with no change to the goal, and are then read no more", async () => {
  // Only the test moves the clock, so each read takes the next answer.
  fakeTime();
  const kept = { steps: [STEP], written_at: "2026-11-23T10:00:00Z", stale: true };
  const asked = show((_url, n) => (n === 0 ? read({ ...kept, writing: true }) : read({ ...kept, why: FAILED })), { ended: true });

  await screen.findByTestId("next-steps-writing");
  expect(nextStepReads(asked)).toBe(1);
  await pass(WRITING_MS);

  expect(nextStepReads(asked)).toBe(2);
  expect(screen.queryByTestId("next-steps-writing")).toBeNull();
  expect(screen.getByTestId("next-steps-stale").textContent).toContain("Open this again in a minute");
  // Said: no more reads on a pace.
  await pass(WRITING_MS * 10);
  expect(nextStepReads(asked)).toBe(2);
});

test("with no steps stored, a write that failed says why in place of the spinner, and no read starts another write on a pace", async () => {
  fakeTime();
  // The read still answers, with what Muxxy's records say is left, and says why it has no steps.
  const asked = show((_url, n) => (n === 0 ? read({ writing: true }) : read({ why: FAILED })), { ended: true });

  await screen.findByTestId("next-steps-writing");
  await pass(WRITING_MS);

  expect((await screen.findByTestId("next-steps-why")).textContent).toBe(`No next steps to show yet: ${FAILED[0].toUpperCase()}${FAILED.slice(1)}.`);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByTestId("next-steps-writing")).toBeNull();
  // A read on the pace would ask for a new write, a model call: the store's own read again, later, is the only one.
  const told = nextStepReads(asked);
  await pass(WRITING_MS * 10);
  expect(nextStepReads(asked)).toBe(told);
});

test("an ended goal with nothing left to suggest says so, and one that cannot be read says what to do", async () => {
  show(() => read({ written_at: "2026-11-23T10:00:00Z" }), { ended: true });
  expect((await screen.findByTestId("next-steps-none")).textContent).toBe("I found nothing in this goal's records that calls for more work.");
  cleanup();
  forget();

  show(() => new Error("there are no next steps to show yet: ask again in a minute"), { ended: true });
  expect((await screen.findByRole("alert")).textContent).toContain("ask again in a minute");
});

test("a goal being planned says only where it came from", async () => {
  show(() => read({ continues: { id: "g-0", title: "Muxxy branding" } }), { ended: false, planning: true });
  expect((await screen.findByRole("link", { name: "Muxxy branding" })).getAttribute("href")).toBe("/goals/g-0");
  expect(screen.queryByRole("button")).toBeNull();
});

test("a met goal with no recommended step still offers a follow-on goal", async () => {
  show(() => read({ written_at: "2026-11-23T10:00:00Z" }), { ended: true });

  expect(await screen.findByTestId("next-steps-none")).toBeTruthy();
  const link = screen.getByRole("link", { name: "Add follow-on goal" });
  expect(link.getAttribute("href")).toBe("/goals/new?step=3&from=describe&follow=g-1");
});

test("a follow-on goal is offered when next steps are turned off", async () => {
  show(() => read({ enabled: false }), { ended: true });

  expect((await screen.findByRole("link", { name: "Add follow-on goal" })).getAttribute("href")).toContain("follow=g-1");
});

test("a goal that is still running offers no follow-on goal", async () => {
  const asked = show(() => read({ enabled: false }), { ended: false });
  await waitFor(() => expect(asked.filter((a) => a.url.startsWith("/v1/goals/g-1/next-steps")).length).toBe(1));
  expect(screen.queryByRole("link", { name: "Add follow-on goal" })).toBeNull();
});

test("under a goal that approves its own plan, a goal started here is said to approve its plan itself", async () => {
  show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true, autonomy: "yolo" });

  await screen.findByTestId("next-step");
  const says = screen.getByTestId("next-steps-says").textContent ?? "";
  expect(says).toContain("At YOLO it approves the plan itself and starts the tasks.");
  expect(says).not.toContain("until you approve");
});

test("a goal that cannot be started from a step says why beside the button, which is given back", async () => {
  show(() => read({ steps: [STEP], written_at: "2026-11-23T10:00:00Z" }), { ended: true });
  const button = await screen.findByRole("button", { name: "Start a goal from this" });
  const answered = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    init?.method === "POST"
      ? Promise.resolve(new Response(JSON.stringify({ detail: "The goal's budget is spent. Raise it, then start this step." }), { status: 409, headers: { "Content-Type": "application/json" } }))
      : answered(url, init),
  );
  fireEvent.click(button);
  expect(button.textContent).toBe("Starting…");
  expect((await screen.findByTestId("action-failed")).textContent).toContain("The goal's budget is spent. Raise it, then start this step.");
  expect(screen.getByRole("button", { name: "Start a goal from this" }).hasAttribute("disabled")).toBe(false);
});
