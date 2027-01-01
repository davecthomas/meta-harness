# Muxxy finds, reads and shows every kind of thing one way

A person asks Talk with Muxxy about "the last task that ran", "the most recent CI checks" or "what's new". Muxxy
answers for every kind of thing it holds, finished or not. One table names the kinds, and three functions read it.
Voice, the Overview's Activity and connected apps all go through them.

## Why

On January 1 the owner asked Talk with Muxxy about the last task that ran. Muxxy said it could not see the tasks.
Production's record of that conversation shows why:

- **It never asked for a task.** Muxxy called `goals`, `goal`, `plan`, `goal` and `plan`. It called neither `task` nor
  `find`.
- **`goal` names no task.** It gives a goal's tasks as counts by stage.
- **`plan` lists only a plan's new tasks.** That goal's plan runs 2 picked issues as they are, so the list was empty.
  The Plan page counts both kinds (`plan_view.tasks_of`), and the tool reads `drafts` alone.
- **`task` would have failed too.** It takes "most recent", and then drops every finished task
  (`talk_tools._most_recent`). Every task the owner had was finished.

The same gap holds for every kind of thing, since each part of voice knows its own few kinds:

| What a person refers to | Where the code finds it | How |
|---|---|---|
| A goal, a task | `talk_tools.meant` | By letters in its title, through the palette's search. By "most recent", open ones only. By the open page |
| A repo, a spec file, a System health problem, a person | `talk_actions._Lookups` | Four functions of one shape: read a list, match the words, give one or ask which |
| A review round, a finding | `talk_actions.NUMBERED` | The person says its number |
| CI checks, a pull request, a deploy, a run, a review | Nowhere | |

So "the most recent" works for two kinds, open ones only, and a person can name four more. No tool gives the
newest of a kind.

The facts are recorded. The event record holds every review, every checks outcome and every deploy with its time.
`GET /v1/overview/activity` already turns events into sentences with links, newest first. It stops at 24 hours, and
it covers pull requests, tasks, approvals, issues and goals. It leaves out checks, reviews, runs and deploys.

Connected apps have the same gap. Their `list_goals` gives open goals only, and nothing gives what happened last.

What works stays. Since December 13 production holds 32 kept lines from 11 conversations. The tools `needs`,
`goals`, `goal`, `plan` and `task` answered 19 of 22 calls, and the other 3 were a bug since fixed. `find` ran in
one conversation, and `ask` and `open` in none, so nothing shows the phrases failing.

## What we want

The shortest flow:

1. The person says "tell me about the last task that ran". Muxxy answers: "The last task was 'Remove the Graph view
   from a goal's Work tab'. It finished yesterday at 4:57 PM."
2. "Show me" opens that task's page.
3. "What's new?" gets the newest things that happened, however long ago, and Muxxy says the first two or three.
   "And before that?" gets the ones before them.

The same steps work for every kind in the table below: "the most recent CI checks", "the last review that asked for
changes", "the newest goal from a document".

### One table of kinds

`src/meta_harness/planner/things.py` holds `KINDS`, one row for each kind of thing a person asks about. A row says:

- **`name` and `called`:** the kind's one word, and the words people use for it.
- **`newest`:** where its newest are read. A kind with a list reads that list by the time its page sorts by. A kind
  with no list reads the events that record it, by the event's time.
- **`news`:** the events about one that "what's new" says, each with its words.
- **`says`:** the sentence for one, from `said.py`.
- **`page`:** the page that shows one, by its id in `console/src/features/speech/pages.ts`.
- **`narrows`:** one field a person may narrow the kind by, with the values that field takes.
- **`within`:** what one belongs to: a goal, a task or a repo. "The last review of this task" reads that task's.
- **`named`:** the words of one that a person may say to name it. A kind nobody names, such as checks, has none.

| Kind | People say | Newest read from | Narrowed by | Page |
|---|---|---|---|---|
| `goal` | goal | `GET /v1/goals`, by when it started, else when it was created | Its type (`goal_types.TYPES`) | The goal |
| `plan` | plan | `plan_saved`, `plan_approved` | Saved, approved | The goal's Plan tab |
| `plan_review` | plan review | `plan_review_finished` | | The goal's Plan tab |
| `document_review` | document review | `document_review_finished` | | The goal's Overview tab |
| `update` | update, progress report | `goal_update_written` | | The goal's Overview tab |
| `issue` | issue, ticket | The issue events the Overview's Activity shows | | The goal's Work tab |
| `task` | task | `GET /v1/tasks`, by when its status last changed | Its stage (`shown.STAGES`) | The task |
| `run` | run, attempt | `attempt_finished` | | The task's Attempts tab |
| `pull_request` | pull request, PR | `pull_request_created`, `pull_request_merged`, `pull_request_closed` | Opened, merged, closed | The task's Changes tab |
| `checks` | checks, CI, the build | `pull_request_checks`, `merge_checks` | Passed, failed | The task's Checks tab |
| `review` | review of a pull request | `pull_request_reviewed` | Clean, changes asked | The task's Reviews tab |
| `security_review` | security review | `security_reviewed` | Passed, failed | The task's Timeline tab |
| `approval` | approval | The approval events the Overview's Activity shows | | The task's Timeline tab |
| `deploy` | deploy, release, what went live | `merge_checks` that say `live`, `shipped_version`, `deploy_window` | | Repos, or Deploys for Muxxy's own |
| `fix` | fix Muxxy applied | `GET /v1/supervisor/remedies` | | The task |
| `problem` | problem, error | `GET /v1/sysadmin/health`, by when it was last seen | | Muxxy Health |
| `person` | user, invite | `GET /v1/admin/users`, by last sign-in, else by invite | Signed in, invited | Users |
| `repo` | repo | By name only | | Repos |
| `spec_file` | spec, document | By name only, in one repo | | |

"What's new" says the events the Overview's Activity shows today. They are the `news` of six rows: `goal` (created,
met, watching started or stopped), `plan` (approved), `issue`, `task` (each change of status), `pull_request` and
`approval`. Every other row answers when a person asks for its kind.

What the rows need:

- **`goal`:** `GET /v1/goals` takes `type` and sorts by `started`. "The newest goal from a document" is type `spec`.
- **`task`:** the list's `sort=last_updated` with `stage`, the order the Tasks page's Last updated column gives.
- **`review`:** a review of a pull request Muxxy opened. A goal that reviews a person's pull request is a `goal`
  of type `pull_request`. The tool's words for each kind tell the two apart.
- **`checks`:** only an outcome is said: passed, failed or stopped. A record that a newer commit replaced the
  checks, or that none ran, is skipped.
- **`update`:** reads the stored update (`updates.latest`). It never starts a new one, which costs money.
- **`deploy`:** a person gets the changes that went live on their repos. A sysadmin also gets Muxxy's own deploys,
  since the event rules give `deploy_window` to no one else.
- **Sentences:** `overview_activity`'s five maps (`PULLS`, `TASKS`, `STATUS`, `ISSUES`, `GOALS`) become the `says`
  of their rows, word for word. Each other row gets one new sentence in `said.py`, such as "The checks of
  PR owner/repo#12 failed: lint and test." and "The review of PR owner/repo#12 asked for 2 changes." The plan
  and document review rows use `said.review_line`, the line the goal's page shows.

### Three functions read the table

- **`things.newest(kind, within, which, after, since)`** gives the newest of a kind, newest first, finished or
  not. Each one is an item as the Overview's Activity serves it (`id`, `at`, `line`, `context`), with its `kind`
  and `page`. One thing is given once, by its newest event. `after` names the last one given, for the ones before
  it. With no kind it gives what is new: every row's `news`, with no limit on their age unless `since` sets one.
  An events read goes back from now in growing windows of time, as `overview_activity._recent` reads the last
  day, until it has enough.
- **`things.find(kind, words)`** gives the one thing the words name, the several they fit, or none. It holds the
  rules `talk_tools.meant` has now. No words mean the one the conversation is on, else the one on the open page.
  `open page` means that page's. `most recent`, `most recent started` and `most recent created` read `newest`.
  Other words are matched against the row's `named`, closest first (`_tiers`). A goal and a task are matched by
  the palette's search, as now.
- **`things.page(one)`** gives the address of the page that shows it.

Each runs as the person asking. The row rules and `owners.event_clause` decide what they get, so a kind only a
sysadmin reads gives anyone else nothing.

"Most recent" means the newest, finished or not, when the person asks a question. When they ask for a change it
means the newest open one, since a finished one takes no change. `do` says which it is.

### Every entry point goes through them

| Entry point | Today | With this |
|---|---|---|
| Voice, a new tool `newest` | | Takes `kind`, `which`, `goal`, `task` and `after`. Answers from `things.newest` with up to `talk_tools.MOST`, the most one spoken answer holds. Its `kind` choices and their words are built from the table |
| Voice: `goal`, `plan`, `task`, `open` and each input `ask` and `do` fill | `meant`, and four functions in `_Lookups` | `things.find` |
| Voice, "show me" | `open` takes a page that `find` or `page` returned | Each thing `newest` gives carries its page, and `open` takes it |
| The Overview's Activity | Its own read and maps | `things.newest` with no kind and `since` a day ago. The route and its answer do not change |
| Connected apps (`/mcp`) | Nine tools, open goals only | One more read, `get_latest`, which passes on `GET /v1/newest` as the person and decides nothing, as `get_progress` does |

`GET /v1/newest` serves `things.newest` with `kind`, `which`, `goal_id`, `task_id`, `after` and `limit`. Voice
calls the function, so the route is `Unspoken`.

The fixed tools close their own gaps:

- **`goal`** names the tasks whose status changed last, up to `talk_tools.MOST`, each with its stage, beside
  the counts.
- **`plan`** lists the tasks the Plan page counts (`plan_view.tasks_of`): picked issues and new tasks.
- **The skill** (`config/skills/talk-with-muxxy/SKILL.md`) sends "last", "latest", "newest", "most recent" and
  "what's new" to `newest`, and a question about a goal, a plan or a task to its own tool, as now.

### What stays

- **The fixed tools, `find`, the catalog and its phrases.** The model picks a tool and a kind from a short list.
  No second model call sorts the request.
- **Embeddings.** Goals keep theirs. No other kind gets any: "most recent" goes by time, and the record shows no
  name that failed to match.
- **What needs the person.** `needs` and the Inbox stay with `planner/needs.py` and `informs.py`.
- **The Task page's Timeline and the Audit page.** A Timeline title labels one step of one task, and the Audit
  page lists changes people made to settings. `find` opens both.
- **`issues` and `repos` inputs.** An issue key is turned into a ref with no match to make, and `repos` finds each
  repo with `things.find`.
- **The three `most recent` names** of `docs/specs/voice-find.md`. That spec's lines now say which ones each
  picks from, as this one does.

### Order of build

1. **The reported gap.** `most recent` finds a finished goal or task for a question. `goal` names its newest
   tasks. `plan` counts picked issues. The skill's words change with them.
2. **The table and `newest`.** `things.py` with the six rows that have `news`, the goal list's `type` and
   `started`, `GET /v1/newest`, the `newest` tool, and the Overview's Activity reading through it.
3. **The other rows,** each with its sentence.
4. **One `find`.** `meant` and the four lookups read through `things.find`. Connected apps get `get_latest`.
   `AGENTS.md` and the design doc's "Talk with Muxxy" section gain the rule: a new kind of thing comes with its
   row.

Paths: src/meta_harness/planner, src/meta_harness/said.py, src/meta_harness/tasks/client.py, src/meta_harness/edge,
config/skills/talk-with-muxxy, tests/planner, tests/edge, tests/config, AGENTS.md, docs/technical-design.md

## Tests

- With every task finished, `task` with `most recent` answers with the one whose status changed last. A change
  asked of `most recent` picks an open one, and says so when none is open.
- `goal` names the tasks whose status changed last, finished ones too, and no more than `talk_tools.MOST`.
- `plan` on a plan of two picked issues and no new task lists two tasks, as `plan_view.glance` counts them.
- For each row, `things.newest` gives its newest first and includes one that ended. One table-driven test holds a
  case for every row, and fails a row with no case.
- `newest` with no kind gives an item older than 24 hours when nothing is newer, and no checks record, which is
  no row's `news`. `GET /v1/overview/activity` still stops at 24 hours, and its own tests pass with no change.
- A goal narrowed to `spec` gives the newest goal from a document, with a newer goal of another type present.
- Checks narrowed to failed skip a newer record that passed, and a record that a newer commit replaced.
- A pull request opened and then merged is given once, as merged.
- Another person's goal gives nothing. A `deploy_window` reaches a sysadmin and no one else.
- Reading `update` calls no model.
- The inputs `repo`, `spec`, `signature` and `email` find what they found before: their tests pass with no change.
- `get_latest` gives the route's answer as the person who connected the app.
- The `newest` tool's `kind` choices are the table's names.
- Guards, in `tests/planner/test_things.py`:
  - an event type named by two rows;
  - a row whose page is no entry in `pages.ts`, in a test with the `console_source` mark;
  - a row with no sentence;
  - a `talk_*.py` file in `src/meta_harness/planner`, or a `connect_*.py` file in `src/meta_harness/edge`, that
    calls the matcher (`_tiers`) or names a row's time (`created_at`, `started_at`, `status_changed_at`,
    `updated_at`, `work_began_at`). Only `things.py` matches a name or picks the newest.
