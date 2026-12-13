# Change goal: the New goal steps, filled in

A person who started a goal in the wrong repo, or who wants it to do something else, changes it on one page. The
page shows the four New goal steps, filled in from the goal. It says what the change does to work already under
way. The person saves once, and Muxxy plans the goal again once. Five specs build it. Each row links to one, in
the order to build them.

![The Change goal page with step 2 open: acme/web-legacy removed, acme/web-app added, and what happens when you save](change-goal/change-goal.png)

| Spec | What it adds | Needs first |
|---|---|---|
| [The New goal steps become shared parts](change-goal-steps.md) | New goal's four steps as parts another page can use, with fields that can be locked | Nothing |
| [The planner says what a change would do](change-goal-what-happens.md) | A free preview of a change, and Muxxy's repo pick for a saved goal | Nothing |
| [One save changes a goal and plans it once](change-goal-save.md) | The whole change in one request, with one planning run | What a change would do |
| [The Change goal page](change-goal-page.md) | The page at `/goals/{id}/change` | The three above |
| [The Overview says what the goal is, and each setting has one place to change it](change-goal-one-place.md) | The Overview starts with the goal's repos and other facts. Every other editor of these settings leads to the page | The Change goal page |

The first two touch different paths, so they can be built at the same time.

## Why

The Change goal dialog (`console/src/features/goals/ChangeGoal.tsx`) offers two things: add issues, or describe a
change in words. A goal's repos can be changed only on its Settings tab, and that change says nothing about the
work it leaves behind:

- A plan waiting for approval still names the old repo, so it can't be approved. Muxxy plans again only when an
  issue held for its repo finds one (`repos_changed` in `src/meta_harness/planner/service.py`).
- Tasks already running in the old repo keep running, and their pull requests stay open. The change drops only
  issues that have no task yet (`store.update`).
- Issues the goal created in the old repo stay open in the tracker.

## What can change

| Step | Can change | Stays as created |
|---|---|---|
| What does the goal start from? | Nothing | Issues, a spec, a description or a label watch |
| Which repositories and issue tracker? | The repos, by hand or with Let Muxxy pick again | The tracker and its settings: project, assignee, Jira parent |
| The third step | The label, picked issues, the description, and a change described in words | The spec or epic, Create an epic, Plan only |
| How should it run? | Autonomy, budget, allowed overage, priority, parallel tasks, adversarial plan review | Start after |

The locked settings decide where every issue lives and how the goal began. Changing them partway would mean moving
issues between trackers or projects. A person who needs that cancels the goal and starts a new one.
