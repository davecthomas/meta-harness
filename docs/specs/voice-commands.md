# One list of commands for the palette and the shortcuts

## Why

The command palette (`console/src/components/CommandPalette.tsx`) holds a short fixed list: the pages, New goal,
and the goals and tasks a search finds. Every other action lives in its page's button, so only that page can
run it. One list of commands lets the palette run any of them, and gives anything else that drives Muxxy the
same list.

## What we want

- **Each feature declares its commands** in a `commands.ts` beside its routes. `Feature` gains a `commands`
  field (`console/src/features/types.ts`), and `features/index.ts` registers them as it registers routes.
- **A command has** an id (`goals.approve`), a label, one sentence that says what it does, its arguments (a
  goal, a task, an amount, words), whether it changes anything, whether its button asks first, and what it
  runs: a page to open, or the described send its button runs (`api.ts`).
- **The palette and the keyboard shortcuts read the list.** The palette runs a send through `useAction`, so the
  answer shows as it does after a press. It offers a command when the open page gives its arguments, such as
  "Approve the plan" on a goal's page.
- **A command for each page**, made from the navigation's entries (`Feature.nav`), under the entry's label. An
  admin's pages are offered to admins only.
- **Every action in the console is in the list.** A button that takes no form is a command that runs its send,
  under its button's label. A form is a command that opens its page and names the sends the form runs.
  `console/src/commands.test.ts` fails a described send (`api.ts`) that no command names.
- **A command asks first when its button does** (`ConfirmButton`): Cancel the goal, Merge and Cancel the task
  among them.

**Open**

| Command | Opens |
|---|---|
| Open a goal | `/goals/{id}`, found through `GET /v1/search` |
| Open the plan | `/goals/{id}/plan` |
| Open a task | `/tasks/{id}`, found through `GET /v1/search` |
| New goal | `/goals/new` |
| Go back | The page before |

**A goal and its plan** (`features/goals/api.ts`)

| What the command does | Runs |
|---|---|
| Approve the plan | `approvePlan` |
| Plan again, with words or without | `replan` |
| Review the plan, Fix its findings | `reviewPlan`, `fixFindings` |
| Take Muxxy's fix to the plan, Dismiss it, Undo it | `acceptFix`, `dismissFix`, `undoFix` |
| Pause the goal, Resume it, Mark it done, Reopen it, Read its issues now | `goalAction` |
| Raise the budget, to an amount | `resumeBudget` |
| Change the goal, with words | `changeGoal` |
| Ask for an update | `askForGoalUpdate` |
| Watch the goal's label, Stop watching | `setWatch` |
| Get a stuck goal moving | `unstick` |
| Fix the default branch, Rerun its checks | `fixBase`, `rerunBase` |
| Start a goal from a next step | `startNextStep` |
| Act as me on the goal | `goalActAsMe` (`features/github/api.ts`) |
| Close the issues the goal left open | `closeLeftOpen` |
| Cancel the goal, saying what canceling does | `GET /v1/goals/{id}/cancel-effects`, `cancelGoal` |
| Restore canceled goals, Delete them | `restoreGoals`, `deleteCanceledGoals` |

**An issue in a goal** (`features/goals/api.ts`)

| What the command does | Runs |
|---|---|
| Run it anyway | `runAnyway` |
| Run a set-aside issue again | `retrySetAside` |
| Undo its split | `undoSplit` |
| Remove it from the goal, Close it once removed | `removeIssue`, `closeRemovedIssue` |
| Add issues to the goal, by key | `addIssues` |

**A task** (`features/tasks/api.ts`)

| What the command does | Runs |
|---|---|
| Merge | `mergeTask` |
| Retry the task, Retry it with a stronger model, Start it over | `retryTask`, `restartTask` |
| Rerun its checks | `restartChecks` |
| Tell the task's agent, now or when it stops, with words | `messageTask` |
| Stop its run after this turn, Pick one of its attempts | `messageTask` |
| Ask Muxxy about the task, with words | `askTask` |
| Raise the task's spend limit, to an amount, Check its budget again, End it | `decideBudget` |
| Run it as several attempts | `setAttempts` |
| Send its review's findings to be fixed now | `proceedReview` |
| Clear the task | `clearTask` |
| Cancel the task | `cancelTask` |

**A System health problem** (`features/admin/api.ts`), for an admin

| What the command does | Runs |
|---|---|
| File an issue for it | `fileProblem` |
| Start a goal that fixes it | `fixProblem` |

**By hand.** Each of these is a command that opens the page. A person fills the form in. A send is named by the
command that opens the page its form is on.

| Page or form | The sends it runs |
|---|---|
| New goal | `createGoal`, `similarGoals`, `answerSimilar`, `goalTitle`, `newGoalNeeds`, `draftGoal`, `draftFromSpec`, `enrichGoal`, `speechHeard` |
| A goal's settings | `patchGoal`, `acceptEnrichment` |
| Editing a plan | `savePlan`, `dismissPlanGap`, `dismissPlanFinding`, `setPlanReview` |
| Splitting an issue, fixing its text, choosing issues that are not ready | `splitDrafts`, `splitIssue`, `fixDraft`, `fixAccept`, `chooseStatuses` |
| Reviewing a task's changes | `claimReview`, `releaseReview`, `reviewVerdict`, `dismissFinding`, `commentOnLines` |
| Approving a workflow change, which a person reads first | `approveWorkflowChange` |
| Settings, model keys, the GitHub connection, the account menu | `saveSettings`, `setModelKey`, `removeModelKey`, `githubConnect`, `githubFinish`, `githubChooseOwners`, `githubDisconnect`, `viewAs`, `signIn`, `signOut` |
| Configuration | `saveConfig`, `rollbackConfig`, `readSkill` |
| The sysadmin pages | Every other send in `features/admin/api.ts` |
| The Overview: its question box, the kill switch, what Muxxy told you | `overviewAsk`, `setKillSwitch`, `setKillSwitchMode`, `markInformsRead` |

**Needs you.** Each item in the needs list is a command, labeled by its button and its goal ("Approve the plan:
Speed up the build"). It runs the item's first button, as `NeedButton` does. The palette reads the items
through `console/src/features/overview/needsYou.ts`.

Paths: console/src/features, console/src/components/CommandPalette.tsx

## Tests

- The registry test fails a navigation entry with no command, a command with no sentence, two commands with
  one label, and a described send that no command names.
- The palette lists a goal's commands on that goal's page and runs one through `useAction`.
- An admin's commands are offered to an admin and to nobody else.
- Each item in the needs list shows in the palette under its button's label.
