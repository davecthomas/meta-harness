import { expect, test, vi } from "vitest";
import { bind, buttonLabel, described, does, givenBy, heldKey, keysShown, offered, opens, sending, sends, taken, type Command } from "./commands";
import { COMMANDS, FEATURES } from "./features";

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

// The sends still to name: no command runs them yet, since the tasks' and forms' commands are not built. This
// list only shrinks. A command that names one takes it off, and a new send comes with its command:
// a button that takes no form is a command that runs its send, and a form is a command that opens its page.
const NOT_NAMED = [
  "acceptEnrichment", "answerSimilar", "approveWorkflowChange", "askTask", "cancelTask", "chooseStatuses", "claimReview",
  "clearTask", "commentOnLines", "costsRestart", "createGoal", "decideBudget", "deprovisionUser", "dismissFinding",
  "dismissPlanFinding", "dismissPlanGap", "dismissProblem", "draftFromSpec", "draftGoal", "enrichGoal", "fixAccept",
  "fixDraft", "githubChooseOwners", "githubConnect", "githubDisconnect", "githubFinish", "goalTitle", "inviteUser",
  "markInformsRead", "messageTask", "newGoalNeeds", "overviewAsk", "patchGoal", "previewPublicPage", "proceedReview",
  "readSkill", "releaseReview", "removeModelKey", "resetInviteEmail", "resetPublicPage", "restartChecks", "restartTask",
  "reviewVerdict", "rollbackConfig", "saveConfig", "saveInviteEmail", "savePlan", "savePublicPage", "saveSettings",
  "setAttempts", "setInviteDomains", "setKillSwitch", "setKillSwitchMode", "setModelKey", "setPlanReview", "setProblemKind",
  "setUserRole", "signIn", "signOut", "similarGoals", "speechHeard", "splitDrafts", "splitIssue", "undismissProblem", "viewAs",
];

const named = [...new Set(COMMANDS.flatMap((command) => ("send" in command.runs ? [command.runs.send as string] : [])))].sort();

test("every navigation entry has a command under its label", () => {
  const missing = FEATURES.flatMap((feature) => feature.nav)
    .filter((entry) => !COMMANDS.some((c) => c.label === entry.label && "page" in c.runs && c.runs.page({}) === entry.to && Boolean(c.admin) === Boolean(entry.admin)))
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

test("every described send is named by a command, or is on the list of those still to name", () => {
  const described = describedSends();
  expect(named.filter((name) => !described.includes(name)), "a command names a send no api.ts describes").toEqual([]);
  const unnamed = described.filter((name) => !named.includes(name) && !NOT_NAMED.includes(name));
  expect(unnamed, "add the command that runs the send to its feature's commands.ts, or the command that opens its form").toEqual([]);
  expect(NOT_NAMED.filter((name) => named.includes(name)), "a command names it now: take it off NOT_NAMED").toEqual([]);
  expect(NOT_NAMED.filter((name) => !described.includes(name)), "no api.ts describes it now: take it off NOT_NAMED").toEqual([]);
  expect(NOT_NAMED.length, "NOT_NAMED only shrinks").toBeLessThanOrEqual(65);
});

const sources = import.meta.glob(["/src/**/*.ts", "/src/**/*.tsx", "!/src/**/*.test.ts", "!/src/**/*.test.tsx"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;

// The sends a command names that pages still call on the api themselves, each with the files that do: the
// tasks' and the Health page's buttons, whose commands are not built. This list only shrinks, and no file joins
// one of its entries. A page draws the command (components/CommandButton.tsx) or runs `described(command, given)`.
const CALLED_BY_PAGES: Record<string, string[]> = {
  fileProblem: ["features/admin/HealthCard.tsx", "features/goals/needActions.tsx"],
  fixProblem: ["features/admin/HealthCard.tsx", "features/goals/needActions.tsx"],
  mergeTask: ["features/goals/needActions.tsx", "features/tasks/TaskActions.tsx", "features/tasks/TaskManagerPanel.tsx"],
  retryTask: ["features/goals/needActions.tsx", "features/tasks/Remedies.tsx", "features/tasks/TaskManagerPanel.tsx"],
};

// A send is named once, in its command: a page that called the api's member beside it could send something the
// palette, and any other caller of the list, does not. Only a feature's commands (commands.ts, *Commands.ts)
// call a member a command names.
test("a send a command names is called only by its command", () => {
  const callers: Record<string, string[]> = {};
  for (const [path, text] of Object.entries(sources)) {
    const file = path.replace(/^\/src\//, "");
    if (/(^|\/)(commands|\w+Commands)\.ts$/.test(file)) continue;
    for (const hit of text.matchAll(/\b\w*[aA]pi\.(\w+)\(/g)) if (named.includes(hit[1]) && !callers[hit[1]]?.includes(file)) (callers[hit[1]] ??= []).push(file);
  }
  for (const files of Object.values(callers)) files.sort();
  expect(callers, "draw the command with CommandButton, or run described(command, given) from the page's own control").toEqual(CALLED_BY_PAGES);
  expect(Object.keys(CALLED_BY_PAGES).length, "CALLED_BY_PAGES only shrinks").toBeLessThanOrEqual(4);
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
  expect(ofGoals.length).toBeGreaterThan(30);
  const without = ofGoals.filter((command) => !command.takes.includes("goal")).map((command) => command.id);
  expect(without.sort()).toEqual(["goals.delete_canceled", "goals.new", "goals.restore"]);
  expect(COMMANDS.filter((command) => command.takes.includes("goals")).map((command) => command.id).sort()).toEqual(["goals.delete_canceled", "goals.restore"]);
  expect(ofGoals.filter((command) => "send" in command.runs && !command.changes).map((command) => command.id), "a command that sends changes something").toEqual([]);
});

const approve: Command = { id: "test.approve", label: "Approve the plan", says: "Approves the plan.", takes: ["goal"], changes: true, runs: sends("approvePlan", (given) => [given.goal ?? ""]) };
const users: Command = { id: "test.users", label: "Users", says: "Opens the Users page.", takes: [], changes: false, admin: true, runs: opens(() => "/sysadmin/users") };
const raise: Command = { id: "test.raise", label: "Raise the budget", says: "Raises the budget.", takes: ["goal", "amount"], changes: true, runs: opens(() => "/") };

test("the open page gives a command its goal or its task, by the features' routes", () => {
  expect(givenBy(FEATURES, "/goals/g-1")).toEqual({ goal: "g-1", task: undefined });
  expect(givenBy(FEATURES, "/goals/g-1/plan")).toEqual({ goal: "g-1", task: undefined });
  expect(givenBy(FEATURES, "/tasks/t-1")).toEqual({ goal: undefined, task: "t-1" });
  for (const fixed of ["/", "/goals", "/goals/new", "/tasks", "/nowhere"]) expect(givenBy(FEATURES, fixed)).toEqual({ goal: undefined, task: undefined });
});

test("a command is offered only when all it takes is given, and an admin's only to an admin", () => {
  const all = [approve, users, raise];
  expect(offered(all, givenBy(FEATURES, "/goals/g-1"), false)).toEqual([approve]);
  expect(offered(all, givenBy(FEATURES, "/goals"), false)).toEqual([]);
  expect(offered(all, givenBy(FEATURES, "/goals"), true)).toEqual([users]);
  expect(offered(all, { goal: "g-1", amount: 20 }, true)).toEqual(all);
});

// The goal's row lists the moves the goal offers now (planner/goal_moves.py), so a caller offers Resume to a
// paused goal and never Pause, and offers neither before it has read the row.
test("a command that is one of a goal's moves is offered only for a goal whose row lists the move", () => {
  const pause = COMMANDS.find((command) => command.id === "goals.pause")!;
  const resume = COMMANDS.find((command) => command.id === "goals.resume")!;
  const review = COMMANDS.find((command) => command.id === "goals.review_plan")!;
  expect(offered([pause, resume, review], { goal: "g-1" }, false, ["resume", "cancel"])).toEqual([resume, review]);
  expect(offered([pause, resume, review], { goal: "g-1" }, false)).toEqual([review]);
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
  expect(() => described(users, {})).toThrow("The command test.users opens a page and describes no send.");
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
