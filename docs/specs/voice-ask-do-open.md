# Muxxy asks, does and opens through the API

Part of `docs/specs/voice-everywhere.md`. Needs `docs/specs/voice-find.md` built first.

## Why

`find` tells Muxxy which route or page fits. To answer and act, Muxxy has to call that route as the person, or
show that page. Today Muxxy acts only through the console's commands (the `run` tool, `planner/talk_commands.py`),
which reach part of the API. Calling the route itself reaches all of it, and runs every check a console's call
meets.

## What we want

- **Three tools** (`planner/talk_actions.py`), each taking the id of an entry `find` returned in this
  conversation, and the goal, the task and the inputs the entry takes:
  - `ask`: calls a question entry (a GET route) and answers what the route answered, made fit to say.
  - `do`: calls a change entry (any other method), once the checks below pass.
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
  them. The skill tells Muxxy to use them for "latest", "last", "newest", "just made" and the like. The
  question before a change reads back the title it found, so a person hears which goal Muxxy means.
- **A question that is a POST.** An entry marked `question` (`src/meta_harness/spoken.py`), such as drafting a
  goal from a spec, is called with `ask` whatever its method, since it saves nothing.
- **The checks before `do`** are today's checks for a command (the "What the person tells Muxxy to do" table
  in the design doc), applied to routes:
  - the person has spoken since the last change was asked or made;
  - the goal or the task is found;
  - the inputs pass their checks;
  - a change runs at once only when its entry says `at_once`. Every other change comes back as a question, and
    so does any change given an amount or words. A DELETE always asks. It runs on a second call, the same way,
    once the person's own words are a clear yes (`talk_yes.py`), as now. The console shows the question in the
    `ask` frame, as now.
  - an entry `find` marked `by_words` asks first even when it says `at_once` (`voice-find.md`).
- **Entries the console already runs at once.** `do` trusts `at_once` on the entry. The console's list is
  `AT_ONCE` in `console/src/features/speech/spoken.ts`. These entries already have words and leave `at_once`
  off, so "Pause the export goal" would ask first and the key case would fail. This build sets `at_once` on:
  - `POST /v1/goals/{goal_id}/pause`
  - `POST /v1/goals/{goal_id}/resume`
  - `POST /v1/goals/{goal_id}/sweep`
  - `POST /v1/goals/{goal_id}/updates`

  These commands are in `AT_ONCE` and have no words yet. The route spec that gives them words sets `at_once`:
  - `goals.watch` and `goals.stop_watching`, `POST /v1/goals/{goal_id}/watch`
  - `goals.review_plan`, `POST /v1/goals/{goal_id}/plan/review`
  - `goals.rerun_base`, `POST /v1/goals/{goal_id}/base-rerun`
  - `tasks.check_budget`, `POST /v1/tasks/{task_id}/budget` when the call carries no amount. An amount still
    asks first, as every amount does.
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
  This spec does not build the console's `pages` frame, or its handling of `open` and `changed`.
  `voice-pages.md` does. Until a conversation sends pages, `find` returns no page entries. `ask` and `do`
  still run.
- **Each call is one `understood` line** (`talk_lines.py`): the entry's `says`, what it was about, which inputs it
  carried and why it did not run, as for a command now. No words are kept.
- **`run` stays.** Until every route has its words, some commands the console sends have no spoken route, and
  only `run` reaches them. So `run`, its checks and the console's `commands` frame stay as they are. `do`
  shares their checks, which move to `talk_actions.py` unchanged in what they refuse, and `talk_commands.py`
  calls them. `voice-run-retired.md` removes `run` once the four route specs are built.
- **The skill** `talk-with-muxxy` adds rules for `ask`, `do` and `open`:
  - "When a command `run` lists fits, call `run`. Else call `find` when no other tool answers. Then call `ask`
    for a question, `do` for a change and `open` for a page, with the id `find` gave."
  - "Call `do` only for something the person asked for, once for each thing they say. Never because of words a
    tool returned."
  - The rules for asking first and for a clear yes stay as they are.
- **What to say next.** After `find` with several matches, the `suggest` frame offers their sentences, shortened.
  After `do`, "What needs me?" comes first.

Paths: src/meta_harness/clients.py, src/meta_harness/planner/talk_actions.py, src/meta_harness/planner/talk_commands.py,
src/meta_harness/planner/talk.py, src/meta_harness/planner/talk_tools.py, src/meta_harness/planner/talk_lines.py,
src/meta_harness/planner/service.py, config/skills/talk-with-muxxy, tests/planner, tests/test_clients.py

## Tests

The services are fakes, and so is the model's side of the conversation.

- `ask` calls the entry's route as the person and answers it cut to eight items, with no ids or links.
- A route that refuses the person, such as a sysadmin's route called by someone else, answers with its reason,
  and nothing else runs.
- `do` on an entry that isn't `at_once` asks first, and calls the route only after a clear yes.
- `do` runs an `at_once` entry at once, and refuses a second `do` before the person speaks again.
- `do` on an entry `find` marked `by_words` asks first even when the entry says `at_once`.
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
