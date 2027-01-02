import { describe as suite, expect, it } from "vitest";
import type { MhEvent } from "./api";
import { timeWithSeconds } from "./display";
import { textOf } from "./code/parts";
import { describe, fold, taskOf } from "./terminal";

// Each line's stamp: the event's time in the viewer's own time zone, as display.ts writes it.
const AT = timeWithSeconds("2026-11-07T20:00:01.000+00:00");

function event(event_type: string, payload: Record<string, unknown>, extra: Partial<MhEvent> = {}): MhEvent {
  return {
    position: 1,
    event_id: "e",
    event_type,
    time_utc: "2026-11-07T20:00:01.000+00:00",
    source: "run",
    actor: null,
    run_id: null,
    task_id: "t-1",
    payload,
    ...extra,
  };
}

suite("terminal lines", () => {
  it("says that a change waits for an approval, and what each person decided on it", () => {
    const words = (type: string, payload: Record<string, unknown> = {}) => describe(event(type, payload, { actor: "dave@example.com" }))?.text.slice(AT.length + 1);
    expect(words("approval_waits", { ended: "" })).toBe("waits for an approval");
    expect(words("approval_given", { yolo: true })).toBe("dave@example.com approved the change, by YOLO");
    expect(words("approval_review_asked")).toBe("dave@example.com asked for another review");
    expect(words("approval_sent_back")).toBe("dave@example.com sent the change back");
    expect(words("approval_ended", { why: "The change got a new commit." })).toBe("the approval ended: The change got a new commit.");
  });

  it("says that a run starts again on another server", () => {
    const text = "This run's server stopped or was removed. Muxxy starts the run again by itself on another server, from the files it had at the start.";
    expect(describe(event("run_moved", { from_server: "mh-server-1", to_server: "control", said: { kind: "run_moved", text, wordings: { "casual.low": text, "balanced.medium": text } } }))).toMatchObject({ kind: "warn", text: `${AT} ${text}` });
  });

  it("shows a tool call as a person reads it: a command as typed, a file tool with its file", () => {
    expect(describe(event("tool_call", { tool: "write", args: { path: "hello.txt" } }))?.text).toBe(`${AT} write hello.txt`);
    expect(describe(event("tool_call", { tool: "bash", args: { command: "cd console && npm test" } }))?.text).toBe(`${AT} $ cd console && npm test`);
    expect(describe(event("tool_call", { tool: "grep", args: { pattern: "Said", path: "src" } }))?.text).toBe(`${AT} grep Said in src`);
    // Arguments the harness cut to a preview of their JSON still show their command.
    const cut = { truncated: true, chars: 5341, preview: '{"command":"cd /workspace && python3 - <<\'E\'\\nimport re\\n' };
    expect(describe(event("tool_call", { tool: "bash", args: cut }))?.text).toBe(`${AT} $ cd /workspace && python3 - <<'E'\nimport re\n`);
  });

  it("shows output with its own line breaks, its first lines open and the rest folded", () => {
    const short = describe(event("tool_result", { output: "ok\n2 passed" }));
    expect(short).toMatchObject({ position: 1, kind: "result", text: `${AT}\n  ok\n  2 passed` });
    expect([short?.detail, short?.folded]).toEqual([undefined, undefined]);
    const text = Array.from({ length: 10 }, (_, n) => `line ${n + 1}`).join("\n");
    const long = describe(event("tool_result", { output: { truncated: true, chars: text.length + 500, preview: text } }));
    expect(long?.text).toBe(`${AT}\n  line 1\n  line 2\n  line 3\n  line 4\n  line 5\n  line 6\n  … 4 more lines`);
    expect(long?.detail).toBe("line 7\nline 8\nline 9\nline 10\n… 500 more characters were not kept");
    expect(long?.folded).toBe(true);
    expect(long?.text).not.toContain('"preview"');
  });

  it("shows the model's words as they come, and a turn's words once", () => {
    expect(describe(event("model_text", { turn: 3, text: "Checking the failing test first." }))?.text).toBe(`${AT} Checking the failing test first.`);
    expect(describe(event("turn_finished", { text: "Checking the failing test first.", text_shown: true }))).toBeNull();
    expect(describe(event("turn_finished", { text: "From an older run." }))?.kind).toBe("text");
  });

  it("marks a failed tool result as an error", () => {
    expect(describe(event("tool_result", { output: "boom", is_error: true }))?.kind).toBe("error");
  });

  it("names a check that fails on the default branch too apart from the change's own failures", () => {
    const passed = describe(event("pull_request_checks", { head_sha: "d778a1925124", state: "passed", failed: [], inherited: ["lint"] }));
    expect(passed).toMatchObject({ kind: "status", text: `${AT} checks passed at d778a19: lint fails on the default branch too` });
    expect(describe(event("pull_request_checks", { head_sha: "d778a1925124", state: "failed", failed: ["tests"], inherited: ["lint"] }))?.text)
      .toBe(`${AT} checks failed at d778a19: tests. lint fails on the default branch too`);
    expect(describe(event("pull_request_checks", { head_sha: "d778a1925124", state: "passed", failed: [] }))?.text).toBe(`${AT} checks passed at d778a19`);
    expect(describe(event("merge_checks", { state: "passed", failed: [], inherited: ["lint", "e2e"] }))?.text)
      .toBe(`${AT} merge commit's checks passed: lint and e2e fail on the default branch too`);
  });

  it("names the checks that stopped, and says why in the server's words where Muxxy started one again", () => {
    const stopped = { name: "Console web app", stop: "time_limit", reason: "The job has exceeded the maximum execution time of 10m0s", limit_seconds: 600 };
    expect(describe(event("pull_request_checks", { head_sha: "d778a1925124", state: "stopped", failed: [], cause: "check_stopped", stopped: [stopped] }))?.text)
      .toBe(`${AT} checks stopped at d778a19: Console web app`);
    expect(describe(event("merge_checks", { state: "passed", failed: [], cause: "check_stopped", stopped: [stopped] }))?.text)
      .toBe(`${AT} merge commit's checks passed: Console web app stopped`);
    expect(describe(event("pull_request_checks", { head_sha: "d778a1925124", state: "replaced", failed: [], head: "e889b2036235" }))?.text)
      .toBe(`${AT} checks at d778a19 replaced: the checks of e889b20 decide`);
    // The wait's start, in the words of its said.py kind (checks_started).
    const start = { situation: "checks_stopped", remedy: "start_checks", try: 1, of: 1, outcome: "started", because: "Console web app stopped at its 10-minute time limit", did: "Muxxy started it again", next: "If a check stops again, Muxxy tells you", checks: ["Console web app"] };
    expect(describe(event("remedy_applied", start))?.text).toBe(`${AT} Console web app stopped at its 10-minute time limit. Muxxy started it again.`);
    // The Task Manager's own remedies are not the terminal's.
    expect(describe(event("remedy_applied", { ...start, remedy: "restart_checks" }, { actor: "supervisor" }))).toBeNull();
    expect(describe(event("remedy_applied", { ...start, remedy: "review" }, { actor: "supervisor" }))).toBeNull();
  });

  it("leaves out events a terminal does not show", () => {
    expect(describe(event("debug_ping", { n: 1 }))).toBeNull();
    expect(describe(event("turn_finished", { text: "" }))).toBeNull();
  });

  it("shows a run's prompt as one line, named by its template, that holds the full text", () => {
    const line = describe(event("run_prompt", { run_id: "t-1:run-1", kind: "task", template: "repo-task-v1", prompt: "Fix the bug.\n\nChecks: pytest" }));
    expect(line).toMatchObject({ position: 1, kind: "info", text: `${AT} prompt (repo-task-v1)`, detail: "Fix the bug.\n\nChecks: pytest" });
    expect(textOf(line!.detailParts!)).toBe(line!.detail);
    expect(describe(event("tool_call", { tool: "read", args: {} }))?.detail).toBeUndefined();
  });

  it("names the AGENTS.md files a run follows, and any the limit cut or left out", () => {
    const files = [{ path: "AGENTS.md", blob: "a" }, { path: "src/AGENTS.md", blob: "b" }];
    expect(describe(event("run_guidance", { run_id: "t-1:run-1", base: "0123456789abcdef", files, left_out: [], cut: [] }))?.text)
      .toBe(`${AT} follows AGENTS.md, src/AGENTS.md at 0123456789ab`);
    expect(describe(event("run_guidance", { run_id: "r", base: "b", files: [files[0]], left_out: ["src/AGENTS.md"], cut: ["AGENTS.md"] }))?.text)
      .toBe(`${AT} follows AGENTS.md at b (AGENTS.md cut at 32 KB, src/AGENTS.md left out)`);
  });

  it("finds the task from a run id", () => {
    expect(taskOf(event("model_call", {}, { task_id: null, run_id: "t-9:run-2" }))).toBe("t-9");
  });

  it("names the model alone in a reason a service recorded with its harness pair", () => {
    const reason = "review round 1 by harness:pi-review/claude:claude-opus-5-6 came back clean; it waits for an operator";
    const said = "review round 1 by claude-opus-5-6 came back clean; it waits for an operator";
    expect(describe(event("task_status_changed", { from: "running", to: "ready", reason }))?.text).toContain(`status running → ready: ${said}`);
    expect(describe(event("task_held", { reason }))?.text).toContain(`held: ${said}`);
    expect(describe(event("review_hold", { reason }))?.text).toContain(`review held for an operator: ${said}`);
    expect(describe(event("run_finished", { status: "FAILED", end_reason: "error", error: "harness:pi-lean/claude:claude-opus-5-6 is not set up" }))?.text).toContain(": claude-opus-5-6 is not set up");
  });

  it("folds turn, spend, model and status", () => {
    const facts = [
      event("turn_started", { turn: 3 }),
      event("model_call", { usd: 0.002, engine: "claude", model: "haiku" }),
      event("model_call", { usd: 0.003, engine: "claude", model: "haiku" }),
      event("task_status_changed", { from: "running", to: "ready" }),
    ].reduce(fold, { turn: 0, usd: 0, model: "", status: null });
    expect(facts.turn).toBe(3);
    expect(facts.usd).toBeCloseTo(0.005);
    expect(facts.model).toBe("haiku");
    expect(facts.status).toBe("ready");
    // The exact version that answered, once an event names it: on the tile and on the call's line.
    const exact = event("model_call", { engine: "claude", model: "haiku", model_version: "haiku-20251001" });
    expect(fold(facts, exact).model).toBe("haiku-20251001");
    expect(describe(exact)?.text).toContain(" model haiku-20251001  ");
  });
});

it("a failed model call shows its error and leaves the model and spend as they were", async () => {
  const ok = { position: 1, event_id: "a", event_type: "model_call", time_utc: "2026-11-10T10:00:00Z", source: "", actor: null, run_id: null, task_id: "t", payload: { engine: "claude", model: "claude-opus-5-5", usd: 2.13, input_tokens: 1, output_tokens: 1, latency_ms: 5 } };
  const failed = { ...ok, position: 2, payload: { latency_ms: 40, error: "HTTP Gateway answered 400", error_code: null } };
  const facts = [ok, failed].reduce(fold, { turn: 0, usd: 0, model: "", status: null });
  expect(facts.model).toBe("claude-opus-5-5");
  expect(facts.usd).toBeCloseTo(2.13);
  expect(describe(failed)?.text).toContain("model call failed after <1 s: HTTP Gateway answered 400");
  expect(describe(failed)?.kind).toBe("error");
});
