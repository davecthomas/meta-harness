import { expect, test } from "vitest";
import { bind, givenBy, offered, opens, sends, type Command } from "./commands";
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

// The sends still to name: no command runs them yet, since the goals', tasks' and forms' commands are not
// built. This list only shrinks. A command that names one takes it off, and a new send comes with its command:
// a button that takes no form is a command that runs its send, and a form is a command that opens its page.
const NOT_NAMED = [
  "acceptEnrichment", "addIssues", "answerSimilar", "approvePlan", "approveWorkflowChange", "askForGoalUpdate", "askTask", "cancelGoal",
  "cancelTask", "changeGoal", "chooseStatuses", "claimReview", "clearTask", "closeLeftOpen", "closeRemovedIssue", "commentOnLines",
  "costsRestart", "createGoal", "decideBudget", "deleteCanceledGoals", "deprovisionUser", "dismissFinding", "dismissFix",
  "dismissPlanFinding", "dismissPlanGap", "dismissProblem", "draftFromSpec", "draftGoal", "enrichGoal", "fixAccept", "fixDraft",
  "fixFindings", "githubChooseOwners", "githubConnect", "githubDisconnect", "githubFinish", "goalActAsMe", "goalTitle", "inviteUser",
  "markInformsRead", "messageTask", "newGoalNeeds", "overviewAsk", "patchGoal", "previewPublicPage", "proceedReview", "readSkill",
  "releaseReview", "removeIssue", "removeModelKey", "replan", "resetInviteEmail", "resetPublicPage", "restartChecks", "restartTask",
  "restoreGoals", "resumeBudget", "retrySetAside", "reviewPlan", "reviewVerdict", "rollbackConfig", "runAnyway", "saveConfig",
  "saveInviteEmail", "savePlan", "savePublicPage", "saveSettings", "setAttempts", "setInviteDomains", "setKillSwitch",
  "setKillSwitchMode", "setModelKey", "setPlanReview", "setProblemKind", "setUserRole", "setWatch", "signIn", "signOut", "similarGoals",
  "speechHeard", "splitDrafts", "splitIssue", "startNextStep", "undismissProblem", "undoFix", "undoSplit", "unstick", "viewAs",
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
  expect(NOT_NAMED.length, "NOT_NAMED only shrinks").toBeLessThanOrEqual(88);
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

test("a command given its arguments takes nothing more and runs the same send", () => {
  const bound = bind(approve, { goal: "g-1" }, { label: "Approve the plan: Speed up the build" });
  expect([bound.id, bound.label, bound.takes]).toEqual(["test.approve", "Approve the plan: Speed up the build", []]);
  expect("send" in bound.runs && [bound.runs.send, bound.runs.described({}).path]).toEqual(["approvePlan", "/v1/goals/g-1/approve"]);
});
