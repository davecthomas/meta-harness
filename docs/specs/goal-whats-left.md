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
- **Its items come in three groups, in this order:**
  - **Follow-ups from reviews:** each issue Muxxy filed for the goal, from its `follow_ups_filed` events. Each
    shows the issue's key and title, its status in the tracker, and the pull request and the findings it came
    from. A closed follow-up shows as done. A follow-up another goal holds names that goal, with a link, in place
    of a start button.
  - **Issues the goal left:** on an ended goal only, each issue open, held, set aside, failed or refused at the
    end, with the reason Muxxy recorded. A running goal still holds these issues, and `store.add_refs` refuses an
    issue an open goal holds, so a start button on one would fail until the goal ends.
    The issues the goal created that are still open keep their **Close as not planned** button. That list moves
    here from `LeftOpenIssues`, which goes, so the ended goal's page lists those issues once.
  - **Suggestions:** the planner's, written as today from the plan's gaps, the spec and the goal's records. The
    planner gets the two groups above and suggests no work they already cover.
- **The first two groups come from records.** They show as soon as the page loads, with no model call.
  Follow-ups show on a running goal too, since no goal holds them. Only Suggestions waits for the model, under
  its own heading. Its waiting line says that the
  planner is writing suggestions and promises no time.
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
  from every item checked. The two DevFlow follow-ups above could have shipped in one pull request this way.
- **"Plan it first" is the default way to start.** Muxxy creates the new goal with Plan only on (`plan_only`). The
  planner drafts the plan. Approving the plan creates its new issues: the person approves it, or Muxxy does at
  the autonomy levels that approve their own plans. The goal then pauses, and Muxxy builds nothing until the
  person presses **Build this plan**. The other choice, "Plan and build", starts the way a step starts today.
  Next to the button, the page says what each choice does and costs.
- **What's already started shows its goal.** An item someone started a goal from shows that goal, as a step does
  now, and starting the same item twice makes one goal. A suggestion is known by its step id; a follow-up or a left
  issue by its issue key.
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
  repos, tracker and settings. Its plan creates no issue for that work.
- Starting from two items makes one goal that holds both.
- Starting the same item twice makes one goal.
- A goal started with "Plan it first" pauses once its plan is approved and its new issues exist. It starts
  no task until Build this plan.
- "Plan and build" creates a goal with Plan only off.
- The waiting line names no time.
