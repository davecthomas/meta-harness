# Talk with Muxxy can do whatever the API can

A person can ask Muxxy anything the console can show, tell it to do anything the console can do, and ask it to
open any page. Every API route a person can call says what it does in plain words, with a few phrases a person
would say for it. When a person speaks, Muxxy matches their words against those phrases, finds the route or the
page they mean, and calls it as them. Muxxy knows whether the person is a sysadmin, so it never offers what they
can't use, and it tells them so when they ask for it.

Six builds, in this order. `ask`, `do` and `open` are part of `voice-find.md`.

| Order | Spec | What it adds | Needs first |
|---|---|---|---|
| 1 | [Muxxy finds what the person means, then asks, does and opens](voice-find.md) | The catalog, `find`, `ask`, `do` and `open`, and the person's role | Nothing |
| 2 | [Every page says what it shows](voice-pages.md) | Words and phrases for each page and tab, and the console's side of `open`, `changed` and `ask` | 1 |
| 3 | [The planner's goal, plan and issue parts say what they do](voice-routes-planner-parts.md) | Words for the planner's modules about goals, plans and issues | Nothing |
| 4 | [The planner's people, keys and health routes say what they do](voice-routes-planner-admin.md) | Words for people, keys, costs, System health, and the Configuration and pickup routes the planner includes from another router | Nothing |
| 5 | [The task service and the other services say what they do](voice-routes-tasks.md) | Words for the task service, the scheduler, the event service and the edge | Nothing |
| 6 | [Muxxy stops running the console's commands](voice-run-retired.md) | Removes the `run` tool and the console's `commands` frame | 2, 3, 4 and 5 |

Rows 3, 4 and 5 touch different files and do not depend on each other. They stay three builds. Each waiting list
is about as long as the goal-routes build that already shipped, and one combined build would be the three lists
across the planner, costs, tasks, the scheduler, events and the edge. A route that has no words yet is left out
of the catalog, so it can't be found, and nothing else changes. Muxxy can find a route by voice once that route's
spec and `voice-find.md` are built.

## Why

Talk with Muxxy answers five kinds of question through tools of its own (`planner/talk_tools.py`): what needs the
person, their goals, one goal, a plan and a task. It runs the commands the console sends it
(`planner/talk_commands.py`) that take nothing but a goal, a task, an amount or words. That covers part of what a
person can do in the console:

- **Many questions get no answer.** A sysadmin who asks how the System health goals are doing hears that Muxxy
  can't say. No tool reads them: `goals` gives the person's newest open goals, the first eight, and doesn't mark
  which are System health goals.
- **Many commands are out of reach.** The console leaves out a command that needs a row of a page, an item of the
  needs list or a System health problem. Adding issues, removing one, and filing or fixing a System health
  problem can't be done by voice.
- **What it can do depends on the console's list, not on the API.** A route with no console command, or a
  command whose inputs a person can't say, is out of reach by voice.
- **Muxxy isn't told who the person is.** The console offers an admin's commands only to an admin, and the
  planner reads as the person. Muxxy itself isn't told whether the person is a sysadmin, so it can't say "only a
  sysadmin can do that". It says it can't see it.

The API is the full list of what a person can do. A program that uses the API (VL-14066) needs each route
described too, so one description serves both.

## How it works

1. **Each route says what it does.** A route a person can call declares one sentence (`says`), three to six
   phrases a person would say for it, and the inputs a person can give it by voice (`src/meta_harness/spoken.py`).
   A route that a person shouldn't use by voice, such as signing in, says why instead.
2. **Each page says what it shows.** Each console page and tab declares the same: a sentence and phrases
   (`voice-pages.md`).
3. **The planner holds one catalog.** It gathers every service's routes (`GET /v1/spoken`) and the console's
   pages, and keeps a vector for each phrase from the embedding model of a new AI models job
   (`voice-find.md`).
4. **Muxxy finds what the person means.** When no tool of its own fits, Muxxy calls `find` with what the person
   wants, in their words. The planner matches those words against the phrases and returns the few routes and pages
   that fit best, held to what the person may use. An entry only a sysadmin may use comes back marked, so Muxxy
   can say so.
5. **Muxxy acts through the API.** It calls `ask` to read a route, `do` to change something, and `open` to show a
   page (`voice-find.md`). `ask` and `do` call the route as the person, through the service's client, so
   every check a console's call meets, this call meets too. `open` tells the console which page to show.
6. **Muxxy knows the role.** Its instructions say whether the person is a sysadmin. The role is the one in
   effect: a sysadmin viewing the console as a user is a user here too, as the edge already decides
   (`edge/app.py`, `admit`).

## Key cases

What a person says, the route or page Muxxy reaches, and what it fills in. Each row is a test in the spec named
under the table. A change asks first unless its row says it runs at once, and the question reads back what
Muxxy understood.

**Creating goals.** All of these call `POST /v1/goals`, with the inputs in the third column. Each asks first.

| The person says | Muxxy fills in | Muxxy asks, then does |
|---|---|---|
| "Create a new goal based on the spec called voice everywhere in the meta-harness repo, running in YOLO mode" | First `ask`, `POST /v1/goals/draft-from-spec` with `spec`: `{source: file, repo: davecthomas/meta-harness, path: docs/specs/voice-everywhere.md}`, found by name among `GET /v1/repos/davecthomas/meta-harness/spec-files`, and `repos`. Then create with the same `spec`, `repos`, the drafted `title` and `statement`, and `autonomy`: `yolo` | Muxxy reads back the drafted title and statement: "Create 'Talk with Muxxy can do whatever the API can' from voice-everywhere.md in meta-harness, at YOLO? It will …" The goal is created only after a yes to those words. When YOLO isn't one of the person's levels, the route refuses, and Muxxy says why. |
| "Start a goal for the Jira label muxxy-bug in the web app repo" | `tracker`: `jira`. `label`: `muxxy-bug`. `repos`: the web app's full name. `statement`: what the person says the goal should do. Muxxy asks for that when they did not say | "Create a goal for the issues labeled muxxy-bug in acme/web-app, to …?" |
| "Watch the Jira label muxxy-ux and work on each issue as it comes in" | `tracker`: `jira`. `label`: `muxxy-ux`. `watch`: on. `title` and `statement` from `watch.title` and `watch.statement`. `max_usd`: the budget the person names when asked. No repos | "Watch muxxy-ux, at the budget you named?" |
| "Make a goal to fix VL-1523 and VL-1530" | `tracker`: `jira`. `refs`: `jira:VL-1523`, `jira:VL-1530`. `statement`: the person's words. No repos, so Muxxy picks them | "Create a goal for VL-1523 and VL-1530? Muxxy picks the repos." |
| "Create a goal from the Jira epic VL-1400 in the web app repo" | `spec`: `{source: issue, ref: jira:VL-1400}`, one ref. `repos`: the web app. `title` and `statement` from the draft | "Create a goal from the epic VL-1400 in acme/web-app?" |
| "New goal: add dark mode to the settings page, in the web app repo, chill mode" | `statement`: the words. `repos`: the web app. `autonomy`: `ask` (Chill) | "Create a goal to add dark mode to the settings page in acme/web-app, at Chill?" |

**Finding a goal or a task without its name.**

| The person says | Muxxy reaches | With |
|---|---|---|
| "Open up the task list for the most recent goal I started" | The goal page's Work tab: `open`, `/goals/{id}?tab=work` | The goal: the person's open goal that started last |
| "Cancel the most recent goal" | `do`, `POST /v1/goals/{goal_id}/cancel` | The goal that started last. Asks first: "Cancel 'Export button'? Its running tasks stop." |
| "Cancel it and close its issues" | The same route with `close_issues: true` | The goal the conversation is on. Asks first |
| "How is the goal I just made doing?" | The `goal` tool | The goal created last |

**Everyday questions and changes.**

| The person says | Muxxy reaches | Notes |
|---|---|---|
| "What needs me?" | The `needs` tool | As now |
| "Pause the export goal" | `do`, `POST /v1/goals/{goal_id}/pause` | Runs at once |
| "What has the export goal cost so far?" | `ask`, `GET /v1/goals/{goal_id}/spend` | |
| "Raise the export goal's budget to 50 dollars" | `do`, `PATCH /v1/goals/{goal_id}` with `max_usd: 50` | Asks first, reading back $50 |
| "Add VL-1531 to the export goal" | `do`, `POST /v1/goals/{goal_id}/issues` with `refs: ["jira:VL-1531"]` | Asks first |
| "Retry the export button task" | `do`, `POST /v1/tasks/{task_id}/retry` | Asks first |
| "Merge the export button task" | `do`, `POST /v1/tasks/{task_id}/merge` | Asks first. The route refuses while checks run, and Muxxy says why |
| "Show me the goals" | `open`, the Goals page | |

**A sysadmin, and someone who isn't one.**

| The person says | A sysadmin gets | Anyone else hears |
|---|---|---|
| "How are the System health goals doing?" | `ask`, `GET /v1/goals?system_health=true` | "Only a sysadmin or a Muxxy dev can see System health goals." |
| "Take me to Logs" | `open`, `/sysadmin/logs` | "Only a sysadmin can open Logs." |
| "File an issue for the stuck task problem" | `do`, `POST /v1/sysadmin/health/{signature}/file`, the problem found by its title. Asks first | "Only a sysadmin can do that." |
| "Turn on the kill switch" | `do`, `POST /v1/kill-switch`. Always asks first | "Only a sysadmin can do that." |

**What the cases need.** These cases add to the specs below:
- The draft and create routes take a spec by its repo and path, so its text never passes through the model.
  Muxxy drafts first and reads the title and statement back before the yes (`voice-find.md`). The body of each
  Creating goals row is the one `voice-find.md` checks against `GoalIn`.
- An input can name a field inside the body, such as `spec.path`. New input kinds cover what the cases need:
  - `spec`: a file in a named repo, found by name;
  - `issues`: keys such as VL-1523, given the tracker's prefix;
  - `repos`: several repos;
  - a `choice` labeled with the words people use, such as Chill, Standard, Assertive and YOLO
    (`src/meta_harness/spoken.py`).
- A goal or a task can be named by when it started or was created: "the most recent goal", "the goal I just
  made" (`voice-find.md`).

## Which build tests which rows

- **`voice-find.md`:** every Creating goals row, every Finding row except opening the Work tab, and the Everyday
  rows for what needs the person, pause, cost, budget and adding an issue. Also "How are the System health
  goals doing?"
- **`voice-pages.md`:** opening the Work tab, "Show me the goals", and "Take me to Logs".
- **`voice-routes-planner-admin.md`:** "File an issue for the stuck task problem".
- **`voice-routes-tasks.md`:** retry, merge, and the kill switch.
- **`voice-run-retired.md`:** the whole table, after `run` is gone.

## Keeping the catalog current

There is no separate table of phrases to keep up to date. The words live on each route and each page, in the
same change that adds or alters it, and the catalog is built from the running code.

| When a change | What keeps the catalog right |
|---|---|
| Adds a route | CI fails a route a person can call that has neither words nor a reason it has none (`tests/test_spoken_routes.py`). A new route ships with its phrases or it doesn't merge. |
| Removes a route | Its words go with it. The catalog is read from the routes each service serves, so a removed route is gone from it after the next deploy. |
| Changes a route's path, inputs or admin rule | The entry is read from the route as it is now. That covers its method, its path, its inputs and whether only a sysadmin may call it. Nothing is copied by hand. |
| Changes what a route does | Its `says` and phrases sit beside the route's code, so the same pull request changes them. A review of the change reads them. |
| Adds, removes or renames a page or a tab | CI fails a page or a tab with no words (`console/src/features/speech/pages.test.ts`). The console sends its pages as each conversation opens, so the catalog has the pages that build of the console has. |
| Makes two entries share a phrase | CI fails it. The route test reads every service's entries together, and the pages test reads every page's. A phrase a page and a route share is allowed: `find` returns both, and Muxxy asks which the person means. |

**The vectors follow the words.** The planner reads each service's `GET /v1/spoken` again when a conversation
opens and its copy is more than five minutes old. Each answer holds a hash of its entries, so an unchanged
service costs nothing more. The planner keeps one vector for each phrase text and embedding model. A phrase that
changed gets a new vector the first time it is read. A phrase that no entry holds any more is dropped. A deploy
restarts the services, so new words are in use within five minutes of it, with no step for anyone to run.

**Matching stays good as the catalog grows.** `mh talk phrases` embeds every phrase and lists each one whose
best match is another entry's, so a person can see where two entries sound alike. It is a paid run, as the
deployment, and runs by hand, since no test calls a model (`voice-find.md`).

## What stays and what goes

- **Stays:**
  - The tools `needs`, `goals`, `goal`, `plan` and `task`, for the questions people ask most, and "What needs
    me?" to open each conversation.
  - Checking each change before it runs: the person has spoken since the last one, the goal or task is found by
    name, and amounts and words are valid.
  - Asking first, and running only on a clear yes (`talk_yes.py`).
  - The `understood` lines (`talk_lines.py`).
- **Goes, last:** the `run` tool, the console's `commands` frame and the console's side of running a command for
  a conversation (`features/speech/spoken.ts`). `do` replaces them, since every command a conversation could
  run calls one route. They stay until builds 3, 4 and 5 are built, so no command goes quiet while its route
  has no words yet (`voice-run-retired.md`).
- **Not changed:** the command palette and the keyboard shortcuts keep the console's command list
  (`console/src/commands.ts`).

The other way would keep `run` for good and add routes beside it. Most commands call a route, so the same
request would match twice. One catalog from the API avoids that, and it covers routes the console has no command
for. While both are on, Muxxy uses `run` for a command the console listed and `find` for the rest.

## Rules every spec keeps

- A phrase is what a person would say, in plain words, such as "pause the export goal" or "what's my budget".
  Each entry has three to six. A question entry has at least one phrase that asks. A change has at least one
  that tells. No two entries share a phrase. A phrase names no id, path, link or branch.
- `says` is one sentence that a person may hear, so it goes through the speak-simply and no-ai-slop2 skills like
  every fixed string. Phrases are a person's own words, so the scanner leaves them out.
- A phrase names a goal or task with `{goal}` or `{task}`, such as "pause {goal}". The catalog reads each one as
  "this goal" or "this task" when it makes a phrase's vector.
- A command in `AT_ONCE` (`console/src/features/speech/spoken.ts`) has `at_once` on its entry.
  `voice-find.md` sets the flag on the entries that already have words. The route spec that gives the others
  their words sets it too, and each of those specs names its routes.
- Each build's pull request says, in its design notes, what changes in the design doc's "Talk with Muxxy"
  section.
