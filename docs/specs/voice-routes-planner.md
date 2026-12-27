# The planner's goal routes say what they do

Part of `docs/specs/voice-everywhere.md`. A route declares its words with `src/meta_harness/spoken.py`.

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
  "Only a sysadmin can see System health goals." (`inbound.NotAllowed`). With `false` it leaves System health goals
  out and answers the rest as now. Without it, it answers both, as now. The row rules already hide System health goals from anyone but a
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
  (`POST /v1/goals/draft-from-spec`), shows them to the person, and sends the text with what they approved. By
  voice the person must hear the title and the statement before they say yes, since at YOLO Muxxy acts on that
  text with no other stop. So it is two calls, and the spec's text never passes through the model:
  - **Draft.** `POST /v1/goals/draft-from-spec` gains a spec by `repo` and `path`. The planner reads the file from
    the repo's default branch with the person's access, as the spec-files route does, and drafts the title and
    the statement from it. It saves nothing, so its entry is a `question`, and Muxxy calls it with `ask`.
  - **Create.** `POST /v1/goals` takes the same `spec: {repo, path}` in place of its text, and reads the file the
    same way. `title` and `statement` stay required: Muxxy sends the drafted ones, and its question reads both
    back. The goal is created only after a yes to those words.
  - New goal keeps sending the text, title and statement it shows the person, as now.
- **Tracker settings the person doesn't say**, such as a Jira project, take the defaults `GET /v1/trackers`
  already gives New goal (`goal_defaults`). `POST /v1/goals` fills them in when `tracker_settings` leaves them
  out.
- **Every route on `tests/spoken_waiting/planner_service.txt`.** That list also holds routes from other planner
  modules, since the route test puts every planner module outside the parts and admin lists on it. Each of
  those routes gets a `Spoken` or `Unspoken` entry too: `trust_api`, `document_flow`, `stuck_follow_ups`,
  `goal_edits`, `notices`, `start_items`, `goal_types`, `check_limits`, `self_healing`, `goal_save`,
  `person_hold_api`, `pull_request_goal`, `cancel_tasks_api`, `gateway_version_api` and `costs/by_hand`.
- **The draft route's entry** is written here. This spec takes the `POST /v1/goals/draft-from-spec` line off
  `tests/spoken_waiting/planner_parts.txt`, since `spec_draft.py` is on that list. The parts spec
  (`voice-routes-planner-parts.md`) still lists `spec_draft.py` and calls spec routes `Unspoken`. It must drop
  this route before either spec is built.
- This spec empties `tests/spoken_waiting/planner_service.txt` and deletes it.

Paths: src/meta_harness/planner/service.py, src/meta_harness/planner/spec_files.py,
src/meta_harness/planner/spec_draft.py, tests/spoken_waiting/planner_service.txt,
tests/spoken_waiting/planner_parts.txt, tests/planner, src/meta_harness/planner/trust_api.py,
src/meta_harness/planner/document_flow.py, src/meta_harness/planner/stuck_follow_ups.py,
src/meta_harness/planner/goal_edits.py, src/meta_harness/planner/notices.py,
src/meta_harness/planner/start_items.py, src/meta_harness/planner/goal_types.py,
src/meta_harness/planner/check_limits.py, src/meta_harness/planner/self_healing.py,
src/meta_harness/planner/goal_save.py, src/meta_harness/planner/person_hold_api.py,
src/meta_harness/planner/pull_request_goal.py, src/meta_harness/planner/cancel_tasks_api.py,
src/meta_harness/planner/gateway_version_api.py, src/meta_harness/costs/by_hand.py

## Tests

- Every route in `planner/service.py` a person can call is in `GET /v1/spoken` or is `Unspoken` (the
  route test, `tests/test_spoken_routes.py`, checks it once the list is gone).
- The goal list's entry takes its status and System health filter, and its phrases include one about System
  health goals.
- `GET /v1/goals?system_health=true` answers a sysadmin only System health goals, and refuses anyone else with
  the sentence above. `false` leaves them out. No filter answers as now.
- `POST /v1/goals/draft-from-spec` with `spec: {repo, path}` reads the file and answers a title and a statement,
  and saves nothing. Its entry is a `question`. The draft's model call is a fake.
- `POST /v1/goals` with `spec: {repo, path}`, a title and a statement saves the goal with the file's text as its
  spec. A path the repo doesn't have is refused, and so is a spec with no statement.
- By voice, "create a goal from the spec called voice everywhere in the meta-harness repo" drafts first, and the
  question before the create reads back the drafted title and statement.
- `POST /v1/goals` with `tracker: jira`, a label and `watch` saves a watching goal with no repos.
- `POST /v1/goals` with `refs: ["jira:VL-1523"]` and no repos saves a goal whose repos Muxxy picks.
- The key cases for creating goals (`voice-everywhere.md`) each reach this route with the inputs in their row,
  through the word match and a fake model side.
- A route whose inputs a person can't say is `Unspoken`, and its reason names the page that does it.
