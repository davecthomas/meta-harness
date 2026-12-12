import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import type { MhEvent } from "../../api";
import { theme } from "../../theme";
import { Decisions, decisionOf } from "./Decisions";

afterEach(() => vi.unstubAllGlobals());

const ev = (event_type: string, payload: Record<string, unknown>, actor: string | null = null): MhEvent =>
  ({ position: 1, event_id: event_type, event_type, time_utc: "2026-11-21T20:00:00Z", source: "", actor, run_id: null, task_id: "t-1", payload }) as MhEvent;

test("each decision says what it was about, who decided and what they decided", () => {
  expect(decisionOf(ev("task_routed", { tier: "complex", method: "classifier", confidence: 0.82, candidates: ["harness:pi-careful/claude:claude-opus-5-5"] }))).toEqual({
    kind: "Choosing a model",
    by: "The classifier model",
    what: "Sent the task to the complex tier, 82% sure. It runs first on pi-careful · claude-opus-5-5",
  });
  // The classifier that picked the tier is named, a fallback too, when Muxxy recorded it.
  expect(decisionOf(ev("task_routed", { tier: "simple", method: "classifier", confidence: 0.9, candidates: [], classifier: "jev:jev-latest" })).by).toBe("jev:jev-latest");
  expect(decisionOf(ev("task_routed", { tier: "standard", method: "default", candidates: [] })).by).toBe("Muxxy's routing rules (default)");
  expect(decisionOf(ev("pull_request_reviewed", { round: 3, verdict: "changes", findings: 1, reviewer: "harness:pi-review/openai-responses:gpt-6-sol" }))).toEqual({
    kind: "Reviewing a pull request",
    by: "pi-review · gpt-6-sol",
    what: "Asked for changes in review 3: 1 problem found",
  });
  expect(decisionOf(ev("pull_request_reviewed", { round: 1, verdict: "clean", findings: 0, reviewer: "harness:pi-review/claude:claude-opus-5-5" })).what).toBe("Approved it, in review 1");
  expect(decisionOf(ev("remedy_applied", { did: "split it into 2 smaller issues", because: "the issue is too large for one pull request." }, "planner"))).toEqual({
    kind: "Fixing a stuck task",
    by: "The Goal Planner",
    what: "split it into 2 smaller issues, because the issue is too large for one pull request",
  });
});

test("the list holds decisions only, each in columns, and a kind picked reads only that kind", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (url: string) => {
    asked.push(decodeURIComponent(url));
    const reviewed = ev("pull_request_reviewed", { round: 2, verdict: "clean", findings: 0, reviewer: "harness:pi-review/claude:claude-opus-5-5" });
    return Promise.resolve(new Response(JSON.stringify({ events: [reviewed] }), { status: 200, headers: { "Content-Type": "application/json" } }));
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Decisions /></MemoryRouter></MantineProvider>);

  const row = await screen.findByTestId("decision");
  expect([...row.querySelectorAll("td")].slice(2).map((td) => td.textContent)).toEqual(["Reviewing a pull request", "pi-review · claude-opus-5-5", "Approved it, in review 2"]);
  expect(screen.getByText("Decided by")).toBeTruthy();
  // A run ending and a merge are results, not decisions: they are not read here.
  expect(asked[0]).toContain("event_type=task_routed,pull_request_reviewed,remedy_applied");
  expect(asked[0]).not.toContain("attempt_finished");
  fireEvent.click(screen.getByText("Choosing a model"));
  await waitFor(() => expect(asked.at(-1)).toContain("event_type=task_routed&"));
});

test("another kind keeps the decisions shown until its answer lands", async () => {
  let release!: () => void;
  const out = new Promise<void>((done) => (release = done));
  vi.stubGlobal("fetch", async (url: string) => {
    const routing = decodeURIComponent(url).includes("event_type=task_routed&");
    if (routing) await out;
    const shown = routing
      ? ev("task_routed", { tier: "simple", method: "default", candidates: [] })
      : ev("pull_request_reviewed", { round: 2, verdict: "clean", findings: 0, reviewer: "harness:pi-review/claude:claude-opus-5-5" });
    return new Response(JSON.stringify({ events: [shown] }), { status: 200, headers: { "Content-Type": "application/json" } });
  });
  render(<MantineProvider theme={theme}><MemoryRouter><Decisions /></MemoryRouter></MantineProvider>);

  expect((await screen.findByTestId("decision")).textContent).toContain("Reviewing a pull request");
  fireEvent.click(screen.getByText("Choosing a model"));
  expect(screen.getByTestId("decision").textContent).toContain("Reviewing a pull request");
  release();
  await waitFor(() => expect(screen.getByTestId("decision").textContent).toContain("Muxxy's routing rules"));
});
