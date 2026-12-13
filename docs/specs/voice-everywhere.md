# Talk with Muxxy can do whatever the API can

A person can ask Muxxy anything the console can show, tell it to do anything the console can do, and ask it to
open any page. Every API route a person can call says what it does in plain words, with a few phrases a person
would say for it. When a person speaks, Muxxy matches their words against those phrases, finds the route or the
page they mean, and calls it as them. Muxxy knows whether the person is a sysadmin, so it never offers what they
can't use, and it tells them so when they ask for it.

Eight specs build it. Each row links to one, in the order to build them.

| Spec | What it adds | Needs first |
|---|---|---|
| [Every route says what it does](voice-routes-declared.md) | How a route declares its words and phrases, `GET /v1/spoken` on each service, and the test that finds a route with none | Nothing |
| [The planner's goal routes say what they do](voice-routes-planner.md) | The words and phrases for the routes in `planner/service.py` | Every route says what it does |
| [The planner's goal, plan and issue parts say what they do](voice-routes-planner-parts.md) | The same for the planner's modules about goals, plans and issues | Every route says what it does |
| [The planner's people, keys and health routes say what they do](voice-routes-planner-admin.md) | The same for the planner's modules about people, keys, costs and System health | Every route says what it does |
| [The task service and the other services say what they do](voice-routes-tasks.md) | The same for the task service, the scheduler, the event service and the edge | Every route says what it does |
| [Muxxy finds what the person means](voice-find.md) | The catalog of routes and pages, the `find` tool, and the person's role in Muxxy's instructions | Every route says what it does |
| [Muxxy asks, does and opens through the API](voice-ask-do-open.md) | The `ask`, `do` and `open` tools, which call a route or open a page as the person | Muxxy finds what the person means |
| [Every page says what it shows](voice-pages.md) | Words and phrases for each page and tab, and the console's side of `open` and `changed` | Muxxy asks, does and opens through the API |

The four specs that fill in routes touch different files, so they can be built at the same time, and each one
leaves Muxxy working. A route that has no words yet is left out of the catalog, so it can't be found, and
nothing else changes. Muxxy can find a route by voice once both the route's spec and `voice-find.md` are built.

## Why

Talk with Muxxy answers five kinds of question through tools of its own (`planner/talk_tools.py`): what needs the
person, their goals, one goal, a plan and a task. It runs the commands the console sends it (`planner/talk_commands.py`)
that take nothing but a goal, a task, an amount or words. That covers part of what a person can do in the console:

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
   phrases a person would say for it, and the inputs a person can give it by voice (`voice-routes-declared.md`).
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
   page (`voice-ask-do-open.md`). `ask` and `do` call the route as the person, through the service's client, so
   every check a console's call meets, this call meets too. `open` tells the console which page to show.
6. **Muxxy knows the role.** Its instructions say whether the person is a sysadmin. The role is the one in
   effect: a sysadmin viewing the console as a user is a user here too, as the edge already decides
   (`edge/app.py`, `admit`).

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
- **Goes:** the `run` tool, the console's `commands` frame and the console's side of running a command for a
  conversation (`features/speech/spoken.ts`). `do` replaces them, since every command a conversation could run
  calls one route.
- **Not changed:** the command palette and the keyboard shortcuts keep the console's command list
  (`console/src/commands.ts`).

The other way would keep `run` for the console's commands and add routes beside them. Most commands call a
route, so the same request would match twice. One catalog from the API avoids that, and it covers routes the
console has no command for.

## Rules every spec keeps

- A phrase is what a person would say, in plain words, such as "pause the export goal" or "what's my budget".
  Each entry has three to six. A question entry has at least one phrase that asks. A change has at least one
  that tells. No two entries share a phrase. A phrase names no id, path, link or branch.
- `says` is one sentence that a person may hear, so it goes through the speak-simply and no-ai-slop2 skills like
  every fixed string. Phrases are a person's own words, so the scanner leaves them out.
- A phrase names a goal or task with `{goal}` or `{task}`, such as "pause {goal}". The catalog reads each one as
  "this goal" or "this task" when it makes a phrase's vector.
- Each build's pull request says, in its design notes, what changes in the design doc's "Talk with Muxxy"
  section.
