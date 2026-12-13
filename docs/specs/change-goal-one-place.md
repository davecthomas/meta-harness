# The Overview says what the goal is, and each setting has one place to change it

Needs `docs/specs/change-goal-page.md` built first.

## Why

The goal's Overview tab tells the story of its work, and says nothing about what the goal is. It doesn't show
even the repos the goal works in. To learn them, a person opens the Settings tab, where the repos sit in a list of
more than a dozen rows that mixes what the goal is with how it runs.

Once the Change goal page exists, the Settings tab would also be a second place to change the repos, the label and
how the goal runs. It has no "What happens when you save" box, so a repo change there would still skip the choice
about running tasks.

So the facts that say what the goal is move to the top of the Overview, the Settings tab keeps how the goal runs,
and each of these settings is changed in one place: the Change goal page.

## What we want

- **The Overview starts with "About this goal"**, a short read-only summary above the spec and the story
  (`tabs/OverviewTab.tsx`). Its rows, in this order:
  - **Repos**: each repo with its base mark (`RepoMarker`), and Muxxy's reason for it (`repo_reasons`) under it,
    as the Settings tab shows them now. The row keeps the id `goal-repos`.
  - **Issues from**: the tracker and its settings, then the label, "Picked issues" or the spec. The tracker part
    says "Set when the goal was created. It can't be changed.", as it does now.
  - **How much Muxxy does without asking**.
  - **Budget**: spent and the limit, as `BudgetRow` (`budget.tsx`) shows them.
  - **Started**: when the goal started, or "Not started".
- **Each row has a pencil that opens the Change goal page at the step that holds it.** Repos opens step 2. The
  label opens step 3, or step 4 for a source whose label is under More. How much Muxxy does without asking and
  Budget open step 4. Issues from and Started have no pencil. An ended goal shows the rows with no pencils.
- **The rows move; they are not copied.** They come off the Settings tab, so each fact shows in one place. They
  live in a new `GoalSummary.tsx` that the Overview draws.
- **The Settings tab keeps how the goal runs**: Assignee, Parent (Jira only), GitHub access, Priority, Parallel
  tasks, Don't start incomplete issues, Mark new files with their run, Created, and Met or Ended. Priority and
  Parallel tasks show their values with a pencil that opens step 4.
- **The tabs keep their order.** The Overview stays first.
- **The inline edits go**: `LabelEdit`, `ReposEdit` with `RepoChoice`, `AutonomyEdit`, `PriorityEdit` and
  `ParallelEdit` in `GoalFields.tsx`, and the inline budget edit (`BudgetEdit`) that `BudgetRow` draws on the
  Settings and Spend tabs. On the Spend tab the budget's pencil opens step 4 too. The budget buttons of a need, such
  as raising a reached budget, stay as they are.
- **GitHub access, Don't start incomplete issues and Mark new files with their run** are not New goal steps. They
  keep their inline edits.
- **The description on the goal's page.** Its pencil and Improve with AI open the Change goal page at the step that
  holds the description. A new description then plans the goal again, like any other change to what the goal does.
  The title keeps its inline pencil.
- **Needs.** The `no_repo_found` need marks the Overview tab now: `needs: ["no_repo_found"]` and
  `needAt: "goal-repos"` move from the Settings tab to the Overview tab (`tabs/index.ts`). The need's "Choose the
  repos" (`needActions.tsx`) opens the page at step 2. So does a held issue's "Change the goal's repos"
  (`sizing.tsx`). `planner/needs.py` still decides the list; only where the button leads changes.
- **Words that name the old dialog.** The Work tab's "pick issues with Add issues" (`tabs/WorkTab.tsx`) and the
  Goals help topic (`console/src/features/help/topics.ts`) describe the page instead. The help topic reads: "On a
  goal that has not ended, Change goal opens its steps, filled in. Change its repos, issues, description or how it
  runs, and see what happens to work under way before you save."
- **Help that describes the tabs** (`topics.ts`) says what each holds now:
  - The tabs list: Overview reads "What the goal is: its repos, where its issues come from, how much Muxxy does
    without asking, its budget and when it started. Then where it was planned from, the Goal Planner's updates,
    the Narrative so far and what comes next." Settings reads "How the goal runs: who its issues are assigned to,
    GitHub access, priority, parallel tasks and its dates."
  - The goal page topic's "The Settings tab changes the goal's settings." becomes "Change goal changes the goal."
  - The autonomy topic's "You can change it later on the goal's Settings tab." becomes "You can change it later
    with Change goal."
  - The comments in `needActions.tsx` and `sizing.tsx` that place the Repos field on the Settings tab name the
    Overview.
- **`api.changeGoal` stays** (`POST /v1/goals/{id}/changes`). The voice command "Change the goal, with words"
  (`goals.change` in `console/src/features/goals/goalCommands.ts`) uses it.
- **A source test** fails a file under `console/src/features/goals` that edits the repos, label, autonomy, budget,
  priority or parallel tasks in place, outside the steps.

Paths: console/src/features/goals, console/src/features/help

## Tests

- The Overview shows About this goal first, with each repo, its base mark and Muxxy's reason for it.
- Each row's pencil opens the Change goal page at the right step. An ended goal's rows have no pencils.
- The Settings tab shows none of the rows the Overview shows, and the Overview shows none of the Settings tab's.
- Priority and Parallel tasks on the Settings tab show a pencil that opens step 4, and no input.
- The Spend tab's budget pencil opens step 4, and a need's budget buttons still work.
- GitHub access, Don't start incomplete issues and Mark new files with their run still save in place.
- The `no_repo_found` need marks the Overview tab. Choose the repos and Change the goal's repos open the page at
  step 2.
- The description's pencil and Improve with AI open the page at the step that holds the description.
- The help topic and the Work tab name the Change goal page.
- The source test fails a file that imports one of the removed inline edits.
