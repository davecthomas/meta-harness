import type { Access } from "../../access";
import { unsent, type Failure } from "../../action";
import { moneyShort } from "../../display";
import { AUTONOMY, type Autonomy } from "../goals/autonomy";
import { allowed, type Argument, type Command, type Given } from "../../commands";

// The commands a person can have Muxxy run by saying so, and how one goes over a conversation's socket. The
// planner's side is src/meta_harness/planner/talk_commands.py. The list of commands is handed in: it holds this
// feature's own (features/index.ts), so nothing here imports it.

// What a person can give a command by saying it, and what to say when it is missing.
const SAY = {
  goal: "Say which goal it is for.",
  task: "Say which task it is for.",
  amount: "Say how much, in dollars.",
  words: "Say the words for it.",
} satisfies Partial<Record<Argument, string>>;
type Said = keyof typeof SAY;
const sayable = (argument: Argument): argument is Said => argument in SAY;

// The commands this person can have run: those their access allows (commands.ts allowed), and only one that takes
// nothing a person cannot say, such as an issue's row. One the console does itself (`does`) is left out: Talk is one,
// and running it would end the conversation that asked for it.
export function spoken(commands: readonly Command[], access: Access): Command[] {
  return commands.filter((command) => allowed(command, access) && !("does" in command.runs) && command.takes.every(sayable));
}

// The commands that run as soon as they are said: another command puts each back, or it loses nothing and starts no
// new work of its own. Muxxy asks about every other one that changes something, even where its button does not: a
// press is never misheard.
export const AT_ONCE: ReadonlySet<string> = new Set([
  "goals.pause",
  "goals.resume",
  "goals.watch",
  "goals.stop_watching",
  "goals.sweep",
  "goals.ask_update",
  "goals.review_plan",
  "goals.rerun_base",
  "tasks.check_budget",
]);

// A command as the planner is told of it. asks: whether Muxxy asks the person first.
export function commandFrame({ id, label, says, takes, may = [], asks, changes }: Command) {
  return { id, label, says, takes, may: may.filter(sayable), asks: asks !== undefined || (changes && !AT_ONCE.has(id)), changes };
}

// What the planner gives a command: the goal and the task by id, an amount in dollars, words.
export function givenIn(sent: unknown): Given {
  const { goal, task, amount, words } = (sent && typeof sent === "object" ? sent : {}) as Record<string, unknown>;
  const text = (value: unknown) => (typeof value === "string" && value ? value : undefined);
  return { goal: text(goal), task: text(task), amount: typeof amount === "number" ? amount : undefined, words: text(words) };
}

// Why a command cannot run with what it was given, or null when it has all it takes.
export function missing(command: Command, given: Given): Failure | null {
  const lacks = command.takes.filter(sayable).filter((argument) => given[argument] === undefined);
  return lacks.length ? unsent(`"${command.label}" was not told all it needs.`, lacks.map((argument) => SAY[argument]).join(" ")) : null;
}

// Every input of a question as the planner sent it, for the panel: a name people read and the lines of its value.
// The goal and the task are left out, since the question's `about` names them.
export type Input = [name: string, lines: string[]];

const NAMED: Record<string, string> = { amount: "Amount", max_usd: "Budget", words: "Words", autonomy: "Level", level: "Level", repos: "Repos", spec: "Spec" };
const readable = (key: string): string => {
  const words = key.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

// Where a new goal's spec comes from: its file and repo, or its issue.
function specLines(spec: Record<string, unknown>): string[] {
  const text = (value: unknown) => (typeof value === "string" && value ? value : "");
  const path = text(spec.path);
  const ref = text(spec.ref);
  if (path) return [text(spec.repo) ? `File ${path} in ${text(spec.repo)}` : `File ${path}`];
  if (ref) return [`Issue ${ref}`];
  return text(spec.source) ? [`Source ${text(spec.source)}`] : [];
}

function linesOf(key: string, value: unknown): string[] {
  if (key === "spec" && value && typeof value === "object" && !Array.isArray(value)) return specLines(value as Record<string, unknown>);
  if ((key === "autonomy" || key === "level") && typeof value === "string") return [value in AUTONOMY ? AUTONOMY[value as Autonomy].label : value];
  if (typeof value === "number") return [key === "amount" || key === "max_usd" ? moneyShort(value) : String(value)];
  if (typeof value === "boolean") return [value ? "Yes" : "No"];
  if (typeof value === "string") return value ? [value] : [];
  if (Array.isArray(value)) return value.filter((item): item is string | number => typeof item === "string" || typeof item === "number").map(String);
  return [];
}

// The inputs a question holds, in the order the planner sent them. One with no value to show is left out.
export function inputsOf(given: Record<string, unknown>): Input[] {
  const inputs: Input[] = [];
  // The model names a spec with dotted keys (spec.path, spec.repo, spec.ref): they read as one row, where the first sits.
  const spec: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(given)) if (key.startsWith("spec.")) spec[key.slice(5)] = value;
  let specShown = false;
  for (const [key, value] of Object.entries(given)) {
    if (key === "goal" || key === "task") continue;
    if (key.startsWith("spec.")) {
      if (specShown) continue;
      specShown = true;
      const lines = specLines(spec);
      if (lines.length) inputs.push(["Spec", lines]);
      continue;
    }
    const lines = linesOf(key, value);
    if (lines.length) inputs.push([NAMED[key] ?? readable(key), lines]);
  }
  return inputs;
}
