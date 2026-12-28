import { expect, test } from "vitest";
import { does, opens, sending, sends, type Command } from "../../commands";
import { COMMANDS } from "../index";
import { AT_ONCE, commandFrame, givenIn, inputsOf, missing, spoken } from "./spoken";
import { accessOf } from "../../access";

// A user and a sysadmin, by the areas the server serves each (access_levels.TABLE).
const USER = accessOf({ roles: ["operator"], areas: { own_goal: "change", repos: "read" } });
const ADMIN = accessOf({ roles: ["operator", "admin"] });

const ids = (commands: readonly Command[]) => commands.map((command) => command.id);

test("a person can have run what takes a goal, a task, an amount, words or nothing, and never a press of Talk itself", () => {
  const mine = ids(spoken(COMMANDS, USER));
  expect(mine).toEqual(expect.arrayContaining(["pages.tasks", "goals.new", "goals.pause", "goals.approve", "goals.change", "tasks.merge", "tasks.raise_limit", "tasks.tell"]));
  // One takes an issue's row, one an attempt, one an item of the needs list, and Talk would end the conversation.
  for (const id of ["goals.remove_issue", "tasks.pick_attempt", "needs.approve_plan", "speech.talk"]) {
    expect(ids(COMMANDS)).toContain(id);
    expect(mine).not.toContain(id);
  }
  expect(spoken([{ id: "t", label: "T", says: "Does it.", takes: [], changes: false, runs: does(() => undefined) }], ADMIN)).toEqual([]);
});

test("a command of an area is told of only to whoever reads the area", () => {
  const areas = COMMANDS.filter((command) => command.area && !command.takes.length);
  expect(areas.length).toBeGreaterThan(5);
  expect(ids(spoken(COMMANDS, ADMIN))).toEqual(expect.arrayContaining(ids(areas)));
  // A user reads the repositories' settings and not Muxxy Health or the users.
  const told = ids(spoken(COMMANDS, USER));
  expect(areas.filter((command) => command.area === "repos").map((command) => command.id).every((id) => told.includes(id))).toBe(true);
  expect(areas.filter((command) => command.area === "health" || command.area === "users").map((command) => command.id).filter((id) => told.includes(id))).toEqual([]);
  // A server from before areas: anyone but an admin is told of none.
  expect(ids(spoken(COMMANDS, accessOf({ roles: ["operator"] }))).filter((id) => ids(areas).includes(id))).toEqual([]);
});

test("a command is told by its id, label, sentence and what it takes, with only what a person can say of what it may take", () => {
  const raise = sending("t.raise", "Raise it", "Raises it.", { takes: ["goal"], may: ["amount", "count"] }, sends("resumeBudget", () => ["g-1"]), { title: "Raise it?", says: "Raises it.", confirm: "Raise" });
  expect(JSON.parse(JSON.stringify(commandFrame(raise)))).toEqual({ id: "t.raise", label: "Raise it", says: "Raises it.", takes: ["goal"], may: ["amount"], asks: true, changes: true });
  const page: Command = { id: "t.page", label: "Page", says: "Opens it.", takes: [], changes: false, runs: opens(() => "/") };
  expect(commandFrame(page)).toMatchObject({ may: [], asks: false, changes: false });
});

test("Muxxy asks before every command that changes something, but for the few a word puts back or that lose nothing", () => {
  const told = spoken(COMMANDS, ADMIN).map(commandFrame);
  // Each one that runs at once is a command a person can say whose button does not ask either.
  expect(told.filter((command) => command.changes && !command.asks).map((command) => command.id).sort()).toEqual([...AT_ONCE].sort());
  // Their buttons run at once, and a word misheard could do them.
  for (const id of ["goals.act_as_me", "goals.start", "goals.undo_fix", "goals.dismiss_fix", "tasks.retry", "tasks.stop_after_turn"]) {
    expect(COMMANDS.find((command) => command.id === id)?.asks).toBeUndefined();
    expect(told.find((command) => command.id === id)?.asks).toBe(true);
  }
  // One that opens a page changes nothing, and opens at once.
  expect(told.find((command) => command.id === "pages.tasks")?.asks).toBe(false);
});

// The planner leaves out a command past these and cuts a label or a sentence at them (talk_commands.py MOST,
// ID_MOST, LABEL_MOST, SAYS_MOST).
test("every command told of is one the planner keeps whole", () => {
  const told = spoken(COMMANDS, ADMIN);
  expect(told.length).toBeLessThanOrEqual(300);
  expect(ids(told.filter((command) => command.id.length > 64 || command.label.length > 80 || command.says.length > 300))).toEqual([]);
});

test("what the planner gives a command is read by its kind, and anything else is left out", () => {
  expect(givenIn({ goal: "g-1", task: "t-1", amount: 40, words: "Smaller tasks.", round: 2 })).toEqual({ goal: "g-1", task: "t-1", amount: 40, words: "Smaller tasks." });
  expect(givenIn({ goal: "", amount: "40", words: null })).toEqual({});
  for (const nothing of [undefined, null, "g-1"]) expect(givenIn(nothing)).toEqual({});
});

test("a command lacking what it takes says what to say, and one with all of it lacks nothing", () => {
  const tell = COMMANDS.find((command) => command.id === "tasks.tell")!;
  expect(missing(tell, { task: "t-1" })).toMatchObject({ said: '"Tell the task\'s agent" was not told all it needs.', next: "Say the words for it." });
  expect(missing(tell, {})?.next).toBe("Say which task it is for. Say the words for it.");
  expect(missing(tell, { task: "t-1", words: "Keep the old API." })).toBeNull();
  // What it may also be given it runs without.
  expect(missing(COMMANDS.find((command) => command.id === "goals.raise_budget")!, { goal: "g-1" })).toBeNull();
});

test("a question's inputs read by name: a spec by its file or issue, repos as a list, the level by its name", () => {
  expect(inputsOf({ goal: "Speed up", spec: { source: "file", path: "docs/spec.md", repo: "acme/api" }, repos: ["acme/api", "acme/web"], autonomy: "full", max_usd: 40, watch: true, round_count: 2, none: "" })).toEqual([
    ["Spec", ["File docs/spec.md in acme/api"]],
    ["Repos", ["acme/api", "acme/web"]],
    ["Level", ["Assertive"]],
    ["Budget", ["$40"]],
    ["Watch", ["Yes"]],
    ["Round count", ["2"]],
  ]);
  expect(inputsOf({ spec: { source: "issue", ref: "acme/api#4" } })).toEqual([["Spec", ["Issue acme/api#4"]]]);
});
