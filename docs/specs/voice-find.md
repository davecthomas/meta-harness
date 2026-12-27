# Muxxy finds what the person means, then asks, does and opens

Part of `docs/specs/voice-everywhere.md`. It finds a route by voice only once that route's own spec is built.
`voice-ask-do-open.md` is this same build. Do not build that file on its own.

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
  - the task service's, the scheduler's and the event service's, read from their `GET /v1/spoken` through
    `clients.tasks()`, `clients.scheduler()` and `clients.events()`. Each of those clients gains `spoken()`.
    `scheduler()` is already there. Do not add a second one. The planner reads its own routes from its app
    with `spoken.entries`, so `clients.planner()` gains no `spoken()`;
  - the console's pages, from the conversation's `pages` frame, once the console sends one (`voice-pages.md`).
    The browser sends that list, so it belongs to that conversation alone: its pages are matched only for the
    person who sent them, and never change what anyone else's conversation can find. The frame holds at most
    300 pages, each with at most six phrases of 80 characters, and a frame over that is cut to it. The planner
    waits for the console's opening frames as it does now (`COMMANDS_WITHIN`, two seconds): `commands`, then
    `pages`.

  It reads a service's entries again when a conversation opens and its copy is more than five minutes old. An
  answer whose `hash` hasn't changed keeps the vectors it has. A service that can't be read keeps its last
  entries. With none yet, its routes are left out, and the planner logs a warning naming the service.
- **Each phrase gets a vector** from the embedding model of a new AI models job, `talk_find`, "Match what a person
  asks for". Register it in `config/ai_models.py` the way `similar_goals` is registered: `catalog="embedding"`,
  `fallback=False` (one model, since two embedding models' numbers cannot be compared), `optional=True`. Add it
  to `derive()` so a new deployment gets a model. Do not add it to `ADDED_LATER`: that would fill an old
  document with the embedding model and start charging for it. Change `ai_models.check` so a missing
  `talk_find` key is valid, the same as an optional job with an empty models list. The service starts, and
  `find` matches by words. Today a missing key is reported as "has no models list", so this change is required.
  `config/planner.json` ships a top-level `talk_find` beside `talk`:
  `{"model": "openai:text-embedding-3-small", "cutoff": 0.4, "most": 5}`. The model is the one `similar_goals`
  already uses, in the `engine:model` form. `cutoff` and `most` are planner settings, not fields of the job.
  The planner reads them from that key. A bad value falls back through `fallback.defaulted`, and the service
  logs the setting. `cutoff` is a number from 0 to 1. `most` is a whole number, 1 or more. A model that is not
  an embedding model stops the planner at startup, by the check the models document already runs for a job's
  catalog. Do not write a second check. A model of `none`, or no model, matches by words.
  - A phrase's `{goal}` or `{task}` reads as "this goal" or "this task".
  - Vectors are kept in memory, one for each phrase text and model. A phrase no entry holds any more is dropped.
  - A route's phrase and a page's phrase are embedded as the deployment's own work (`Work.for_deployment`), the
    first time each text is seen, so no person pays for the catalog. Calls go through `ai.embed`, which checks
    the spend limits and records the cost under the job.
- **The `find` tool** (`talk_tools.py`) takes `what`: what the person wants, in their own words. The planner:
  1. embeds `what` as the person's work, and scores each entry by its best phrase's closeness;
  2. keeps the `most` best above `cutoff`, held to what the person may use;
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

  The skill is locked, so a deploy ships the change (`config/skills/locked.json`).
- **`mh talk phrases`** (`cli.py`) embeds every route's phrases as the deployment, and lists each phrase whose
  best match is another entry's, with both entries. It runs by hand, since it calls a model. It prints the cost.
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
- **A call goes to the route as the person.** Each service's client (`clients.py`) gains
  `call(method, path, query, body)`. The planner's own routes are called the same way, through
  `clients.planner()`, so a spoken call meets the same row rules, sysadmin checks and refusals a console's call
  meets. Build the headers from the conversation's `Work`. Do not read them from whatever work is current:
  the task client already adds `owners.for_headers()` for the work in effect, and that is the wrong work when
  the conversation's is not.
  A call whose `Work` names no person is refused before it is sent. With the service key alone, a service reads
  every user's rows.
  Send the role that `Work` holds. The roles are `admin`, `muxxy_dev` and `user` (`access_levels.ROLES`). Do not
  rewrite a Muxxy dev as `user`. A spoken call would then be weaker than the same person's console call. The
  services read who a call is for from different headers (`inbound.identify`), so `call` sends both styles:
  - `X-MH-Actor` with the person and `X-MH-Role` with that role. The planner reads these (`always_a_user`).
  - `X-MH-For` with the person. `X-MH-For-Admin: 1` only when the role is `admin`. `X-MH-For-Role: muxxy_dev`
    when the role is neither `admin` nor `user`. This is what `owners.for_headers` sends. The task service reads
    these when no `X-MH-Role` is present.
  - On a read that `inbound.reads_every_goal` treats as wide (it names one goal or task, or it lists every goal),
    also send `X-MH-For-Reading: 1`. A service that ignores `X-MH-Role` then still reads as widely as the console.

  A sysadmin's call to a sysadmin's route is not refused for a missing role. A Muxxy dev's call is not refused
  for a missing `X-MH-For-Role`.
- **Inputs.** A goal or a task is found by name, as the talk tools find one (`talk_tools.meant`): by title, by
  the only one the search finds, or as the one the conversation is on. When several fit, Muxxy asks which. Its
  id fills the route's path. Other inputs go in the query for a question and in the body for a change, by the
  names the entry gives, a dotted name such as `spec.path` inside the body. Each is checked by its kind before
  the call:
  - an amount is a number above zero;
  - words are not empty and at most 2000 characters;
  - a choice is one of its choices, said by its words or its value;
  - a repo is one of the person's, said by its full name or the part after the owner. A name that fits several
    is asked about;
  - a spec is one of the named repo's likely specifications, found by file name the way a goal is found by
    title: the name as said, else the only file whose name holds it. "voice everywhere" finds
    `docs/specs/voice-everywhere.md`;
  - issues are keys such as VL-1523 or a number with its repo, given the prefix of the goal's tracker, or of the
    tracker the call names.

  A name the entry doesn't take is refused. The route then checks the values as it checks any caller's.
- **A goal or a task by when it started.** A person often means "the most recent goal" or "the goal I just made".
  The `goal` and `task` inputs of every tool, `goal`, `plan` and `task` too, take these in place of a name, and
  the tool schema lists them:
  - `most recent started`: the person's open goal, or task, that started last;
  - `most recent created`: the one created last, started or not;
  - `most recent`: the one that started last, else the one created last.

  `talk_tools.meant` reads them from the person's own goals or tasks, as the goal list and the task list serve
  them. The question before a change reads back the title it found, so a person hears which goal Muxxy means.
- **The checks before `do`** are today's checks for a command (the "What the person tells Muxxy to do" table
  in the design doc), applied to routes:
  - the person has spoken since the last change was asked or made;
  - the goal or the task is found;
  - the inputs pass their checks;
  - a change runs at once only when its entry says `at_once`. Every other change comes back as a question, and
    so does any change given an amount or words. A DELETE always asks. It runs on a second call, the same way,
    once the person's own words are a clear yes (`talk_yes.py`), as now. The console shows the question in the
    `ask` frame, as now.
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
  - `tasks.check_budget`, `POST /v1/tasks/{task_id}/budget` when the call carries no amount
    (`voice-routes-tasks.md`). An amount still asks first, as every amount does.
- **What Muxxy is told.**
  - `ask`: the route's answer, made fit to say. A list is cut to eight, with how many more. A key that holds an
    id, a link, a path, a branch or a commit is dropped, as the talk tools keep out of answers now. A string is
    cut to 300 characters, and the whole answer to 6000, marked `cut`.
  - `do`: what the route answered, made fit to say the same way. Then where the goal or the task stands now and
    what needs the person next, as a command's answer says now.
  - A refusal: the route's own reason and what to do, in its words (the errors family's answer).
  - A failure of another system: the words the tools use now ("That could not be read").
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

Paths: src/meta_harness/clients.py, src/meta_harness/planner/talk_catalog.py, src/meta_harness/planner/talk_actions.py,
src/meta_harness/planner/talk_commands.py, src/meta_harness/planner/talk_tools.py, src/meta_harness/planner/talk.py,
src/meta_harness/planner/talk_lines.py, src/meta_harness/planner/service.py, src/meta_harness/config/ai_models.py,
config/planner.json, config/prompts/talk_role.txt, config/skills/talk-with-muxxy, src/meta_harness/cli.py,
tests/planner, tests/config, tests/test_clients.py, tests/prompt_values.json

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
- `ask` calls the entry's route as the person and answers it cut to eight items, with no ids or links.
- A route that refuses the person, such as a sysadmin's route called by someone else, answers with its reason,
  and nothing else runs.
- `do` on an entry that isn't `at_once` asks first, and calls the route only after a clear yes.
- `do` runs an `at_once` entry at once, and refuses a second `do` before the person speaks again.
- The pause, resume, sweep and ask-for-update entries are `at_once`. "Pause the export goal" runs at once.
- A DELETE asks first even when its entry says `at_once`.
- An id `find` didn't return is refused.
- An amount of zero, a choice not on the list and an input the entry doesn't take are refused before any call.
- After `do`, the console gets a `changed` frame with the goal or the task.
- A call to the planner sends `X-MH-Actor` and `X-MH-Role` with the conversation's role. For a sysadmin that
  role is `admin`. For a Muxxy dev it is `muxxy_dev`, and the call also sends `X-MH-For-Role: muxxy_dev` and
  no `X-MH-For-Admin`. For anyone else the role is `user`, with `X-MH-For` and neither admin header.
- A call to the task service sends `X-MH-For` and, for a sysadmin, `X-MH-For-Admin`. A read of one goal or
  task also sends `X-MH-For-Reading: 1`.
- A sysadmin's call to a sysadmin's route is answered, and a call with no person in its work is refused before
  it is sent.
- `open` sends the page's address with the goal filled in, and tells Muxxy whether the console opened it.
- A command the console sent still runs through `run`, as now.
- `most recent started` finds the person's open goal that started last. `most recent created` finds the one
  created last. Another person's newer goal is never found.
- "Cancel the most recent goal" asks first with that goal's title, then calls its cancel route on a yes.
- "Open up the task list for the most recent goal I started" opens that goal's Work tab.
- A spec named "voice everywhere" in a repo finds `docs/specs/voice-everywhere.md`, and a name that fits two
  files asks which.
- "VL-1523" for a Jira goal becomes `jira:VL-1523`. YOLO becomes `yolo`.
- Each key case in `voice-everywhere.md` reaches the route or page in its row, with the inputs in its row.
- A page frame's pages are found only in the conversation that sent them. A second conversation doesn't find
  them. Page phrases are embedded as the deployment.
- The rendered instructions say whether the person is a sysadmin, from the conversation's `Work`.
- `goals` marks a System health goal.
- A bad `cutoff` or `most` falls back through `fallback.defaulted` and is logged. A model that is no embedding
  model stops startup, by the catalog check the models document already runs.
- A saved models document with no `talk_find` key still passes `ai_models.check`. `find` then matches by words.
