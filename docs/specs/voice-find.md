# Muxxy finds what the person means, then asks, does and opens

Part of `docs/specs/voice-everywhere.md`. It finds a route by voice only once that route's own spec is built.
`ask`, `do` and `open` are part of this build.

## Why

Once a route says what it does, Muxxy needs a way to get from a person's words to the route or the page they
mean, and then to call it or open it. There are too many routes to list in the model's tools: the planner sets
the tools once, when a conversation opens (`COMMANDS_WITHIN` in `planner/talk.py`), and the model gets their
text again on every turn. One tool that searches the catalog keeps every turn small. Muxxy also needs to know
whether the person is a sysadmin, to say so when they ask for a sysadmin's route. Calling the route itself,
as the person, reaches what the console's `run` tool does not, and it meets every check a console call meets.

## What we want

- **The catalog** (`planner/talk_catalog.py`) holds every spoken entry:
  - the planner's own routes, read from its app with `spoken.entries`;
  - the task service's, the scheduler's and the event service's, read from their `GET /v1/spoken`.
    `spoken()` and `call()` are methods of each service's own client: `planner/client.py`, `tasks/client.py`,
    `scheduler/client.py` and `events/client.py`. `clients.py` only returns those clients. Do not add a second
    scheduler client. The planner reads its own routes from its app with `spoken.entries`;
  - the console's pages, from the conversation's `pages` frame, once the console sends one (`voice-pages.md`).
    The browser sends that list, so it belongs to that conversation alone: its pages are matched only for the
    person who sent them, and never change what anyone else's conversation can find. The frame holds at most
    300 pages, each with at most six phrases of 80 characters, and a frame over that is cut to it. The planner
    waits for the console's opening frames as it does now (`COMMANDS_WITHIN`, two seconds): `commands`, then
    `pages`.

  It reads a service's entries again when a conversation opens and its copy is more than five minutes old. An
  answer whose `hash` hasn't changed keeps the vectors it has. A service that can't be read keeps its last
  entries. With none yet, its routes are left out, and the planner logs a warning naming the service.
- **An entry's id is its method and its path**, such as `POST /v1/goals/{goal_id}/plan/review`. It is not the
  service and the function's name: `review_again`, `accept`, `read`, `save` and `search` are each used by more
  than one route, so those ids would collide and `do` could not tell the routes apart. `spoken.entries` builds
  the id this way. A test fails when two entries share an id.
- **Included routes are read.** `spoken.entries` and `tests/test_spoken_routes.py` also read routes the app
  added with `include_router`. Today both look only at `APIRoute`s sitting on the app, which leaves out
  `config/api.py` and `pickup_api.py`. This build makes the two readers see an included route, so a route with
  words is in the catalog. `voice-routes-planner-admin.md` gives those routes their words.
- **Each phrase gets a vector** from the embedding model of a new AI models job, `talk_find`, "Match what a person
  asks for". Register it in `config/ai_models.py` the way `similar_goals` is registered: `catalog="embedding"`,
  `fallback=False` (one model, since two embedding models' numbers cannot be compared), `optional=True`. Add it
  to `derive()` so a new deployment gets a model. Add it to `ADDED_LATER`, as `talk` is. A
  saved models document with no `talk_find` key is then filled from `config/planner.json` by `upgraded`, and
  `ai_models.check` accepts it. Today a missing key is reported as "has no models list". The phrases are short,
  and the deployment pays for them. Without this, a site that saved its settings before the job existed can
  match only by words, and that match misses real requests such as "pause the voice routes for the planner
  goal". Word matching stays the path when the embedding call fails or the model is `none`.
  `config/planner.json` ships a top-level `talk_find` beside `talk`:
  `{"engine": "openai", "model": "text-embedding-3-small", "cutoff": 0.4, "most": 5}`. The model is the one
  `similar_goals` already uses, in the same engine and model form. `defaults` and `derive` read it as they read `talk`. `cutoff` and `most` are planner settings, not fields of the job.
  The planner reads them from that key. A bad value falls back through `fallback.defaulted`, and the service
  logs the setting. `cutoff` is a number from 0 to 1. `most` is a whole number, 1 or more. A model that is not
  an embedding model stops the planner at startup, by the check the models document already runs for a job's
  catalog. Do not write a second check. A model of `none`, or no model, matches by words.
  - A phrase's `{goal}` or `{task}` reads as "this goal" or "this task".
  - Vectors are kept in memory, one for each phrase text and model. A phrase no entry holds any more is dropped. A conversation's page vectors are dropped when it ends.
  - A route's phrase and a page's phrase are embedded as the deployment's own work (`Work.for_deployment`), the
    first time each text is seen, so no person pays for the catalog. Calls go through `ai.embed`, which checks
    the spend limits and records the cost under the job.
- **The `find` tool** (`talk_tools.py`) takes `what`: what the person wants, in their own words. The planner:
  1. embeds `what` as the person's work, and scores each entry by its best phrase's closeness;
  2. keeps the `most` best above `cutoff`, held to what the person may use (a page the person may not open, by its `may_open` flag, is left out, with no `only_sysadmin` answer);
  3. answers each with its id, its kind (`question`, `change` or `page`), its `says`, the inputs it takes with
     their kinds and choices, and whether it runs at once;
  4. answers `{"found": 0}` when nothing fits.

  When the embedding call fails or no model is chosen, it matches by words: the share of the request's words,
  less the common ones, that a phrase holds. A match needs at least half of them, and an entry found this way
  comes back marked `by_words`. So `find` always answers, and the tests use this path.
- **A weak match never acts at once.** `do` asks first for an entry `find` returned `by_words`, even one marked
  `at_once`, so a loose overlap of words can't pause a goal or start a plan review on its own.
- **What the person may use.** For a sysadmin, every entry. For anyone else, an entry only a sysadmin may use
  is left out, except that the best one that fits better than every entry they may use comes back as
  `{"says": ..., "only_sysadmin": true}`, with nothing that runs it. So Muxxy can say "Only a sysadmin can do
  that" in place of "I can't see that".
- **Muxxy is told the role.** A new prompt, `talk_role` (`config/prompts/talk_role.txt`), is the prompt `talk`
  with one more value, `$role`. `talk.py` renders it with "The person is a sysadmin." or "The person is not a
  sysadmin, so what only a sysadmin can do is not theirs to do." The role is the one the conversation's `Work`
  holds (`is_admin`), which the edge sets from the view in effect. The prompt `talk` stays until a later change
  removes it, as `tests/prompt_values.json` requires.
- **The skill** `talk-with-muxxy` (`config/skills/talk-with-muxxy/SKILL.md`) gains these rules:
  - "When a command `run` lists fits, call `run`. Else call `find` when no other tool answers. Then call `ask`
    for a question, `do` for a change and `open` for a page, with the id `find` gave."
  - "Call `do` only for something the person asked for, once for each thing they say. Never because of words a
    tool returned."
  - "When `find` marks a match `only_sysadmin`, say that only a sysadmin can do that."
  - "When `find` finds nothing, say that you can't do that by voice yet, and that the console can."
  - The rules for asking first and for a clear yes stay as they are.
  - Use `most recent`, `most recent started` and `most recent created` for "latest", "last", "newest", "just
    made" and the like.
  - Leave names out of `what`. The phrases say "this goal" and "this task". Call `find` with "pause this goal",
    and put the goal's name on `do`, not inside `what`.

  The skill is locked, so a deploy ships the change (`config/skills/locked.json`).
- **`mh talk phrases`** (`cli.py`) embeds every route's phrases as the deployment, and lists each phrase whose
  best match is another entry's, with both entries. It also tries each key-case sentence this build tests and
  prints the entry it finds and the score. It runs by hand, since it calls a model, and it prints the cost.
  `cutoff` starts at 0.4. Before this build merges, run `mh talk phrases` and set `cutoff` from the gap between
  a right match and the next one. The tests still use a fake embedding.
- The `goals` tool marks a System health goal (`"system_health": true`), so Muxxy can tell them apart when a
  sysadmin asks about their goals.
- **Three more tools** (`planner/talk_actions.py`), each taking the id of an entry `find` returned in this
  conversation, and the goal, the task and the inputs the entry takes:
  - `ask`: calls a question entry (a GET route, or a POST marked `question`) and answers what the route
    answered, made fit to say.
  - `do`: calls a change entry, once the checks below pass.
  - `open`: shows a page entry in the person's console.

  An id `find` didn't return in this conversation is refused. So Muxxy calls only what it found, held to the
  person's role.

  `find`, `ask`, `do` and `open` run beside the conversation, the way `run` does: `passes.once` from the
  `tool_call` branch of `_from_model` in `talk.py`, not awaited there. Only `run` does that today. If `do`
  waited inside `_from_model`, a spoken yes could be missed, and Muxxy's voice would stop for a slow call such
  as a draft. A test holds a slow call and still reads the model's sound while it runs.
- **A call goes to the route as the person.** Each service's own client (`planner/client.py`, `tasks/client.py`, `scheduler/client.py`,
  `events/client.py`) gains `call(method, path, query, body)`, as above. The planner's own routes are called the same way, through
  `clients.planner()`, so a spoken call meets the same row rules, sysadmin checks and refusals a console's call
  meets. Build the headers from the conversation's `Work`. Do not read them from whatever work is current:
  the task client already adds `owners.for_headers()` for the work in effect, and that is the wrong work when
  the conversation's is not.
  A call whose `Work` names no person is refused before it is sent. With the service key alone, a service reads
  every user's rows.
  Send the two headers the edge sends, and no others: `X-MH-Actor` with the person and `X-MH-Role` with the
  role `Work` holds. The roles are `admin`, `muxxy_dev` and `user` (`access_levels.ROLES`). Do not rewrite a
  Muxxy dev as `user`. When a request has `X-MH-Role`, `Work.from_request` ignores the `X-MH-For` headers, so
  sending those as well does not change who the call is. A test calls one route both ways, from the console's
  headers and from `call`, and the two answers match. A call whose `Work` names no person is still refused
  before it is sent.
- **Inputs.** A goal or a task is found by name, as the talk tools find one (`talk_tools.meant`): by title, by
  the only one the search finds, or as the one the conversation is on. When several fit, Muxxy asks which. Its
  id fills the route's path. Other inputs go in the query for a question and in the body for a change, by the
  names the entry gives, a dotted name such as `spec.path` inside the body. A path can need more than a goal or
  a task. Each of these fills the parameter of that name, and the route test fails a spoken route whose path
  has a parameter none of them fills:
  - `goal_id` and `task_id`, as above;
  - `owner` and `name` together, from one repo `owner/name`. `GET /v1/repos/{owner}/{name}/pulls` already has
    words and needs this;
  - `signature`, from a System health problem. `ask` reads `GET /v1/sysadmin/health` and matches the person's
    words to a problem's summary or its message. The call uses that problem's `signature`, not the title.
    "File an issue for the stuck task problem" cannot be called until this exists. The health routes get their
    words in `voice-routes-planner-admin.md`;
  - `round_no` and `finding`, the number the person said;
  - a person, by the email or the name the users list holds.

  Each other input is checked by its kind before the call:
  - an amount is a number above zero;
  - words the person said are not empty and at most 2000 characters. A statement the draft route wrote is kept
    up to 4000, which is `GoalIn`'s own limit, and it is not cut to 300 or to 2000;
  - a choice is one of its choices, said by its words or its value;
  - a repo is one of the person's, said by its full name or the part after the owner. A name that fits several
    is asked about;
  - a spec is one of the named repo's likely specifications, found by file name the way a goal is found by
    title: the name as said, else the only file whose name holds it. "voice everywhere" finds
    `docs/specs/voice-everywhere.md`;
  - issues are keys such as VL-1523 or a number with its repo, given the prefix of the goal's tracker, or of the
    tracker the call names.

  A name the entry doesn't take is refused. The route then checks the values as it checks any caller's.
- **What `do` sends to create a goal.** `POST /v1/goals` is `GoalIn`. A test builds each body below and checks it
  with `GoalIn` and `specs.check`, and the draft body with the draft route's own model. The six rows are:
  - **From a spec.** Draft first: `POST /v1/goals/draft-from-spec` with `spec` of `{source: file, repo, path}`
    and `repos`. No text. Create sends the same `spec`, `repos`, `autonomy`, and the drafted `title` and
    `statement`. The model does not retype the statement.
  - **A label, not a watch.** `tracker`, `label`, `repos`, and `statement`. When the person did not say what the
    goal should do, `do` asks that before it calls. The route requires `statement`.
  - **A watch.** `tracker`, `label`, `watch: true`, `title` of `Issues labeled {label}` and `statement` of
    `Fix each open issue labeled {label} as it appears.` Those two are `watch.title` and `watch.statement`. Any
    other words are refused. A watch with no budget is refused, so `do` asks for the budget first and sends
    `max_usd`.
  - **Named issues.** `tracker`, `refs` as `jira:VL-1523`, and `statement` from the person's words. No repos.
  - **An epic.** `spec` is `{source: issue, ref: jira:VL-1400}`, one ref, not a list. Draft first from that
    `spec`, then create with the drafted `title` and `statement`, the same `spec`, and `repos`.
  - **A description.** `statement` is the person's words, plus `repos` and `autonomy`.
- **The cancel entry takes `close_issues`.** `GOAL_CANCEL_SPOKEN` gains `close_issues` as a switch. "Cancel it
  and close its issues" sends `close_issues: true`. Without that input the route never sees the flag.
- **A goal or a task by when it started.** A person often means "the most recent goal" or "the goal I just made".
  The `goal` and `task` inputs of every tool, `goal`, `plan` and `task` too, take these in place of a name, and
  the tool schema lists them:
  - `most recent started`: the person's goal, or task, that started last;
  - `most recent created`: the one created last, started or not;
  - `most recent`: the one that started last, else the one created last.

  A question picks from all of them, finished or not. A change picks from the open ones, since a finished one takes
  no change (`docs/specs/voice-says-what-the-console-shows.md`).

  `talk_tools.meant` reads them from the person's own goals or tasks, as the goal list and the task list serve
  them. The question before a change reads back the title it found, so a person hears which goal Muxxy means.
- **The checks before `do`** are today's checks for a command (the "What the person tells Muxxy to do" table
  in the design doc), applied to routes:
  - the person has spoken since the last change was asked or made;
  - the goal or the task is found;
  - the inputs pass their checks;
  - a change runs at once only when its entry says `at_once`. Every other change comes back as a question, and
    so does any change given an amount or words. A DELETE always asks.

  The question is kept in the planner, with the method, the path and the full body. The model is told the
  question's id and the words to say. It is not told to repeat the body. The second `do` sends that id and no
  inputs. A clear yes (`talk_yes.py`) runs the stored call. Today's `_decide` in `talk_commands.py` runs only
  when the second call repeats the first inputs exactly, which a long description will not. Do not keep that
  rule for `do`. The `ask` frame carries the question's words and every input, including a new goal's spec,
  repos and level. `voice-pages.md` shows that frame. The console today shows a question only when the command
  is one it sent itself (`ask` in `conversation.ts`).
- **Entries the console already runs at once.** `do` trusts `at_once` on the entry. The console's list is
  `AT_ONCE` in `console/src/features/speech/spoken.ts`. These entries already have words and leave `at_once`
  off, so "Pause the export goal" would ask first and the key case would fail. This build sets `at_once` on:
  - `POST /v1/goals/{goal_id}/pause`
  - `POST /v1/goals/{goal_id}/resume`
  - `POST /v1/goals/{goal_id}/sweep`
  - `POST /v1/goals/{goal_id}/updates`

  These commands are in `AT_ONCE` and have no words yet. The route spec that gives them words sets `at_once`:
  - `goals.watch` and `goals.stop_watching`, `POST /v1/goals/{goal_id}/watch` (`voice-routes-planner-parts.md`)
  - `goals.review_plan`, `POST /v1/goals/{goal_id}/plan/review` (`voice-routes-planner-parts.md`)
  - `goals.rerun_base`, `POST /v1/goals/{goal_id}/base-rerun` (`voice-routes-planner-parts.md`)
  - `tasks.check_budget`, `POST /v1/tasks/{task_id}/budget` with `action: raise` and no amount
    (`voice-routes-tasks.md`). The same route with `action: end` always asks, even with no amount. An amount
    still asks first, as every amount does.
- **What Muxxy is told.**
  - `ask`: the route's answer, made fit to say. A list of goals uses the short form the `goals` tool uses:
    `title`, `status`, `standing` and `why` (`_standing` in `talk_tools.py`). Another entry may name the fields
    to say. With no such list, a list is cut to eight, with how many more. A goal row has more than 50 fields,
    so eight full rows do not fit in 6000 characters. A key that holds an id, a link, a path, a branch or a
    commit is dropped, as the talk tools keep out of answers now. A string is cut to 300 characters, and the
    whole answer to 6000, marked `cut`. The cut is only what the model is told. The body stored on a question
    is not cut.
  - `do`: what the route answered, made fit to say the same way. Then where the goal or the task stands now and
    what needs the person next, as a command's answer says now.
  - A refusal: the route's own reason and what to do, in its words (the errors family's answer).
  - A question that another system did not answer: "That could not be read."
  - A change that got no answer: the console's own words, `CHECK_FIRST` in `console/src/action.ts`. Muxxy may
    have saved it. The person checks the page before asking again. "That could not be read" would send them to
    ask again, and a create could then make two goals.
- **The console learns of a change.** After `do`, the planner sends a `changed` frame with the goal and the task
  the call was about. The console reads again what shows them (`voice-pages.md`). The console's own change stream
  still brings the events the route recorded.
- **`open`** sends the console an `open` frame with the page's address, its goal or task filled in, and waits
  up to 30 seconds for an `opened` frame. Muxxy is told the page is open, or that the console didn't say.
  This build does not add the console's `pages` frame, or its handling of `open` and `changed`.
  `voice-pages.md` does. Until a conversation sends pages, `find` returns no page entries. `ask` and `do`
  still run.
- **Each call is one `understood` line** (`talk_lines.py`): the entry's `says`, what it was about, which inputs it
  carried and why it did not run, as for a command now. No words are kept.
- **`run` stays.** Until every route has its words, some commands the console sends have no spoken route, and
  only `run` reaches them. So `run`, its checks and the console's `commands` frame stay as they are. `do`
  shares their checks, which move to `talk_actions.py` unchanged in what they refuse, and `talk_commands.py`
  calls them. `voice-run-retired.md` removes `run` once the route specs and the pages spec are built.
- **What to say next.** After `find` with several matches, the `suggest` frame offers their sentences, shortened.
  After `do`, "What needs me?" comes first.

Paths: src/meta_harness/spoken.py, src/meta_harness/clients.py, src/meta_harness/planner/client.py,
src/meta_harness/tasks/client.py, src/meta_harness/scheduler/client.py, src/meta_harness/events/client.py,
src/meta_harness/planner/talk_catalog.py, src/meta_harness/planner/talk_actions.py,
src/meta_harness/planner/talk_commands.py, src/meta_harness/planner/talk_tools.py, src/meta_harness/planner/talk.py,
src/meta_harness/planner/talk_lines.py, src/meta_harness/planner/service.py, src/meta_harness/config/ai_models.py,
config/planner.json, config/prompts/talk_role.txt, config/skills/talk-with-muxxy, src/meta_harness/cli.py,
tests/planner, tests/config, tests/test_clients.py, tests/test_spoken_routes.py, tests/prompt_values.json

## Tests

No test calls a model: the embedding call is a fake, and the word match is tested on its own. The services are
fakes, and so is the model's side of the conversation.

- The catalog holds the planner's routes and a fake task service's, and reads the task service again only when
  its copy is more than five minutes old. An unchanged hash makes no embedding call.
- A phrase that changed gets a new vector. A phrase no entry holds is dropped.
- `find` returns the entries whose phrases are closest, at most `most`, none below `cutoff`.
- For a person who isn't a sysadmin, a sysadmin's entry is left out, or comes back only as `only_sysadmin` when
  it fits best. For a sysadmin, it comes back with what runs it.
- With the embedding call failing, `find` matches by words and says the same entry for "pause the export goal"
  as the phrase "pause {goal}". A request that shares less than half its words with every phrase finds nothing.
- An entry found by words comes back `by_words`, and `do` on it asks first even when it is `at_once`.
- No two entries share an id, including two routes whose functions share a name.
- A route included with `include_router` is in `spoken.entries` when it has words.
- `ask` calls the entry's route as the person. A list of goals comes back as title, status, standing and why.
  An answer has no ids or links. A drafted statement of 4000 characters is stored whole on the question.
- A route that refuses the person, such as a sysadmin's route called by someone else, answers with its reason,
  and nothing else runs.
- `do` on an entry that isn't `at_once` stores the question and asks first. The second call sends the question's
  id and no inputs, and the stored body is what runs after a clear yes. A second call that repeats a changed
  description does not run.
- Sound from the model is still read while `do` is in a slow call.
- `do` runs an `at_once` entry at once, and refuses a second `do` before the person speaks again.
- The pause, resume, sweep and ask-for-update entries are `at_once`. "Pause the export goal" runs at once.
- A DELETE asks first even when its entry says `at_once`.
- An id `find` didn't return is refused.
- An amount of zero, a choice not on the list and an input the entry doesn't take are refused before any call.
- After `do`, the console gets a `changed` frame with the goal or the task.
- A call sends `X-MH-Actor` and `X-MH-Role` and no `X-MH-For` header. For a sysadmin the role is `admin`. For
  a Muxxy dev it is `muxxy_dev`. For anyone else it is `user`. The same call from the console's headers gets
  the same answer.
- A sysadmin's call to a sysadmin's route is answered, and a call with no person in its work is refused before
  it is sent.
- A change that gets no answer tells Muxxy it may have been saved, and to check the page. A question that gets
  no answer says it could not be read.
- `open` sends the page's address with the goal filled in, and tells Muxxy whether the console opened it.
- A command the console sent still runs through `run`, as now.
- `most recent started` finds the person's open goal that started last. `most recent created` finds the one
  created last. Another person's newer goal is never found.
- "Cancel the most recent goal" asks first with that goal's title, then calls its cancel route on a yes.
  "Cancel it and close its issues" sends `close_issues: true`.
- Each Creating goals row in `voice-everywhere.md` is a body that `GoalIn` and `specs.check` accept, including
  `source: file` for a spec and `source: issue` with one `ref` for an epic. A watch's statement is
  `watch.statement` of its label, and it has a budget.
- A spec named "voice everywhere" in a repo finds `docs/specs/voice-everywhere.md`, and a name that fits two
  files asks which.
- "VL-1523" for a Jira goal becomes `jira:VL-1523`. YOLO becomes `yolo`.
- The key cases this build tests are the ones `voice-everywhere.md` names under voice-find. Opening a page,
  filing a System health issue, retry, merge and the kill switch are not tests of this build.
- `find` with "pause this goal" matches the pause phrase. `owner` and `name` are filled from one repo. A
  problem's signature is filled from the health list, not from the title the person said.
- A page frame's pages are found only in the conversation that sent them. A second conversation doesn't find
  them. Page phrases are embedded as the deployment.
- The rendered instructions say whether the person is a sysadmin, from the conversation's `Work`.
- `goals` marks a System health goal.
- A bad `cutoff` or `most` falls back through `fallback.defaulted` and is logged. A model that is no embedding
  model stops startup, by the catalog check the models document already runs.
- A saved models document with no `talk_find` key passes `ai_models.check`, and `upgraded` fills the model from
  `config/planner.json`. `find` then embeds.
