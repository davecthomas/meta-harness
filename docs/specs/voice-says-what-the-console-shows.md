# Talk with Muxxy says anything the console shows

Anything a person can see in the console, they can ask Muxxy aloud and hear it. Muxxy answers from the reads the
pages draw, says what else it holds, and records each question it could not answer.

## Why

On January 1 the owner asked Talk with Muxxy about the last task that ran. Muxxy said it could not see the tasks.
It had called `goals`, `goal`, `plan`, `goal` and `plan`, and none of them names a task. That one question has a
small fix. What let it happen is how voice is built, and that has six parts:

1. **Voice keeps its own cut of what exists.** Each fixed tool is a hand-written part of a read:
   - `goal` gives a goal's tasks as counts by stage and names none.
   - `plan` lists only a plan's new tasks. The Plan page also counts picked issues (`plan_view.tasks_of`).
   - `task` gives a stage, a reason and `has_pull_request`. It gives no time, no pull request, no checks outcome
     and no review.
   - `most recent` drops every finished goal and task (`talk_tools._most_recent`).
   - Voice writes no time and no amount with `display.py`.
2. **"Complete" counts declarations.** Every route says `Spoken` or `Unspoken` with a reason, and a test holds
   that. About 130 routes are open to voice and about 100 are closed. About 40 of the closed ones give the reason
   that a page shows it. The pages read at least 16 closed routes, the Tasks list, a task's attempts, its changes
   and its checks among them. The Timeline reads events, which have no entry for voice. No test asks whether a
   question gets an answer.
3. **The general path goes unused.** Production holds 32 kept lines from 11 conversations since December 13.
   `find` ran in one conversation, and `ask` and `open` in none. The skill sends Muxxy to `find` only "when no
   other tool answers", and a thin answer from `goal` looks like an answer.
4. **A miss leaves no record.** No words are kept, and the January 1 conversation is recorded as five answered
   calls. A gap shows only when a person reports it.
5. **Each surface builds its own facts.** Connected apps have nine tools of their own (`edge/connect_*.py`).
   Their `get_progress` names every task of a goal, and voice's `goal` names none.
6. **A conversation follows a goal and a task only.** "It", "next" and "show me" work for those two and for a
   need.

The fixed tools answer what they hold: `needs`, `goals`, `goal`, `plan` and `task` answered 19 of 22 calls, and
the other 3 were a bug since fixed.

## What we want

Voice is one more page. A page draws what the server decided, with the parts every page shares: `said.py` for a
sentence, `shown.py` for a stage, `needs.py` for what needs the person, `conditions.py` for a notice and
`display.py` for a time or an amount. Voice says the same, from the same parts. Three rules follow:

1. **What a page shows, Muxxy can say.**
2. **No answer is a dead end.** Each answer says what else it holds and which page shows it.
3. **A miss is recorded.**

The shortest flow:

1. "Tell me about the last task that ran." Muxxy: "The last task was 'Remove the Graph view from a goal's Work
   tab'. It finished yesterday at 4:57 PM. Its pull request merged and its checks passed."
2. "What did the review say?" Muxxy answers about that task's review, with no name said.
3. "Show me" opens the task's Reviews tab.
4. "Which tasks failed this week?" Muxxy says how many, and names the newest two or three.
5. A question Muxxy cannot answer gets "I can't say that yet. The console shows it", and the question is kept.

### One record of things

`src/meta_harness/planner/things.py` holds `KINDS`, one row for each kind of thing the console shows. A row says:

- **`name` and `called`:** the kind's one word, and the words people use for it.
- **`list`:** where its things are read. A kind with a list route reads that route. A kind with none reads the
  events that record it. Newest comes first, finished or not.
- **`narrows`:** the words a person may narrow the kind by, each a value of one of its fields.
- **`parts`:** the kinds that belong to one: a task has runs, a pull request, checks and reviews.
- **`named`:** the words of one that a person may say to name it. A kind nobody names, such as checks, has none.
- **`news`:** the events about one that "what's new" says, each with its words.
- **`page`:** the page that shows one, by its id in `console/src/features/speech/pages.ts`.

| Kind | People say | Read from | Narrowed by | Its parts | Page |
|---|---|---|---|---|---|
| `goal` | goal | `GET /v1/goals` | Open or ended, and its type (`goal_types.TYPES`) | Plan, document review, updates, issues, tasks | The goal |
| `plan` | plan | `plan_saved`, `plan_approved` | Saved, approved | Plan review | The goal's Plan tab |
| `plan_review` | plan review | `plan_review_finished` | | | The goal's Plan tab |
| `document_review` | document review | `document_review_finished` | | | The goal's Overview tab |
| `update` | update, progress report | `goal_update_written` | | | The goal's Overview tab |
| `issue` | issue, ticket | `GET /v1/goals/{goal}/issues`, and the issue events | Its Board column | Task | The goal's Work tab |
| `task` | task | `GET /v1/tasks` | Its stage (`shown.STAGES`) | Runs, pull request, checks, reviews, approvals, fixes | The task |
| `run` | run, attempt | `attempt_finished` | | | The task's Attempts tab |
| `pull_request` | pull request, PR | `pull_request_created`, `pull_request_merged`, `pull_request_closed` | Opened, merged, closed | Checks, reviews | The task's Changes tab |
| `checks` | checks, CI, the build | `pull_request_checks`, `merge_checks` | Passed, failed | | The task's Checks tab |
| `review` | review of a pull request | `pull_request_reviewed` | Clean, changes asked | | The task's Reviews tab |
| `security_review` | security review | `security_reviewed` | Passed, failed | | The task's Timeline tab |
| `approval` | approval | The approval events | | | The task's Timeline tab |
| `deploy` | deploy, release, what went live | `merge_checks` that say `live`, `shipped_version`, `deploy_window` | | | Repos, or Deploys for Muxxy's own |
| `fix` | fix Muxxy applied | `GET /v1/supervisor/remedies` | | | The task |
| `problem` | problem, error | `GET /v1/sysadmin/health` | | | Muxxy Health |
| `person` | user, invite | `GET /v1/admin/users` | Signed in, invited | | Users |
| `repo` | repo | `GET /v1/repos` | | Goals, deploys | Repos |
| `spec_file` | spec, document | A repo's spec files, by name only | | | |

What the rows need:

- **`goal`:** `GET /v1/goals` takes `type` and sorts by `started`. "The newest goal from a document" is type `spec`.
- **`task`:** its time is when its status last changed, the Tasks page's Last updated (`sort=last_updated`).
- **`review`:** a review of a pull request Muxxy opened. A goal that reviews a person's pull request is a `goal`
  of type `pull_request`. The tool's words for each kind tell the two apart.
- **`checks`:** only an outcome is said: passed, failed or stopped. A record that a newer commit replaced the
  checks, or that none ran, is skipped.
- **`update`:** reads the stored update (`updates.latest`). It never starts a new one, which costs money.
- **`deploy`:** a person gets the changes that went live on their repos. A sysadmin also gets Muxxy's own deploys,
  since the event rules give `deploy_window` to no one else.
- **`news`:** the events the Overview's Activity shows today. They belong to six rows: `goal`, `plan`, `issue`,
  `task`, `pull_request` and `approval`. `overview_activity`'s five maps (`PULLS`, `TASKS`, `STATUS`, `ISSUES`,
  `GOALS`) become those rows' words, word for word.

### One card for a thing

`things.card(kind, id)` gives one thing in the form every kind shares. Each part comes from what the pages draw:

| Part | What it holds | From |
|---|---|---|
| `name`, `kind` | What it is called | `shown.task_name`, `store.goal_title` |
| `says` | Where it stands, in one sentence | `said.py`, `shown.stage`, `board.place` |
| `when` | The time that counts, in words and in the deployment's time zone | `display.py` |
| `parts` | For each kind in the row's `parts`: how many, and the newest few by name with where each stands | `things.look` |
| `needs` | How many things it needs from the person, and the first | `needs.of_goal`, as now |
| `can` | What the person can do to it now, by the labels of its buttons | The need's actions, as now |
| `notices` | Each notice that affects it, such as an outage | `conditions.py` |
| `cost` | What it spent, and its budget | `display.money` |
| `page` | The page that shows it | `pages.ts` |

A row with no sentence of its own gets one in `said.py`, such as "The checks of PR owner/repo#12 failed: lint and
test." The plan and document review rows use `said.review_line`, the line the goal's page shows.

### Two reads answer a question

- **`things.look(kind, of, which, since, after)`** gives how many things match, and the newest of them as short
  cards (`name`, `says`, `when`, `page`).
  - `of` names the goal, the task or the repo they belong to.
  - `which` is one or more of the row's `narrows` words.
  - `since` is one of `today`, `yesterday`, `this week`, `last week` and `this month`, worked out in the
    deployment's time zone.
  - `after` names the last one given, for the ones before it.
  - With no kind it gives what is new: every row's `news`, with no limit on their age. With `of`, that is what
    happened to one goal or one task.
  - One thing is given once, by its newest event. An events read goes back from now in growing windows of
    time, as `overview_activity._recent` reads the last day.
- **`things.card(kind, id)`** gives one thing in full.

A third function names a thing:

- **`things.find(kind, words)`** gives the one thing the words name, the several they fit, or none. It holds the
  rules `talk_tools.meant` has now. No words mean the thing the conversation is on, else the one on the open page.
  `open page` means that page's. `most recent`, `most recent started` and `most recent created` read `look`.
  Other words are matched against the row's `named`, closest first (`_tiers`). A goal and a task are matched by
  the palette's search, as now.

Each runs as the person asking. The row rules and `owners.event_clause` decide what they get, so a kind only a
sysadmin reads gives anyone else nothing.

"Most recent" means the newest, finished or not, when the person asks a question. When they ask for a change it
means the newest open one, since a finished one takes no change. `do` says which it is.

### The tools Muxxy is given

| Tool | Today | With this |
|---|---|---|
| `look`, new | | `things.look`. Takes `kind`, `of`, `which`, `since` and `after`. Answers with the count and up to `talk_tools.MOST`. Its `kind` choices and their words are built from the table |
| `tell`, new | | `things.card`. Takes `kind` and a name, found by `things.find` |
| `goals` | Open goals by title | `look` for open goals |
| `goal`, `plan`, `task` | Each its own cut | `tell` for that kind, so each answer is a card |
| `needs`, `page`, `find`, `ask`, `do`, `open`, `form` | | As now. Each input `ask` and `do` fill is found by `things.find` |
| `missed`, new | | Records a question Muxxy could not answer |

- **A conversation is on one thing of any kind:** the one last spoken of. `tell` with no name answers about it.
  `tell` with a kind in its `parts` answers about its newest one, so "what did the review say?" needs no name.
- **`open` takes the page a card gives,** so "show me" works after any answer.
- **The skill** (`config/skills/talk-with-muxxy/SKILL.md`) says which tool answers what:
  - a question about the work goes to `needs`, `look` or `tell`;
  - a setting, a sysadmin page or a total goes to `find`;
  - before Muxxy says it cannot answer, it calls `find`; when that finds nothing, it calls `missed`.

### What a page shows, Muxxy can say

A test reads every `read(...)` in the console's `api.ts` files and fails one that voice cannot answer. A read is
answered when it is one of:

- a route a row of `KINDS` reads;
- a `Spoken` route;
- an entry in `NOT_SAID` with one of three reasons: text too long to say, such as a diff, a file or a terminal,
  which `open` shows; a form's own pick list; or the person's own settings.

"A page shows it" is no longer a reason for a read a page makes. The build closes each read the test finds today.
The Tasks list becomes `task`'s list, a task's attempts its runs, and its checks its `checks`. A notice reaches
voice on the card of what it affects.

### Muxxy knows what it missed

- **`missed`** takes what the person asked, in a few of their words. It adds a line to `planner.talk_line` with the
  tool `missed` and those words, in a new column that only this line fills. No other line keeps words.
- **The person sees it** under What Muxxy understood on their Settings page, as a line that says Muxxy could
  not answer, with the words.
- **System health counts it.** The call logs one warning with fixed words and none of the person's.
- **`tests/planner/talk_questions.json` holds real questions,** starting with the ones in this spec. Each names
  the call that answers it and a fact its answer must hold. CI runs each call against seeded rows, with no model.
- **`mh talk check`** puts each question to the conversation's model as typed words, the `text` frame a
  conversation already takes. It lists each question whose first call is not the case's. It costs one model call
  for each question, and CI never runs it.

### Connected apps get the same reads

`/mcp` gains `look` and `tell`, which pass on `GET /v1/things` and `GET /v1/things/{kind}/{id}` as the person and
decide nothing, as `get_progress` does. Their nine tools stay, and `list_goals` and `get_progress` read through
`things`. An app gets longer lists than a listener does, up to its own `LIST_MOST`.

The two routes serve `things.look` and `things.card`. Voice calls the functions, so both routes are `Unspoken`.
The Overview's Activity keeps its route and its answer, and reads `things.look` with no kind for the last day.

### What stays

- **`needs`, `page`, `find`, `ask`, `do`, `open`, `form`, the catalog and its phrases.** The model picks a tool
  and a kind from a short list. No second model call sorts the request.
- **The names `goals`, `goal`, `plan` and `task`.** They answered 19 of 22 calls.
- **`Spoken` and `Unspoken`** for every route, and the test that holds it.
- **Embeddings.** Goals keep theirs. No other kind gets any: the record shows no name that failed to match.
- **The Inbox** stays with `planner/needs.py` and `informs.py`.
- **The Task page's Timeline and the Audit page** keep their own words. `find` opens both.
- **`issues` and `repos` inputs.** An issue key is turned into a ref with no match to make, and `repos` finds each
  repo with `things.find`.

### Order of build

1. **Cards for a goal, a plan and a task.** `things.py` with those rows, `things.card` and `things.find` for
   them. `goal`, `plan` and `task` answer with cards: times, the pull request, checks, the review and the newest
   tasks. `most recent` finds a finished one for a question.
2. **`look`, "what's new" and the rows that have `news`.** The goal list's `type` and `started`. The Overview's
   Activity reads through `things`.
3. **`missed`, the questions file and `mh talk check`.** The skill's order of tools.
4. **The other rows,** each with its sentence.
5. **The page test,** and the reads it finds closed.
6. **One `find` for every input,** and a conversation on a thing of any kind.
7. **`look` and `tell` for connected apps.** `AGENTS.md` and the design doc's "Talk with Muxxy" section gain the
   rules: a new kind of thing comes with its row, and a new read on a page comes with its answer.

Paths: src/meta_harness/planner, src/meta_harness/said.py, src/meta_harness/tasks/client.py, src/meta_harness/edge,
src/meta_harness/cli.py, config/skills/talk-with-muxxy, console/src/features/speech, tests/planner, tests/edge,
tests/config, AGENTS.md, docs/technical-design.md

## Tests

- Every question in `talk_questions.json` is answered by its call, and the answer holds its fact. The file holds
  "the last task that ran", "what's new", "the most recent CI checks", "the most recent review", "the newest goal
  from a document", "which tasks failed this week" and "what did the review say" after a task was spoken of.
- For each row, `things.look` gives its newest first and includes one that ended. One table-driven test holds a
  case for every row, and fails a row with no case.
- A task's card holds when its status last changed, its pull request's state, its newest checks outcome and its
  newest review. A goal's card names its newest tasks, finished ones too, and no more than `talk_tools.MOST`.
- A plan's card on a plan of two picked issues and no new task counts two tasks, as `plan_view.glance` does.
- A card's time and cost are the strings `display.py` gives for the deployment's time zone and locale.
- A card carries a notice that affects its task, and none that does not.
- With every task finished, `tell` for a task named `most recent` answers with the one whose status changed last.
  A change asked of `most recent` picks an open one, and says so when none is open.
- `look` with no kind gives an item older than 24 hours when nothing is newer, and no checks record, which is no
  row's `news`. `GET /v1/overview/activity` still stops at 24 hours, and its own tests pass with no change.
- `look` for tasks narrowed to stopped, since this week, counts every one that matches and leaves out one that
  stopped last week.
- A goal narrowed to `spec` gives the newest goal from a document, with a newer goal of another type present.
- A pull request opened and then merged is given once, as merged.
- Another person's goal gives nothing. A `deploy_window` reaches a sysadmin and no one else.
- Reading `update` calls no model.
- `missed` adds its line with the words, logs a warning that holds none of them, and shows in the person's own
  record and in no one else's.
- The inputs `repo`, `spec`, `signature` and `email` find what they found before: their tests pass with no change.
- `look` and `tell` on `/mcp` give the routes' answers as the person who connected the app.
- Guards:
  - a console read that no row, no `Spoken` route and no `NOT_SAID` entry answers, in a test with the
    `console_source` mark;
  - an event type named by two rows, a row whose page is no entry in `pages.ts`, and a row with no sentence;
  - a `talk_*.py` file in `src/meta_harness/planner`, or a `connect_*.py` file in `src/meta_harness/edge`, that
    calls the matcher (`_tiers`) or names a row's time (`created_at`, `started_at`, `status_changed_at`,
    `updated_at`, `work_began_at`). Only `things.py` matches a name or picks the newest.
