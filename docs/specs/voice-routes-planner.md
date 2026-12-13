# The planner's goal routes say what they do

Part of `docs/specs/voice-everywhere.md`. Needs `docs/specs/voice-routes-declared.md` built first.

## Why

`planner/service.py` holds the routes people use most: the goal list, one goal, creating, changing, pausing,
resuming, cancelling and reopening a goal, its issues, its tasks, search and the needs list. Each needs its words
before Muxxy can find it by voice.

## What we want

- **Every route in `planner/service.py` that a person can call** gets a `Spoken` entry (`spoken.py`), or an
  `Unspoken` one with why. The entries sit beside the routes, as constants where they are long.
- **`says` uses the console's words.** Where a button or a page already says what the route does, `says`
  matches it, so a person hears what they read. A command's sentence in the console (`says` on a command in
  `console/src/features/goals/goalCommands.ts`, `issueCommands.ts` and `planCommands.ts`) is the place to start.
- **The goal list** (`GET /v1/goals`) takes the inputs a person can say: its status filter as a `choice`, and a
  new filter, `system_health`. Today the System Health Goals page reads every goal and keeps those whose
  `audience` is `sysadmin` itself (`forSystemHealth` in `console/src/features/goals/GoalHistory.tsx`), which a
  spoken read can't do. With `system_health=true` the route answers only System health goals, and with `false`
  only the person's own. Without it, it answers both, as now. The row rules already hide System health goals
  from anyone but a sysadmin, so the filter widens nothing. The entry's phrases cover "how are my goals doing"
  and "how are the System health goals doing", so a sysadmin's question about them reaches it.
- **Inputs a person can't say.** A route that takes a list of issue refs, such as adding issues, takes them as
  `words`: the person says the issues ("add issue 12 and issue 14 from the web app"), and the route's own model
  checks them. Where the route can't take them that way, it is `Unspoken` with why, and the reason names the
  page that does it.
- **Creating a goal** (`POST /v1/goals`) is spoken with the inputs New goal asks for that a person can say: its
  description as `words`, its repos as `repo`, and how much Muxxy does without asking as a `choice`. Muxxy asks
  before it creates one, as for any change.
- This spec empties `tests/spoken_waiting/planner_service.txt` and deletes it.

Paths: src/meta_harness/planner/service.py, tests/spoken_waiting/planner_service.txt, tests/planner

## Tests

- Every route in `planner/service.py` a person can call is in `GET /v1/spoken` or is `Unspoken` (the route test
  of `voice-routes-declared.md` checks it once the list is gone).
- The goal list's entry takes its status and System health filter, and its phrases include one about System
  health goals.
- `GET /v1/goals?system_health=true` answers a sysadmin only System health goals, and answers anyone else none.
  `false` leaves them out. No filter answers as now.
- A route whose inputs a person can't say is `Unspoken`, and its reason names the page that does it.
