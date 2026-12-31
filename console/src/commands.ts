import { matchRoutes } from "react-router-dom";
import type { Access, Area } from "./access";
import { api, type Stage } from "./api";
import type { Send } from "./client";
import type { Need } from "./features/goals/needActions";
import type { Feature } from "./features/types";

// The one list of what the console can do. A feature declares its commands in a commands.ts beside its routes
// (features/types.ts `commands`), and features/index.ts registers them. The command palette and the keyboard
// shortcuts read the list (components/CommandPalette.tsx), and so does a spoken conversation (features/speech): each
// runs what a button runs and nothing of its own, through one hook (runCommand.ts). commands.test.ts fails a navigation entry or a
// described send that no command names, and a page that calls a send a command runs: the page draws the
// command (components/CommandButton.tsx) or runs `described(command, given)` from its own control. A form's
// sends are named by the command that opens its page (`names`), and the form runs them itself.

// What a command takes before it can run: the goal or the task it is about, an amount in dollars, words, an
// item of the needs list, an issue of the goal or several, canceled goals, items of a goal's What's left and how
// a goal started from them begins, a count, one of a task's attempts, a round of a task's review, a System
// health problem, a pull request's commit, a server for task sandboxes, or a question of a document's review (its
// finding) and one of the answers it offers. The open page gives a goal or a task (givenBy); the needs list gives
// a need; a row gives the rest.
export type Argument = "goal" | "task" | "amount" | "words" | "need" | "issue" | "issues" | "goals" | "items" | "stops_after" | "count" | "attempt" | "round" | "problem" | "selection" | "commit" | "server" | "finding" | "option";

// What a caller gives a command. goal, task: an id. amount: dollars. need: the need as the planner serves it, with
// the goal it is about. issue: an issue's ref, such as github:owner/repo#7; issues: several. goals: ids. items:
// the keys of items of a goal's What's left, each a suggestion's id or an issue's ref. stops_after: the stage a goal
// started from them stops after: plan for "Plan it first", build for "Plan and build". count: how many, such as
// attempts at once.
// attempt, round: their numbers. problem: a System health problem's signature. commit: the one a page showed.
// server: the server a button is about, by its name in Google Cloud. finding: a document's question, by its finding's
// id. option: the number of the answer picked, from 1.
export interface Given {
  goal?: string;
  task?: string;
  amount?: number;
  words?: string;
  need?: Need & { goal_id?: string };
  issue?: string;
  issues?: string[];
  goals?: string[];
  items?: string[];
  stops_after?: Stage;
  count?: number;
  attempt?: number;
  round?: number;
  problem?: string;
  selection?: Need["selection"];
  commit?: string;
  server?: string;
  finding?: string;
  option?: number;
}

// What the caller gave for one of the things a command takes. A command run without it is the caller's mistake:
// `offered` lists a command only for a caller that gives all it takes.
export function taken<A extends Argument>(given: Given, argument: A): NonNullable<Given[A]> {
  const value = given[argument];
  if (value === undefined) throw new Error(`A command ran without its ${argument}.`);
  return value as NonNullable<Given[A]>;
}

// A member of `api` that describes a send (client.ts `send`).
export type SendName = { [K in keyof typeof api]: (typeof api)[K] extends (...args: any[]) => Send<any> ? K : never }[keyof typeof api];
type Describes<K extends SendName> = Extract<(typeof api)[K], (...args: any[]) => Send<any>>;
// The send a member of `api` describes, and what the service answers it with.
export type Sent<K extends SendName> = ReturnType<Describes<K>>;
export type Answer<K extends SendName> = Sent<K> extends Send<infer T> ? T : never;

// A described send a command runs, by its member of `api`: its answer keeps its type (described).
export interface SendRuns<K extends SendName> {
  send: K;
  described: (given: Given) => Sent<K>;
}

// What a command runs: a page to open, a described send, or something the console does itself, which opens no
// page and sends nothing, such as turning a spoken conversation on. A send is named by its member of `api`, so
// the registry's test can say which sends no command names. An address outside the console opens in a new tab.
export type Runs =
  | { page: (given: Given) => string }
  | { send: SendName; described: (given: Given) => Send<unknown> }
  | { does: () => void };

// Runs a page: the address it opens, from what the caller gave.
export function opens(page: (given: Given) => string): Runs {
  return { page };
}

// Runs a described send: the member of `api`, and its arguments from what the caller gave. Only useAction runs
// what it describes (action.ts).
export function sends<K extends SendName>(send: K, args: (given: Given) => Parameters<Describes<K>>): SendRuns<K> {
  return { send, described: (given) => (api[send] as (...with_: unknown[]) => Sent<K>)(...args(given)) };
}

// Runs something the console does itself: the same function its button runs.
export function does(what: () => void): Runs {
  return { does: what };
}

// What a command's button asks before it runs (components/ConfirmButton.tsx): the question, what will happen,
// the words on the button that goes ahead, and the dialog's way out where its button has words of its own.
export interface Asks {
  title: string;
  says: string;
  confirm: string;
  cancel?: string;
}

// One thing the console can do.
export interface Command {
  // Its name for code, by feature: "goals.new", "pages.tasks".
  id: string;
  // Its name, which stands alone wherever it shows: "Pause the goal", "Fix the default branch".
  label: string;
  // Its button's words where the place already says what it is about: "Pause", "Fix it". Without it, the label
  // (buttonLabel).
  short?: string;
  // One sentence that says what it does.
  says: string;
  // What it takes before it can run. None: it runs anywhere.
  takes: readonly Argument[];
  // What it may also be given, and runs without: the spend limit a retry sends, a note for the planner. A caller
  // that has it gives it; one that has not runs the command all the same, and the service keeps what it holds.
  may?: readonly Argument[];
  // For a command that opens a page with a form: the sends the form runs. The form runs them itself, since a
  // person fills it in, and the registry counts them as named (commands.test.ts).
  names?: readonly SendName[];
  // Whether it changes anything. A command that opens a page changes nothing.
  changes: boolean;
  // Set when its button asks first.
  asks?: Asks;
  // The area of the access table it is about (access.ts), or several: it is offered to someone who changes one of
  // them when it changes something, and to someone who reads one when it opens a page or is a goal's move.
  area?: Area | readonly Area[];
  // Its keyboard shortcut, each key apart: "g o", "n". A key held with ⌘ on a Mac, or Ctrl, is "mod+.": it
  // works while the person types in a field too, where a plain key is text.
  keys?: string;
  // Set when it is one of a goal's moves (planner/goal_moves.py MOVES), under the move's name. The goal's row
  // lists the moves the goal offers now, and the command is offered only for a goal that lists this one.
  move?: string;
  // Set when it merges a task's pull request. A change that a person approves is merged on its task's page, where they
  // read it first (features/tasks/shownChange.ts approvedOnItsPage), so no caller away from that page runs it there.
  merges?: boolean;
  runs: Runs;
}

// A command that runs a send, typed by the send.
export type Sends<K extends SendName = SendName> = Command & { runs: SendRuns<K> };

// A command that sends and so changes something: what a feature declares for each button that takes no form.
// asks: given when its button asks first, and then the command is known to carry its question.
// label: its name, or its name with its button's shorter words (Command.short).
// takes: what it takes, or that with what it may also be given (Command.may).
export function sending<K extends SendName>(id: string, label: Named, says: string, takes: Takes, runs: SendRuns<K>, asks: Asks): Sends<K> & { asks: Asks };
export function sending<K extends SendName>(id: string, label: Named, says: string, takes: Takes, runs: SendRuns<K>): Sends<K>;
export function sending<K extends SendName>(id: string, label: Named, says: string, takes: Takes, runs: SendRuns<K>, asks?: Asks): Sends<K> {
  const named = typeof label === "string" ? { label } : label;
  const taking = "takes" in takes ? takes : { takes };
  return { id, ...named, says, ...taking, changes: true, asks, runs };
}

// A command's name, alone or with the words its button shows.
export type Named = string | { label: string; short: string };

// What a command takes, alone or with what it may also be given.
export type Takes = readonly Argument[] | { takes: readonly Argument[]; may: readonly Argument[] };

// The words a command's button shows: its short words where it has them, since the button's place says what it
// is about. The palette and anything else that lists commands away from their place show the label.
export function buttonLabel(command: Command): string {
  return command.short ?? command.label;
}

// The send a command describes for what the caller gave: what a page's own control runs through useAction
// (action.ts) in place of a member of `api`, so each send is named once, in its command. A command that opens
// a page describes none.
export function described<K extends SendName>(command: Sends<K>, given: Given): Send<Answer<K>>;
export function described(command: Command, given: Given): Send<unknown>;
export function described(command: Command, given: Given): Send<unknown> {
  if (!("send" in command.runs)) throw new Error(`The command ${command.id} describes no send.`);
  return command.runs.described(given);
}

// A shortcut as a person reads it: "g o" as it is, and "mod+." as "⌘. or Ctrl+.".
export function keysShown(keys: string, or = " or "): string {
  const held = /^mod\+(.+)$/.exec(keys)?.[1].toUpperCase();
  return held ? `⌘${held}${or}Ctrl+${held}` : keys;
}

// The command a press of this key runs while ⌘ or Ctrl is held, if one has that shortcut.
export function heldKey(commands: readonly Command[], key: string): Command | undefined {
  return commands.find((command) => command.keys === `mod+${key.toLowerCase()}`);
}

// The command that opens a page, under the page's name. Every navigation entry is one (commandsOf), and a page
// with no entry declares its own with this, so every page command reads alike. names: the sends the page's forms
// run (Command.names).
export function pageCommand(entry: { label: string; says?: string; to: string; area?: Area | readonly Area[]; keys?: string; names?: readonly SendName[] }): Command {
  const name = entry.label.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return {
    id: `pages.${name}`,
    label: entry.label,
    says: entry.says ?? `Opens the ${entry.label} page.`,
    takes: [],
    changes: false,
    area: entry.area,
    keys: entry.keys,
    names: entry.names,
    runs: opens(() => entry.to),
  };
}

// Every command: a page command for each navigation entry, then what each feature declares, in the features' order.
export function commandsOf(features: readonly Feature[]): Command[] {
  return features.flatMap((feature) => [...feature.nav.map(pageCommand), ...(feature.commands ?? [])]);
}

// What the open page gives a command: the goal or the task its address names, by the features' own routes. A
// fixed address such as /goals/new names neither.
export function givenBy(features: readonly Feature[], pathname: string): Given {
  const routes = features.flatMap((feature) => feature.routes).map((route) => ({ path: route.path }));
  const params = matchRoutes(routes, pathname)?.at(-1)?.params ?? {};
  return { goal: params.goalId, task: params.taskId };
}

// Whether this person's access lets them run the command: what they change or read of its area (Command.area). A
// goal's move is offered by the goal's own row (Command.move), so its area says only who reads such goals.
export function allowed(command: Command, access: Access): boolean {
  if (!command.area) return true;
  const areas: readonly Area[] = typeof command.area === "string" ? [command.area] : command.area;
  return command.changes && !command.move ? areas.some(access.changes) : access.reads(areas);
}

// The commands a caller may run now: the ones whose every argument it gives, and that its access allows (allowed).
// moves: what the row of the goal given says the goal offers now. A command that is one of a goal's moves is
// offered only when the row lists it, so not before the row is read. merges: whether the task given may be merged from
// here, so not before its row is read either (Command.merges).
export function offered(commands: readonly Command[], given: Given, access: Access, moves: readonly string[] = [], merges = false): Command[] {
  return commands.filter(
    (command) =>
      allowed(command, access) && command.takes.every((argument) => given[argument] !== undefined) && (!command.move || moves.includes(command.move)) && (!command.merges || merges),
  );
}

// A command with its arguments given, so it takes nothing more: what a list of things to run holds. named: its
// own id and label, when it is one of several made from one command, such as one for each item of the needs list.
export function bind(command: Command, given: Given, named: { id?: string; label?: string } = {}): Command {
  const runs = command.runs;
  const bound: Runs = "page" in runs ? { page: () => runs.page(given) } : "send" in runs ? { send: runs.send, described: () => runs.described(given) } : runs;
  return { ...command, id: named.id ?? command.id, label: named.label ?? command.label, takes: [], runs: bound };
}
