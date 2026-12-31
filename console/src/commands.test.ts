import { expect, test, vi } from "vitest";
import { bind, buttonLabel, described, does, givenBy, heldKey, keysShown, offered, opens, sending, sends, taken, type Command, type Given } from "./commands";
import { COMMANDS, FEATURES } from "./features";
import { accessOf } from "./access";

// A user and a sysadmin, by the areas the server serves each (access_levels.TABLE).
const USER = accessOf({ roles: ["operator"], areas: { own_goal: "change", repos: "read", kill_switch: "read" } });
const ADMIN = accessOf({ roles: ["operator", "admin"] });

// The registry of commands (commands.ts, features/index.ts COMMANDS): every page and every described send is
// in it, so the palette, the shortcuts and any later caller run one list.

const apis = import.meta.glob("/src/**/api.ts", { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// Every member of an api.ts that describes a send: the member's name above each `send(`.
function describedSends(): string[] {
  const found = new Set<string>();
  for (const [path, text] of Object.entries(apis)) {
    for (const hit of text.matchAll(/(?<![.\w$])send[<(]/g)) {
      const above = [...text.slice(0, hit.index).matchAll(/^ {2}([A-Za-z]\w*):/gm)];
      const name = above[above.length - 1]?.[1];
      expect(name, `${path} describes a send outside its api object`).toBeTruthy();
      found.add(name);
    }
  }
  return [...found].sort();
}

// The sends a command runs, and every send a command names: the ones it runs, and the ones the form of the page
// it opens runs (Command.names).
const run = [...new Set(COMMANDS.flatMap((command) => ("send" in command.runs ? [command.runs.send as string] : [])))].sort();
const named = [...new Set([...run, ...COMMANDS.flatMap((command) => command.names ?? [])])].sort();

test("every navigation entry has a command under its label", () => {
  const missing = FEATURES.flatMap((feature) => feature.nav)
    .filter((entry) => !COMMANDS.some((c) => c.label === entry.label && "page" in c.runs && c.runs.page({}) === entry.to && c.area === entry.area))
    .map((entry) => entry.label);
  expect(missing, "commandsOf (commands.ts) makes a command for each navigation entry").toEqual([]);
});

test("every command has a name of its own and one sentence that says what it does", () => {
  const ids = COMMANDS.map((command) => command.id);
  expect(ids.filter((id, at) => ids.indexOf(id) !== at), "two commands share an id").toEqual([]);
  const unsaid = COMMANDS.filter((command) => !/^[A-Z][^.!?]*\.$/.test(command.says)).map((command) => command.id);
  expect(unsaid, "say what the command does in one sentence (commands.ts `says`)").toEqual([]);
  expect(COMMANDS.filter((command) => !command.label.trim()).map((command) => command.id)).toEqual([]);
});

// The palette lists a command under its label, and a caller that hears a label must find one command. A command
// for a need is listed with what the need is about after its label ("Fix it: Speed up the build"), so two of
// those may share a label, as their buttons do.
test("no two commands share a label", () => {
  const labels = COMMANDS.filter((command) => !command.takes.includes("need")).map((command) => command.label);
  expect(labels.filter((label, at) => labels.indexOf(label) !== at)).toEqual([]);
});

// Every action in the console is in the list. A button that takes no form is a command that runs its send, and
// a form is a command that opens its page and names the sends the form runs (Command.names).
test("every described send is named by a command", () => {
  const described = describedSends();
  expect(named.filter((name) => !described.includes(name)), "a command names a send no api.ts describes").toEqual([]);
  const unnamed = described.filter((name) => !named.includes(name));
  expect(unnamed, "add the command that runs the send to its feature's commands.ts, or name it in the command that opens its form").toEqual([]);
});

// A form's sends are named by the command that opens the form's page: the form runs them, since a person fills
// it in. A command that sends runs its one send and names no other.
test("a command names a form's sends only when it opens the page that holds the form", () => {
  const naming = COMMANDS.filter((command) => command.names?.length);
  expect(naming.length).toBeGreaterThan(5);
  expect(naming.filter((command) => !("page" in command.runs)).map((command) => command.id)).toEqual([]);
  // A send is named once: by the command that runs it, or by one form's page.
  const names = COMMANDS.flatMap((command) => command.names ?? []);
  expect(names.filter((name, at) => names.indexOf(name) !== at || run.includes(name)), "a send named twice").toEqual([]);
});

const sources = import.meta.glob(["/src/**/*.ts", "/src/**/*.tsx", "!/src/**/*.test.ts", "!/src/**/*.test.tsx"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// A send a command runs is named once, in its command: a page that called the api's member beside it could send
// something the palette, and any other caller of the list, does not. Only a feature's commands (commands.ts,
// *Commands.ts) call a member a command runs. A form's sends (Command.names) are the form's to run.
test("a send a command runs is called only by its command", () => {
  const callers: Record<string, string[]> = {};
  for (const [path, text] of Object.entries(sources)) {
    const file = path.replace(/^\/src\//, "");
    if (/(^|\/)(commands|\w+Commands)\.ts$/.test(file)) continue;
    for (const hit of text.matchAll(/\b\w*[aA]pi\.(\w+)\(/g)) if (run.includes(hit[1]) && !callers[hit[1]]?.includes(file)) (callers[hit[1]] ??= []).push(file);
  }
  for (const files of Object.values(callers)) files.sort();
  expect(callers, "draw the command with CommandButton, or run described(command, given) from the page's own control").toEqual({});
});

// A command's question is shown whole (components/ConfirmButton.tsx): its title, what will happen, and the
// words on the button that goes ahead.
test("every command that asks first has its question, what will happen and its button's words", () => {
  const asking = COMMANDS.filter((command) => command.asks);
  expect(asking.length).toBeGreaterThan(0);
  const short = asking.filter((command) => !command.asks?.title.trim() || !/[.]$/.test(command.asks.says.trim()) || !command.asks.confirm.trim()).map((command) => command.id);
  expect(short, "give the command's `asks` a title, a sentence and its button's words").toEqual([]);
  expect(asking.filter((command) => !("send" in command.runs)).map((command) => command.id), "only a command that sends asks first").toEqual([]);
});

// The open page gives a goal's command its goal (givenBy), so the palette offers the command on that goal's pages.
// The commands for canceled goals take the goals picked, and New goal takes nothing.
test("every command of a goal takes the goal", () => {
  const ofGoals = COMMANDS.filter((command) => command.id.startsWith("goals."));
  expect(ofGoals.map((command) => command.id)).toEqual(expect.arrayContaining(["goals.settings", "goals.issues", "goals.plan"]));
  expect(ofGoals.length).toBeGreaterThan(30);
  const without = ofGoals.filter((command) => !command.takes.includes("goal")).map((command) => command.id);
  expect(without.sort()).toEqual(["goals.delete_canceled", "goals.new", "goals.restore"]);
  expect(COMMANDS.filter((command) => command.takes.includes("goals")).map((command) => command.id).sort()).toEqual(["goals.delete_canceled", "goals.restore"]);
  expect(ofGoals.filter((command) => "send" in command.runs && !command.changes).map((command) => command.id), "a command that sends changes something").toEqual([]);
});

// The open page gives a task's command its task, so the palette offers the command on the task's page. Each of
// the task's buttons is one, a form's page among them.
test("every command of a task takes the task", () => {
  const ofTasks = COMMANDS.filter((command) => command.id.startsWith("tasks."));
  expect(ofTasks.length).toBeGreaterThan(15);
  expect(ofTasks.filter((command) => !command.takes.includes("task")).map((command) => command.id)).toEqual([]);
  expect(ofTasks.filter((command) => "send" in command.runs && !command.changes).map((command) => command.id), "a command that sends changes something").toEqual([]);
  // Every send the task's api describes is a task's command or a task's form.
  const sent = new Set(ofTasks.flatMap((command) => ("send" in command.runs ? [command.runs.send] : (command.names ?? []))));
  for (const name of ["mergeTask", "retryTask", "restartTask", "restartChecks", "messageTask", "askTask", "decideBudget", "setAttempts", "proceedReview", "clearTask", "cancelTask", "approveWorkflowChange"]) expect([...sent], name).toContain(name);
});

const find = (id: string) => {
  const found = COMMANDS.find((command) => command.id === id);
  if (!found) throw new Error(`no command ${id}`);
  return found;
};
const bodyOf = (command: Command, given: Given) => JSON.parse(String(described(command, given).init.body ?? "{}"));

// What a command may also be given it reads when given, and it runs without: the service keeps what it holds.
test("a command reads what it may also be given, and runs without it", () => {
  const may = COMMANDS.filter((command) => command.may?.length);
  expect(may.map((command) => `${command.id}:${command.may?.join(",")}`).sort()).toEqual([
    "goals.raise_budget:amount",
    "goals.replan:words",
    "health.file_issue:selection",
    "health.send:selection",
    "needs.file_health_issue:selection",
    "needs.merge:commit",
    "needs.merge_as_is:commit",
    "needs.retry:amount",
    "needs.send_to_self_healing:selection",
    "tasks.merge:commit",
    "tasks.restart:amount",
    "tasks.retry:amount",
    "tasks.retry_stronger:amount",
  ]);
  expect(may.filter((command) => command.may?.some((argument) => command.takes.includes(argument))).map((command) => command.id), "an argument is taken or may be given, not both").toEqual([]);
  // A caller that gives none is offered the command all the same. A merge is offered once the task's row says it may be.
  expect(offered(may, { task: "t-1" }, USER).map((command) => command.id)).not.toContain("tasks.merge");
  expect(offered(may, { task: "t-1" }, USER, [], true).map((command) => command.id).sort()).toEqual(["tasks.merge", "tasks.restart", "tasks.retry", "tasks.retry_stronger"]);
  expect(bodyOf(find("tasks.merge"), { task: "t-1" })).toEqual({});
  expect(bodyOf(find("tasks.merge"), { task: "t-1", commit: "9f3c1ab" })).toEqual({ head: "9f3c1ab" });
  expect(bodyOf(find("tasks.retry"), { task: "t-1" })).toEqual({});
  expect(bodyOf(find("tasks.retry"), { task: "t-1", amount: 20 })).toEqual({ max_usd: 20 });
  expect(bodyOf(find("tasks.retry_stronger"), { task: "t-1", amount: 20 })).toEqual({ max_usd: 20, complexity: "high" });
  expect(bodyOf(find("tasks.restart"), { task: "t-1" })).toEqual({});
  expect(bodyOf(find("goals.replan"), { goal: "g-1", words: "Smaller tasks." })).toEqual({ note: "Smaller tasks." });
  const selection = [{ generation: "trial", key: "worker:failure", episode: "a", revision: 7 }];
  expect(bodyOf(find("health.file_issue"), { problem: "sig", selection })).toEqual({ selection });
  expect(bodyOf(find("health.send"), { problem: "sig", selection })).toEqual({ selection });
});

// A send that does two things by a flag is two commands, each under its own name.
test("each answer to a task held for budget, and each way to steer it, is a command of its own", () => {
  expect([find("tasks.raise_limit"), find("tasks.check_budget"), find("tasks.end")].map((command) => bodyOf(command, { task: "t-1", amount: 30 }))).toEqual([
    { action: "raise", max_usd: 30 },
    { action: "raise" },
    { action: "end" },
  ]);
  const steer = (id: string) => bodyOf(find(id), { task: "t-1", words: "Keep the old API.", attempt: 2 });
  expect(["tasks.tell", "tasks.tell_at_stop", "tasks.stop_after_turn", "tasks.pick_attempt"].map(steer)).toEqual([
    { text: "Keep the old API.", when: "next_turn" },
    { text: "Keep the old API.", when: "after_stop" },
    { text: "", when: "stop" },
    { text: "2", when: "choose" },
  ]);
  expect(find("tasks.end").asks?.cancel).toBe("Keep it waiting");
});

const approve: Command = { id: "test.approve", label: "Approve the plan", says: "Approves the plan.", takes: ["goal"], changes: true, runs: sends("approvePlan", (given) => [given.goal ?? ""]) };
const users: Command = { id: "test.users", label: "Users", says: "Opens the Users page.", takes: [], changes: false, area: "users", runs: opens(() => "/sysadmin/users") };
const lift: Command = { id: "test.lift", label: "Lift the kill switch", says: "Lets work start again.", takes: [], changes: true, area: "kill_switch", runs: opens(() => "/") };
const raise: Command = { id: "test.raise", label: "Raise the budget", says: "Raises the budget.", takes: ["goal", "amount"], changes: true, runs: opens(() => "/") };

test("the open page gives a command its goal or its task, by the features' routes", () => {
  expect(givenBy(FEATURES, "/goals/g-1")).toEqual({ goal: "g-1", task: undefined });
  expect(givenBy(FEATURES, "/goals/g-1/plan")).toEqual({ goal: "g-1", task: undefined });
  expect(givenBy(FEATURES, "/tasks/t-1")).toEqual({ goal: undefined, task: "t-1" });
  for (const fixed of ["/", "/goals", "/goals/new", "/tasks", "/nowhere"]) expect(givenBy(FEATURES, fixed)).toEqual({ goal: undefined, task: undefined });
});

test("a command is offered only when all it takes is given, and one with an area only to whoever reads it", () => {
  const all = [approve, users, raise];
  expect(offered(all, givenBy(FEATURES, "/goals/g-1"), USER)).toEqual([approve]);
  expect(offered(all, givenBy(FEATURES, "/goals"), USER)).toEqual([]);
  expect(offered(all, givenBy(FEATURES, "/goals"), ADMIN)).toEqual([users]);
  expect(offered(all, { goal: "g-1", amount: 20 }, ADMIN)).toEqual(all);
  // A command that changes its area is offered to whoever changes it: one who only reads the area is not offered it.
  const reader = accessOf({ areas: { users: "read", kill_switch: "read" } });
  expect(offered([users, lift], {}, reader)).toEqual([users]);
  expect(offered([users, lift], {}, accessOf({ areas: { kill_switch: "change" } }))).toEqual([lift]);
});

// A /v1/me from an edge from before areas says only roles: the console keeps the rule it had, an admin reads and
// changes every area and anyone else none.
test("with no areas from the server, an admin is offered every area's command and anyone else none", () => {
  expect(offered([users, lift], {}, accessOf({ roles: ["operator", "admin"] }))).toEqual([users, lift]);
  expect(offered([users, lift], {}, accessOf({ roles: ["operator"] }))).toEqual([]);
  expect(offered([users, lift], {}, accessOf(undefined))).toEqual([]);
});

// The goal's row lists the moves its viewer may make now (planner/goal_moves.py), so a caller offers Resume to a
// paused goal and never Pause, and offers neither before it has read the row. A command that changes the goal
// otherwise is under `change` or `follow_up`, so a row that lists no move, as a sysadmin reading another user's goal
// is served, offers none of them.
test("a command that is one of a goal's moves is offered only for a goal whose row lists the move", () => {
  const pause = COMMANDS.find((command) => command.id === "goals.pause")!;
  const resume = COMMANDS.find((command) => command.id === "goals.resume")!;
  const review = COMMANDS.find((command) => command.id === "goals.review_plan")!;
  expect(offered([pause, resume, review], { goal: "g-1" }, USER, ["resume", "cancel", "change"])).toEqual([resume, review]);
  expect(offered([pause, resume, review], { goal: "g-1" }, USER)).toEqual([]);
  // Every command that takes a goal and changes something is offered only under one of the goal's moves, so a row
  // with none offers nothing that changes it.
  const changing = COMMANDS.filter((command) => command.changes && command.takes.includes("goal") && command.takes.length === 1);
  expect(changing.length).toBeGreaterThan(10);
  expect(offered(changing, { goal: "g-1" }, ADMIN, [])).toEqual([]);
  // Every move the goal's page draws a button for is a command's.
  const moves = COMMANDS.flatMap((command) => command.move ?? []);
  for (const move of ["build", "start", "resume", "raise_budget", "reopen", "sweep", "pause", "cancel"]) expect(moves, move).toContain(move);
});

// A command's label stands alone, since the palette lists it with no page around it. Its button shows its short
// words where it has them, since the button's place says what it is about.
test("a command's button shows its short words, and its label where it has none", () => {
  const pause = COMMANDS.find((command) => command.id === "goals.pause")!;
  const review = COMMANDS.find((command) => command.id === "goals.review_plan")!;
  expect([pause.label, buttonLabel(pause)]).toEqual(["Pause the goal", "Pause"]);
  expect(buttonLabel(review)).toBe(review.label);
});

test("a command describes its send for what the caller gave, and one that opens a page describes none", () => {
  const cancel = sending("test.cancel", "Cancel goal", "Cancels the goal.", ["goal"], sends("cancelGoal", (given) => [taken(given, "goal"), false]));
  const sent = described(cancel, { goal: "g-1" });
  expect([sent.path, sent.init.method, sent.init.body]).toEqual(["/v1/goals/g-1/cancel", "POST", JSON.stringify({ close_issues: false })]);
  expect(() => described(cancel, {})).toThrow("A command ran without its goal.");
  expect(() => described(users, {})).toThrow("The command test.users describes no send.");
});

test("a command given its arguments takes nothing more and runs the same send", () => {
  const bound = bind(approve, { goal: "g-1" }, { label: "Approve the plan: Speed up the build" });
  expect([bound.id, bound.label, bound.takes]).toEqual(["test.approve", "Approve the plan: Speed up the build", []]);
  expect("send" in bound.runs && [bound.runs.send, bound.runs.described({}).path]).toEqual(["approvePlan", "/v1/goals/g-1/approve"]);
});

test("a command the console does itself keeps its function when bound, and names no send", () => {
  const done = vi.fn();
  const toggle: Command = { id: "test.toggle", label: "Toggle", says: "Toggles it.", takes: [], changes: false, keys: "mod+.", runs: does(done) };
  const bound = bind(toggle, { goal: "g-1" });
  expect("does" in bound.runs && bound.runs.does).toBe(done);
  expect("send" in bound.runs || "page" in bound.runs).toBe(false);
});

test("a shortcut held with ⌘ or Ctrl reads as both keys, and a press finds its command whatever the letter's case", () => {
  expect(keysShown("mod+.")).toBe("⌘. or Ctrl+.");
  expect(keysShown("mod+j", " / ")).toBe("⌘J / Ctrl+J");
  expect(keysShown("g o")).toBe("g o");
  const held: Command = { id: "test.held", label: "Held", says: "Does it.", takes: [], changes: false, keys: "mod+j", runs: does(() => undefined) };
  expect(heldKey([approve, held], "J")).toBe(held);
  expect(heldKey([approve, held], ".")).toBeUndefined();
  // A plain shortcut is never run by a held key.
  expect(heldKey([{ ...held, keys: "j" }], "j")).toBeUndefined();
});
