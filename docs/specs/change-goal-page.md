# The Change goal page

Needs these built first: `docs/specs/change-goal-steps.md` (the shared steps),
`docs/specs/change-goal-what-happens.md` (`GET /v1/goals/{id}/change` and the repo pick) and
`docs/specs/change-goal-save.md` (`POST /v1/goals/{id}/change`).

## Why

The Change goal dialog (`console/src/features/goals/ChangeGoal.tsx`) offers two things: add issues, or describe a
change in words. A person who picked the wrong repo has to find the Repos field on the Settings tab. That field
doesn't say what happens to the work under way. The page shows every setting a person may change, in the steps
they used to make the goal.

## What we want

- **A page at `/goals/{id}/change`**, registered in `console/src/features/goals/index.tsx`. The open step is in the
  address (`?step=2`), as on New goal, so Back closes it. The Change goal button on the goal's page opens the page,
  and so does its entry in the phone menu. The dialog `ChangeGoal.tsx` and its test go.
- **The top of the page**, as on New goal: the trail Goals / {title} / Change, the goal's title with its pencil,
  the badge "Changing this goal", and the line "Open a step to change it. Nothing changes until you save."
- **The four steps**, from `console/src/features/goals/steps/`, filled in with `fromGoal(goal)`. Each is folded to
  its answer with a pencil at first. A changed step says "Changed" beside its question.
  1. **What does the goal start from?** Locked.
  2. **Which repositories and issue tracker?** The repo picker. A saved repo the person unticks is marked
     "removed", and a new one is marked "added". "Let Muxxy pick again" calls `POST /v1/goals/{id}/repos/pick`,
     ticks the repos Muxxy picks and shows its reason under each. Under the button: "Muxxy reads the goal and picks
     its repos, with a reason for each." When Muxxy finds none, the step shows the `no_repo_found` need's
     sentence. The tracker and its settings are locked.
  3. **The third step**, by the goal's source, as on New goal:
     - Issues that already exist: the label and Pick issues. The tracker's switches are locked.
     - A spec or an epic: the spec, locked.
     - I'll describe it: the description, with Improve with AI.
     - Watch a label: the label.

     Every source but a label watch also gets "What should change". This is the dialog's field today: 4000
     characters, with the microphone. Its help reads "Muxxy plans again with this as its note." Create an epic and
     Plan only show only when they are set, and they are locked. When the step is folded, under its answer: "Open
     it to add issues or describe a change."
  4. **How should it run?** As on New goal: the autonomy picker, and under More the adversarial plan review,
     budget, allowed overage, priority, parallel tasks and label. A label watch shows its budget per month. Start
     after shows only when it is set, and it is locked.

  The description shows in the step where New goal shows it.
- **"What happens when you save"**: a box under the steps, shown once the form differs from the goal. It reads
  `GET /v1/goals/{id}/change` with `useData(read, { keep: true })`, the change in its path.
  - Started tasks in a removed repo: "2 tasks are running in {repos}." (or "1 task is running in {repos}."), and
    a choice between "Cancel them and close their pull requests" and "Let them finish in {repos}". Neither is
    chosen at first, and Save waits for a choice. When the save plans again and some of the tasks wait on a pull
    request, "Let them finish" adds: "Muxxy looks at their pull requests again after you approve the new plan."
  - Issues not started in a removed repo: "3 issues in {repos} have not started. They leave the goal." When the
    goal created some of them, a checkbox follows, ticked at first: "Close them in {tracker} as not planned".
    When the goal created only some of them: "{m} of them existed before the goal, so they stay open."
  - The plan:
    - `now`: "Muxxy plans the goal again for {repos}." when the repos changed, or "Muxxy plans the goal again
      with your change." when they didn't. Then "You approve the new plan before any task runs.", or at YOLO
      "Muxxy approves the new plan itself."
    - `waits`: "Muxxy is drafting a plan now. It plans your change after that."
    - `kept`: the answer's `why`.
    - `none`: "Muxxy saves the change and doesn't plan the goal again."
  - Each reason in `refused`, shown beside Save.
- **The buttons.** Cancel goes back to the goal's page. When the form has changes it asks first
  (`useUnsavedChanges`, as New goal does). The save button reads "Save and plan again (up to {planning_usd})"
  when `plan` is `now`, and "Save" otherwise. It is off until something changes, while the running tasks wait for
  a choice, and while `refused` holds a reason. Beside the buttons, when `plan` is `now`: "One save, one new plan,
  however many steps you change." `console/src/money.ts` writes every amount.
- **Saving** sends `POST /v1/goals/{id}/change` through `useAction`. The send's `about` names the goal's row and
  the kinds the save changes: goal, issue, task, plan and needs. When the save succeeds, the goal's page opens and
  says each line of `said` and of `done.errors` (`sayEach`). A failure shows beside the button with what to do
  next, titled "The goal was not changed", as New goal's "The goal was not saved" alert does. The form keeps what
  the person entered.
- **A goal that has ended** (met or canceled) shows "This goal has ended. Reopen it on its page to change it.",
  with a link to the goal's page, and no steps.
- **Phone width.** The page fits a 360 px screen, as the phone-width browser test checks for every page.

Paths: console/src/features/goals

## How it looks

Step 2 open, after the person moved the goal from `acme/web-legacy` to `acme/web-app` and chose to cancel the
running tasks:

![The Change goal page with step 2 open: acme/web-legacy removed, acme/web-app added, and what happens when you save](change-goal/change-goal.png)

## Tests

- The Change goal button, and its entry in the phone menu, open `/goals/{id}/change`. No dialog opens.
- The page fills each step from the goal, folded, with step 1 and the tracker locked.
- Unticking a saved repo marks it "removed", and ticking a new one marks it "added". The step says "Changed".
- Let Muxxy pick again ticks the picked repos and shows each reason. An empty pick shows the `no_repo_found`
  sentence.
- The box shows the running tasks, the issues not started and the plan sentence from the preview. Save stays off
  until the person chooses what happens to the running tasks.
- At YOLO the plan sentence says Muxxy approves the new plan itself.
- A change to step 4 alone shows "Save", and the box says Muxxy doesn't plan the goal again.
- Save sends the whole change in one request, opens the goal's page and says the answer's lines.
- A refused save shows its reason beside the button, and the form keeps what the person entered.
- A goal that has ended shows the reopen line and no steps.
- Cancel with changes asks before leaving.
