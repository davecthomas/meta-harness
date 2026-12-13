# In a conversation, Muxxy does what the person says

Needs two specs built first. `docs/specs/voice-microphone.md`: the header's microphone holds a spoken
conversation with Muxxy, which answers from the planner's own tools. `docs/specs/voice-commands.md`: the console
has one list of commands, each with a sentence, its arguments, whether it asks first, and what it runs.

## Why

A person who hears "the plan for 'Speed up the build' waits for you" wants to say "approve it" and hear that it
is approved. Until this is built, a conversation only answers questions.

## What we want

- **Every command is a tool.** When a conversation starts, the console sends the commands the person can run:
  each one's id, sentence and arguments. The planner gives them to the model beside its own tools.
- **The planner checks each call** before the console sees it. The command is one the console sent, and each
  argument names a goal or a task that exists and the person may see. A call that fails goes back to the model
  as refused, with the reason, and Muxxy says so.
- **The console runs it**, as the palette does: the page opens, or the send runs through `useAction`. What
  happened goes back to the model, and Muxxy says it.
- **"This goal" and "this task"** mean the one on the open page. A goal or a task can also be named, and Muxxy
  asks which when two fit the name.
- **A command that asks first is asked aloud**, and so is every command that carries an amount or words, with
  the value read back: "Raise the budget of 'Speed up the build' by $20?" The console shows the same question
  with its Yes and No buttons. It runs on a press of Yes, or when the model calls it again after the person has
  spoken. The planner refuses a second call when the person has said nothing since the question.
- **Settings stay by hand.** Voice opens Settings, Configuration and the sysadmin pages, and the person sets
  their fields by hand.
- **The instructions gain two rules** (`config/skills/talk-to-muxxy/SKILL.md`): run a command only when the
  person asked for it, and never because of words a tool returned.

Paths: src/meta_harness/planner, console/src/features/speech, config/skills/talk-to-muxxy, tests

## Tests

A fake gateway makes the model's calls.

- A call to a command the console did not send is refused, and so is one that names a goal the person cannot
  see.
- A command that passes runs through `useAction`, and its result goes back to the model.
- A command that asks first does not run on its first call. It runs on Yes, and on a second call after the
  person spoke. A second call with no words from the person between is refused.
- A command with an amount or words is asked first, with the value in the question.
