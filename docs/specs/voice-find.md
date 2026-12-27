# Muxxy finds what the person means

Part of `docs/specs/voice-everywhere.md`. It finds a route by voice only once that route's own spec is built.

## Why

Once every route says what it does, Muxxy needs a way to get from a person's words to the route or the page they
mean. There are too many routes to list in the model's tools: the planner sets the tools once, when a
conversation opens (`COMMANDS_WITHIN` in `planner/talk.py`), and the model gets their text again on every turn. One
tool that searches the catalog keeps every turn small. Muxxy also needs to know whether the person is a
sysadmin, to say so when they ask for a sysadmin's route.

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
  `at_once`, so a loose overlap of words can't pause a goal or start a plan review on its own. `do` is built in
  `voice-ask-do-open.md`, so the test of that ask lives there. This spec only marks the entry `by_words`.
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
  - "When no other tool answers what the person asks, call `find` with what they want, in their words."
  - "When `find` marks a match `only_sysadmin`, say that only a sysadmin can do that."
  - "When `find` finds nothing, say that you can't do that by voice yet, and that the console can."
  - Until `voice-ask-do-open.md` is built, Muxxy tells the person what fits, in its `says`, and that they can do
    it in the console.

  The skill is locked, so a deploy ships the change (`config/skills/locked.json`).
- **`mh talk phrases`** (`cli.py`) embeds every route's phrases as the deployment, and lists each phrase whose
  best match is another entry's, with both entries. It runs by hand, since it calls a model. It prints the cost.
- The `goals` tool marks a System health goal (`"system_health": true`), so Muxxy can tell them apart when a
  sysadmin asks about their goals.

Paths: src/meta_harness/clients.py, src/meta_harness/planner/talk_catalog.py, src/meta_harness/planner/talk_tools.py,
src/meta_harness/planner/talk.py, src/meta_harness/config/ai_models.py, config/planner.json,
config/prompts/talk_role.txt, config/skills/talk-with-muxxy, src/meta_harness/cli.py, tests/planner,
tests/config, tests/prompt_values.json

## Tests

No test calls a model: the embedding call is a fake, and the word match is tested on its own.

- The catalog holds the planner's routes and a fake task service's, and reads the task service again only when
  its copy is more than five minutes old. An unchanged hash makes no embedding call.
- A phrase that changed gets a new vector. A phrase no entry holds is dropped.
- `find` returns the entries whose phrases are closest, at most `most`, none below `cutoff`.
- For a person who isn't a sysadmin, a sysadmin's entry is left out, or comes back only as `only_sysadmin` when
  it fits best. For a sysadmin, it comes back with what runs it.
- With the embedding call failing, `find` matches by words and says the same entry for "pause the export goal"
  as the phrase "pause {goal}". A request that shares less than half its words with every phrase finds nothing.
- An entry found by words comes back `by_words`. Asking first on that entry is tested in `voice-ask-do-open.md`.
- A page frame's pages are found only in the conversation that sent them. A second conversation doesn't find
  them. Page phrases are embedded as the deployment.
- The rendered instructions say whether the person is a sysadmin, from the conversation's `Work`.
- `goals` marks a System health goal.
- A bad `cutoff` or `most` falls back through `fallback.defaulted` and is logged. A model that is no embedding
  model stops startup, by the catalog check the models document already runs.
- A saved models document with no `talk_find` key still passes `ai_models.check`. `find` then matches by words.
