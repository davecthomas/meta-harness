# System health: Muxxy finds, files and fixes its own problems

Status: asked for by the owner on 2026-12-04. Not built. An epic: the stories are at the end.

## Why

Every warning and error a service logs reaches the sysadmin's Needs you as a "Check an error" card, and its
only button opens the Logs page. On 2026-12-03 the sysadmin's list held six such cards, and none named a
decision a person could make:

- A GitHub App permission was missing. It needs one grant from the sysadmin, made once.
- A goal hit the planner's own cap of 60 updates and logged an error 43 times. That is a Muxxy bug.
- The billing export had no table yet. The sysadmin already knew and was waiting on another team.
- One stuck task showed three times, once for each service that logged it.

Needs you is for decisions. A log line is a fact about the deployment. Muxxy has what it needs to sort these
facts, file the ones that are its own defects, and fix them in its own repo, with the sysadmin deciding how
much of that runs without them.

## Today

- `problems.py` sends each non-retry warning and each error as a `service_problem` event, at most once an hour
  for the same problem, with its count. A problem's signature is its logger and its message template.
- `problems.recent` reads the last day of those events. `actions.for_problems` makes one `fix_problem` need
  for each, unless `waits_out` finds an outside system's outage behind it.
- The event service gives these events only to a sysadmin, so only the sysadmin sees the cards.
- The Inbox shows a browser notification for each new need, when the user turned notifications on.
- The scheduler runs at most the task policy's `max_parallel` tasks at once (12), within `MH_MAX_SANDBOXES`
  (12). Users take turns for a free slot (`fair_order`). Nothing is kept for the deployment's own work except
  a deploy's smoke task, which runs whatever else is running.

## What a problem is

Each signature is one **problem**, kept in a new table, `planner.health_problem`. A problem has:

- Its signature, service, logger, level, the code location that logged it, and its latest message.
- Counts for the last hour, day and week, with when it was first and last seen.
- The tasks and goals its messages named, as a list of IDs.
- Its **kind**, its **priority** and its **state**, defined below.

### Kind

The kind decides what happens to a problem. It comes from the log call first, then from these rules, in order:

| Kind | How it is known | What happens |
|---|---|---|
| `outage` | `waits_out` finds an outside system down behind it, as now | Shown on the Health page as an outage. Never filed. |
| `setup` | The log call marks it with `extra={"problem": "setup"}`: a missing permission, setting or table | Shown with its remedy. If an action exists for the remedy (`grant_github`, `fix_setting`), the sysadmin's Needs you gets that action. Never filed. |
| `work` | Every message names the same task or goal, and the signature has named fewer than 3 different ones in the last week | Belongs to that work. The work's own need says what it waits for. Never filed. |
| `defect` | Everything else: every error, and a warning whose signature named 3 or more different tasks or goals in a week | A suggestion for a fix. It may be filed and fixed. |

A log site that knows its kind says so. A test lists every `log.warning` and `log.error` in `src/` that has
no kind and fails when the list grows, so new code marks its kind.

### Priority

A `defect` is **high** when any one of these holds, each a sysadmin setting:

- It happened 20 or more times in the last day (`high.per_day`).
- It named 3 or more different tasks or goals in the last day (`high.spread`).
- It has gone on for 6 hours or more with no hour free of it (`high.hours`).
- It stopped tasks from starting or finishing: the scheduler or the run service logged it at ERROR.

Every other `defect` is **normal**. Each sweep works out priority again, so a problem rises when it
grows and falls when it goes quiet. It falls only after a day under the line, so it never flaps.

### State

```text
seen ──► suggested ──► filed ──► fixing ──► fix merged ──► verified
              │           │         │            │
              └► dismissed ◄────────┘            └► regressed ──► filed (same issue, reopened)
```

- **seen**: a problem of any kind. Only a `defect` moves on.
- **suggested**: a `defect` waiting for the sysadmin, or for the setting that files it.
- **filed**: an issue exists for it in the tracker.
- **fixing**: a sysadmin goal is working that issue.
- **fix merged**: the fix's pull request merged. Muxxy waits for the deploy that holds it.
- **verified**: 24 hours have passed since that deploy without the problem. The issue closes.
- **regressed**: it came back after the deploy. The issue reopens, with a comment saying when and how often.
  A regressed problem is never started again on its own: it waits for the sysadmin.
- **dismissed**: the sysadmin chose not to fix it, for a time they pick (a day, a week, or for good) and with
  a reason. It comes back as `suggested` when that time ends, or when it reaches high priority after a
  dismissal that was not for good.

## The settings

A new configuration kind, **System health**, on the sysadmin's Configuration page. Like every setting, each
is checked at service startup (AGENTS.md). The table's last column says what a bad value does.

| Setting | Values | Default | A bad value |
|---|---|---|---|
| `suggestions` | on, off | on | Falls back to on |
| `file_issues` | `ask`, `automatic` | `ask` | Falls back to `ask` |
| `auto_start` | `off`, `high` | `off` | Stops the service: it spends money |
| `tracker`, `project` | Picked from the registered trackers and their projects | Jira, the sysadmin's own project | Stops the service |
| `issue_type` | Picked from the project's issue types | Bug | Stops the service |
| `label` | Picked from the tracker's labels | `muxxy-sysadmin-system-health` | Stops the service |
| `assignee` | Picked from the tracker's users | The sysadmin | Falls back to none |
| `repo` | Picked from the repo registry | Muxxy's own repo | Stops the service |
| `high.per_day`, `high.spread`, `high.hours` | Whole numbers | 20, 3, 6 | Fall back to the defaults |
| `goal_budget` | Dollars, at most the task policy's goal ceiling | $25, `block` | Stops the service |
| `monthly_budget` | Dollars | $200 | Stops the service |
| `starts_per_day` | Whole number | 3 | Stops the service |
| `autonomy` | Picked from the task policy's levels, never `yolo` | `standard` | Stops the service |
| `auto_merge` | on, off | off | Stops the service |

The task policy gains `system_parallel` (see Capacity).

Each value that must match a list is picked from that list, as the console's rule says. The label is a
setting so another deployment can use its own, and it ships as `muxxy-sysadmin-system-health`.

## The Health page

A new sysadmin page, **Health**, at `/sysadmin/health`, replaces the "Check an error" cards. It lists
problems grouped by kind, `defect` first, high before normal. Each row shows:

- The service, the message and the code location, linking to the line on GitHub at the deployed commit.
- Counts for the last hour, day and week, and first and last seen.
- The tasks and goals it named, each linking to its page.
- The kind, the priority and the state. A filed problem links to its issue. A fixing one links to its goal
  and its pull request.
- Its buttons, by state: **File issue** and **Dismiss** for `suggested`. **Fix it** for `filed`, which starts
  a sysadmin goal on the issue. **Open logs** on every row.

With `suggestions` off, the page lists problems and offers no File issue or Fix it, and nothing is filed or
started.

A sysadmin can change a problem's kind on its row, for example from `setup` to `defect`. Muxxy keeps that
choice for the signature from then on.

## Needs you

`for_problems` no longer adds anything to Needs you. A problem reaches it only as a decision, through
`planner/actions.py`, and only for a sysadmin:

| Action | When | Label (`ASKS`) |
|---|---|---|
| `fix_setup` | A `setup` problem whose remedy has an action | That action's own label, such as `grant_github`'s |
| `file_health_issue` | A high `defect` is `suggested` and `file_issues` is `ask` | "File the issue" |
| `start_health_goal` | A high `defect` is `filed`, and `auto_start` is `off` or a limit stopped it | "Fix it" |
| `review_health_fix` | A sysadmin goal's plan or pull request waits for the sysadmin | As for any goal's plan or review |

A normal-priority `defect` never reaches Needs you. It waits on the Health page. `fix_problem` is removed in
a later pull request, once no running code reads it.

## Filing the issue

When the sysadmin clicks File issue, or `file_issues` is `automatic` and a `defect` becomes high, Muxxy files
one issue in the configured tracker and project:

- **Type** `issue_type`. **One label**, `label`. **Priority**: the tracker's highest for high, its default
  for normal. **Assignee** `assignee`. **Status** Ready for Development, since Muxxy picks up nothing else.
- **Title**: what goes wrong, in a sentence, drafted from the message.
- **Body**, in the repo's issue form, with its Problem, Fix, Tests and `Paths:` sections. Code writes the
  facts: signature, service, location, counts, first and last seen, three sample messages and the tasks and
  goals named. A model drafts the Problem and the Fix from those facts and the code around the location, as
  the planner drafts other text. The model comes from `config/`, its kind is `health_issue`, and its spend
  counts against `monthly_budget`. `Paths:` names the logging file's directory.
- **Written through `outbound.prepare`**, as `Context(destination=tracker, kind="health_issue",
  author="model")`: it redacts credentials and runs the writing pass. A log message can hold a token, so the
  redaction is on for this kind whatever the task policy says.
- **Once for a signature.** Before filing, Muxxy looks for an open issue with the label whose body holds the
  signature. If it finds one, it links the problem to it and comments with the new counts.

While a problem is `filed`, Muxxy comments on its issue at most once a day, and only when its priority or its
counts have changed by half or more. An issue closed in the tracker by a person moves the problem to
`dismissed` for good, with "closed in the tracker" as the reason.

The issue then gets the trail every worked issue gets (VL-15080): the branch link, the pull request link
and a comment at each status change.

## Sysadmin goals

A sysadmin goal is a goal whose `audience` is `sysadmin`. It is new, and nullable, on `planner.goal`.

- **Who sees it.** `may_see` answers true for a sysadmin goal only to a sysadmin. Every list, count, page and
  route that calls `may_see` follows from that: goals, tasks, events, needs, Overview, narratives,
  Performance and search. No other user sees it, its tasks or its costs, and it counts toward no user's
  statistics. User statistics shows it on its own line, **System**.
- **Owner.** Its owner is `system`, a name no console user can have. The deployment's own keys pay for it,
  as they do for an admin's work.
- **What it holds.** One issue: the problem's. The goal is created with that issue picked by ref, the
  `repo` setting, `goal_budget`, `autonomy` and `auto_merge`. Its provenance is `system_health` with the
  signature.
- **Its page** shows the problem's row from the Health page above the board, so its reason is in view.
- **Costs.** `daily_cost.operator` is `system`. The sysadmin's cost pages show System health as one line.
- **Workflow files.** A fix that changes a workflow file waits for a person, as every change of one does at
  this autonomy (`tasks/workflow_changes.py`).

## Automatic start

With `auto_start` set to `high`, a sweep starts a sysadmin goal for each `filed` high `defect`, in priority
order, while all of these hold:

- Fewer sysadmin goals are open than `system_parallel`.
- Fewer than `starts_per_day` goals have started on their own in the last 24 hours.
- The month's System health spend is under `monthly_budget`.
- The problem has never regressed and was never dismissed.
- The problem was not logged by the health code itself (`meta_harness.health`), so a fault there cannot
  start goals to fix itself.
- The kill switch is off.

When a limit stops a start, the problem waits as `filed`, and the sysadmin's Needs you shows
`start_health_goal`, saying which limit stopped it. Turning `auto_start` off starts nothing new and stops
nothing running.

## Capacity

The task policy gains `system_parallel`, the slots kept for sysadmin goals: 2 by default, 0 to turn them off.

- The scheduler admits a sysadmin goal's tasks only into those slots, and every other task only into the
  `max_parallel` slots. So system work never takes a user's slot, and a user's work never takes a system
  slot. A free system slot stays free.
- Both lanes share the repo-area locks. A system task and a user's task on the same paths still run one at a
  time.
- A held system task's hold is new: `system_lane`, "2 system tasks are running, the most kept for system
  health. This one starts when one ends".
- The check at save becomes `max_parallel + system_parallel <= MH_MAX_SANDBOXES`.
- `MH_MAX_SANDBOXES` rises from 12 to 14 in `deploy/vm/boot.sh`. The VM is an e2-standard-32, sized for 12
  sandboxes at their profiles' caps (`deploy/terraform/release/variables.tf`). That story checks that 14
  fit in its CPU, memory and disk, and changes the machine type in the same pull request if they do not.

## Notifications

Every notification below goes to sysadmins only, through the Inbox, which already shows a browser
notification for each new need when the user turned notifications on.

| What happened | Where it shows |
|---|---|
| A `defect` became high | Needs you (`file_health_issue` or `start_health_goal`), unless an automatic setting acts first |
| A sysadmin goal started on its own | The Inbox, as an item with no button, cleared when read, linking to the goal |
| A sysadmin goal's plan or pull request waits | Needs you (`review_health_fix`) |
| A fix was verified | The Health page row, and the issue's closing comment |
| A fix regressed | Needs you (`start_health_goal`), and a comment on the reopened issue |
| A limit stopped an automatic start | Needs you (`start_health_goal`), naming the limit |
| A `setup` problem with an action | Needs you (`fix_setup`) |

The Inbox gains items that inform and ask nothing. It lists them below the needs and never counts them in
the number in the bar.

## Events

- `service_problem` version 2 adds `logger`, `path`, `line`, `kind` and `named` (the task and goal IDs in the
  message). Version 1 stays registered, and `problems.recent` reads both.
- New: `health_problem_changed` (state, kind or priority, with the reason), `health_issue_filed` and
  `health_goal_started` (`by`: the sysadmin, or `auto_start`).

## Out of scope

- Email, Slack or paging. The Inbox and the tracker carry every notification for now.
- Fixing a problem in a repo other than the `repo` setting.
- A problem from a sandbox's own logs. Only the services' logs feed this.
- Watching the label with one standing goal (VL-14591). Each problem gets a goal of its own.

## Checks

- A problems test: the kind rules in their order, the 3-task spread turning `work` into `defect`, and a
  marked `setup` warning staying `setup`.
- A priority test: each `high.*` line, and a problem falling to normal only after a day under all of them.
- A state test: each move in the diagram, with `fix merged` waiting for the deploy that holds the merge
  commit, `verified` after 24 quiet hours, and `regressed` reopening the issue.
- A needs test: `fix_problem` is never served, a normal `defect` never reaches Needs you, and a non-sysadmin
  is served none of the new actions.
- A filing test: one issue per signature, the label alone, Ready for Development, the body through
  `outbound.prepare` with redaction on, and a second filing for the same signature commenting instead.
- A visibility test: a sysadmin goal, its tasks, events and costs are absent from every route for a
  non-sysadmin, using `may_see`, and the User statistics line System counts them.
- An automatic start test: each limit stops a start and says which, a regressed problem never starts on its
  own, and a problem from `meta_harness.health` never starts.
- An admission test: with 12 user tasks running, a system task starts in its slot; with 2 system tasks
  running, a third waits with `system_lane` while a user task starts; a shared area still runs one at a time.
- A settings test: each bad value falls back or stops the service as the table says.
- A console test: the Health page's rows, buttons by state, and the kind change; the Inbox's informing items
  apart from the count.
- The kind test over `src/`, which fails when an unmarked warning or error is added.
- `uv run pytest -q -n auto` and `npm test` in `console/` pass.

## Stories

The epic's stories, in build order. Each is one pull request. The `Paths:` keep parallel stories apart.

1. **Problems, kinds and priority.** `planner.health_problem`, `service_problem` v2, the kind and priority
   rules and the kind test over `src/`. Marks the existing `setup` warnings. Paths: `src/meta_harness/problems.py`,
   `src/meta_harness/health`, `tests/health`.
2. **System health settings.** The configuration kind, its startup checks and its Configuration section.
   Paths: `src/meta_harness/config`, `console/src/features/admin`.
3. **The Health page, and Needs you without log lines.** The page, the buttons by state, the new actions in
   `planner/actions.py` and `fix_problem` no longer served. Paths: `src/meta_harness/planner/actions.py`,
   `src/meta_harness/planner/needs.py`, `console/src/features/admin`, `console/src/features/overview`.
4. **Filing the issue.** Drafting, `outbound.prepare`, the signature check, comments while filed. Paths:
   `src/meta_harness/health`, `src/meta_harness/outbound`, `config/`.
5. **Sysadmin goals.** `audience`, `may_see`, the `system` owner, costs and the System line. Paths:
   `src/meta_harness/owners.py`, `src/meta_harness/planner`, `src/meta_harness/costs`.
6. **System slots.** `system_parallel`, the admission lanes, the save check, `MH_MAX_SANDBOXES` 14 and the
   machine check. Paths: `src/meta_harness/scheduler`, `src/meta_harness/config`, `deploy/`.
7. **Automatic start and verification.** `auto_start`, its limits, `fix merged`, `verified` and
   `regressed`. Paths: `src/meta_harness/health`, `src/meta_harness/planner/sweep.py`.
8. **Inbox items that inform.** Informing items apart from needs, and the notifications table. Paths:
   `console/src/components/Inbox.tsx`, `src/meta_harness/planner/needs.py`.

Stories 1, 2 and 6 can run at once. Story 3 needs 1 and 2. Stories 4 and 5 need 1. Story 7 needs 4, 5 and 6.
Story 8 needs 3.

## Bugs found on the way

Filed apart from the epic, each labeled `muxxy-bug`:

- A goal at `updates.max_per_goal` logs an error on every sweep (43 times on 2026-12-03 for g-073fb2a27c1c).
  Reaching a cap Muxxy set itself is not an error: it should stop writing updates and say so once on the
  goal's page.
- One task's problem appears once for each service that logged it (t-61885281a206, three times). Story 1's
  `work` kind fixes the cards. The bug is that the task's own need did not show why it waited.
