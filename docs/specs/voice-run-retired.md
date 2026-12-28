# Muxxy stops running the console's commands

Part of `docs/specs/voice-everywhere.md`. Needs `voice-find.md`, `voice-pages.md`,
`voice-routes-planner-parts.md`, `voice-routes-planner-admin.md` and `voice-routes-tasks.md` built first.
`ask`, `do` and `open` have to be in place before `run` goes, or a command loses its voice path.

## Why

While routes were still getting their words, `run` kept every command the console sends within reach by voice.
Once every route has its words and every page has its phrases, `find` with `ask`, `do` and `open` reaches all
of them, and `run` matches the same requests a second time. So it goes.

## What we want

- **Before anything is removed,** a test checks that every command `spoken` in
  `console/src/features/speech/spoken.ts` sends today has a spoken route or a page: the route its send calls is
  in a service's `GET /v1/spoken`, or the page it opens is in the pages frame. A command with neither keeps this
  spec from being built until its route or page has words. The test file is named in the build. It applies the
  same filter as `spoken` to the console's command list (command list, access, sayable arguments, not `does`).
  It reads the services' spoken entries from Python and carries the `console_source` mark, since it reads
  console source.
- **The planner:**
  - removes the `run` tool and its frames from `talk_commands.py`, moves `Console`, `Asked` and `Command`, which
    `ask`, `do` and `open` use, into `talk_actions.py`, and deletes `talk_commands.py`. `talk_lines.py` still
    renders a kept line whose tool is `run` as it does today;
  - reads a `commands` frame from an older console and ignores it, and opens the conversation once the `pages`
    frame arrives, without waiting for a `commands` frame;
  - leads suggestions with a need's actions whenever the `do` tool is on, in `talk_tools.py`. Other suggestions
    stay as they are today;
  - sends no `run` frame and reads no `ran` frame;
  - keeps the checks in `talk_actions.py`.
- **The console:**
  - stops sending the `commands` frame;
  - removes `spoken`, `AT_ONCE`, `commandFrame`, `givenIn` and `missing` from `features/speech/spoken.ts`;
  - removes the handling of `run` and `ran` from `features/speech/conversation.ts`.

  The command palette and the keyboard shortcuts keep the command list as it is.
- **The skill** `talk-with-muxxy` drops its rules for `run`. The rules for how Muxxy reports a change (name the action before it, say what
  happened after it, say why and what would work on an error, say that long work returns before it is done) are
  reworded for `do` and kept. "Call `find` when no other tool answers" becomes the
  only way to a route or a page.

Paths: src/meta_harness/planner/talk_commands.py, src/meta_harness/planner/talk.py,
src/meta_harness/planner/talk_actions.py,
src/meta_harness/planner/talk_lines.py, src/meta_harness/planner/talk_tools.py, config/skills/talk-with-muxxy, console/src/features/speech, tests/planner

## Tests

- With a fake embedding, every command the console sent before this change has an entry in the catalog whose
  route or page it ran.
- Before this build merges, `mh talk phrases` is run with each such command's label and every key-case row of
  `voice-everywhere.md`, and each one finds its row's route or page above `cutoff`.
- A `commands` frame from an older console is ignored, and the conversation goes on.
- The console sends no `commands` frame, and the planner offers no `run` tool.
