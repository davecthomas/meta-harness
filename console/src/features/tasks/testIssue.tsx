import { act, render } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { vi } from "vitest";
import type { MhEvent } from "../../api";
import { theme } from "../../theme";
import type { LaneRun } from "./api";
import { TaskPage } from "./TaskPage";

// One issue's task page for a test, over a fake service that answers from `world`: its planning runs, its build, their
// events and the issue's row. A test changes the world while the page is open, then says what changed (data.ts changed).

export const ISSUE = { ref: "github:o/r#7", title: "Add a dark mode" };
const START = Date.parse("2027-01-01T10:00:00Z");
// A time so many seconds after the first planning run was made.
export const when = (seconds: number): string => new Date(START + seconds * 1000).toISOString();

let position = 0;
export const ev = (task: string, event_type: string, seconds: number, payload: Record<string, unknown> = {}, run_id: string | null = null): MhEvent => ({
  position: ++position, event_id: String(position), event_type, time_utc: when(seconds), source: "", actor: null, run_id, task_id: task, payload,
});

// A planning run's events: it waits, works, keeps its issue whole, writes its summary, and its plan is saved 48 seconds in.
export const planning = (id = "p", from = 0): MhEvent[] => [
  ev(id, "task_created", from, { status: "queued", task_type: "plan", external_ref: `plan:g:${id}` }),
  ev(id, "task_status_changed", from + 2, { from: "queued", to: "running" }),
  ev(id, "run_prompt", from + 2, { kind: "task", run_id: `${id}:run-1`, prompt: "Plan it" }, `${id}:run-1`),
  ev(id, "issue_planned", from + 20, { ref: ISSUE.ref, decision: "keep" }, `${id}:run-1`),
  ev(id, "plan_summarized", from + 30, { summary: "One change does it.", gaps: [], notes: [] }, `${id}:run-1`),
  ev(id, "attempt_finished", from + 40, { attempt: 1, tier: "plan", candidate: "", decision: "finished", spent_usd: "0.64" }, `${id}:run-1`),
  ev(id, "plan_saved", from + 48, { goal_id: "g", version: 52, drafts: 0 }),
  ev(id, "task_status_changed", from + 48, { from: "running", to: "closed", reason: "The planning run finished" }),
];
// A build's events until its run works, and its failure.
export const building = (from = 348): MhEvent[] => [
  ev("b", "task_created", from, { status: "queued" }),
  ev("b", "task_status_changed", from + 5, { from: "queued", to: "running" }),
  ev("b", "run_prompt", from + 5, { kind: "task", run_id: "b:run-1", prompt: "Build it" }, "b:run-1"),
];
export const failing = (at = 900): MhEvent[] => [
  ev("b", "attempt_finished", at, { attempt: 1, tier: "complex", candidate: "", decision: "failed", spent_usd: "3.67" }, "b:run-1"),
  ev("b", "task_status_changed", at, { from: "running", to: "failed", reason: "tests failed" }),
];

const standing = (over: object) => ({ owner: "workflow", situation: "working", reason: "", ask: null, since: when(0), checked_at: when(0), attempts: 0, last_error: null, moves: [], recommended: null, saw: "", ...over });
// What the Task API serves beside each status: whether the task has ended, and how it stands.
const SERVED: Record<string, object> = {
  queued: { ended: false },
  running: { ended: false },
  closed: { ended: true, standing: standing({ over: true }) },
  failed: { ended: true, standing: standing({ owner: "operator", over: true, situation: "failed", reason: "tests failed", moves: ["retry", "cancel"], recommended: "retry" }) },
};
const row = (id: string, status: string, over: object) => ({
  id, title: ISSUE.title, repo: "o/r", status, shown: status, pr_url: null, external_ref: ISSUE.ref, task_type: "feature", depends_on: [], goal_id: "g", status_reason: null,
  acceptance_checks: [], created_at: when(0), updated_at: when(0), ...SERVED[status], ...over,
});
export const runTask = (status: string, id = "p", over: object = {}) => row(id, status, { title: "Plan the goal", task_type: "plan", external_ref: `plan:g:${id}`, ...over });
export const buildTask = (status: string, over: object = {}) => row("b", status, { created_at: when(348), ...over });
export const laneRun = (id = "p", from = 0, to: number | null = 48, over: Partial<LaneRun> = {}): LaneRun => ({
  task_id: id, kind: "plan", version: to === null ? null : 52, started_at: when(from), ended_at: to === null ? null : when(to), given: [{ ...ISSUE, task_id: null }], created: [], ...over,
});

export interface World {
  tasks: Record<string, object>;
  // What the lanes read answers: a status other than 200 is a read that failed.
  lanes: { runs: LaneRun[]; issue?: typeof ISSUE; task_id?: string | null; left?: string | null } | number;
  events: MhEvent[];
  // The issue's row, as the Board's card draws it.
  issue?: object;
  // What each task has spent, as its spend report's total.
  spend?: Record<string, string>;
  // What any other read answers, by its path.
  others?: Record<string, unknown>;
}
// The issue's answer, for these runs and this build.
export const issueLanes = (runs: LaneRun[], task_id: string | null = null, left: string | null = null): World["lanes"] => ({ issue: ISSUE, task_id, runs, left });

const totals = (usd: string) => ({ usd, by_kind: {}, runs: 1, turns: 1, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0 });

// One GET's answer. A path the page only draws a little from is answered with nothing in it.
function answer(world: World, url: URL): { body: unknown; status: number } {
  const ok = (body: unknown) => ({ body, status: 200 });
  const task = /^\/v1\/tasks\/(\w+)$/.exec(url.pathname)?.[1];
  const spent = /^\/v1\/tasks\/(\w+)\/spend$/.exec(url.pathname)?.[1];
  const list = (name: string) => (url.searchParams.get(name) ?? "").split(",").filter(Boolean);
  if (task) return world.tasks[task] ? ok(world.tasks[task]) : { body: { detail: "no such task" }, status: 404 };
  if (spent) {
    const usd = world.spend?.[spent];
    const runs = usd ? [{ run_id: `${spent}:run-1`, attempt: 1, kind: "task", candidate: "", turns: 1, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0, usd, status: "FINISHED" }] : [];
    return ok({ task_id: spent, max_usd: "10", runs, totals: totals(usd ?? "0") });
  }
  if (url.pathname === "/v1/goals/g/lanes") return typeof world.lanes === "number" ? { body: { detail: "no" }, status: world.lanes } : ok(world.lanes);
  if (url.pathname === "/v1/goals/g/issues") return ok({ issues: world.issue ? [{ ref: ISSUE.ref, title: ISSUE.title, repo: "o/r", state: "open", depends_on: [], ...world.issue }] : [], states_checked_at: when(0), states_complete: true });
  if (url.pathname === "/v1/goals/g") return ok({ id: "g", title: "The goal", issues: [], repos: ["o/r"] });
  if (/^\/v1\/goals\/g\/plan\/versions\/\d+$/.test(url.pathname)) return ok({ version: 52, plan: { drafts: [] } });
  if (url.pathname === "/v1/pulls/b/checks") return ok({ repo: "o/r", number: 9, sha: "abc1234", of: "pull_request", state: "passed", passed: 0, failed: [], total: 0, usual_seconds: null, checks: [] });
  if (world.others?.[url.pathname]) return ok(world.others[url.pathname]);
  if (url.pathname === "/v1/events") {
    const types = list("event_type");
    const before = Number(url.searchParams.get("before_position") ?? Infinity);
    const found = world.events.filter((e) => list("task_id").includes(e.task_id!) && (!types.length || types.includes(e.event_type)) && e.position < before);
    return ok({ events: types.length ? found : found.slice(-Number(url.searchParams.get("limit"))), latest_position: position, next_position: position });
  }
  return ok({ base: "", ticket: null, rounds: [], events: [], conditions: [], needs: [], goals: [], total: 0 });
}

// Opens the page. phone: at a phone's width. Gives the address the page is at now, and the live stream, which sends an
// event only to a page that asked for its task's from before it.
export function openIssue(world: World, at: string, phone = false) {
  const streams: { url: URL; live: boolean; heard?: (message: { lastEventId: string; data: string }) => void }[] = [];
  vi.stubGlobal("EventSource", class {
    static CLOSED = 2;
    stream: (typeof streams)[number];
    constructor(url: string) {
      this.stream = { url: new URL(url, "http://console.test"), live: true };
      streams.push(this.stream);
    }
    addEventListener(_: string, heard: (message: { lastEventId: string; data: string }) => void) { this.stream.heard = heard; }
    close() { this.stream.live = false; }
  });
  if (phone) vi.stubGlobal("matchMedia", (query: string) => ({ matches: query.includes("max-width"), media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} }));
  const asked: string[] = [];
  vi.stubGlobal("fetch", (input: string) => {
    asked.push(input);
    const { body, status } = answer(world, new URL(input, "http://console.test"));
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  });
  const place = { now: "" };
  function Place() {
    const { pathname, search } = useLocation();
    place.now = pathname + search;
    return null;
  }
  render(
    <MantineProvider theme={theme}>
      <MemoryRouter initialEntries={[at]}>
        <Place />
        <Routes><Route path="/tasks/:taskId" element={<TaskPage />} /></Routes>
      </MemoryRouter>
    </MantineProvider>,
  );
  const say = (events: MhEvent[]) => act(() => {
    world.events = [...world.events, ...events];
    for (const event of events) for (const stream of streams) {
      if (stream.live && (stream.url.searchParams.get("task_id") ?? "").split(",").includes(event.task_id!)) stream.heard?.({ lastEventId: String(event.position), data: JSON.stringify(event) });
    }
  });
  return { place, asked, streams, say };
}
