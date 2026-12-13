import { matchRoutes } from "react-router-dom";
import { api } from "./api";
import type { Send } from "./client";
import type { Need } from "./features/goals/needActions";
import type { Feature } from "./features/types";

// The one list of what the console can do. A feature declares its commands in a commands.ts beside its routes
// (features/types.ts `commands`), and features/index.ts registers them. The command palette and the keyboard
// shortcuts read the list (components/CommandPalette.tsx), and so can anything else that drives Muxxy, so a new
// caller runs what a button runs and nothing of its own. commands.test.ts fails a navigation entry or a
// described send that no command names.

// What a command takes before it can run: the goal or the task it is about, an amount in dollars, words, or an
// item of the needs list. The open page gives a goal or a task (givenBy); the needs list gives a need.
export type Argument = "goal" | "task" | "amount" | "words" | "need";

// What a caller gives a command. goal, task: an id. amount: dollars. need: the need as the planner serves it,
// with the goal it is about.
export interface Given {
  goal?: string;
  task?: string;
  amount?: number;
  words?: string;
  need?: Need & { goal_id?: string };
}

// A member of `api` that describes a send (client.ts `send`).
export type SendName = { [K in keyof typeof api]: (typeof api)[K] extends (...args: any[]) => Send<any> ? K : never }[keyof typeof api];
type Describes<K extends SendName> = Extract<(typeof api)[K], (...args: any[]) => Send<any>>;

// What a command runs: a page to open, or a described send. A send is named by its member of `api`, so the
// registry's test can say which sends no command names. An address outside the console opens in a new tab.
export type Runs =
  | { page: (given: Given) => string }
  | { send: SendName; described: (given: Given) => Send<unknown> };

// Runs a page: the address it opens, from what the caller gave.
export function opens(page: (given: Given) => string): Runs {
  return { page };
}

// Runs a described send: the member of `api`, and its arguments from what the caller gave. Only useAction runs
// what it describes (action.ts).
export function sends<K extends SendName>(send: K, args: (given: Given) => Parameters<Describes<K>>): Runs {
  return { send, described: (given) => (api[send] as (...with_: unknown[]) => Send<unknown>)(...args(given)) };
}

// What a command's button asks before it runs (components/ConfirmButton.tsx): the question, what will happen,
// and the words on the button that goes ahead.
export interface Asks {
  title: string;
  says: string;
  confirm: string;
}

// One thing the console can do.
export interface Command {
  // Its name for code, by feature: "goals.new", "pages.tasks".
  id: string;
  // Its button's words.
  label: string;
  // One sentence that says what it does.
  says: string;
  // What it takes before it can run. None: it runs anywhere.
  takes: readonly Argument[];
  // Whether it changes anything. A command that opens a page changes nothing.
  changes: boolean;
  // Set when its button asks first.
  asks?: Asks;
  // Offered to an admin only.
  admin?: boolean;
  // Its keyboard shortcut, each key apart: "g o", "n".
  keys?: string;
  runs: Runs;
}

// The command that opens a page, under the page's name. Every navigation entry is one (commandsOf), and a page
// with no entry declares its own with this, so every page command reads alike.
export function pageCommand(entry: { label: string; to: string; admin?: boolean; keys?: string }): Command {
  const name = entry.label.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return {
    id: `pages.${name}`,
    label: entry.label,
    says: `Opens the ${entry.label} page.`,
    takes: [],
    changes: false,
    admin: entry.admin,
    keys: entry.keys,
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

// The commands a caller may run now: the ones whose every argument it gives, and an admin's only for an admin.
export function offered(commands: readonly Command[], given: Given, admin: boolean): Command[] {
  return commands.filter((command) => (admin || !command.admin) && command.takes.every((argument) => given[argument] !== undefined));
}

// A command with its arguments given, so it takes nothing more: what a list of things to run holds. named: its
// own id and label, when it is one of several made from one command, such as one for each item of the needs list.
export function bind(command: Command, given: Given, named: { id?: string; label?: string } = {}): Command {
  const runs = command.runs;
  const bound: Runs = "page" in runs ? { page: () => runs.page(given) } : { send: runs.send, described: () => runs.described(given) };
  return { ...command, id: named.id ?? command.id, label: named.label ?? command.label, takes: [], runs: bound };
}
