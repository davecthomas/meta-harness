import type { MhEvent } from "./api";
import { moneyText, usd } from "./money";

export type LineKind =
  | "turn" | "model" | "tool" | "result" | "file" | "text" | "status" | "warn" | "error" | "info";

export interface Line {
  position: number;
  kind: LineKind;
  text: string;
  // The run the event belongs to, if any.
  run?: string | null;
  // Text the line opens to, shown collapsed under it: a run's full prompt.
  detail?: string;
}

function short(value: unknown, n: number): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > n ? text.slice(0, n) + "…" : text;
}

// How one event reads in a terminal, or null for events a terminal leaves out.
export function describe(e: MhEvent): Line | null {
  const p = e.payload ?? {};
  const line = (kind: LineKind, text: string): Line => ({ position: e.position, kind, text: `${e.time_utc.slice(11, 19)} ${text}` });
  switch (e.event_type) {
    case "task_created": return line("info", `task created from ${p.external_ref}`);
    case "task_status_changed": return line("status", `status ${p.from} → ${p.to}${p.reason ? ": " + moneyText(String(p.reason)) : ""}`);
    case "task_admitted": return line("info", "admitted by the scheduler");
    case "task_held": return line("warn", `held: ${moneyText(String(p.reason ?? ""))}`);
    case "task_routed": return line("info", `routed to tier ${p.tier} (${p.method}): ${(p.candidates ?? []).join(", ")}`);
    case "run_prompt": return { ...line("info", `prompt (${p.template})`), detail: String(p.prompt ?? "") };
    case "turn_started": return line("turn", `── turn ${p.turn} ──`);
    case "model_call":
      // A call that failed carries its error, and no model, tokens or cost.
      if (!p.model) return line("error", `model call failed after ${p.latency_ms ?? "?"}ms: ${short(p.error ?? p.error_code ?? "no answer", 240)}`);
      return line("model", `model ${modelName(p)}  in ${p.input_tokens}  out ${p.output_tokens}  ${usd(p.usd)}  ${p.latency_ms}ms`);
    case "tool_call": return line("tool", `$ ${p.tool} ${short(p.args ?? {}, 160)}`);
    case "tool_result": return line(p.is_error ? "error" : "result", `  ${short(p.output ?? "", 240)}`);
    case "file_changed": return line("file", `M ${p.path}`);
    case "tests_run": return line(p.passed === false ? "error" : "result", `tests ${short(p, 200)}`);
    case "guardrail_blocked": return line("error", `guardrail blocked ${short(p, 200)}`);
    case "compacted": return line("info", "context compacted");
    case "plan_updated": return line("info", `plan: ${(p.steps ?? []).map((s: { step: string; status: string }) => `${s.status === "done" ? "[x]" : s.status === "in_progress" ? "[>]" : "[ ]"} ${s.step}`).join("  ")}`);
    case "turn_finished": return p.text ? line("text", String(p.text)) : null;
    case "run_finished": return line(p.status === "FINISHED" ? "status" : "error", `run ${p.status} (${p.end_reason ?? ""})${p.error ? ": " + p.error : ""}`);
    // A wait for the code host's checks prints nothing while it lasts, so its start and its end are said.
    case "attempt_finished": {
      const pushed = p.tier === "fix" && p.decision === "finished" ? ". Its changes go to the pull request, and the code host's checks run on them: several minutes with nothing to print" : "";
      return line("status", `attempt ${p.attempt} on ${p.candidate}: ${p.decision}, ${usd(p.spent_usd)}${pushed}`);
    }
    case "pull_request_opened": return line("status", `pull request ${p.pr_url} opened. Waiting for the code host's checks: several minutes with nothing to print`);
    case "pull_request_checks": return line(p.state === "failed" ? "error" : "status", `checks ${p.state}${p.head_sha ? ` at ${String(p.head_sha).slice(0, 7)}` : ""}${(p.failed ?? []).length ? `: ${p.failed.join(", ")}` : ""}`);
    case "pull_request_reviewed": return line("status", `review round ${p.round}: ${p.verdict === "clean" ? "clean" : `${p.findings} finding${p.findings === 1 ? "" : "s"}, changes asked`}`);
    case "security_reviewed": return line(p.passed ? "status" : "error", `security review ${p.passed ? "passed" : "did not pass"}: ${p.summary ?? ""}`);
    case "pull_request_merged": return line("status", `merged as ${String(p.merge_sha ?? "").slice(0, 7)}. Waiting for the merge commit's checks`);
    case "merge_checks": return line(p.state === "failed" ? "error" : "status", `merge commit's checks ${p.state}${(p.failed ?? []).length ? `: ${p.failed.join(", ")}` : ""}`);
    case "task_cancel_requested": return line("warn", `cancel requested: ${p.reason}`);
    case "budget_hold": return line("warn", `held for budget: ${moneyText(String(p.reason ?? ""))}`);
    case "review_hold": return line("warn", `review held for an operator: ${p.reason}`);
    case "finding_dismissed": return line("info", `${e.actor ?? "operator"} dismissed finding ${p.finding} of round ${p.round}: ${p.reason}`);
    case "review_proceeded": return line("info", `${e.actor ?? "operator"}: send round ${p.round} to its fix run now`);
    case "budget_decision": return line("info", `${e.actor ?? "operator"}: ${p.action === "end" ? "end the task" : p.max_usd ? `raise the spend limit to ${usd(p.max_usd)}` : "look at the budget again"}`);
    case "operator_message": return line("warn", `${e.actor ?? "operator"}: ${p.when === "stop" ? "stop after this turn" : `${p.text} (${p.when === "after_stop" ? "after it stops" : "next turn"})`}`);
    case "operator_message_delivered": return line("info", `operator message delivered (${p.when})`);
    default: return null;
  }
}

// A model call's model, as <engine>:<model> when the event names the engine.
function modelName(p: Record<string, any>): string {
  return p.engine ? `${p.engine}:${p.model}` : String(p.model);
}

// The task an event belongs to: its task_id, or the task part of its run id (<task id>:run-<n>).
export function taskOf(e: MhEvent): string | null {
  if (e.task_id) return e.task_id;
  if (e.run_id) return e.run_id.split(":")[0];
  return null;
}

// What a tile shows above its terminal, folded from the task's events.
export interface TileFacts {
  turn: number;
  usd: number;
  model: string;
  status: string | null;
}

export function fold(facts: TileFacts, e: MhEvent): TileFacts {
  const p = e.payload ?? {};
  switch (e.event_type) {
    case "turn_started": return { ...facts, turn: Number(p.turn) || facts.turn };
    case "model_call": return { ...facts, usd: facts.usd + (Number(p.usd) || 0), model: p.model ? modelName(p) : facts.model };
    case "task_status_changed": return { ...facts, status: p.to };
    default: return facts;
  }
}
