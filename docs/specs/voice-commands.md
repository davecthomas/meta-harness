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
- **The commands below**, each running what its button runs today.

**Open**

| Command | Opens |
|---|---|
| Open a goal | `/goals/{id}`, found through `GET /v1/search` |
| Open the plan | `/goals/{id}/plan` |
| Open a task | `/tasks/{id}`, found through `GET /v1/search` |
| New goal | `/goals/new` |
| Go back | The page before |

**A goal and its plan**

| Command | Asks first | Calls |
|---|---|---|
| Approve the plan | No | `POST /v1/goals/{id}/approve` |
| Plan again | No | `POST /v1/goals/{id}/replan` |
| Pause the goal, Resume the goal | No | `POST /v1/goals/{id}/pause`, `/resume` |
| Raise the budget, by an amount | No | `POST /v1/goals/{id}/resume-budget` with `add_usd` |
| Cancel the goal | Yes, saying what canceling does | `GET /v1/goals/{id}/cancel-effects`, `POST /v1/goals/{id}/cancel` |

**A task**

| Command | Asks first | Calls |
|---|---|---|
| Merge | Yes | `POST /v1/tasks/{id}/merge` |
| Retry the task | No | `POST /v1/tasks/{id}/restart` |
| Cancel the task | Yes | `POST /v1/tasks/{id}/cancel` |
| Tell the task, with words | No | `POST /v1/tasks/{id}/messages` |
| Approve the workflow change | No | `POST /v1/tasks/{id}/workflow-change/approve` |

**Needs you.** Each item in the needs list is a command, labeled by its button and its goal ("Approve the plan:
Speed up the build"). It runs the item's first button, as `NeedButton` does. The palette reads the items
through `console/src/features/overview/needsYou.ts`.

Paths: console/src/features, console/src/components/CommandPalette.tsx

## Tests

- The registry test fails a navigation entry with no command, a command with no sentence, and two commands
  with one label.
- The palette lists a goal's commands on that goal's page and runs one through `useAction`.
- An admin's commands are offered to an admin and to nobody else.
- Each item in the needs list shows in the palette under its button's label.
