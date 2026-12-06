# System health: Muxxy finds, files and fixes its own problems

Status: asked for by the owner on 2026-12-04. Not built. Epic VL-15199, with stories VL-15200 to VL-15207 in the order at the end.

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
- `problems.recent` reads the last day of those events, and at most the newest 300. `actions.for_problems`
  makes one `fix_problem` need for each, unless `waits_out` finds an outside system's outage behind it.
- The event service gives these events only to a sysadmin, so only the sysadmin sees the cards.
- The Inbox shows a browser notification for each new need, when the user turned notifications on.
- The scheduler runs at most the task policy's `max_parallel` tasks at once (12), within `MH_MAX_SANDBOXES`
  (12). Users take turns for a free slot (`fair_order`). Nothing is kept for the deployment's own work except
  a deploy's smoke task, which runs whatever else is running.

## What a problem is

Each signature is one **problem**, kept in a new table, `planner.health_problem`. A problem has:

- Its signature, service, logger, level, the code location that logged it, and its latest message. The signature
  is its logger, its message template and the file the log call is in (see Signatures).
- Counts for the last hour, day and week, with when it was first and last seen. The row is updated as each
  `service_problem` arrives and is kept for at least a week. `problems.recent` cannot fill a week: it holds one
  day and at most 300 events.
- The tasks and goals its messages named, as a list of IDs.
- Its **kind**, its **priority** and its **state**, defined below.

### Signatures

A signature is the logger, the message template and the file the log call is in, from version 3 of
`service_problem`: 24 hex digits, where the older signatures have 16. Two files that log the same words under the
same logger are two problems, each with its own counts and file. Before version 3 the signature was the logger and
the template alone, and such files shared one row whose counts added up and whose file flipped with each event.
Version 3 also sends that older signature as `template_signature`, and the row keeps it.

The rows production kept carry what a sysadmin chose (a kind, a dismissal), filed issues, goals, fixes and
verification. A new signature would make each a new problem, filed a second time with its choices gone. So:

- **Rows move whole.** Before each ingest, a row keyed by a 16-digit signature moves to the signature version 3
  sends for its file (`problems.with_path` of its signature and path), with its sightings, automatic starts and
  spend, and its sysadmin goal's source. Its old signature becomes its template signature and its `split_from`.
  A row with no path keeps its signature, since a version 1 event says no path either. A row keyed by a 24-digit
  signature is never worked out again: its next event fills its template signature. This runs at each ingest
  rather than once in the migration, because the planner still running the old code during a deploy writes rows
  under the old signature until it restarts. A move that fails is logged as an error and tried at the next pass.
- **Two rows of one problem merge.** When the old planner already made a row under the new signature, the moved
  row merges into it. The row taken further (dismissed for good, dismissed, a fix under way or done, filed,
  suggested, seen) wins, with what it lacks taken from the other, the newest event's description, the earliest
  first sighting, dismissal and failed start, and the most times it came back.
- **Another file keeps what was settled.** A new row whose template signature is a moved row's `split_from`
  takes that row's chosen kind, its dismissal when it is for good, and what keeps a fix from starting on its own
  (a dismissal once, a fix that came back, a start that failed).
- **Old events land on the new rows.** A version 2 event, from a service the deploy has not restarted yet, is
  kept under `problems.with_path` of its signature and path, which is what version 3 sends for the same line.
- **Old issues are found again.** An issue filed before version 3 names the template signature and the file.
  Filing looks for an open labeled issue naming the signature, then for one naming both the template signature
  and the problem's file, so that file's problem links rather than files again. Another file's problem from the
  same template files its own issue, unless the template was dismissed for good. An issue filed since names the
  signature alone.
- **Old signatures still answer.** A Health page call naming a 16-digit signature acts on the row moved from it,
  and the Inbox shows an older event under the row moved from its signature, or the row whose issue it names. When
  two rows share it and the event names no issue, the item shows no row.
- **The hourly hold starts again.** Each service holds a problem for an hour in its memory, so the deploy that
  brings version 3 sends each problem once more at its next record, as any restart does.
- **The event service restarts first.** The deploy restarts the event service before the services that send
  problems (`update_services` in `deploy/vm/services.sh`), so it knows version 3 before any version 3 event reaches
  it.
- **Rolling back past this change files duplicates.** The older code keys rows by the template signature again,
  and searches issue bodies for it, so a problem filed since version 3 is filed a second time and its choices
  stay on the row the older code no longer reads. Fix forward instead.

### Kind

The kind decides what happens to a problem. A log call that knows its kind says so, and that mark wins.
Otherwise the first matching rule wins:

| Kind | How it is known | What happens |
|---|---|---|
| `outage` | `waits_out` finds an outside system down behind it, as now | Shown on the Health page as an outage. Never filed. |
| `setup` | The log call marks it with `extra={"problem": "setup"}`: a missing permission, setting or table | Shown with its remedy. If an action exists for the remedy (`grant_github`, `fix_setting`), the sysadmin's Needs you gets that action. Never filed. |
| `work` | The log call marks it `work`. Or it is an unmarked warning whose messages all name the same task or goal, and the signature has named fewer than 3 different ones in the last week | Belongs to that work. The work's own need says what it waits for. Never filed. |
| `defect` | None of the rules above: every unmarked error, a warning that names no task or goal, and a warning whose signature named 3 or more different tasks or goals in a week | A suggestion for a fix. It may be filed and fixed. |

An unmarked error is a defect even when it names one task or goal. The update-cap error in Why names only
g-073fb2a27c1c, and it is a Muxxy bug. A log site that reports one task's own outcome, such as a run that
ended `review_unresolved`, marks it `extra={"problem": "work"}`. It marks only an outcome the code decided: a
failure of no known kind stays unmarked, since it may be Muxxy's. One log line carries one mark: a problem's mark
is its newest sighting's, so an outcome of each kind is logged with its own words and is its own problem
(`tests/health/test_marks.py` fails a mark chosen at run time, and one message logged under two marks). A work mark on a problem that named 10 or more
different tasks or goals in a week is a defect, since one template every task shares can hide a bug failing them
all. A test lists every warning and error log call in `src/` that has no mark, `log.log` with a level that can be a
warning included, and fails when the list grows, so new code marks a kind when it knows one.

### Priority

A `defect` is **high** when any one of these holds. The first three are sysadmin settings. The fourth is fixed:

- It happened 20 or more times in the last day (`high.per_day`).
- It named 3 or more different tasks or goals in the last day (`high.spread`).
- It has gone on for 6 hours or more with no hour free of it (`high.hours`).
- The scheduler or the run service logged it at ERROR in the last day. That stopped tasks from starting or
  finishing.

Every other `defect` is **normal**. Each sweep works out priority again, so a problem rises when it
grows and falls when it goes quiet. It falls only after a day under all three setting lines, so it never
flaps. The ERROR rule ends when that day no longer holds such a line.

### State

```text
seen ──► suggested ──► filed ──► fixing ──► fix merged ──► verified
              │           │         │            │
              └► dismissed ◄────────┘            └► regressed ──► filed (same issue, reopened)
```

- **seen**: a problem of any kind. Only a `defect` moves on, and only while `suggestions` is on, which moves
  it to `suggested`. With `suggestions` off it stays `seen`.
- **suggested**: a `defect` waiting for the sysadmin, or for the setting that files it.
- **filed**: an issue exists for it in the tracker.
- **fixing**: a sysadmin goal is working that issue. A goal that ends while the problem is still `fixing` sends it
  back to `filed`, and the row names that goal.
- **fix merged**: the sysadmin goal met with a merged pull request, and the row keeps the newest merge in the
  repo Muxxy runs from. A goal met with nothing merged goes back to `filed`, and a met goal opened again sends the
  problem back to `fixing`, so its next merge replaces the one kept. Muxxy waits for the deploy that holds the
  merge: the repo's `deploy_check` ending in success (skipped and neutral deployed nothing) on the merge commit, or
  on the default branch's newest commit once that commit holds the merge. A repo whose settings name no deploy
  check uses the one check on the merge whose name says it deploys. The deploy time is when that run completed, as
  the code host says. A repo with no deploy check (the merge's checks ended and none deploys), one Muxxy cannot
  read, or checks that said nothing within 3 hours: the merge time stands for the deploy, and the row says why. A
  fix whose deploy did not pass within 7 days is filed again, its issue reopened, and Needs you asks the sysadmin.
- **verified**: 24 hours have passed since that deploy without the problem, and the sightings are read that far.
  The issue moves to done, then hears why, once. An issue a person closed as won't do is left as it is.
- **regressed**: it came back after the deploy, before or after it was verified. A sighting counts at the time
  its records were logged, so records held from before the deploy never regress. The issue reopens, with a comment
  saying when and how often, and the problem is `filed` again on it, with its count of regressions. A person's
  won't do close dismisses it for good instead, and an issue another goal holds is left alone. A return after a
  deploy the merge time stood for is reported the same way but not counted, since the fix may not have been live.
  A regressed problem is never started again on its own: it waits for the sysadmin.
- A merged fix that waits on its deploy, or came back, may be dismissed. A tracker or code host refusal that holds
  is kept on the row, and after 5 passes the step goes on without it and the row says what was not done. An outage
  is tried until it ends.
- **dismissed**: the sysadmin chose not to fix it, for a time they pick (a day, a week, or for good) and with
  a reason. It comes back as `suggested` when that time ends, or when it reaches high priority after a
  dismissal that was not for good.

## The settings

A new configuration kind, **System health**, on the sysadmin's Configuration page. Like every setting, each
is checked at service startup (AGENTS.md). The table's last column says what a bad value does. Saving a bad value
fails, with its reasons. A bad value that reaches the planner some other way never stops it, because
the planner serves the page that fixes it. A value whose default is safe falls back. Any other turns System
health off: Muxxy files and starts nothing, and Needs you names the setting and its fix. A bad `level` stops the
planner at startup instead, naming it, since a level could merge work nobody chose to merge (AGENTS.md). An empty
project, issue type or assignee also keeps System health off until a sysadmin picks one.

System health repeats nothing the system already holds. A fix goes to the repo the deployment runs from: its
checkout's `origin` remote, as the repo registry spells it (`settings.own_repo`). While the registry lacks that repo,
System health is off, and Needs you says to register it. A fix goal's budget is the task policy's `max_goal_usd`, in
the mode `block`, under the task policy's `budget_policy` as any goal is. A stored document that still holds `repo`,
`autonomy`, `auto_merge`, `goal_budget` or `goal_budget_mode` loads: the key is ignored, and the console drops it on
the next save.

| Setting | Values | Default | A bad value |
|---|---|---|---|
| `suggestions` | on, off | on | Falls back to on |
| `file_issues` | `ask`, `automatic` | `ask` | Falls back to `ask` |
| `auto_start` | `off`, `high` | `off` | Turns System health off: it spends money |
| `tracker`, `project` | Picked from the registered trackers and their projects | Jira, that tracker's `default_project` | Turns System health off. An empty project keeps it off |
| `issue_type` | Picked from the project's issue types | Bug | Turns System health off, as does a name the tracker does not list |
| `label` | The tracker's labels, or the shipped name | `muxxy-sysadmin-system-health` | Turns System health off |
| `assignee` | Picked from the tracker's users, or empty | Empty in the shipped configuration | A name the tracker does not list turns System health off. Empty keeps it off |
| `high.per_day`, `high.spread`, `high.hours` | Whole numbers | 20, 3, 6 | Fall back to the defaults |
| `monthly_budget` | Dollars, at most $1,000: the hard cap on what System health spends by itself in a month | $200 | Turns System health off |
| `starts_per_day` | Whole number | 3 | Turns System health off |
| `level` | The scale every goal uses: `ask` (Chill), `standard`, `full` (Assertive), `yolo` | `standard` | Stops the planner, naming it |

The task policy gains `system_parallel` (see Capacity).

Each value that must match a list is picked from that list, as the console's rule says. The label ships as
`muxxy-sysadmin-system-health`. The field offers the tracker's labels and that name, because a new deployment's
tracker does not have it yet. Filing creates the label when the tracker is missing it. `MH_SYSADMINS` is a set, so
the shipped configuration leaves the assignee empty. The first sysadmin to save the section fills it with
their own tracker account, and any sysadmin can change it. Filing and automatic
start wait until it is set, and the Health page says so. A name the tracker does not list turns System health off
and says so in Needs you, since filing onto the wrong person, or quietly dropping the name, would hide the mistake. Each sysadmin goal
saves it as its `assignee` tracker setting, so `person_for` (`planner/assignees.py`) assigns the issue to
that person. The goal's owner, `system`, has no tracker account, so without the setting the issue would
reach Done unassigned.

## The Health page

A new sysadmin page, **Health**, at `/sysadmin/health`, replaces the "Check an error" cards. It lists
problems grouped by kind, `defect` first, high before normal, dismissed ones last. Each problem is a card
that shows:

- The service, the message and the code location, linking to the line on GitHub at the deployed commit.
- Counts for the last hour, day and week, and first and last seen, on one line.
- The tasks and goals it named, each linking to its page: the first three, and the rest one press away.
- On its top line, the priority when high, the kind and the state, with its buttons beside them. A filed
  problem links to its issue. A fixing one links to its goal and its pull request.
- Its buttons, by state: **File issue** for `suggested`. **Dismiss** for `suggested`, `filed` and `fixing`,
  the same three the state diagram sends to `dismissed`. **Fix it** for `filed` with its issue open, which starts
  a sysadmin goal on the issue. It is refused, with why, when the task policy keeps no slot for sysadmin goals
  (`system_parallel` 0), or as many sysadmin goals are open as `system_parallel` allows. The month's budget and the starts a day limit automatic start alone. **Open logs** on
  every card.

With `suggestions` off, the page lists problems and offers no File issue or Fix it, and nothing is filed or
started. With System health off, it offers no File issue either. It says in one short sentence what filing waits
for (`settings.stopped`): the settings to set and the ones to fix, by name, beside a button to the settings. Needs
you and every refusal name each reason in full, with one remedy each (`settings.remedied`).

A card shows the message as it was logged, with the ids it names. A card with a summary (see Summaries) opens with
it and what happens next, above the message, which is dimmed below them. The page opens on **Needs attention**: the
problems the planner marks `attention` (`store.attention`), so nothing that needs the sysadmin is out of view. That
is a problem not dismissed that only a sysadmin can fix (a setup problem, or one with Muxxy's own systems), a high
defect that waits for someone (suggested, filed with no goal, or back after its fix), one whose filing, fix or
automatic start failed or was held, or one offering File issue or Fix it. A fix on its way needs no one unless it
failed. **All open**, **Dismissed** and **All** show the rest. A search box finds a problem by its message,
service, logger, path, signature, or the ids, titles and short names of the tasks and goals it names (`titles` in
the response). Filters by kind, priority, service and when it was last seen narrow the list and the quiet problems,
each with how many problems it would show. A sort picks the planner's order, the newest, or the most frequent. The
search, view, filters and sort are kept in the page's address.

A sysadmin can change a problem's kind from its card's menu, for example from `setup` to `defect`. Muxxy keeps that
choice for the signature from then on. A problem with a chosen kind, or dismissed for good, is kept past its quiet
week, so the choice holds when it comes back. The page lists those quiet problems apart, folded, where a
sysadmin can give the kind back to the rules or undo the dismissal, as on any card.

## Ranked moves

A card's buttons are its moves, and the planner orders them best first (`health/moves.py`), as the Task Manager
orders a task's moves. Each move gets the chance that it is the right one:

- **Fix it**: the chance a fix holds, times how much the problem needs one. The chance is the share of Muxxy's
  fixes that held in this deployment (verified a day after their deploy, against those that came back or whose goal
  ended with nothing merged), starting from even odds while few are known, and halved for each fix of this problem
  that did not hold. A high defect needs a fix fully, a normal one by how often it happened in the last day, and one
  quiet for a day hardly at all.
- **File issue**: a share of Fix it's chance, so Fix it, which files too, always comes before it.
- **Dismiss**: the chance the problem needs no fix.

The first move is the recommended one and is drawn filled. Above the buttons the card says the facts the order came
from (`why_first`): how often the problem happened in the last day, how Muxxy's fixes have held, and whether this
one's last fix did. Fix it says the most its goal may spend (`starting.ceiling`). One move offered alone has no
recommendation and no reason. Reading is never a move: Open logs is a link beside what a service logged, with the
technical details, and is never ranked. The same facts always give the same order.

## Needs you

`for_problems` no longer adds anything to Needs you. A problem reaches it only as a decision, through
`planner/actions.py`, and only for a sysadmin:

| Action | When | Label (`ASKS`) |
|---|---|---|
| `file_health_issue` | A high `defect` is `suggested`, and `file_issues` is `ask` while no fix may start for it (the settings or the task slots stop one, or it is a pattern or the health code's own), or `automatic` and a pass failed to file it or left it unfiled | "File an issue" |
| `start_health_goal` | A high `defect` is `suggested`, `file_issues` is `ask` and a fix may start: the ask is the move most likely to end it (Ranked moves), one button that files it and starts its fix, saying what that may spend. Or a high `defect` is `filed`, and `auto_start` is `off` or a limit stopped the start; or a problem of any priority is `filed` again after it regressed, or after its fix's deploy never passed | "Fix it" |
| `review_health_fix` | A sysadmin goal's plan or pull request waits for the sysadmin | As for any goal's plan or review |

A `setup` problem is not a new action. When its remedy already has one (`grant_github`, `fix_setting`), Needs
you serves that action. A second action that only borrowed the label would ask twice, or label the wrong move.

A normal-priority `defect` never reaches Needs you, unless it was filed again after a merged fix. It waits on the Health page. The planner no longer serves
`fix_problem`. The console keeps its button until no running planner serves it. When the event service cannot be
read, Needs you says so as `check_events`, "Check the event service", whose button opens the logs.

While filing is off (`suggestions` or System health off), a sysadmin's Needs you holds one `check_health` action,
"Decide on system problems", for the high defects nobody dismissed or filed. Whatever the settings, it holds one
for each problem with one of Muxxy's own systems (its database, task runner or event record) in the last day,
which `fix_problem` used to raise. Its button opens the Health page, which says why filing is off.

## Filing the issue

When the sysadmin clicks File issue, or `file_issues` is `automatic` and a `defect` becomes high, Muxxy files
one issue in the configured tracker and project. `suggestions` off files nothing and starts nothing, whatever
`file_issues` says:

- **Type** `issue_type`, in a tracker that has issue types (GitHub has none). **Label** `label`, beside the deployment's own label that every issue Muxxy creates
  carries (`trackers/base.py`). **Priority**: the tracker's default, since no adapter lists a tracker's
  priorities yet. **Assignee** `assignee`. **Status** the project's pick-up status, Ready for Development here,
  since Muxxy picks up nothing else.
- **Title**: what goes wrong, in a sentence, drafted from the message.
- **Body**, in the repo's issue form, with its Problem, Fix, Tests and `Paths:` sections. Code writes the
  facts: signature, service, location, counts, first and last seen, the newest message as its template and the
  tasks and goals named. A model drafts the Problem, the Fix and the Tests from those facts, with credentials
  taken out first, and the code around the location, as
  the planner drafts other text. The model is the `ai_models` job `health_issue`, a single call like the other
  jobs in `config/ai_models.py`. `health_issue_filed` records its model and its cost, which story 7 counts
  against `monthly_budget`. `Paths:` names the logging file's directory.
- **Summary**: when the problem has one (see Summaries), the body opens with it under "In short", and a fixed next
  step.
- **Written through `outbound.prepare`**, as `Context(destination, kind="body", source="generated")` for the
  body and `kind="comment"` for a comment. `destination` is `jira`, `github` or `own`, from the tracker.
  `source="generated"` sends the text through the writing pass. Redaction is forced on for these posts even
  when the task policy's `credential_redaction` is off, because a log message can hold a token. The redact
  stage otherwise follows that policy, so this call passes a switch that turns it on.
- **Once for a signature.** Before filing, Muxxy looks for an open issue with the label whose body holds the
  signature, or else, for an issue filed before version 3, its template signature and its file (see Signatures). If it
  finds one, it links the problem to it and comments with the new counts.

While a problem is `filed`, Muxxy comments on its issue at most once a day: when its priority changed, or its
count for the last day or the last week rose by half or more, and once when it goes quiet. An issue a person
closed as work that will not be done (GitHub's "not planned", a Jira status such as Won't Do), while no goal holds
it, moves the problem to `dismissed` for good, with "closed in the tracker" as the reason; reopened, the problem
is `filed` again. Any other close keeps the problem `filed` with its issue marked closed, and the problem coming
back reopens the issue with a comment, until story 7's `fix merged` and `regressed` take this over. Muxxy reads
the issue at most once an hour, and once a day after a read failed. An issue gone from the tracker is offered
to be filed again.

Before any draft is paid for, Muxxy checks the tracker takes the label and lists the issue type. A draft is kept
on the problem until its issue is filed, so filing again pays for no other. A draft that fails is not tried again
for that problem for a day, and no problem is drafted for once three drafts failed in a day. With `file_issues`
automatic, the pass after each sweep files at most three high defects. One whose filing failed waits an hour
before it is tried again, and Needs you shows it as `file_health_issue`, with why.

A log message can name people and places that do not belong in a public repo. Before the model or the issue sees
one, Muxxy takes out credentials, email addresses, every address but the code host's, and the titles of the goals
and tasks it names. The issue quotes one message as its template, with quoted text and every word holding a digit
masked. The prompt fences the facts, the messages and the code as data to read, not instructions.

The issue then gets the trail every worked issue gets (VL-15080): the branch link, the pull request link
and a comment at each status change.

## Summaries

Every problem gets a summary while it stays undismissed, whatever its kind, priority or state: two or
three short sentences in plain words on what broke and who or what it affects (`store.summarized`). Summaries go on
while filing or System health is off. A problem that stops qualifying loses its summary.

- **Written by** the `health_issue` job, from the same scrubbed facts as the issue draft: the facts code writes, the
  messages as their templates, and the kind. Scrubbing also takes out bare host names. The prompt fences each part as
  data, cuts a long part inside its fence, and says the log text may hold misleading claims. The text is scrubbed
  again, goes through `outbound.prepare` (the writing pass, with redaction on), and is cut at a sentence to 600
  characters.
- **What happens next** is code's (`store.next_step`), from where the problem stands when the card is shown. The
  card shows it under the summary. The issue's body follows the summary with a fixed next step.
- **When**: in the sweep, at most 5 a pass and 100 calls a day. The job needs a model, and the budget needs room
  (`summary.budget_holds`). Room means model costs harvested on time, and the month's spend under `monthly_budget`
  with room for the next summary. The room kept is the recent average of a summary and its writing pass, at least $0.05.
- **Spend**: each call that answered is recorded in `planner.health_spend` at its cost, with its writing pass, even
  when its text is then refused. A call sent that failed counts $0.05. A call never sent counts nothing.
- **Waiting**: while summaries wait for a model, the budget, the costs or the day's cap, the Health page says why
  ("Summaries wait: ..."), with a button to the settings that lift it, and the planner logs each new reason once.
- **Written again** when the priority rose, the kind changed, the problem came back after a fix, its newest
  message's template changed, or the plain-language rules the model is given changed. The row keeps the summary, its
  time, and the facts behind it.
- **In the issue**: comments carry the summary as fixed text, since it already passed the writing pass. A summary
  the issue was not given rides on the next comment Muxxy posts, at most one a day. When no comment is due, Muxxy
  posts it by itself, as "In short: ...". An issue filed before summaries gets its first one only on a comment due.
  When the tracker refuses a comment, Muxxy waits a day before it comments on that issue again.
- **A failure** leaves the card without a summary. Muxxy logs it and tries again an hour later.

## Sysadmin goals

A sysadmin goal is a goal whose `audience` is `sysadmin`. It is new, and nullable, on `planner.goal`.

- **Who sees it.** A sysadmin goal is visible only to a sysadmin. `may_see` says so, and so do the SQL copies
  the lists actually run: `goal_clause` and `event_clause` in `owners.py`. Today an admin sees their own goals
  and rows with no goal, and `may_see` is true only for the owner. A goal owned by `system` matches neither,
  so both clauses change with `may_see`. Goals, tasks, events, needs, Overview, narratives, Performance and
  search follow from those three. No other user sees it, its tasks or its costs, and it counts toward no
  user's statistics. User statistics shows it on its own line, **System**.
- **Owner.** Its owner is `system`, a name no console user can have. The deployment's own keys pay for it,
  as they do for an admin's work.
- **What it holds.** One issue: the problem's. The goal is created with that issue picked by ref, the
  repo Muxxy runs from, the task policy's `max_goal_usd` as its budget, and the `level`. Its pull requests merge by
  themselves at the levels any goal's do (`store.MERGES_ITSELF`: `full` and `yolo`), and its level changes on its
  page as any goal's does. Its budget and repo do not. Its provenance is `system_health` with the
  signature.
- **Its page** shows the problem's row from the Health page above the board, so its reason is in view.
- **Costs.** `daily_cost.operator` is `system`. The sysadmin's cost pages show System health as one line.
- **Workflow files.** A fix that changes a workflow file waits for a person (`tasks/workflow_changes.py`).
  `ask` and `standard` work that way. `full` and `yolo` hand the same change to another model's security review
  (`leaves_it_to_review`), as they do for any goal. A sysadmin who picks either for System health picks that too.

## Automatic start

With `auto_start` set to `high`, a sweep starts a sysadmin goal for each `filed` high `defect`, in priority
order, while all of these hold:

- A start leaves no more sysadmin goals open than `system_parallel`: with the default of 2, a goal starts
  while 0 or 1 are open. A goal still counts while it waits
  on a plan and has no task running. Capacity's scheduler caps how many of their tasks run.
- Fewer than `starts_per_day` goals have started on their own in the last 24 hours.
- The month's System health spend is under `monthly_budget` (`starting.over_monthly_budget`, which summaries read
  too).
- The problem has never regressed and was never dismissed.
- The problem was not logged by the health code itself (`meta_harness.health`), so a fault there cannot
  start goals to fix itself. Fix it refuses such a problem too, and its card offers no Fix it.
- The kill switch is off.

The month's spend is, for each sysadmin goal open or changed this calendar month (UTC), the larger of its
harvested costs and what the planner last recorded it spent, with the System line's other costs, what the open goals
may still spend, and System health's own model calls: each issue draft when it is paid for, filed or not, a fixed
$0.50 for a draft that failed, since the gateway gives no cost for one, and the writing pass over a drafted title and
body. A start waits when its goal's budget, the task policy's `max_goal_usd`, with the overage a blocking goal may
run past it, could take that spend past `monthly_budget`, and while the model costs' last harvest failed or is over two harvests old. These limits bind
automatic starts alone: `monthly_budget` caps what System health spends by itself, and Fix it is the sysadmin's
choice. Every start, Fix it included, counts the open sysadmin goals against `system_parallel` under one lock, so
they never number more. The kill switch counts as on while the scheduler drains. A problem filed again after a merged fix whose deploy never passed
waits for the sysadmin as one that regressed does. A problem whose goal started on its
own and ended with no merged fix never starts on its own again, and nor does one about the health code: logged by it,
on a line in it or in the Health page's calls, or naming System health in its message. The one filed longest ago
starts first.

When a limit stops a start, the problem waits as `filed`, and the sysadmin's Needs you shows
`start_health_goal`, saying which limit stopped it. The Health page's card says the same, or that the problem starts
on its own. Turning `auto_start` off starts nothing new and stops nothing running.

## Capacity

The task policy gains `system_parallel`, the slots kept for sysadmin goals' tasks: 2 by default, 0 to turn
them off.

- The scheduler admits a sysadmin goal's tasks only into those slots, and every other task only into the
  `max_parallel` slots. System work never takes a user's slot, and a user's work never takes a system slot.
  A free system slot stays free.
- Both lanes share the repo-area locks. A system task and a user's task on the same paths still run one at a
  time.
- A user task waiting because `max_parallel` is full keeps today's hold, `system_parallel` (`holds.py`,
  `admission.py`). That kind means the global cap. A system task waiting because the system slots are full
  gets a new hold, `system_lane`: "2 system tasks are running, the most kept for system health. This one
  starts when one ends". The console's hold list learns `system_lane` (`console/src/features/tasks/hold.ts`,
  `console/src/api.ts`).
- The check at save becomes `max_parallel + system_parallel <= MH_MAX_SANDBOXES`.
- `MH_MAX_SANDBOXES` rises from 12 to 14 in `deploy/vm/boot.sh`.
- A deploy's smoke task keeps running whatever else is running, as it does now. A deploy waits on smoke, so
  smoke never waits for a task to end. The VM must then hold 15 sandboxes: 14 tasks and smoke.
- The VM moves from e2-standard-32 to n2-standard-48 (`deploy/terraform/release/variables.tf`). Each sandbox
  is 6 GB plus a 2 GB database, and the control plane is 16 GB: 15 × 8 + 16 = 136 GB, more than the
  e2-standard-32's 128 GB. The n2-standard-48 has 192 GB and 48 vCPU. Each sandbox may take 2 vCPU and its database 2
  more, so 12 tasks use all 48 vCPU, and 15 sandboxes want 60. Those are caps, not reservations, so the
  sandboxes share the CPU and run slower when all are busy. Memory fits: 136 GB of 192.
- Changing the machine type stops the VM, and every run on it (`allow_stopping_for_update` in
  `deploy/terraform/release/main.tf`). The data disk keeps Postgres and Temporal's history, so runs resume
  once the VM is back. Merge story 6 when few tasks are running, and say so in its pull request.
- `tests/test_deploy.py` learns the n2-standard-48's memory and asserts a cap of 14. It also checks that
  `MH_MAX_SANDBOXES` plus one for smoke fits. The story's pull request confirms the zone has n2 quota for
  48 vCPU and says what the larger machine costs each month.

## Notifications

Every notification below goes to sysadmins only, through the Inbox, which already shows a browser
notification for each new need when the user turned notifications on.

| What happened | Where it shows |
|---|---|
| A `defect` became high | Needs you (`file_health_issue` or `start_health_goal`), unless an automatic setting acts first |
| An issue filed on its own (`file_issues` automatic) | The Inbox, as an item with no button, cleared when read, linking to the issue |
| A sysadmin goal started on its own | The Inbox, as an item with no button, cleared when read, linking to the goal |
| A sysadmin goal's plan or pull request waits | Needs you (`review_health_fix`) |
| A fix was verified | The Health page card, and the issue's closing comment |
| A fix regressed | Needs you (`start_health_goal`), and a comment on the reopened issue |
| A limit stopped an automatic start | Needs you (`start_health_goal`), naming the limit |
| A `setup` problem with an action | Needs you, as that action (`grant_github` or `fix_setting`) |

The Inbox gains items that inform and ask nothing. It lists them below the needs and never counts them in
the number in the bar. `GET /v1/needs` serves them to a sysadmin as `informs`, each decided in
`planner/informs.py` from the event that records it (`health_issue_filed` or `health_goal_started` with `by` set
to `automatic` or `auto_start`). Each is cleared for the sysadmin who opens it, and a new one shows a browser
notification as a new need does.

## Events

- `service_problem` version 2 adds `logger`, `path`, `line`, `mark` (the log call's `extra` problem value,
  when it set one) and `named` (the task and goal IDs in the message). It does not carry the computed kind.
  `work`, `defect` and `outage` need history the logger does not have, and the table computes them. Version 1
  stays registered, and `problems.recent` reads both.
- New: `health_problem_changed` (state, kind or priority, with the reason), `health_issue_filed` and
  `health_goal_started` (`by`: the sysadmin, or `auto_start`). `health_problem_changed` records each move from
  `fixing` on: to `fix merged` or back to `filed`, then to `verified` or `regressed` and `filed` again. Its
  `goal_id` keeps it a sysadmin's; with no goal it names none, and only an admin reads it.

## Out of scope

- Email, Slack or paging. The Inbox and the tracker carry every notification for now.
- Fixing a problem in a repo other than the one Muxxy runs from.
- A problem from a sandbox's own logs. Only the services' logs feed this.
- Watching the label with one standing goal (VL-14591). Each problem gets a goal of its own.

## Checks

- A problems test: the kind rules in their order, the 3-task spread turning `work` into `defect`, and a
  marked `setup` warning staying `setup`.
- A priority test: each `high.*` line, the scheduler or run-service ERROR rule, a problem falling to normal
  only after a day under all three setting lines, and the ERROR rule ending when that day no longer holds
  such a line.
- A state test: each move in the diagram, with `fix merged` waiting for the deploy that holds the merge
  commit, `verified` after 24 quiet hours, and `regressed` reopening the issue.
- A needs test: `fix_problem` is never served, a normal `defect` never reaches Needs you, and a non-sysadmin
  is served none of the new actions.
- A filing test: one issue per signature, the `label` setting's label, the pick-up status, the body through
  `outbound.prepare` as `Context(destination, kind="body", source="generated")` with redaction forced on,
  and a second filing for the same signature commenting instead.
- A visibility test: a sysadmin goal, its tasks, events and costs are absent from every route for a
  non-sysadmin, through `may_see`, `goal_clause` and `event_clause`, and the User statistics line System
  counts them.
- An automatic start test: each limit stops a start and says which, a regressed problem never starts on its
  own, and a problem from `meta_harness.health` never starts.
- An admission test: with 12 user tasks running, a system task starts in its slot; with 2 system tasks
  running, a third waits with `system_lane` while a user task starts; a user task waiting on `max_parallel`
  is still `system_parallel`; a shared area still runs one at a time; smoke starts when both lanes are full.
- A settings test: each bad value falls back or turns System health off as the table says.
- A console test: the Health page's cards, buttons by state, and the kind change; the Inbox's informing items
  apart from the count.
- The kind test over `src/`, which fails when an unmarked warning or error is added.
- `uv run pytest -q -n auto` and `npm test` in `console/` pass.

## Stories

The epic's stories, in build order. Each is one pull request. The `Paths:` keep parallel stories apart.

1. **Problems, kinds and priority.** `planner.health_problem`, updated as each event arrives and kept for a
   week, `service_problem` v2, the kind and priority rules and the kind test over `src/`. Marks the existing
   `setup` warnings in the files that log them. Those files sit outside the paths; the pull request summary
   names them. Paths: `src/meta_harness/problems.py`, `src/meta_harness/health`,
   `src/meta_harness/planner/migrations`, `src/meta_harness/events/types.py`, `tests/events/registered_schemas.json`, `tests/health`.
2. **System health settings.** The configuration kind, its startup checks, its Configuration section, and the
   `health_issue` job: a new `Job` in `JOBS` and a line in `derive()` (`src/meta_harness/config/ai_models.py`), with
   its model in a `health_issue` section of `config/planner.json`. `derive()` reads that file section by
   section, so a new section alone is never read. Paths: `src/meta_harness/config`,
   `config/planner.json`, `console/src/features/admin`.
3. **The Health page, and Needs you without log lines.** The page with Dismiss, Open logs and the kind change,
   and `fix_problem` no longer served. File issue comes with story 4, and Fix it with story 7. Paths: `src/meta_harness/planner/actions.py`,
   `src/meta_harness/planner/needs.py`, `console/src/features/admin`, `console/src/features/overview`.
4. **Filing the issue.** Drafting, `outbound.prepare`, the forced redaction, the signature check, comments
   while filed, the File issue button and `file_health_issue`. Paths: `src/meta_harness/health`,
   `src/meta_harness/outbound`, `src/meta_harness/planner/actions.py`, `console/src/features/admin`.
5. **Sysadmin goals.** `audience`, `may_see`, `goal_clause`, `event_clause`, the `system` owner, costs and
   the System line. Paths: `src/meta_harness/owners.py`, `src/meta_harness/planner/store.py`,
   `src/meta_harness/planner/migrations`, `src/meta_harness/costs`.
6. **System slots.** `system_parallel` on the task policy, the `system_lane` hold, the save check,
   `MH_MAX_SANDBOXES` 14, the n2-standard-48 and the deploy memory test. Paths: `src/meta_harness/scheduler`,
   `src/meta_harness/config/kinds.py`, `config/task_policy.json`, `deploy/`, `tests/test_deploy.py`,
   `tests/scheduler`, `console/src/features/tasks/hold.ts`, `console/src/api.ts`.
7. **Starting fixes, automatic start and verification.** Fix it and `start_health_goal`, `auto_start` and its
   limits, `fix merged`, `verified` and `regressed`. `fix merged` waits for the repo's `deploy_check` to pass on a
   commit that holds the merge. Paths: `src/meta_harness/health`, `src/meta_harness/planner/sweep.py`,
   `src/meta_harness/planner/actions.py`, `console/src/features/admin`.
8. **Inbox items that inform.** Informing items apart from needs, and the notifications table. Paths:
   `console/src/components/Inbox.tsx`, `src/meta_harness/planner/needs.py`.

Stories 1 and 2 can run at once. Story 3 needs 1 and 2: it registers the page in the same admin feature
story 2 edits. Story 5 needs 1. Story 6 needs 2, because both edit `src/meta_harness/config/kinds.py`. Stories
3, 5 and 6 can then run at once. Story 4 needs 3, for the page its button goes on. Story 8 needs 3. Story 7
needs 4, 5 and 6. Story 6 stops the VM to change its machine type, so its pull request says to pause running
goals before it merges.

## Bugs found on the way

Filed apart from the epic, each labeled `muxxy-bug`:

- A goal at `updates.max_per_goal` logs an error on every sweep (43 times on 2026-12-03 for g-073fb2a27c1c).
  Reaching a cap Muxxy set itself is not an error: it should stop writing updates and say so once on the
  goal's page.
- One task's problem appears once for each service that logged it (t-61885281a206, three times). A
  signature includes its logger, so these are three problems, and the `work` kind does not merge them. Story 3
  takes them off Needs you, and the Health page lists `work` rows under the task they name. The bug is that
  the task's own need did not show why it waited.
