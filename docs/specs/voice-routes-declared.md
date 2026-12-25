# Every route says what it does

Part of `docs/specs/voice-everywhere.md`. Needs nothing first.

## Why

Talk with Muxxy can reach only what the console's command list holds. To reach everything the API can do,
each route a person can call has to say what it does, in words Muxxy can match a person's request against. The
words belong beside the route, so a change to the route changes them, and CI has to catch a route with none.

## What we want

- **`src/meta_harness/spoken.py`** holds how a route says what it does:
  - `Spoken(says, phrases, takes={}, at_once=False, admin=False, question=False)`.
    - `says`: one sentence, what the route does or answers, such as "Pauses the goal, so it starts no new task
      until you resume it."
    - `phrases`: three to six things a person would say for it, such as "pause {goal}", "hold off on {goal}",
      "stop starting tasks on {goal}".
    - `takes`: what a person can give it by voice, by the name the route reads it by. A name may point inside
      the body, such as `spec.path` or `watch`. Each is an `Input` of a kind:
      - `goal`, `task`: found by name, or by when it started or was created (`voice-ask-do-open.md`).
      - `amount`: dollars above zero.
      - `number`.
      - `words`.
      - `choice`: its choices, each with the words people use for it and the value the route takes, such as
        Chill for `ask`, Standard for `standard`, Assertive for `full` and YOLO for `yolo`. The words are the
        console's labels.
      - `switch`: on or off, such as watching a label.
      - `repo` and `repos`: one or several of the person's repos, said by name or by the part after the owner.
      - `spec`: a file in the repo the same call names, found by name among the repo's likely specifications
        (`GET /v1/repos/{owner}/{name}/spec-files`).
      - `issues`: one or more issue keys or numbers, as the person says them, such as VL-1523 or "issue 12 in
        the web app". The planner adds the tracker's prefix, such as `jira:VL-1523`.

      A route's path parameters for a goal or a task are inputs of those kinds. Any other input the route
      needs, which a person can't say, means the route can't be spoken. It is `Unspoken` and says why.
    - `at_once`: a change that runs as soon as it is said, with no question first. Only a change that loses
      nothing and that another change puts back, such as pausing a goal, may set it. It takes over the list
      the console keeps now (`AT_ONCE` in `console/src/features/speech/spoken.ts`).
    - `question`: a route that saves nothing though its method isn't GET, such as drafting a goal from a spec.
      Muxxy calls it to answer, never as a change.
    - `admin`: only a sysadmin may call it, when the route checks that inside its own code. A route whose row in
      `access_levels.py` makes it a sysadmin's is one anyway, and needs no flag. A path under `/v1/sysadmin` is
      not enough, since some of them answer other users with their own row.
  - `Unspoken(why)`: a route a person can call but shouldn't use by voice, such as signing in, the talk
    socket itself, or a file upload. `why` is one sentence for a reader of the code.
  - `route(entry)`: what a route passes as `openapi_extra`, so the entry is part of the route's declaration:
    `@app.post("/v1/goals/{goal_id}/pause", openapi_extra=spoken.route(PAUSE))`. The entry may be a constant
    beside the route, so a long one doesn't crowd the decorator.
  - `entries(app)`: the spoken entries of an app's routes, each with its id, method, path, `says`, phrases,
    inputs, whether it changes anything (any method but GET) and whether only a sysadmin may call it, from its row
    in `access_levels.py` or its `admin` flag. The id is
    the service and the route's function name, such as `planner.pause`.
- **A route a person can call** is any route that doesn't have the `service_only` or `service` dependency. This
  rule is deliberately wide. A route that only services call but lacks that dependency, such as `GET /v1/payer`
  or `POST /v1/slots`, is `Unspoken` and says so.
- **`GET /v1/spoken`** on the planner, the task service, the scheduler and the event service answers
  `{hash, entries}`. `entries` holds that service's spoken entries; an `Unspoken` route and a route with no
  words yet are left out. `hash` is a hash of the entries, so a reader can tell when they changed. Any caller
  may read it: it says what routes exist and what they do, which the console already shows.
- **The test.** `tests/test_spoken_routes.py` builds each service's app as its tests do, and fails:
  - a route a person can call with neither `Spoken` nor `Unspoken`, unless it is on its service's list of
    routes still to describe;
  - an entry with fewer than three phrases or more than six, an empty `says`, or a phrase longer than 80
    characters;
  - a phrase that names an id, a path with a slash, a link starting `http` or a branch name, by patterns
    that `spoken.py` holds;
  - a phrase two entries share, across every service;
  - an input named for a path parameter the route doesn't have, or a path parameter for a goal or a task that no
    input names. One `repo` input covers both `{owner}` and `{name}`.
- **The lists of routes still to describe.** This spec adds, for each group of route files, a list of the routes
  that have no words yet, one line each as `METHOD path`. Each list sits in `tests/spoken_waiting/`:
  - `planner_service.txt`: the routes in `planner/service.py`, and the routes of every other planner module that
    `planner/service.py` registers and that neither `voice-routes-planner-parts.md` nor
    `voice-routes-planner-admin.md` names. These are `check_limits.py`, `self_healing.py`, `stuck_follow_ups.py`,
    `goal_types.py`, `document_flow.py`, `goal_edits.py`, `goal_save.py`, `person_hold_api.py`,
    `pull_request_goal.py`, `trust_api.py`, `cancel_tasks_api.py`, `notices.py`, `start_items.py` and
    `costs/by_hand.py`. `voice-routes-planner.md` empties this list.
  - `planner_parts.txt`: the routes in the planner modules `voice-routes-planner-parts.md` names.
  - `planner_admin.txt`: the routes in the modules `voice-routes-planner-admin.md` names.
  - `tasks_and_others.txt`: the routes of the task service, the scheduler, the event service and the edge.

  A list only shrinks. The test fails a route on a list that now has words, so the line comes off in the same
  change. A list with no lines left is deleted, and a missing list counts as empty. Each of the four specs that
  fill in routes empties one list, so they never edit the same file.
- **The fixed-string scan** (`tests/outbound/test_fixed_strings.py`) reads each entry's `says` and leaves its
  phrases out: they are a person's own words, not Muxxy's.
- This spec writes the words for no route. It gives `Unspoken` reasons to `GET /v1/spoken` and to the talk
  routes (`planner/talk_api.py`), since a conversation can't be held by voice from inside one.

Paths: src/meta_harness/spoken.py, src/meta_harness/planner/service.py, src/meta_harness/planner/talk_api.py,
src/meta_harness/tasks/service.py, src/meta_harness/scheduler/service.py, src/meta_harness/events/service.py,
tests/test_spoken_routes.py, tests/spoken_waiting, tests/outbound/test_fixed_strings.py

## Tests

- A route with `Spoken` is in its service's `GET /v1/spoken`, with its id, method, path, phrases and inputs.
- An `Unspoken` route and a route on a waiting list are not.
- A route that `access_levels.py` makes a sysadmin's, or with the `admin` flag, is marked as a sysadmin's in its entry.
- The hash changes when an entry's words change, and stays the same when nothing changed.
- The route test fails a new route with no words, a route on a list that now has words, a phrase two entries
  share, and an entry with two phrases.
- A route with `service_only` needs no words.
