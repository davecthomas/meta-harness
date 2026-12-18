# Find the repeated work in runs, and learn from it

## Why

On production, 100 of 3,319 runs went past 40 turns. They spent $317 of the $962 that runs cost, and 35 of them did
not finish. Runs of 20 turns or fewer finish 97% of the time. Nothing in Muxxy looks at what a run did with its turns.
The lessons pass (`planner/lessons.py`) learns rules for a repo's AGENTS.md from review findings and people's
messages, never from the run itself.

What the user gets: lower spend and time per merged task, and fewer runs stopped at their turn limit. The Performance
page already measures both.

## What we want

- **Plain code checks every finished run for repeated work**, from its events, with no model. Start with:
  - the same command failing the same way again;
  - the same file read, or the same search run, again with no change in between;
  - a command run again because its output was cut off.

  Each kind has one sentence, said in one place. A check flags repetition, never length: a first test run, a long
  task or a careful read is not waste.
- **Each finding feeds the lessons pass** as evidence. A repo where runs keep guessing how to run its tests then gets a
  rule in its AGENTS.md. The bar for a rule stays as it is: 3 events across 2 tasks.
- **Sysadmin, Performance page:** a "Repeated work" section for the page's range. Each kind shows its runs, turns and
  spend, the repos it came from, and a link to an example run. A kind's spend is what the model calls of its flagged
  turns cost.
- **Muxxy dev:** a kind found in two or more repos comes from how Muxxy runs agents. Beside such a kind, a Muxxy dev
  or an admin sees "File an issue for Muxxy". It files one issue on Muxxy's own repo (`muxxy_devs.own_repo()`) with
  the kind and its example runs.

## Shape

- One module holds the checks: pure functions from one run's events to findings, in one list. A new kind is one
  function and its sentence.
- Check once, read many. A planner pass (`passes.every`) checks each finished run once and records its findings as one
  new event (`events/types.py`), with each finding's turns and spend. The lessons pass and `GET /v1/performance` read
  that event, never every tool call again.
- The lessons pass takes its evidence from sources behind one interface, each giving `{task_id, kind, text}` items for
  a time window. Its three sources today (people's messages, judged findings, repaired checks) move behind it
  unchanged, and repeated work is the fourth.
- Every read of events goes through `events/pages.py` (`every`, `for_tasks`). `lessons._read` is a copy of
  `pages.every`, so it goes.
- `issue_builder.write`, the one way Muxxy files an issue, files it.
- The section lives in `console/src/features/performance` and reads through its `api.ts`. Money goes through
  `money.ts`.
- `docs/technical-design.md` says what changed under Learning rules and the Performance page.

## Checks

- Each kind has tests built from a real run's events: one run it flags, and one it leaves alone (a first test run, a
  long careful run).
- The pass records each run once, also across a restart.
- Lessons: repeated work becomes evidence, and the three earlier sources give the same items as before.
- Performance: the section's turns and spend add up from the recorded events.
- Console: the section draws each kind. The button shows only to a Muxxy dev or an admin, and only for a kind found in
  two or more repos.

Paths: src/meta_harness/planner, src/meta_harness/events/types.py, tests/events/registered_schemas.json,
src/meta_harness/tasks/performance.py, src/meta_harness/tasks/service.py, tests, console/src/features/performance,
docs/technical-design.md
