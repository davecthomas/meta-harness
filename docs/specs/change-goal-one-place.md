# One place to change a goal

Needs `docs/specs/change-goal-page.md` built first.

## Why

Once the Change goal page exists, the goal's Settings tab would be a second place to change the repos, the label
and how the goal runs. It has no "What happens when you save" box, so a repo change there would still skip the
choice about running tasks. Each of these settings gets one place to change it.

## What we want

- **The Settings tab** (`tabs/SettingsTab.tsx`) shows these settings with their values and a pencil: Label, Repos,
  How much Muxxy does without asking, Budget, Priority and Parallel tasks. The pencil opens the Change goal page
  at the step that holds the setting. Repos opens step 2. Label opens step 3, or step 4 for a source whose label is
  under More. The rest open step 4.
- **Their inline edits go**: `LabelEdit`, `ReposEdit` with `RepoChoice`, `AutonomyEdit`, `PriorityEdit` and
  `ParallelEdit` in `GoalFields.tsx`, and the inline budget edit (`BudgetEdit`) that `BudgetRow` in `budget.tsx`
  draws on the Settings and Spend tabs. On the Spend tab the budget's pencil opens step 4 too. The budget buttons
  of a need, such as raising a reached budget, stay as they are.
- **GitHub access, Don't start incomplete issues and Mark new files with their run** are not New goal steps. They
  keep their inline edits.
- **The description on the goal's page.** Its pencil and Improve with AI open the Change goal page at the step that
  holds the description. A new description then plans the goal again, like any other change to what the goal does.
  The title keeps its inline pencil.
- **Needs.** The `no_repo_found` need's "Choose the repos" (`needActions.tsx`) opens the page at step 2. So does a
  held issue's "Change the goal's repos" (`sizing.tsx`). The Settings tab's `needs: ["no_repo_found"]` and
  `needAt: "goal-repos"` (`tabs/index.ts`) move to the page. `planner/needs.py` still decides the list; only where
  the button leads changes.
- **Words that name the old dialog.** The Work tab's "pick issues with Add issues" (`tabs/WorkTab.tsx`) and the
  Goals help topic (`console/src/features/help/topics.ts`) describe the page instead. The help topic reads: "On a
  goal that has not ended, Change goal opens its steps, filled in. Change its repos, issues, description or how it
  runs, and see what happens to work under way before you save."
- **`api.changeGoal` stays** (`POST /v1/goals/{id}/changes`). The voice command "Change the goal, with words"
  (`docs/specs/voice-commands.md`) uses it.
- **A source test** fails a file under `console/src/features/goals` that edits the repos, label, autonomy, budget,
  priority or parallel tasks in place, outside the steps.

Paths: console/src/features/goals, console/src/features/help

## Tests

- The Settings tab shows each of those settings with a pencil that opens the right step, and no input for it.
- The Spend tab's budget pencil opens step 4, and a need's budget buttons still work.
- GitHub access, Don't start incomplete issues and Mark new files with their run still save in place.
- Choose the repos and Change the goal's repos open the page at step 2.
- The description's pencil and Improve with AI open the page at the step that holds the description.
- The help topic and the Work tab name the Change goal page.
- The source test fails a file that imports one of the removed inline edits.
