# Advanced settings: a field for every setting a sysadmin tunes

## Why

Muxxy has settings that a sysadmin needs and cannot change with a field. Some live in a configuration document
and change only by editing that document's JSON on Configuration. Others live in an environment variable or a
file under `config/`, so changing one takes a pull request and a deploy. Five messages send people to a Planning
field that does not exist, and three tell a sysadmin to change an environment variable.

A goal's budget showed the cost. It stopped at $100 because the most one goal may spend could change only in
JSON. Version 1.95.0 gave that setting and the most one task may spend fields on Task policy. This spec does the
same for the rest, on one new tab.

## The flow

1. A sysadmin opens Configuration and picks the Advanced tab.
2. Each setting is one row: its name, its value or "<value>, the default", and an info tip that says what it
   does and the range it takes.
3. They press the row's pencil, type a value and press Enter. The row shows the new value, marked not saved. The
   field refuses a value outside the range and names the range.
4. Review and save saves the staged changes as one version, as on every tab. Each setting takes effect the next
   time its code reads it, with no deploy or restart. A run keeps the limits it started with.
5. Emptying a field removes the value, and the default applies again. A switch or choice that differs from its
   default has a Use the default button, which does the same.

## The settings

Every setting below exists and works today. Each table gives the setting's key in the Advanced document, where
it lives now, the default the field shows when the document leaves it out, and the range a save takes. The
document is flat: one key for each setting, and an object for a setting with one value for each size.

### Spending

| Field | Key | Lives now | Default | Range |
|---|---|---|---|---|
| Task spend limit by size: small, medium, large | `max_usd_by_size` | `task_policy.max_usd_by_size` | Each size left out: Task spend limit with no size | Each above $0 and at most the most one task may spend |
| Task spend limit with no size | `default_task_usd` | The constant `run_service/shared.py` `DEFAULT_SPEND_LIMIT_USD` | $10 | Above $0 and at most the most one task may spend |
| Cap on Muxxy's model calls in 24 hours | `model_calls_day_usd` | Environment, `MH_MODEL_CALLS_DAY_USD`, read in `spend.py` | The environment's value, else $100 | Whole dollars from $1 to $1,000 |
| Daily cap on narratives and What's left suggestions | `narratives_max_usd` | `planning.narratives.max_usd` | $1 | Above $0, at most $1,000 |
| Daily cap on each person's Overview | `overview_max_usd` | `planning.overview.max_usd` | $1 | Above $0, at most $1,000 |
| Daily cap on the writing pass | `writing_pass_day_usd` | `config/planner.json`, `writing_pass.daily_max_usd` | The file's value, $20 | Above $0, at most $1,000 |
| Spend limit of one review, of a plan or a document | `review_max_usd` | `planning.adversarial_review.max_usd` | The planner's spend limit for the goal's owner: `planning.max_usd`, or the owner's own on Settings | Above $0, at most $1,000 |
| Default overage for a new goal | `default_overage_percent` | The constant `planner/budget.py` `DEFAULT_OVERAGE_PERCENT` | 10% | 0% to 1000%, as a goal's own overage |

Every amount is at most $1,000, the most any spend ceiling takes, because every spend limit in Muxxy is a hard
cap. The model-calls cap, the four daily caps and the review limit have no highest value today, so each field
adds it.

### Planning

| Field | Key | Lives now | Default | Range |
|---|---|---|---|---|
| Most tasks from one issue | `max_split_parts` | `planning.max_split_parts` | 8 | 1 to 20 |
| Most new tasks in one plan | `max_new_tasks` | `planning.max_new_tasks` | 5 | A whole number above 0 |
| Plan reviews Muxxy starts itself | `plan_review_rounds` | `planning.adversarial_review.max_rounds` | 2 | A whole number above 0 |
| Document reviews Muxxy starts itself | `document_review_rounds` | `config/goal_types.json`, `spec.round_limit` | The file's value, 2 | A whole number above 0 |
| Narratives and What's left suggestions | `narratives_enabled` | `planning.narratives.enabled` | On | On or off |
| Narrative readers | `narrative_readers` | `planning.narratives.personas` | Product and Developer (`planner/narratives.py` `READERS`) | One row for each reader: a label and the text that says who reads it |

### Tasks and runs

| Field | Key | Lives now | Default | Range |
|---|---|---|---|---|
| Turns per task by size: small, medium, large | `max_turns_by_size` | `task_policy.max_turns_by_size` | 100, 200, 400 | Each a whole number above 0 |
| Disk per run | `disk_per_run_gb` | Environment, `RUN_DISK_LIMIT_GB` | The environment's value, else 10 GB | Whole GB from 1 to 100 |
| Days Muxxy keeps a run folder: closed, failed, failed egress check | `closed_run_days`, `failed_run_days`, `egress_check_run_days` | The task policy keys of the same names | 2, 7, 2 | Each above 0 and at most 90 |
| Database beside every run | `sandbox_services` | Environment, `MH_SANDBOX_SERVICES` | The environment's value: on in production | On or off |

The highest disk and day values keep a typo from filling the data disk that every run shares.

### Pull requests and files

| Field | Key | Lives now | Default | Range |
|---|---|---|---|---|
| Repair the default branch | `merge_wait_minutes` | `task_policy.merge_wait_minutes`: only above 0 or 0 counts | On | A whole number of minutes, 0 or more, as the code reads it now. The switch shows on above 0, stores 60 when turned on and 0 when turned off |
| File headers | `file_headers` | `config/provenance.json`, `enabled` | The file's value, on | On or off |
| File header text | `file_header_text` | `config/provenance.json`, `text` | "Created by Muxxy in run $run_id on $candidate." | The rules `provenance_headers.check_settings` holds now |
| Theme label of a security alert | `security_alert_label` | `config/theme_labels.json`, `security_alerts` | The file's value | A label, or None, which stores "" |

The header text's default changes from "Created by the meta-harness in run …", which names the product by an
old name in files Muxxy writes to other people's repos.

### Timing

| Field | Key | Lives now | Default | Range |
|---|---|---|---|---|
| How often label-watching goals look for new issues | `label_watch_seconds` | Environment, `MH_LABEL_WATCH_SECONDS` | The environment's value, else 300 seconds | 0, which stops every watch, or 60 seconds to 1 hour |
| Least time between two planner updates on a goal | `updates_min_seconds` | `planning.updates.min_seconds` | 90 seconds | Whole seconds above 0 |
| Least time between two Overview reports | `overview_min_seconds` | `planning.overview.min_seconds` | 300 seconds | Whole seconds above 0 |

The least non-zero watch keeps a goal from asking GitHub and the trackers for issues too often.

### Settings of one profile or one repo

Three settings belong to one harness profile or one registered repo. Each gets its field where a sysadmin edits
that profile or repo, and the Advanced tab holds none of them:

- **Database beside this profile's runs** (`profiles.<name>.services`): on, off or "as the deployment" on the
  profile's view, on Harness profiles. As the deployment leaves `services` out, so Database beside every run
  applies. Off stores `[]` and on stores `["postgres"]`, as `sandbox.services_for` reads them now.
- **File headers for this repo**: on, off or "as the deployment" on the repo's settings, on the Repos page's
  Settings tab. It is the key `file_headers` in the repo's entry of the repos document: true, false, or left
  out for as the deployment. The repo's own setting comes first, then the repo's entry in
  `config/provenance.json`'s `repos`, then File headers on Advanced.
- **Theme labels**: on the same tab, a list of themes, each a label and the paths it covers, and the label of
  work none of them covers. These are the keys `themes` and `default_theme` in the repo's entry. Rows can be
  added and removed. A path goes to the theme that lists the longest path holding it, and no path may sit in two
  themes (`planner/themes.py`). The sysadmin picks a label from the labels Muxxy can list, or types one, since a
  new theme's label is on no issue yet. While the repo's entry has no themes, the editor shows the ones in
  `config/theme_labels.json` as the default.

A repo's entry gets these keys only when a sysadmin sets them on a registered repo. `config/provenance.json` and
`config/theme_labels.json` stay as the default for a repo whose entry leaves them out. Muxxy copies nothing into
the repos document, because a key under a repo's name registers that repo (`planner/repos.py`).

### Left out on purpose

These have no field here, because each depends on a provider, a prompt or the service's own pace: the raise-limit
cap of twice a task's limit (`supervisor/remedies/raise_limit.py`), the most planning runs in an hour
(`planning_spend.py` `MAX_RUNS_AN_HOUR`), the response token limits of updates, the Overview and narratives,
`config/output_limits.json`, and the loop timings `MH_BASE_CHECK_SECONDS`, `MH_CHECKS_MISSING_SECONDS`,
`MH_SECURITY_ALERTS_SECONDS` and `MH_SUPERVISOR_SECONDS`.

## Rules

1. **One new kind holds the Advanced tab.** It is `advanced`, titled Advanced, with a check like every kind
   (`src/meta_harness/config/kinds.py`). Its tab sits after Task policy. Each group above is a section of the
   tab. Each value is an `InlineField`, as on Task policy: a size setting is one row with a field for each size,
   and emptying one size removes only that size. The page's "Advanced: JSON" button becomes "Edit JSON", the
   name the read-only spec gives it, so the tab and the button differ.
2. **One list declares each setting.** A new module, `src/meta_harness/config/advanced.py`, lists each setting:
   its key, its type (amount, whole dollars, whole number, days, percent, seconds, switch, text, label, size
   object or reader list), its range, and its default's source. A source is a constant, an environment setting,
   a value in a file under `config/`, or another kind's value. The check, the readers and the served defaults
   all read this list.
3. **The server serves each default and range.** `GET /v1/config` serves each setting's default and range by
   key, as it serves `spend_ceilings`. `GET /v1/me/defaults` also serves the default overage, since New goal is
   every user's. The console writes no number of its own. A console from before this ignores the new answers. A
   service from before it serves none, and each field then says "The default" with no value.
4. **The seed copies the owner's values.** The kind's first version is its seed. The seed reads the task policy
   and planning documents with `store.settled_document`, which takes no lock, so it can run inside the save that
   seeds those two kinds on a fresh database. It copies each moved key whose value Advanced's check takes, and
   logs and leaves out any other, so that setting starts at its default. So no value the check takes changes
   when this ships. In file mode, Advanced's document is its seed, built from `config/task_policy.json` and
   `config/planner.json` on each read. The seed copies nothing from an environment variable or a file setting:
   those stay the default (rule 6).
5. **The old keys stay until a later pull request.** The moved keys stay in the stored task policy and planning
   documents, and their checks keep only the type of each value. The check that holds a size limit under the
   most one task may spend runs only on Advanced (rule 9). No code reads the old stored keys once this ships,
   except old code running beside new for a few seconds during the deploy. So rolling Task policy or Planning
   back no longer brings back a moved value. A later pull request removes the old keys from the stored
   documents and their type checks. `config/task_policy.json` and `config/planner.json` keep them, since they
   are Advanced's source in file mode and on a fresh database. `add_shipped` adds a shipped size to Advanced
   from `seed_task_policy()`, the file. `raise_shipped_size_limits` stays on task policy as it is, words and
   all, and the later pull request removes it with the old keys.
6. **An environment variable or file becomes the default.** Its code still reads it where it does now, as the
   default a document's value overrides. A deployment that sets one keeps its value until a sysadmin saves
   another. The startup checks of these variables and files read their own value, as now. Muxxy holds a default
   outside its setting's range to the nearest end, logs it through `fallback.py`, and shows the held value.
7. **A reader asks one function, on each use.** `advanced.value(key)` answers the active Advanced document's
   value, else the default from the setting's source. The code paths that read one of these settings read it
   through this function, each time they use it. That ends the readers that read once a process today:
   `goal_types._round_limit`, `themes.settings`, `provenance_headers.settings` and `writing._filed`. Workflow
   code never reads it: the `DEFAULT_SPEND_LIMIT_USD` defaults of the workflow types and the starter's
   command-line default stay the constant (`run_service/shared.py`, `starter.py`). Only
   `task_activities._spend_limit` and `planner/budget_api.py` read Task spend limit with no size. A run reads
   its disk limit and Database beside every run once, when it takes its lease, and keeps both in its progress,
   so a save during the run changes neither.
8. **The label watch reads its pace each turn.** The pass always starts. `passes.every` takes the seconds to
   wait as a number or as a function it asks before each wait. The label watch passes a function that answers
   `advanced.value("label_watch_seconds")`, or 60 when that is 0. At 0, a turn looks at no goal, so a value saved
   after 0 starts the watch within 60 seconds and with no restart.
9. **The checks cross kinds where a limit does.** A size limit the Advanced document sets may not pass the most
   one task may spend. Advanced's check reads `others["task_policy"]`, and the task policy's check reads
   `others["advanced"]`. So a save refuses Most one task may spend below a size limit, and the reason names the
   size limit on Advanced to lower first. Muxxy holds the no-size limit to the most one task may spend, as it
   holds a task with no size today, and never refuses it.
10. **A bad stored value falls back.** Every service that reads Advanced checks the stored document when it
    starts, as AGENTS.md asks of every setting. A value the check refuses never stops a service. It falls back
    to its default through `fallback.py`, which logs it and lists it on what needs the operator. Its remedy says
    to save a value on the Advanced tab, with no restart. For every cap, the default is the lower side, so falling
    back spends less. A stop would lock the sysadmin out of the page that fixes the value.
11. **Every message that names a setting says a sysadmin can change it.** The server writes these the same for
    every reader, so each says "A sysadmin can raise <field>" or "A sysadmin can turn on <field>", with the
    field's name:
    - the five that say "Raise it in Configuration, Planning" or "Turn them on in Configuration, Planning"
      (`planner/narratives.py`, `planner/next_steps.py`);
    - the Overview's daily cap, which names no way to raise it (`planner/overview.py`);
    - the writing pass's daily cap, which says to edit `config/planner.json` (`run_service/writing.py`);
    - the model-calls cap, which names `MH_MODEL_CALLS_DAY_USD` (`spend.py`);
    - the two disk stops, which name `RUN_DISK_LIMIT_GB` (`said.py` `run_disk_limit`, `run_service/activities.py`).

    The console's empty-readers line goes (`console/src/features/narratives/Narrative.tsx`): it cannot show,
    since the planner gives the default readers when a deployment sets none.
12. **Each message brings its field to the console.** For a sysadmin, the console shows a link to the field
    beside each message in rule 11, opening `/config?kind=advanced&field=<key>`, which scrolls to the field and
    opens it. Anyone else sees only the words. Each message gets there by its own path:
    - `spend.Limit` gains `fix_at` and `fix_field`, and `spend.OverLimit` copies them;
    - `errors.body` serves an error's `fix_at` and `fix_field`, and `ErrorAlert` draws the link;
    - a served `why` from narratives or next steps comes with a `fix_field` beside it;
    - the disk stop's field comes through the task's need, since a task stop's button belongs to `planner/needs.py`;
    - Muxxy Health's button (`health/destination.py`) adds `&field=` when a problem names one.

    `fix_at` is `config:advanced`, without the key. System health reads a dotted `config:<kind>.<key>` as a
    setting that fell back, and calls it fixed once the name leaves the fallback list (`health/checks.py`).
    A reached cap is never on that list, so the key goes in `fix_field`.
13. **The Overview's cap error is a setting's.** `OverviewError` becomes a `SettingError`, since a sysadmin
    raises the cap, where today it is an `OutsideError` (`planner/overview.py`). The cap stays one for each
    person's Overview.
14. **Settings names where the sysadmin sets each value it shows.** Each row of a user's Settings page that
    shows the sysadmin's value says so. That covers Most tasks from one issue, Most new tasks in one plan and the
    task limits by size. A sysadmin's row links to the Advanced field.
15. **Every copy of the overage default reads the served value.** New goal's form (`goals/useGoalForm.ts`), the
    goal page (`goals/budget.tsx`, which shows the goal's own value), the Budget policy line on Task policy
    (`config/ConfigViews.tsx`, "which is 10%"), the help, the goal creation route's default
    (`planner/service.py`) and the new goal's default (`planner/store.py` `NewGoal`) read
    `default_overage_percent`. None keeps a 10 of its own.
16. **The repos check holds the new repo keys.** `check_repos` refuses a theme list that `themes.problems`
    refuses, and a `file_headers` that is not true or false. The planner checks them at startup, as it checks
    the files now.
17. **Help and the design say where each setting is.** The sysadmin's help topic drops its JSON list and names
    the Advanced tab with each of its settings (`features/help/topics.ts`). Each setting's section of
    `docs/technical-design.md` names its field.

## Read-only access

`docs/specs/read-only-access.md` gives each role a level for each area. Under it, every setting here reads for
a Muxxy dev and a user, as Task policy and Planning do:

- The `advanced` kind is one area, Read for both, and the read-only spec's Configuration table holds its line.
  Each setting shapes a person's tasks or explains what they see: why a task stopped at a disk limit, why a
  narrative did not come. None holds a credential, so rule 4 of that spec holds.
- The per-profile and per-repo settings stay in the profiles and repos documents, which the read-only table
  gives both roles.
- The Advanced tab honors staging's `readOnly`, as every view does. For a reader it draws no pencil, Use the
  default, Save, Rollback or Edit JSON, and shows the badge that says only a sysadmin can change it.
- A message in rule 11 shows a reader the words, never the link.

## Checks

- Each setting: with no Advanced value, its reader answers its source's default. With one, it answers that
  value, on its next use.
- The check refuses a value outside each range with the range in its reason, and the reason shows beside the
  field. The save refuses Most one task may spend below a size limit Advanced sets, with a reason that names it.
  Muxxy holds a no-size limit above the ceiling to the ceiling.
- Seed: with task policy and planning setting keys of their own, the first Advanced version holds each value
  Advanced's check takes, in database mode and in file mode, and leaves out and logs any other. On a fresh
  database, the first save seeds every kind without waiting.
- An environment variable or file value still applies when the document leaves the setting out. Muxxy holds one
  outside its range to the nearest end and logs it.
- Startup: a stored value the check refuses falls back to its default, shows on what needs the operator, and
  stops no service.
- Label watch: saving 0 stops the looks within one turn. Saving a value after 0 starts them within 60 seconds,
  with no restart.
- A run keeps the disk limit and database setting it leased with when a sysadmin saves new ones.
- Repos: a repo's theme labels and header setting apply when its entry sets them, and the files apply when it
  does not. Setting them registers no repo.
- Console: the tab renders each setting with its served default, edits in place, and stages. A field emptied
  stages the key's removal. `/config?kind=advanced&field=<key>` opens that field. A reader sees no control that
  changes anything.
- Messages: each message in rule 11 names its field. A sysadmin sees the link beside it in the console and on
  Muxxy Health, and a reached cap stays open on Muxxy Health until it is dealt with.
- The overage default: New goal and a goal created without one take `default_overage_percent`.

Paths: src/meta_harness/config, src/meta_harness/spend.py, src/meta_harness/said.py, src/meta_harness/errors.py,
src/meta_harness/fallback.py, src/meta_harness/passes.py, src/meta_harness/planner, src/meta_harness/run_service,
src/meta_harness/supervisor, src/meta_harness/health, config, tests, console/src/components,
console/src/features/config, console/src/features/settings, console/src/features/goals, console/src/features/repos,
console/src/features/narratives, console/src/features/overview, console/src/features/tasks,
console/src/features/help, docs/technical-design.md
