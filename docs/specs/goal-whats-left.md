# A finished goal shows what's left, and each item is one click from a goal

## Why

A goal can end with work left in four places, and its page shows only one of them:

- **Follow-up issues.** Muxxy files a review finding that doesn't block the merge as an issue after the merge
  (`planner/follow_ups.py`). It has no goal label, so the goal can still finish. Muxxy records a
  `follow_ups_filed` event naming the goal, and no page reads it.
- **Issues the goal left:** open, held, set aside, failed or refused when it ended.
- **The plan's gaps**, and parts of the spec left out of scope.
- **The planner's suggestions**, shown as Next steps (`planner/next_steps.py`, `NextSteps.tsx`).

The planner writes Next steps from the goal's own issues, tasks, plan and spec (`narratives._goal_facts`), so it
never sees the follow-ups. On Dec 15, "Rank daily activity quartiles by events, most active first" (g-effc3189e2e2)
filed the D363 citation follow-up (VL-16307). "Add totals row to cost simulator table" (g-904e37409c54) filed the
release row follow-up (VL-16313). Neither goal's page mentions its follow-up. Next steps suggested other work
instead, and the second goal took more than 30 seconds to show it while saying it would take a few seconds.

Starting a goal from a step also passes only a sentence (`next_steps.fields_for`). If a step came from a
follow-up, the new goal's planner would write that work up again as a new issue, so the same work would be
filed twice.

A separate planner that drafts a plan for each finished goal would follow its own rules, and they would come
to differ from the planner's. It would also pay for plans on goals nobody continues. So this spec gathers what's
left from Muxxy's records, which costs nothing, and lets the planner draft a plan only when a person starts a goal
from an item.

## What we want

- **Next steps becomes "What's left".** It sits where Next steps is now. Every place in the console that names
  Next steps uses the new name: Help, the goal's commands, the Overview's work report and the Performance page.
  So do the AI models description (`config/ai_models.py`) and the spend limit's message (`narratives.py`).
- **Its items come in three groups, in this order:**
  - **Follow-ups from reviews:** each issue Muxxy filed for the goal, from its `follow_ups_filed` events. Each
    shows the issue's key and title, its status in the tracker, and the pull request and the findings it came
    from. A closed follow-up shows as done. A follow-up another goal holds names that goal, with a link, in place
    of a start button. When Muxxy adds a finding raised again to an open follow-up as a comment, it records
    an event for that too, so the goal lists that issue. Today it records none.
  - **Issues the goal left:** on an ended goal only, each issue open, held, set aside, failed or refused at the
    end, with the reason Muxxy recorded. A running goal still holds these issues, and `store.add_refs` refuses an
    issue an open goal holds, so a start button on one would fail until the goal ends.
    A left issue whose pull request is still open has no start button, since the new goal would get the old
    goal's task. The `left-open` list leaves these out the same way.
    The issues the goal created that are still open keep their **Close as not planned** button. That list moves
    here from `LeftOpenIssues`, which goes, so the ended goal's page lists those issues once.
  - **Suggestions:** the planner's, written as today from the plan's gaps, the spec and the goal's records. The
    planner gets the two groups above and suggests no work they already cover. The follow-ups' keys are part of
    what makes the planner write the suggestions again, and `follow_ups_filed` counts as a change to the goal
    (`events/types.py`), so the page reads again when one arrives. This matters because a sweep marks a goal
    met before it files the last pull request's follow-ups, so suggestions can be written in between.
- **A met goal's follow-ups are always filed.** A met goal's hourly look (`sweep.follow_up_goal`) also files
  the follow-ups not filed yet. Today, if the tracker refuses the last follow-ups, a met goal is never swept
  again, so they are never filed.
- **The first two groups need no model call.** A follow-up's key, pull request and number of findings come
  from its event. Its title, status and acceptance checks come from a tracker read. When the tracker doesn't
  answer, the item shows what the event holds and says the tracker couldn't be read. Follow-ups show on a running
  goal too, since no goal holds them. Only Suggestions waits for the model, under its own heading. Its waiting
  line says that the planner is writing suggestions and promises no time.
- **A problem with suggestions never hides the other groups.** Today the whole read fails when Muxxy has stored
  no suggestions and can't write them: they're off, over their daily limit, or failed (`NextStepsError`). Instead,
  the first two groups show, and Suggestions says why it has none and what to do.
- **Each item says more than one sentence:**
  - what it covers: the issues by key, or a suggestion's work in a few lines, shown without a click;
  - which repos it touches;
  - what done looks like: the issue's acceptance checks, or the suggestion's;
  - where it came from: the pull request, the issue's reason, or the plan gap or spec line;
  - what starting it costs: what planning may spend (the figure the Change goal page's "What happens when you
    save" box shows, `plan_api._planning_usd`), and the budget the new goal gets. Muxxy guesses no other cost.
- **A goal started from a follow-up or a left issue takes those issues in.** They join the new goal as picked
  issues (`refs`), with the first goal's repos, tracker and settings. Its statement names the issues and the goal
  they came from. Its planner plans those issues and doesn't write them up again.
- **Several items can start one goal.** Each item has a checkbox, and "Start a goal from these" makes one goal
  from every item checked. A goal's page lists only its own items, so the items come from one goal.
- **"Plan it first" is the default way to start.** Muxxy creates the new goal with Plan only on (`plan_only`). The
  planner drafts the plan. Approving the plan creates its new issues: the person approves it, or Muxxy does at
  the autonomy levels that approve their own plans. The goal then pauses, and Muxxy builds nothing until the
  person presses **Build this plan**. The other choice, "Plan and build", starts the way a step starts today.
  Next to the button, the page says what each choice does and costs.
- **What's already started shows its goal.** Muxxy stores each item someone started a goal from: its key (a
  suggestion's step id, or the issue key), its title and reason, and the goal it started. The list draws started
  items from that record, because they would otherwise disappear:
  - a new goal that takes a left issue deletes the ended goal's record of it (`store.add_refs`);
  - starting a suggestion changes the key Muxxy keeps the suggestions under (`next_steps.py`), so the next read
    writes the list again without it;
  - `from_step` holds one value, so it can't record several items.

  Starting the same item twice makes one goal.
- **The new goal says where it came from**, as "This goal continues ..." does now.
- **Add follow-on goal stays**, for a goal the person writes from scratch.
- **One read and one start.** `GET /v1/goals/{id}/next-steps` also answers with the follow-ups and the left
  issues. Starting takes one or more items and the choice of how to start. `write=false` still writes no
  suggestions.

A follow-up stuck in Draft still shows here, with its status. Picked issues can start in any status, so a goal
can take it in. The bug that leaves follow-ups in Draft is VL-16366.

## Tests

No test calls a model or a tracker.

- A goal whose merged pull request left follow-ups lists each follow-up's key, title, status and pull request.
- A closed follow-up shows as done. A follow-up another goal holds names that goal and has no start button.
- The follow-ups and the left issues are in the read while the planner is still writing the suggestions.
- A running goal's read has its follow-ups and no left issues.
- On an ended goal, Close as not planned works from the left issues, and `LeftOpenIssues` is gone.
- The facts the planner writes the suggestions from include the follow-ups and the left issues.
- Starting from a follow-up creates a goal with that issue in its `refs`, Plan only on, and the first goal's
  repos, tracker and settings. The test checks what the planning run receives: the issue, as one the goal
  already holds.
- Starting from two items makes one goal that holds both.
- Starting the same item twice makes one goal.
- A started left issue, a started suggestion and a goal started from two items each still show with their goal
  after the next read.
- A follow-up filed after the planner wrote the suggestions makes it write them again.
- A met goal whose last follow-ups the tracker refused files them on its next hourly look.
- With the tracker down, each follow-up shows its key, pull request and number of findings, and says why the rest
  is missing.
- With suggestions off, over their limit or failed, the read still has the follow-ups and the left issues.
- A left issue whose pull request is open has no start button.
- A finding added to an open follow-up as a comment lists that follow-up on the goal.
- A goal started with "Plan it first" pauses once its plan is approved and its new issues exist. It starts
  no task until Build this plan.
- "Plan and build" creates a goal with Plan only off.
- The waiting line names no time.

## Build plan

Six pull requests, each shipping on its own. Each updates `docs/technical-design.md` for what it changes. Opus
builds every pull request but one, at xhigh effort. Fable builds the start route, which has the most ways to go
wrong: two clicks must make one goal, taking a left issue deletes the ended goal's record of it, one goal can
hold both existing issues and a suggestion that has no issue yet, and the old start route must keep working until
the console stops calling it. A mistake there loses a record or pays for a second goal.

| Pull request | What it builds | Comes after | Built by |
|---|---|---|---|
| Follow-ups always filed | A met goal's hourly look files the follow-ups not filed yet. A finding added to an open follow-up as a comment records an event. `follow_ups_filed` and that event count as a change to the goal. | none | Opus |
| What's left read | `GET /v1/goals/{id}/next-steps` also answers with the follow-ups and the left issues, with their tracker details. It answers when the tracker is down or suggestions fail. A left issue whose pull request is open has no start button. | Follow-ups always filed | Opus |
| Suggestions | The planner's facts and digest include both groups, so a follow-up filed later makes it write the suggestions again. Each suggestion names its repos, what done looks like and where it came from. | What's left read | Opus |
| Start route | A table of started items, and a start that takes one or more items and the choice of how to start. Issues join the new goal as picked issues, and Plan only is on for "Plan it first". | What's left read | Fable |
| What's left panel | Next steps becomes "What's left" wherever Muxxy names it. The panel draws the three groups. Close as not planned moves into the left issues, and `LeftOpenIssues` goes. | What's left read | Opus |
| Starting from the console | Checkboxes, "Start a goal from these", the two start choices with what each costs, and started items shown with their goal. | Start route, What's left panel | Opus |

Tests go with the pull request that builds what they check. Suggestions and Start route both change
`next_steps.py`, so they run one after the other. The panel can run beside either.

## Built so far, for the start route

Rows 1, 2, 3 and 5 of the build plan are merged and deployed:

| Row | Pull request | Merge commit |
|---|---|---|
| Follow-ups always filed | PR #1745 | f977219b |
| What's left read | PR #1746 | 928798d0 |
| Suggestions | PR #1747 | 22a008d1 |
| What's left panel | PR #1748 | eb4b72eb |

The start route (Fable) comes next, then Starting from the console. What the start route builds on:

- **The read.** `GET /v1/goals/{id}/next-steps` (`planner/next_steps.py`, `planner/whats_left.py`) answers on
  every read with:
  - `follow_ups`: `ref`, `title`, `status`, `closed`, `pull_requests` (`url`, `findings`), `repos`, `checks`,
    `held_by` (`id`, `title`, or null), `can_start`, `why_not`, `unread`;
  - `left`, on an ended goal only: `ref`, `title`, `why`, `suggested`, `can_start`, `why_not`, `can_close`;
  - `steps`: `id`, `title`, `why`, `statement`, `goal` (the goal started from it, or null), and `repos` and
    `done` on steps written since PR #1747;
  - `budget_usd`, `planning_usd`, `started`, `continues`, `unread`, and `why` when there are no suggestions.
- **Who may start what.** `whats_left.startable` decides `can_start` and `why_not` once: closed, held by an open
  goal, or a left issue whose pull request may be open (`cancel_issues.pull_open`). The start route refuses by
  the same function, so the page and the server can't disagree.
- **Whose holds count.** `store.holding` and `store.holders` read under the person's row rules, as
  `store.add_refs` does. So a follow-up held by another user's open goal shows as startable, and `add_refs`
  reads with the same rules. The start route decides which reading it uses and says so.
- **Why started items need their own table.** A new goal that takes a left issue deletes the ended goal's
  record of it (`store.add_refs`). Starting a suggestion changes the digest Muxxy keeps the steps under, so the
  next read writes them again without it. `from_step` (`next_steps._record_origin`) holds one value. The
  started-items table holds each item's key (a step's `id`, or the issue's ref), title and reason, and the goal
  it started.
- **What a started goal gets.** `next_steps.fields_for` gives the first goal's repos, tracker and settings
  (`HANDED_ON`), and `next_steps.budget_for` its budget. A goal started from issues also needs `refs` and, for
  "Plan it first", `plan_only` (`GoalIn` in `planner/service.py`). Build this plan turns `plan_only` off.
- **The old start route stays.** `POST /v1/goals/{id}/next-steps/{step}/goal` (`start_goal`, one lock per goal
  and step) is what the console calls today, through `startNextStep` in `console/src/features/goals/api.ts`.
  It keeps working until Starting from the console stops calling it.
- **The console.** `console/src/features/goals/WhatsLeft.tsx` draws the three groups. Follow-ups and left
  issues have no start button yet. Their types (`FollowUp`, `LeftIssue`, `Startable`) are in `api.ts`.
- **Design notes.** Each pull request so far left `docs/technical-design.md` alone and put its design notes in
  its description, by the owner's rule. One docs pull request applies them later. Do the same.
