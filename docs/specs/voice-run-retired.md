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
  spec from being built until its route or page has words.
- **The planner:**
  - removes the `run` tool and what is left of `talk_commands.py`;
  - reads a `commands` frame from an older console and ignores it;
  - sends no `run` frame and reads no `ran` frame;
  - keeps the checks in `talk_actions.py`.
- **The console:**
  - stops sending the `commands` frame;
  - removes `spoken`, `AT_ONCE`, `commandFrame`, `givenIn` and `missing` from `features/speech/spoken.ts`;
  - removes the handling of `run` and `ran` from `features/speech/conversation.ts`.

  The command palette and the keyboard shortcuts keep the command list as it is.
- **The skill** `talk-with-muxxy` drops its rules for `run`. "Call `find` when no other tool answers" becomes the
  only way to a route or a page.

Paths: src/meta_harness/planner/talk_commands.py, src/meta_harness/planner/talk.py,
src/meta_harness/planner/talk_actions.py, config/skills/talk-with-muxxy, console/src/features/speech, tests/planner

## Tests

- Every command the console sent before this change reaches its route or page through `find`, by one of the
  command's own words.
- Every row of the key cases table in `voice-everywhere.md` reaches the route or page in its row.
- A `commands` frame from an older console is ignored, and the conversation goes on.
- The console sends no `commands` frame, and the planner offers no `run` tool.
