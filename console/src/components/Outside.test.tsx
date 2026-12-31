import { act, cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { OutsideSystem } from "../api";
import { leaks } from "../said";
import { theme } from "../theme";
import { changed, READ_AGAIN_MS, streamIs } from "../data";
import { forgetOutside, goalBadge, heldBy, heldWords, noticeWords, OutsideNotice, systemName, WaitsOnOutside, waitsWords } from "./Outside";

// The one notice for an outside system that is down, and the one calm state for what it holds.

const ACTIONS: OutsideSystem = { id: "github_actions", name: "GitHub Actions", since: "2026-12-02T10:00:00Z", says: "GitHub Actions is down, so checks on pull requests are not starting.", url: "https://www.githubstatus.com", held: 3 };
const MODELS: OutsideSystem = { id: "anthropic", name: "Anthropic", since: "2026-12-02T11:00:00Z", says: "Anthropic's API is refusing calls, so runs are waiting to start.", held: 0 };

function respond(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

// The service's answer to GET /v1/outside, changed by a test as it goes.
let answer: () => Promise<Response>;
beforeEach(() => {
  forgetOutside();
  answer = () => respond({ down: [], checked_at: "" });
  vi.stubGlobal("fetch", (url: string) => (url === "/v1/outside" ? answer() : respond({ detail: "not stubbed" }, 404)));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const show = (node: React.ReactNode) => render(<MantineProvider theme={theme}>{node}</MantineProvider>);

test("with every system up there is no notice", async () => {
  show(<OutsideNotice />);
  await act(async () => undefined);
  expect(screen.queryByTestId("outside-notice")).toBeNull();
});

test("a system that is down gets one calm line: what it means, since when, how much waits on it, and its own status page", async () => {
  answer = () => respond({ down: [ACTIONS, MODELS], checked_at: "" });
  show(<OutsideNotice />);
  const notice = await screen.findByTestId("outside-notice");
  // Calm: blue, never the red or orange of something to act on.
  expect(notice.getAttribute("style") ?? "").toMatch(/-blue-/);
  expect(notice.getAttribute("style") ?? "").not.toMatch(/-(red|orange|yellow)-/);
  const actions = screen.getByTestId("outside-github_actions").textContent ?? "";
  expect(actions).toMatch(/^GitHub Actions is down, so checks on pull requests aren't starting\. Since .+\. 3 items wait on it\. GitHub Actions status$/);
  expect(screen.getByRole("link", { name: "GitHub Actions status" }).getAttribute("href")).toBe("https://www.githubstatus.com");
  // Nothing held, and no page of its own: neither is said.
  const models = screen.getByTestId("outside-anthropic").textContent ?? "";
  expect(models).not.toMatch(/wait on it/);
  expect(screen.queryByRole("link", { name: "Anthropic status" })).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

test("a read that fails keeps the last reading, and with none yet treats nothing as down", async () => {
  vi.useFakeTimers();
  answer = () => respond({ detail: "the planner did not answer" }, 404);
  show(<OutsideNotice />);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  expect(screen.queryByTestId("outside-notice")).toBeNull();

  // A read that failed is read again a while later.
  answer = () => respond({ down: [ACTIONS], checked_at: "" });
  await act(async () => vi.advanceTimersByTimeAsync(READ_AGAIN_MS));
  expect(screen.getByTestId("outside-notice")).toBeTruthy();

  // The stream says an outside system changed, and this read fails: the last reading stays.
  answer = () => respond({ detail: "the planner did not answer" }, 404);
  await act(() => changed({ kinds: ["outside"] }));
  expect(screen.getByTestId("outside-notice")).toBeTruthy();

  // The notice goes when the stream says the system is back.
  answer = () => respond({ down: [], checked_at: "" });
  await act(() => changed({ kinds: ["outside"] }));
  expect(screen.queryByTestId("outside-notice")).toBeNull();
});

test("with the stream up and nothing changing, the systems are read once in an hour", async () => {
  // The planner tells each outage's start and end as an event, so no page reads them on a pace.
  vi.useFakeTimers();
  let reads = 0;
  answer = () => {
    reads += 1;
    return respond({ down: [ACTIONS], checked_at: "" });
  };
  act(() => streamIs(true));
  show(<OutsideNotice />);
  await act(async () => vi.advanceTimersByTimeAsync(10));
  await act(async () => vi.advanceTimersByTimeAsync(60 * 60 * 1000));
  expect(reads).toBe(1);
  await act(() => changed({ kinds: ["outside"] }));
  expect(reads).toBe(2);
});

test("heldBy reads the served fields: a task's standing, a goal's standing, a repo's health, and an issue's task", () => {
  const task = { standing: { owner: "outside", system: "github_actions" } };
  expect(heldBy(task)).toBe("github_actions");
  expect(heldBy({ standing: { owner: "operator", system: "github_actions" } })).toBeNull();
  expect(heldBy({ standing: { state: "needs_you", outside: "github_actions" } as never })).toBe("github_actions");
  expect(heldBy({ standing: { state: "needs_you", outside: null } as never })).toBeNull();
  expect(heldBy({ held_by: "github_actions" })).toBe("github_actions");
  expect(heldBy({ held_by: null })).toBeNull();
  expect(heldBy({ task_id: "t-1" }, { "t-1": task })).toBe("github_actions");
  expect(heldBy({ task_id: "t-2" }, { "t-1": task })).toBeNull();
  expect(heldBy({ task_id: null }, { "t-1": task })).toBeNull();
  expect(heldBy(null)).toBeNull();
  // An owner of outside that names no system still holds the task.
  expect(heldBy({ standing: { owner: "outside" } })).toBeTruthy();
  // Never from a status or a reason's words: nothing but those fields is read.
  expect(heldBy({ status: "failed", status_reason: "GitHub Actions is having an outage", standing: null } as never)).toBeNull();
});

test("a goal an outside system holds shows that as its status, whatever its own", () => {
  expect(goalBadge({ status: "stalled", started_at: "x", standing: { outside: "github_actions" } as never })).toBe("waits_outside");
  expect(goalBadge({ status: "stalled", started_at: "x", standing: { outside: null } as never })).toBe("stalled");
  // A goal that stopped after its plan waits, paused, for Build this plan: it reads as Planned, not as never started.
  expect(goalBadge({ status: "paused", started_at: null, standing: null, ending: "planned" })).toBe("planned");
  expect(goalBadge({ status: "paused", started_at: null, standing: null, ending: null })).toBe("not_started");
  expect(goalBadge({ status: "paused", started_at: null, standing: null })).toBe("not_started");
});

test("what waits on a system names it as a person knows it, and never by its id", async () => {
  answer = () => respond({ down: [ACTIONS], checked_at: "" });
  show(<><WaitsOnOutside system="github_actions" /><WaitsOnOutside system="some_other_system" size="xs" /></>);
  await screen.findByText("Waiting on GitHub Actions. Nothing needed from you.");
  expect(screen.getByText("Waiting on an outside service. Nothing needed from you.")).toBeTruthy();
  expect(document.body.textContent).not.toContain("some_other_system");
});

test("a system with trouble short of an outage names what waits on it, and no page says it is down", async () => {
  answer = () => respond({ down: [], trouble: [ACTIONS], checked_at: "" });
  show(<><OutsideNotice /><WaitsOnOutside system="github_actions" /></>);
  await screen.findByText("Waiting on GitHub Actions. Nothing needed from you.");
  expect(screen.queryByTestId("outside-notice")).toBeNull();
});

test("every string the notice and the waiting state can show is plain words", () => {
  // What a service could send as a system's sentence, at its worst: written for a log.
  const logged: OutsideSystem = { ...ACTIONS, says: "GitHub GET /repos/o/r/actions/runs answered 503: {\"message\": \"Service Unavailable\"} at 06daae279d3d (github_actions outage_detected)" };
  const shown = [
    ...[ACTIONS, MODELS, logged, { ...ACTIONS, held: 1 }, { ...ACTIONS, held: 0 }].map(noticeWords),
    heldWords(1),
    heldWords(12),
    waitsWords(systemName("github_actions", [ACTIONS])),
    waitsWords(systemName("anthropic", [MODELS])),
    // A system the reading does not hold, and an id that would leak if it were shown.
    waitsWords(systemName("github_actions", [])),
    waitsWords(systemName("outside", [])),
  ];
  for (const text of shown) expect(leaks(text), text).toEqual([]);
  expect(shown.join(" ")).not.toMatch(/github_actions|\/repos\/|503|06daae279d3d/);
});
