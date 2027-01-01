# Talk with Muxxy says what a goal's page and a task's page show

A person can ask Muxxy aloud about the work a goal's page or a task's page shows, and hear what the page shows.
Muxxy answers from the reads those pages draw, and each read closed to voice names what answers in its place.

## Why

On January 1 the owner asked Talk with Muxxy about the last task that ran. Muxxy said it could not see the tasks.
It had called `goals`, `goal`, `plan`, `goal` and `plan`, and none of them names a task. That one question has a
small fix. What let it happen is how voice is built, and that has four parts:

1. **Voice keeps its own cut of what exists.** Each fixed tool is a hand-written part of a read:
   - `goal` gives a goal's tasks as counts by stage and names none.
   - `plan` lists only a plan's new tasks. The Plan page also counts picked issues (`plan_view.tasks_of`).
   - `task` gives a stage, a reason and `has_pull_request`. It gives no time, no pull request, no checks outcome
     and no review.
   - `most recent` drops every finished goal and task (`talk_tools._most_recent`).
   - No tool says a time. Voice's files use no `display.py` and know no time zone.
2. **"Complete" counts declarations.** Every route says `Spoken` or `Unspoken` with a reason, and a test holds
   that. About 130 routes are open to voice and about 100 are closed. About 40 of the closed ones give the reason
   that a page shows it. The pages read at least 16 closed routes, the Tasks list, a task's attempts, its changes
   and its checks among them. The Timeline reads events, which have no entry for voice.
3. **The general path goes unused.** Production holds 32 kept lines from 11 conversations since December 13.
   `find` ran in one conversation, and `ask` and `open` in none. The skill sends Muxxy to `find` only "when no
   other tool answers", and a thin answer from `goal` looks like an answer.
4. **A miss is recorded as an answer.** A `find` that finds nothing ends its kept line as answered
   (`talk_lines.py`). The January 1 conversation is recorded as five answered calls.

The fixed tools answer what they hold: `needs`, `goals`, `goal`, `plan` and `task` answered 19 of 22 calls, and
the other 3 were a bug since fixed.

## What we want

Voice is one more page. A page draws what the server decided, with the parts every page shares: `said.py` for a
sentence, `shown.py` for a stage, `needs.py` for what needs the person and `display.py` for a time.
Voice says the same, from the same parts.

The shortest flow:

1. "Tell me about the last task that ran." Muxxy: "The last task was 'Remove the Graph view from a goal's Work
   tab'. It finished yesterday at 4:57 PM. Its pull request merged and its checks passed."
2. "What did the review say?" Muxxy: "The review asked for 2 changes, and both are fixed."
3. "Show me" opens the task's Reviews tab.
4. "What's new?" gets the newest things that happened, however long ago, and Muxxy says the first two or three.

### One table of kinds

`src/meta_harness/planner/things.py` holds `ROWS`, one row for each kind of thing a goal's page or a task's page
shows. A row says:

- **`name` and `called`:** the kind's one word, and the words people use for it.
- **`found`:** where its things are read, newest first, finished or not.
- **`says`:** the sentence for one, from `said.py`.
- **`parts`:** the kinds that belong to one: a task has runs, a pull request, checks and reviews.
- **`page`:** the page that shows one.

| Kind | People say | One thing is | Found by | Page |
|---|---|---|---|---|
| `goal` | goal | A goal | `GET /v1/goals` | The goal |
| `plan` | plan | A version of a goal's plan | `plan_saved`, `plan_approved` | The goal's Plan tab |
| `plan_review` | plan review | A review of one plan version | `plan_review_finished` | The goal's Plan tab |
| `document_review` | document review | A review of one version of a goal's document | `document_review_finished` | The goal's Overview tab |
| `update` | update, progress report | One of a goal's updates | `goal_update_written` | The goal's Overview tab |
| `issue` | issue, ticket | One of a goal's issues | `GET /v1/goals/{goal_id}/issues` | The goal's Work tab |
| `task` | task | A task | `GET /v1/tasks` | The task |
| `run` | run, attempt | One run of a task | `GET /v1/pulls/{task_id}/attempts` | The task's Attempts tab |
| `pull_request` | pull request, PR | A task's pull request | `pull_request_created`, `pull_request_merged`, `pull_request_closed` | The task's Changes tab |
| `checks` | checks, CI, the build | The checks of one commit | `pull_request_checks`, `merge_checks` | The task's Checks tab |
| `review` | review of a pull request | One round of a task's review | `pull_request_reviewed` | The task's Reviews tab |
| `deploy` | deploy, release, what went live | A merge that went live | `merge_checks` that say `live` | Repos |

What the rows need:

- **`goal`:** it is narrowed by open or ended, and by its type. `GET /v1/goals` takes `type`, read with
  `goal_types.type_from`, and sorts by `started`, which falls back to when the goal was created. "The newest goal
  from a document" is type `spec`.
- **`task`:** it is narrowed by its stage (`shown.STAGES`). Its time is when its status last changed, the Tasks
  page's Last updated (`sort=last_updated`). The list is the Tasks page's, so it leaves out a deploy's smoke
  tasks. A goal's tasks go through `membership.current`, as `goal` reads them now.
- **`pull_request`:** it is narrowed by opened, merged or closed. A pull request opened and then merged is one
  thing, said as merged.
- **`review`:** a review of a pull request Muxxy opened. A goal that reviews a person's pull request is a `goal`
  of type `pull_request`. The tool's words for each kind tell the two apart. A round's findings stay with
  `GET /v1/tasks/{task_id}/reviews`, which is `Spoken` now.
- **`checks`:** only an outcome is said: passed, failed or stopped. A record that the checks are pending, that a
  newer commit replaced them, or that none ran, is skipped. Failed checks are said with the first sentence of
  `said.KINDS["fixing_checks"]`.
- **`run`:** read from what serves the attempts route, so a person hears the runs the Attempts tab shows them. A
  reader who may not see a goal's spend gets none, there and here.
- **`update`, `plan_review` and `document_review`:** the event finds the newest. The sentence comes from the
  stored row: `updates.latest`, and `said.review_line` over `review_run.current`. Reading an update never starts
  a new one, which costs money.
- **The rows the Overview's Activity already says** take their words from it: `things.py` imports its maps
  (`PULLS`, `TASKS`, `STATUS`, `ISSUES`, `GOALS`) and its `_stands` and `_goal_action`. Each other row gets one
  sentence in `said.py`.

### A card for a goal, a plan and a task

`goal`, `plan` and `task` keep every field they answer with today. `things.card` adds what the page shows beside
them:

| Part | What it holds | From |
|---|---|---|
| `when` | The time that counts, as "Yesterday, 4:57 PM", in the person's own time zone | `display.day_time` |
| `parts` | For each kind in the row's `parts`: its kind, how many, and the newest few by name with where each stands | `things.look` |
| `page` | The page that shows it | The pages the console sent |

- **A plan's card** counts the tasks the Plan page counts (`plan_view.tasks_of`): picked issues and new tasks.
- **The person's time zone** comes from the console, which sends it when the conversation opens. The console
  writes every time in the viewer's own zone, so a person hears the time they see.
- **`most recent`** is the newest, finished or not, for a question and for a change alike. `most recent started`
  and `most recent created` keep their meaning, over finished ones too. A change the one found cannot take says
  why, as `do` does now.

### One list for every kind

`things.look(kind, of, which)` gives the newest things of a kind, up to `talk_tools.MOST`, and whether there are
more. Each is a sentence, its time and its page.

- `of` names the goal or the task they belong to.
- `which` is one of the words its row is narrowed by. Only `goal`, `task` and `pull_request` have any.
- With no kind it gives what is new: the Overview's Activity, with no limit on its age. With `of`, that is what
  happened to one goal or one task. `overview_activity` keeps its route, its answer and its tests, and gains a
  read with no limit on age.
- An events read asks the events service for the newest events of the row's types (`before_position`), so it
  reads no event twice.

`things.look` and `things.card` run as the person asking. The row rules and `owners.event_clause` decide what
they get.

### The tools Muxxy is given

Muxxy gets one new tool, `look`, which takes `kind`, `of` and `which` and answers from `things.look`. Its `kind`
choices and their words are built from the table. Every other tool keeps its name.

- **`open` takes the page an answer gives.** The page's id joins the ids `find` and `page` returned
  (`session.found`). An answer carries no page when the console sent none the person may open.
- **A card's `parts` name their kinds,** so Muxxy goes on with `look` for that kind and `of` that goal or task.
- **The skill** (`config/skills/talk-with-muxxy/SKILL.md`) says which tool answers what:
  - a question about one goal, one plan or one task goes to its own tool, with `most recent` for "the last one";
  - a list, "what's new" and every other kind go to `look`;
  - a setting, a sysadmin page or a total goes to `find`;
  - before Muxxy says it cannot answer, it calls `find`.
- **A `find` that finds nothing is recorded as a miss** in `planner.talk_line`: a new way for a line to end,
  beside `answered`. Its line reads "Understood a question about what Muxxy can do for you. Found nothing." No
  words are kept.
- **A `look` line in What Muxxy understood** names the kind by the first word its row is called by: "Understood
  a question about checks, and answered it." With no kind it says "what is new".

No test checks which tool the model picks, since CI calls no model. The skill's order and the kinds a card names
are what this spec does about it.

### A closed route names what answers in its place

`spoken.Unspoken` gains one of two fields for a GET of the planner or the task service:

- **`answered_by`:** the row of `things.ROWS`, or the `Spoken` route, that says what the route holds.
- **`never`:** one of three reasons. Its text is too long to say, such as a diff, a file or a terminal, which
  `open` shows. It is a form's own data. It is the person's own settings.

"A page shows it" is no longer a reason. `tests/test_spoken_routes.py` fails a closed GET with neither field,
and one whose `answered_by` names no row and no `Spoken` route. The GETs closed today go in a list in that test
that only shrinks. The build takes off it the ones a goal's page and a task's page read: the Tasks list is
answered by `task`, a task's attempts by `run`, and its checks by `checks`.

`tests/planner/talk_questions.json` holds real questions, starting with the ones in this spec. Each names the call
that answers it and a fact its answer must hold. CI runs each call against seeded rows, with no model. A row with
no question fails.

### What stays

- **Every tool's name, the catalog and its phrases.** No second model call sorts the request.
- **How a thing is named.** `talk_tools.meant` finds a goal or a task, and `talk_actions._Lookups` a repo, a spec
  file, a problem and a person. A conversation stays on one goal and one task.
- **What is kept of a conversation.** No words are kept.
- **Embeddings.** Goals keep theirs. No other kind gets any: the record shows no name that failed to match.
- **Connected apps, the Inbox, the Task page's Timeline and the Audit page.**

### Order of build

1. **Cards.** `things.py` with the rows a card needs: `goal`, `plan`, `task`, `run`, `pull_request`, `checks` and
   `review`. `goal`, `plan` and `task` gain the card's parts, and the skill's lines for them change with them.
   `most recent` finds a finished one. The console sends its time zone. A `find` that finds nothing is recorded
   as a miss. The test for closed routes, with today's list.
2. **`look`.** The tool, "what's new", the goal list's `type` and `started`, the task list's order through the
   client, the skill's order of tools, the `look` line and the questions file.
3. **The other rows,** `issue`, `plan_review`, `document_review`, `update` and `deploy`, each with its sentence.
   The closed routes that a row now answers leave the list. `AGENTS.md` and the design doc's "Talk with Muxxy"
   section gain the rule for a closed route.

Paths: src/meta_harness/planner, src/meta_harness/tasks, src/meta_harness/spoken.py, src/meta_harness/said.py,
src/meta_harness/display.py, config/skills/talk-with-muxxy, console/src/features/speech, tests/planner, tests/tasks,
tests/config, tests/test_spoken_routes.py, AGENTS.md, docs/technical-design.md

## Tests

- Every question in `talk_questions.json` is answered by its call, and the answer holds its fact. The file holds
  at least one question for each row, "the last task that ran", "what's new", "the most recent CI checks", "the
  most recent review", "the newest goal from a document" and "what did the review say" after a task was spoken of.
- For each row, `things.look` gives its newest first and includes one that ended.
- `goal`, `plan` and `task` each answer with every field they had, and `tests/planner/test_talk_tools.py` passes
  with no field removed.
- A task's card holds when its status last changed, its pull request's state, its newest checks outcome and its
  newest review. A goal's card names its newest tasks, finished ones too, and no more than `talk_tools.MOST`.
- A plan's card on a plan of two picked issues and no new task counts two tasks, as `plan_view.glance` does.
- A card's time is the string `display.py` gives for the zone the console sent, and differs for another zone.
- With every task finished, `task` named `most recent` answers with the one whose status changed last. A retry
  asked of `most recent` is asked of that same task.
- The newest task is never a deploy's smoke task.
- `look` with no kind gives an item older than 24 hours when nothing is newer. `GET /v1/overview/activity` still
  stops at 24 hours, and its own tests pass with no change.
- A goal narrowed to `spec` gives the newest goal from a document, with a newer goal of another type present.
- A pull request opened and then merged is given once, as merged.
- Checks that stopped are said as stopped. A pending record, a replaced one and one with no checks are skipped.
- A person gets a merge that went live on their own goal's repo, and nothing of another person's goal.
- Reading `update` calls no model.
- `open` with the page a `look` answer gave opens it. An answer for a page the console did not send holds no page.
- A `find` that finds nothing keeps a line that ended as a miss. One that finds a match keeps an answered line.
- A `look` call keeps a line that names its kind.
- A closed GET with neither `answered_by` nor `never` fails, and so does one added to the list.
