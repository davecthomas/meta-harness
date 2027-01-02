import type { MhEvent } from "./api";
import { modelName, modelNames, modelsNamed, money, moneyText, number, timeWithSeconds } from "./display";
import { markdownParts, textOf, type Part } from "./code/parts";
import { callModel, callParts, fileShown, modelCallText, outputParts, outputText, sent, type OutputText, type Shown } from "./toolCalls";
import { checksAgainWords, mergedOnApproval, withBaseFailures } from "./features/tasks/path";
import { sayServed, type Served } from "./said";
import type { ChecksPayload, MergeChecksPayload } from "./features/tasks/api";

export type LineKind =
  | "turn" | "model" | "tool" | "result" | "file" | "text" | "status" | "warn" | "error" | "info";

export interface Line {
  position: number;
  kind: LineKind;
  text: string;
  // The run the event belongs to, if any.
  run?: string | null;
  // The task the event belongs to, for a page that shows several tasks' lines.
  task?: string | null;
  // Text the line opens to, shown under it: a run's full prompt, or the rest of a command's output.
  detail?: string;
  // Starts closed, as a long output does; a prompt starts open.
  folded?: boolean;
  // `text` and `detail` in parts, when some of either is code, for its colors (code/Code.tsx).
  parts?: Part[];
  detailParts?: Part[];
  // The tool call the line shows, with what it prints, and the call an output answers. An output's parts wait for the
  // two to meet (partsOf).
  call?: { id: string; shown: Shown };
  answers?: string;
  output?: { time: string; found: OutputText };
}

function short(value: unknown, n: number): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > n ? text.slice(0, n) + "…" : text;
}

// What a commit's checks found, after a colon: the change's failures, then those the default branch has too, and the
// checks that stopped by name. Why each stopped is the server's to say: the status line that ends the task on it, and
// the line for a check Muxxy started again, carry its words.
function checksFound(p: ChecksPayload | MergeChecksPayload): string {
  const stopped = (p.stopped ?? []).map((c) => c.name).join(", ");
  const named = p.state === "stopped" ? stopped : stopped && `${stopped} stopped`;
  const found = [withBaseFailures((p.failed ?? []).join(", "), p.inherited), named].filter(Boolean).join(". ");
  return found ? `: ${found}` : "";
}

// A pull request's checks at a commit: how they ended, and for checks a newer commit holds, which commit that is.
function checksLine(p: ChecksPayload): string {
  const at = p.head_sha ? ` at ${String(p.head_sha).slice(0, 7)}` : "";
  if (p.state === "replaced") return `checks${at} replaced: the checks of ${String(p.head ?? "a newer commit").slice(0, 7)} decide`;
  return `checks ${p.state}${at}${checksFound(p)}`;
}

// A line from its parts, which it keeps when one of them is code.
function lineOf(e: MhEvent, kind: LineKind, parts: Part[]): Line {
  const all = [`${timeWithSeconds(e.time_utc)} `, ...parts];
  return { position: e.position, kind, text: textOf(all), parts: parts.every((part) => typeof part === "string") ? undefined : all };
}

// A command's output with its own line breaks: its first lines, and the rest folded under them.
function output(e: MhEvent, kind: LineKind, value: unknown): Line {
  const found = outputText(value);
  const time = timeWithSeconds(e.time_utc);
  if (found.first.length === 0) return { position: e.position, kind, text: `${time} (no output)${found.cut > 0 ? `\n  … ${notKept(found.cut)}` : ""}` };
  const { parts, detailParts } = outputLines(time, found, null);
  return {
    position: e.position,
    kind,
    text: textOf(parts),
    detail: detailParts && textOf(detailParts),
    folded: detailParts && true,
    // What a failed call gave back is its error, never the file it asked for.
    answers: kind !== "error" && e.payload?.tool_call_id ? String(e.payload.tool_call_id) : undefined,
    output: { time, found },
  };
}

function notKept(characters: number): string {
  return `${number(characters)} more characters were not kept`;
}

function outputLines(time: string, found: OutputText, shown: Shown | null): { parts: Part[]; detailParts?: Part[] } {
  const { first, rest, cut } = found;
  const left = cut > 0 ? notKept(cut) : "";
  const more = rest.length ? `${rest.length} more line${rest.length === 1 ? "" : "s"}` : left;
  return {
    parts: [`${time}\n`, ...outputParts(found, shown, 0, first.length, "  "), more ? `\n  … ${more}` : ""],
    detailParts: rest.length ? [...outputParts(found, shown, first.length), left ? `\n… ${left}` : ""] : undefined,
  };
}

// A line in parts, for its colors. shown: what the call an output answers printed, when that call is here (filesShown).
export function partsOf(line: Line, shown: Shown = { file: "", numbered: false }): Pick<Line, "parts" | "detailParts"> {
  return line.output ? outputLines(line.output.time, line.output.found, line.kind === "error" ? null : shown) : line;
}

// What each output line shows, by the line's position: the call it answers says it. A call id can come again in a later
// run, so an output takes the newest call before it.
export function filesShown(lines: Line[]): Map<number, Shown> {
  const calls = new Map<string, Shown>();
  const files = new Map<number, Shown>();
  for (const line of lines) {
    if (line.call) calls.set(line.call.id, line.call.shown);
    const shown = line.answers && calls.get(line.answers);
    if (shown) files.set(line.position, shown);
  }
  return files;
}

// A reason a service recorded, as the log shows it: its amounts written as money, and each model named alone. The
// record names a model by its pair, harness profile included, which nobody outside Configuration reads.
const recorded = (reason: unknown): string => modelsNamed(moneyText(String(reason ?? "")));

// How one event reads in a terminal, or null for events a terminal leaves out.
export function describe(e: MhEvent): Line | null {
  const p = e.payload ?? {};
  const line = (kind: LineKind, text: string): Line => ({ position: e.position, kind, text: `${timeWithSeconds(e.time_utc)} ${text}` });
  switch (e.event_type) {
    case "task_created": return line("info", `task created from ${p.external_ref}`);
    case "task_status_changed": return line("status", `status ${p.from} → ${p.to}${p.reason ? ": " + recorded(p.reason) : ""}`);
    case "task_admitted": return line("info", "admitted by the scheduler");
    case "task_held": return line("warn", `held: ${recorded(p.reason)}`);
    case "task_routed": return line("info", `routed to tier ${p.tier} (${p.method}): ${modelNames(p.candidates ?? [])}`);
    case "run_prompt": return { ...line("info", `prompt (${p.template})`), detail: String(p.prompt ?? ""), detailParts: markdownParts(String(p.prompt ?? "")) };
    case "run_guidance": {
      // The repository's AGENTS.md files the run follows, read at its task's base commit (run_service/guidance.py).
      const files = ((p.files ?? []) as { path: string }[]).map((f) => f.path);
      const missing = [...((p.cut ?? []) as string[]).map((f) => `${f} cut at 32 KB`), ...((p.left_out ?? []) as string[]).map((f) => `${f} left out`)];
      return line("info", `follows ${files.join(", ")} at ${String(p.base ?? "").slice(0, 12)}${missing.length ? ` (${missing.join(", ")})` : ""}`);
    }
    case "turn_started": return line("turn", `── turn ${p.turn} ──`);
    case "model_call":
      // A call that failed carries its error, and no model, tokens or cost.
      if (!p.model) return line("error", modelCallText(p));
      return line("model", `model ${callModel(p)}  ${modelCallText(p)}`);
    case "tool_call": {
      const tool = String(p.tool ?? "");
      return { ...lineOf(e, "tool", callParts(tool, p.args)), call: p.tool_call_id ? { id: String(p.tool_call_id), shown: fileShown(tool, p.args) } : undefined };
    }
    case "tool_result": return output(e, p.is_error ? "error" : "result", p.output);
    // The model's words, sent as each model call returns, before its tools run.
    case "model_text": return lineOf(e, "text", markdownParts(sent(p.text).text));
    case "file_changed": return line("file", `M ${p.path}`);
    case "tests_run": return line(p.passed === false ? "error" : "result", `tests ${short(p, 200)}`);
    case "guardrail_blocked": return line("error", `guardrail blocked ${short(p, 200)}`);
    case "compacted": return line("info", "context compacted");
    case "plan_updated": return line("info", `plan: ${(p.steps ?? []).map((s: { step: string; status: string }) => `${s.status === "done" ? "[x]" : s.status === "in_progress" ? "[>]" : "[ ]"} ${s.step}`).join("  ")}`);
    // A turn's words, unless model_text already showed them as they came.
    case "turn_finished": return p.text && !p.text_shown ? lineOf(e, "text", markdownParts(sent(p.text).text)) : null;
    case "run_finished": return line(p.status === "FINISHED" ? "status" : "error", `run ${p.status} (${p.end_reason ?? ""})${p.error ? ": " + modelsNamed(String(p.error)) : ""}`);
    // A wait for the code host's checks prints nothing while it lasts, so its start and its end are said.
    case "attempt_finished": {
      const pushed = p.tier === "fix" && p.decision === "finished" ? ". Its changes go to the pull request, and the code host's checks run on them: several minutes with nothing to print" : "";
      return line("status", `attempt ${p.attempt}${p.candidate ? ` on ${modelName(String(p.candidate))}` : ""}: ${p.decision}, ${money(p.spent_usd)}${pushed}`);
    }
    case "pull_request_opened": return line("status", `pull request ${p.pr_url} opened. Waiting for the code host's checks: several minutes with nothing to print`);
    case "pull_request_checks": return line(p.state === "failed" ? "error" : "status", checksLine(p as ChecksPayload));
    // A check the wait started again, or ran again: which stopped or failed and how, in the server's words.
    case "remedy_applied": {
      const words = checksAgainWords(e);
      return words ? line("status", words) : null;
    }
    case "pull_request_reviewed": return line("status", `review round ${p.round}: ${p.verdict === "clean" ? "clean" : `${p.findings} finding${p.findings === 1 ? "" : "s"}, changes asked`}`);
    case "security_reviewed": return line(p.passed ? "status" : "error", `security review ${p.passed ? "passed" : "did not pass"}: ${p.summary ?? ""}`);
    case "approval_waits": return line("warn", `waits for an approval${p.ended ? `: ${p.ended}` : ""}`);
    case "approval_given": return line("info", `${e.actor ?? "operator"} approved the change${p.yolo ? ", by YOLO" : ""}`);
    case "approval_review_asked": return line("info", `${e.actor ?? "operator"} asked for another review`);
    case "approval_sent_back": return line("warn", `${e.actor ?? "operator"} sent the change back`);
    case "approval_ended": return line("warn", `the approval ended: ${p.why}`);
    case "pull_request_merged": return line("status", `merged as ${String(p.merge_sha ?? "").slice(0, 7)}. Waiting for the merge commit's checks`);
    case "merged_on_approval": return line("status", mergedOnApproval(p));
    case "merge_checks": return line(p.state === "failed" ? "error" : "status", `merge commit's checks ${p.state}${checksFound(p as MergeChecksPayload)}`);
    case "shipped_version": return line("status", `shipped in ${p.version}: ${p.url}`);
    case "task_cancel_requested": return line("warn", `cancel requested: ${modelsNamed(String(p.reason))}`);
    case "budget_hold": return line("warn", `held for budget: ${recorded(p.reason)}`);
    case "review_hold": return line("warn", `review held for an operator: ${modelsNamed(String(p.reason))}`);
    case "sandbox_wait": return line("status", p.waiting ? "waiting for a free task sandbox" : "a task sandbox is free, so the run starts");
    case "run_moved": return line("warn", sayServed(p.said as Partial<Served> | undefined));
    case "finding_dismissed": return line("info", `${e.actor ?? "operator"} dismissed finding ${p.finding} of round ${p.round}: ${p.reason}`);
    case "review_proceeded": return line("info", `${e.actor ?? "operator"}: send round ${p.round} to its fix run now`);
    case "budget_decision": return line("info", `${e.actor ?? "operator"}: ${p.action === "end" ? "end the task" : p.max_usd ? `raise the spend limit to ${money(p.max_usd)}` : "look at the budget again"}`);
    case "operator_message": return line("warn", `${e.actor ?? "operator"}: ${p.when === "stop" ? "stop after this turn" : `${p.text} (${p.when === "after_stop" ? "after it stops" : "next turn"})`}`);
    case "task_question_asked": return line("info", `${e.actor ?? "operator"} asks: ${p.question}`);
    case "task_question_answered": return lineOf(e, "text", ["Muxxy: ", ...markdownParts(String(p.answer))]);
    case "operator_message_delivered": return line("info", `operator message delivered (${p.when})`);
    default: return null;
  }
}

// The task an event belongs to: its task_id, or the task part of its run id (<task id>:run-<n>).
export function taskOf(e: MhEvent): string | null {
  if (e.task_id) return e.task_id;
  if (e.run_id) return e.run_id.split(":")[0];
  return null;
}

// Several tasks' lines with a line above each change of task that says whose output follows. name: what a task is
// called there. Each one's position is just before the line it heads, which no event has.
export function headed(lines: Line[], name: (taskId: string) => string): Line[] {
  let task: string | null = null;
  return lines.flatMap((line) => {
    if (!line.task || line.task === task) return [line];
    task = line.task;
    return [{ position: line.position - 0.5, kind: "turn" as const, text: `── ${name(task)} ──`, task }, line];
  });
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
    case "model_call": return { ...facts, usd: facts.usd + (Number(p.usd) || 0), model: p.model ? callModel(p) : facts.model };
    case "task_status_changed": return { ...facts, status: p.to };
    default: return facts;
  }
}
