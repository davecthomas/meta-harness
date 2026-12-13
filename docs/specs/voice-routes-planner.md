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
- **The goal list** (`GET /v1/goals`) takes the inputs a person can say: its status filter as a `choice`, and a new
  filter, `system_health`. Today the System Health Goals page reads every goal and keeps those whose `audience` is
  `sysadmin` itself (`forSystemHealth` in `console/src/features/goals/GoalHistory.tsx`), which a spoken read can't
  do. With `system_health=true` the route answers only System health goals, and refuses anyone but a sysadmin with
  "Only a sysadmin can see System health goals." (`inbound.NotAllowed`). With `false` it answers only the person's
  own. Without it, it answers both, as now. The row rules already hide System health goals from anyone but a
  sysadmin, so the filter widens nothing. The entry's phrases cover "how are my goals doing" and "how are the System
  health goals doing", so a sysadmin's question about them reaches it.
- **Issues.** A route that takes issue refs, such as adding issues to a goal, takes them as `issues`: the person
  says "VL-1531" or "issue 12 in the web app", and the planner adds the tracker's prefix. The route's own model
  checks them. A route that can't take them that way is `Unspoken` with why, and the reason names the page that
  does it.
- **Creating a goal** (`POST /v1/goals`) is spoken with every input New goal asks for that a person can say:
  - `statement` and `title`: `words`.
  - `repos`: `repos`. None named means Muxxy picks them, as now.
  - `spec`: a file of the first repo named, as `spec`. See below.
  - `spec.ref`: a Jira epic, as `issues`.
  - `label`: `words`. `watch`: a `switch`.
  - `refs`: `issues`.
  - `tracker`: a `choice` of the trackers the configuration has.
  - `autonomy`: a `choice` worded Chill, Standard, Assertive and YOLO.
  - `max_usd`: `amount`.

  Muxxy asks before it creates one, as for any change. The question reads back the source, the repos and the
  level. The route's own checks still refuse what New goal refuses, such as a level the person may not pick.
- **A goal from a spec in a repo.** Today New goal makes three calls. It reads the file
  (`GET /v1/repos/{owner}/{name}/spec-files/text`), drafts a title and a statement
  (`POST /v1/goals/draft-from-spec`), and sends the text. A spoken call is one route, so `POST /v1/goals` does
  that itself:
  - `spec` gains `repo` and `path`. The planner reads the file from the repo's default branch with the person's
    access, as the spec-files route does, and keeps its name and text as the goal's spec.
  - `statement` may be left out when `spec` is given. The planner drafts the title and the statement from the
    spec, as the draft route does for New goal, as the person's work. A draft that fails refuses the create, with
    the draft route's reason.
  - New goal keeps sending the text and statement it shows the person, as now.
- **Tracker settings the person doesn't say**, such as a Jira project, take the defaults New goal fills for that
  tracker. If those defaults live only in the console, this spec moves them to the planner, so New goal and the
  route use the same ones.
- This spec empties `tests/spoken_waiting/planner_service.txt` and deletes it.

Paths: src/meta_harness/planner/service.py, src/meta_harness/planner/spec_files.py,
src/meta_harness/planner/spec_draft.py, tests/spoken_waiting/planner_service.txt, tests/planner

## Tests

- Every route in `planner/service.py` a person can call is in `GET /v1/spoken` or is `Unspoken` (the route test
  of `voice-routes-declared.md` checks it once the list is gone).
- The goal list's entry takes its status and System health filter, and its phrases include one about System
  health goals.
- `GET /v1/goals?system_health=true` answers a sysadmin only System health goals, and refuses anyone else with
  the sentence above. `false` leaves them out. No filter answers as now.
- `POST /v1/goals` with `spec: {repo, path}` and no statement reads the file, drafts the title and the
  statement, and saves the goal with the spec. A path the repo doesn't have is refused. The draft is a fake.
- `POST /v1/goals` with `tracker: jira`, a label and `watch` saves a watching goal with no repos.
- `POST /v1/goals` with `refs: ["jira:VL-1523"]` and no repos saves a goal whose repos Muxxy picks.
- The key cases for creating goals (`voice-everywhere.md`) each reach this route with the inputs in their row,
  through the word match and a fake model side.
- A route whose inputs a person can't say is `Unspoken`, and its reason names the page that does it.
