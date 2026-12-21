import type { Access } from "../../access";
import { unsent, type Failure } from "../../action";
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
