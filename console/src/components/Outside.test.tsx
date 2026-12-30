import { cleanup, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { OutsideSystem } from "../api";
import { leaks } from "../said";
import { theme } from "../theme";
import { forgetOutside, goalBadge, heldBy, systemName, WaitsOnOutside, waitsWords } from "./Outside";

// The one calm state for what an outside system holds. The notice about the outage itself is a condition's
// (NoticesFor.test.tsx).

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

test("a system with trouble short of an outage names what waits on it", async () => {
  answer = () => respond({ down: [], trouble: [ACTIONS], checked_at: "" });
  show(<WaitsOnOutside system="github_actions" />);
  await screen.findByText("Waiting on GitHub Actions. Nothing needed from you.");
});

test("every string the waiting state can show is plain words", () => {
  const shown = [
    waitsWords(systemName("github_actions", [ACTIONS])),
    waitsWords(systemName("anthropic", [MODELS])),
    // A system the reading does not hold, and an id that would leak if it were shown.
    waitsWords(systemName("github_actions", [])),
    waitsWords(systemName("outside", [])),
  ];
  for (const text of shown) expect(leaks(text), text).toEqual([]);
  expect(shown.join(" ")).not.toMatch(/github_actions/);
});
