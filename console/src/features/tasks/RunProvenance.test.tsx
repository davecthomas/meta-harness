import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import { expect, test } from "vitest";
import type { MhEvent } from "../../api";
import { theme } from "../../theme";
import { originText, provenanceOf, RunProvenance, runNumber } from "./RunProvenance";

const ev = (position: number, payload: Record<string, unknown>, eventId = `e-${position}`): MhEvent => ({
  position,
  event_id: eventId,
  event_type: "run_provenance",
  time_utc: "2026-11-20T00:00:00Z",
  source: "run",
  actor: null,
  run_id: String(payload.run_id),
  task_id: "t",
  payload,
});

const EVENTS: MhEvent[] = [
  ev(30, { run_id: "t:run-2", attempt: 2, kind: "review", candidate: "harness:pi-review/openai-responses:gpt-6-sol", follows: "t:run-1", workflow: 1, parent_task_id: "t-plan" }),
  ev(10, { run_id: "t:run-1", attempt: 1, kind: "task", candidate: "harness:pi-careful/claude:claude-opus-5-5", follows: null, workflow: 1, parent_task_id: "t-plan" }),
  // The same event read twice, as the first page and the full read both bring it.
  ev(10, { run_id: "t:run-1", attempt: 1, kind: "task", candidate: "harness:pi-careful/claude:claude-opus-5-5", follows: null, workflow: 1 }, "e-10"),
  ev(50, { run_id: "t:run-3", attempt: 3, kind: "fix", candidate: "harness:pi-careful/claude:claude-opus-5-5", follows: "t:run-2", workflow: 3 }),
  { ...ev(60, { run_id: "t:run-3" }), event_type: "run_prompt" },
];

test("each run's provenance, oldest first and once each", () => {
  const origins = provenanceOf(EVENTS);
  expect(origins.map((o) => [o.runId, o.kind, o.follows])).toEqual([
    ["t:run-1", "task", null],
    ["t:run-2", "review", "t:run-1"],
    ["t:run-3", "fix", "t:run-2"],
  ]);
  expect(runNumber("t:run-12")).toBe(12);
  expect(runNumber("nope")).toBeNull();
});

test("a run's provenance reads as a sentence", () => {
  const [first, review, fix] = provenanceOf(EVENTS);
  expect(originText(first)).toBe("Run 1, the task's own run, following no earlier run");
  expect(originText(review)).toBe("Run 2, a review run, after run 1");
  expect(originText(fix)).toBe("Run 3, a fix run, after run 2, after 2 retries of the task");
  expect(originText({ ...fix, workflow: 2 })).toBe("Run 3, a fix run, after run 2, after one retry of the task");
});

test("the task page lists each run and links the task that made this one", () => {
  render(<MantineProvider theme={theme}><MemoryRouter><RunProvenance events={EVENTS} /></MemoryRouter></MantineProvider>);
  expect(screen.getAllByTestId("run-origin")).toHaveLength(3);
  expect(screen.getByRole("link", { name: "t-plan" }).getAttribute("href")).toBe("/tasks/t-plan");
  // Each run names its model alone: the pair the event recorded shows nowhere, a hover included.
  expect(screen.getAllByTestId("candidate-name").map((name) => name.textContent)).toEqual(["claude-opus-5-5", "gpt-6-sol", "claude-opus-5-5"]);
  expect(screen.getByTestId("run-provenance").innerHTML).not.toMatch(/pi-(review|careful)|openai-responses/);
});

test("a task with no recorded run shows nothing here", () => {
  render(<MantineProvider theme={theme}><MemoryRouter><RunProvenance events={[]} /></MemoryRouter></MantineProvider>);
  expect(screen.queryByTestId("run-provenance")).toBeNull();
  expect(screen.getByText("Not recorded for this task's runs")).toBeTruthy();
});

const at = (position: number, type: string, runId: string, time: string): MhEvent => ({
  ...ev(position, { run_id: runId, attempt: 1, kind: "task", candidate: "c", follows: null, workflow: 1 }),
  event_type: type,
  time_utc: time,
});
const show = (events: MhEvent[]) => {
  render(<MantineProvider theme={theme}><MemoryRouter><RunProvenance events={events} /></MemoryRouter></MantineProvider>);
  return screen.getAllByTestId("run-origin").map((n) => n.textContent ?? "");
};

test("each run's line shows its start and end, with the date and time zone", () => {
  const [line] = show([
    at(1, "run_provenance", "t:run-1", "2026-12-03T12:00:00Z"),
    at(2, "run_prompt", "t:run-1", "2026-12-03T12:10:00Z"),
  ]);
  expect(line).toContain(" · ");
  const [start, end] = line.split(" · ")[1].split(" to ");
  expect(start).toMatch(/2026/);
  expect(start).toMatch(/[A-Z]{2,}|GMT/);
  expect(end).not.toMatch(/2026/);
  expect(end).toMatch(/\d:\d\d/);
});

test("a run that ends on a later day shows both dates", () => {
  const [line] = show([
    at(1, "run_provenance", "t:run-1", "2026-12-03T12:00:00Z"),
    at(2, "run_prompt", "t:run-1", "2026-12-06T12:00:00Z"),
  ]);
  const [start, end] = line.split(" · ")[1].split(" to ");
  expect(start).toMatch(/Dec 3, 2026/);
  expect(end).toMatch(/Dec 6, 2026/);
});

test("a run with no later event is still running", () => {
  const [line] = show([at(1, "run_provenance", "t:run-1", "2026-12-03T12:00:00Z")]);
  expect(line).toMatch(/still running/);
});
