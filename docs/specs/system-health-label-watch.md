# System health files issues, and a goal that watches its label fixes them

## Why

System health starts and runs goals of its own: one per high defect, with its own start rules, its own limit on
how many run at once, its own level and a monthly budget. A goal that watches a label already turns each new issue
into a fix. Two ways to do one job means duplicate code, and two sets of rules for a sysadmin to learn.

## What we want

![New goal with the Self-healing system card picked: the page asks only for the budget per month and the level](system-health-label-watch/new-goal.png)

![The System health tab: the label can't change, a new Fixing row shows the goal that watches it, and three settings are gone](system-health-label-watch/system-health-tab.png)

- **System health files; it doesn't fix.** It files its defects as issues, as it does today: by itself when
  "Filing an issue" says so, or when a sysadmin presses File issue.
- **Its label is always `muxxy:system-health`.** It's no longer a setting. When this ships, System health adds
  the label to every open issue it filed under the old one, so the goal finds them.
- **A goal that watches the label fixes them.** System health starts no goal.
- **New goal gets a "Self-healing system" card** in "What does the goal start from?", beside "Watch a label".
  Only a sysadmin sees it. It starts a goal titled "Self-healing system" that watches `muxxy:system-health` in
  Muxxy's own repo (`settings.own_repo`). The goal gets the `sysadmin` audience, so only sysadmins see it, its
  tasks and its costs. When an open goal already watches the label, the card says so and links to it.
- **The page is short for this card.** The card sets the label, the repo, the title and what the goal works on,
  so the page skips the "Where from?" and "Which repositories and issue tracker?" steps. It shows one line saying
  what the card set, then asks only for the budget per month and how much Muxxy does without asking. Every other
  setting takes the value "Watch a label" starts with. Change goal on this goal offers the same two settings.
- **That card is the one way to start this goal.** "Watch a label" doesn't offer `muxxy:system-health`, and the
  route refuses a goal that watches it unless the request comes from the card and the person is a sysadmin.
- **The System health tab loses four settings:** "Starting a fix" (`auto_start`), "Level" (`level`), "Monthly
  budget" (`monthly_budget`) and "Label" (`label`). A saved document that still holds them loads, and the loader
  drops them, as it drops other removed keys (`settings.REMOVED`).
- **The tab shows the label and the goal that watches it,** with a link to the goal. When no open goal
  watches it, the tab says so, and a button opens New goal with the "Self-healing system" card picked.
- **What goes:**
  - automatic starts (`health/starting.py`), with the rules that hold a problem back from one (`store.auto_hold`);
  - the sysadmin goals System health makes (`health/goals.py`) and the code that starts one (`fixing.start`);
  - Fix it on the Health page, and the `start_health_goal` and `fix_task_policy` needs;
  - the monthly budget, and every check against it (`over_monthly_budget`, which automatic starts and summaries
    call);
  - the task policy's `system_parallel`, and the scheduler's slots kept for System health's goals;
  - `docs/specs/system-health-spend-limit.md`, which only moves the monthly budget into a spend limit.
- **Muxxy tests that each fix worked** (`health/verifying.py`), as it does today. Today a problem moves to fixing
  when its own goal starts, and to fix merged when that goal is met. It moves to fixing when a goal takes in its
  issue instead, and to fix merged when the task for its issue merges its pull request. From there it goes on as
  today: verified after the deploy and a quiet day, or regressed, which reopens the issue. A goal that watches a
  label takes a reopened issue back, as it does any closed issue it holds. Muxxy can test a fix only against a
  problem it logged, so this covers the issues System health filed, which carry the problem's signature, and no
  other issue.
- **The Health page links each problem to its issue's task,** where it now links the problem's goal. Where the
  Health page or Needs you offered to start a goal for a problem, it opens the goal that watches the label, or New
  goal with the "Self-healing system" card picked when none does.
- **Goals already running.** A System health goal still open when this ships runs to its end. Muxxy checks its fix
  the same way, by its issue's task. Its goal stays visible only to sysadmins: the `audience` field and the code
  that reads it stay.

## How to build it

- **The card is a preset of "Watch a label".** It sends the same `watch` request the
  route already takes, so the route's checks still run: a monthly budget, and one open goal per label. Add only
  what differs: the sysadmin check, the `sysadmin` audience and the fixed title.
- **New goal and Change goal keep one set of steps.** The card hides steps and fixes values through the parts the
  page already has, such as `LockedValue` (`steps/locked.tsx`). Don't build a second page or copy a step.
- **One constant for the label.** One file defines `muxxy:system-health`: `health/settings.py`. Filing, the
  card, the route and the tab import it, and no other file spells it out.
- **Testing a fix reuses what it reads today.** It reads the same `pull_request_merged` events it reads now, keyed
  by the issue's task. Don't keep a second path for System health's own goals.
- **Remove what goes completely.** Leave no dead branch, flag, setting, need or test behind. Old settings are
  dropped through `settings.REMOVED`, and a migration only adds: a column no code reads any more goes in a later
  pull request.
- **Follow AGENTS.md** and run the `design-and-scope` skill on each pull request. Search for every place that shows
  or uses what changes: the label, `auto_start`, `level`, `monthly_budget`, `system_parallel` and Fix it. That
  includes help topics, "i" tips, voice routes and the console's tests. Update or remove each one.

## Tests

- No code makes a goal owned by `system`. Only a goal that watches `muxxy:system-health` gets the `sysadmin`
  audience.
- A sysadmin sees the "Self-healing system" card and starts the goal from it. Anyone else sees no card, and the
  route refuses their goal that watches `muxxy:system-health`.
- "Watch a label" doesn't offer `muxxy:system-health`.
- With an open goal already watching the label, the card links to that goal and starts no other.
- A problem whose issue a goal takes in moves to fixing. The merge of its issue's task moves it to fix merged, then
  to verified after a quiet day. A sighting after the deploy moves it to regressed and reopens the issue, and the
  goal that watches the label takes the issue back.
- A System health document that still holds `auto_start`, `level`, `monthly_budget` or `label` loads without
  them.
- Every issue System health files has the label `muxxy:system-health`, and an open issue it filed under the old
  label gets the new one.
- After a sysadmin picks the "Self-healing system" card, New goal asks only for the budget per month and the level,
  and the saved goal watches `muxxy:system-health` in Muxxy's own repo.
- The System health tab shows the open goal that watches its label, or the button to start one when none does.
- The Health page's row for a problem links its issue's task, and offers no Fix it.
