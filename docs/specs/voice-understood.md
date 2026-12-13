# Muxxy shows what it understood in a conversation

Needs `docs/specs/voice-actions.md` built first: in a conversation the model calls a command as a tool, and the
planner checks each call.

## Why

When a spoken command does the wrong thing, or nothing, the person cannot tell whether Muxxy misheard them or
could not do it. A list of what Muxxy took each request to mean answers that, and shows how well voice works.
It holds none of the person's words.

## What we want

- **One line for each tool call**, written by the planner as it checks the call: the time, the command or the
  planner's own tool, the goal or task it named, and how it ended. A call ran, was asked first, was refused or
  failed, and the last two carry the reason.
- **A reply with no tool call is a line too**: the person spoke, and Muxxy answered without one. It names no
  command.
- **No words.** A line holds no sound, nothing the person said and nothing Muxxy said. For a command that
  carries words or an amount, it says that the command had them and never what they were.
- **Kept under the person**, in a new table, `planner.talk_line`, with its row rule
  (`src/meta_harness/row_rules.py`). `GET /v1/me/talk/log` returns the asking person's lines by conversation,
  newest first.
- **The panel shows each line as it happens.** The planner sends it to the console as an `understood` frame,
  and it shows under the words: "Understood: Approve the plan, 'Speed up the build'. Done."
- **Settings lists them** under "What Muxxy understood", by conversation, newest first.

Paths: src/meta_harness/planner, src/meta_harness/row_rules.py, console/src/features/speech,
console/src/features/settings, tests

## Tests

A fake gateway makes the model's calls.

- A checked call writes one line with its command, its goal or task and how it ended, and a refused one holds
  the reason.
- A command with words writes a line that holds none of them.
- A reply with no tool call writes a line that names no command.
- `GET /v1/me/talk/log` returns only the asking person's lines.
- The panel shows a line when its `understood` frame arrives.
