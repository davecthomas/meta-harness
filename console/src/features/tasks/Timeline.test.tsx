import { fireEvent, render, screen, within } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { expect, test } from "vitest";
import type { MhEvent } from "../../api";
import { dateTimeWithZone } from "../../display";
import { theme } from "../../theme";
import { Timeline, entries } from "./Timeline";

let n = 0;
const ev = (event_type: string, payload: Record<string, unknown>): MhEvent => ({
  position: ++n, event_id: String(n), event_type, time_utc: "2026-11-10T10:00:00Z", source: "", actor: null, run_id: "t:run-1", task_id: "t", payload,
});

const EVENTS = [
  ev("task_routed", { tier: "standard", candidates: ["harness:pi-lean/claude:claude-sonnet-5"] }),
  ev("turn_started", { turn: 1 }),
  ev("model_call", { engine: "claude", model: "claude-sonnet-5", input_tokens: 900, output_tokens: 40, usd: 0.012, latency_ms: 800 }),
  ev("tool_call", { tool_call_id: "c1", tool: "bash", args: { command: "uv run pytest -q" } }),
  ev("tool_result", { tool_call_id: "c1", tool: "bash", is_error: false, output: "12 passed", duration_ms: 3100 }),
  ev("tool_call", { tool_call_id: "c2", tool: "edit", args: { path: "src/app.py" } }),
  ev("tool_result", { tool_call_id: "c2", tool: "edit", is_error: true, output: "no match", duration_ms: 4 }),
  ev("file_changed", { path: "src/app.py" }),
  ev("turn_finished", { turn: 1, text: "I ran the tests; they pass." }),
  ev("run_finished", { status: "FINISHED", end_reason: "done" }),
];

test("events become turns with their model calls, tool calls and files, between status lines", () => {
  const list = entries(EVENTS);
  expect(list.map((e) => e.kind)).toEqual(["status", "turn", "status"]);
  const turn = list[1] as Extract<ReturnType<typeof entries>[number], { kind: "turn" }>;
  expect(turn.text).toBe("I ran the tests; they pass.");
  expect(turn.tools.map((t) => [t.tool, t.ok])).toEqual([["bash", true], ["edit", false]]);
  expect(turn.files).toEqual(["src/app.py"]);
});

test("a tool row opens to its arguments and output", () => {
  render(
    <MantineProvider theme={theme}>
      <Timeline events={EVENTS} />
    </MantineProvider>,
  );
  const turn = screen.getByTestId("turn-1");
  expect(within(turn).getByText("I ran the tests; they pass.")).toBeTruthy();
  expect(within(turn).getByText(/900 in · 40 out/)).toBeTruthy();
  fireEvent.click(within(turn).getByText("uv run pytest -q"));
  expect(within(turn).getByText("12 passed")).toBeTruthy();
});

test("a model call opens to the exact version that answered, when, and its request ID, and a failed one to what it has", () => {
  const at = "2026-12-26T15:04:05Z";
  const known = { model_version: "claude-sonnet-5-20260301", served_by: "claude:claude-sonnet-5", provider: "anthropic", at, request_id: "0b3f8c1d2e4a", response_id: "msg_1", fell_back: false };
  render(
    <MantineProvider theme={theme}>
      <Timeline
        events={[
          ev("turn_started", { turn: 1 }),
          ev("model_call", { engine: "claude", model: "claude-sonnet-5", input_tokens: 900, output_tokens: 40, usd: 0.012, latency_ms: 800, ...known }),
          ev("model_call", { latency_ms: 5000, error: "The provider timed out.", served_by: "", at, request_id: "9f2e7a6b5c4d" }),
          ev("model_call", { engine: "claude", model: "claude-sonnet-5", input_tokens: 100, output_tokens: 4, usd: 0.001, latency_ms: 80 }),
        ]}
      />
    </MantineProvider>,
  );
  const turn = screen.getByTestId("turn-1");
  const [answered, failed, old] = within(turn).getAllByTestId("said-details");
  expect(answered.textContent).toBe(`Modelclaude-sonnet-5-20260301${dateTimeWithZone(at)}Request ID 0b3f8c1d2e4a`);
  expect(failed.textContent).toBe(`Details${dateTimeWithZone(at)}Request ID 9f2e7a6b5c4d`);
  expect(old.textContent).toBe("Modelclaude-sonnet-5");
  expect(turn.textContent).not.toContain("msg_1");
});

test("a hold says the task waits, and keeps the scheduler's reason, with its paths and IDs, for Details", () => {
  const [item] = entries([ev("task_held", { reason: "repo area docs of o/r is held by t-1", kind: "repo_area" })]);
  expect(item.kind === "status" && item.text).toBe("Waiting its turn");
  expect(item.kind === "status" && item.hidden).toBe("repo area docs of o/r is held by t-1");
});

test("the scheduler's hold and its admission show as items", () => {
  const list = entries([ev("task_held", { reason: "goal g-1 is paused", kind: "goal_status" }), ev("task_admitted", { repo: "o/r", areas: [] })]);
  expect(list.map((e) => (e.kind === "status" ? e.text : e.kind))).toEqual([
    "Waiting its turn",
    "The task's turn came, so its run starts",
  ]);
});

test("a route's models and an attempt's model are kept for Details by name alone, and the line says what happened", () => {
  const list = entries([
    // Two profiles that run one model name it once.
    ev("task_routed", { tier: "standard", candidates: ["harness:pi-careful/claude:claude-opus-5-5", "harness:pi-lean/claude:claude-opus-5-5", "harness:pi-lean/openai-responses:gpt-6-sol"] }),
    ev("attempt_finished", { attempt: 1, candidate: "harness:pi-careful/claude:claude-opus-5-5", decision: "finished", spent_usd: "0.40" }),
  ]);
  const [routed, attempt] = list.map((e) => (e.kind === "status" ? e : null));
  expect(routed?.text).toBe("Routed to tier standard");
  expect(routed?.hidden).toBe("claude-opus-5-5, gpt-6-sol");
  expect(attempt?.text).toBe("Attempt 1: finished, $0.40");
  expect(attempt?.hidden).toBe("claude-opus-5-5");
});

test("an opened call shows the readable view first, the switch shows its raw JSON, and a long output folds", () => {
  const long = Array.from({ length: 9 }, (_, n) => `row ${n + 1}`).join("\n");
  const events = [
    ev("turn_started", { turn: 1 }),
    ev("tool_call", { tool_call_id: "c1", tool: "bash", args: { command: "echo a\necho b" } }),
    ev("tool_result", { tool_call_id: "c1", tool: "bash", is_error: false, output: long, duration_ms: 300 }),
  ];
  render(
    <MantineProvider theme={theme}>
      <Timeline events={events} />
    </MantineProvider>,
  );
  const turn = screen.getByTestId("turn-1");
  fireEvent.click(within(turn).getByText("$ echo a (2 lines)"));
  expect(within(turn).getByTestId("tool-call").textContent).toContain("echo a\necho b");
  expect(within(turn).getByText(/row 6/)).toBeTruthy();
  expect(within(turn).queryByText(/row 7/)).toBeNull();
  fireEvent.click(within(turn).getByText("3 more lines"));
  expect(within(turn).getByText(/row 9/)).toBeTruthy();
  fireEvent.click(within(turn).getByText("Raw JSON"));
  expect(within(turn).getByText(/"command": "echo a\\necho b"/)).toBeTruthy();
});
