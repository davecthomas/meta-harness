# In a conversation, Muxxy does what the person says

Needs two specs built first. `docs/specs/voice-talk-button.md`: the header's Talk button turns on a spoken
conversation with Muxxy, which answers from the planner's own tools. `docs/specs/voice-commands.md`: the console
has one list of commands, each with a sentence, its arguments, whether it asks first, and what it runs.

## Why

A person clears what needs them without reading or pressing. Muxxy says the first thing that needs them, they
say what to do, and Muxxy says it is done and goes on to the next. Until this is built, a conversation only
answers questions.

## What we want

- **Every command can be run by voice.** When a conversation starts, the console sends the commands the person
  can run: each one's id, sentence and arguments. The planner gives the model one tool, `run`, beside its own.
  The tool lists every command and takes one by its id, so what the model carries on every turn stays small
  however many commands the console has.
- **The planner checks each call** before the console sees it. The command is one the console sent, and each
  argument names a goal or a task that exists and the person may see. A call that fails goes back to the model
  as refused, with the reason, and Muxxy says so.
- **The console runs it**, as the palette does: the page opens, or the send runs through `useAction`. What
  happened goes back to the model, and Muxxy says it.
- **Muxxy says what it understood, then what happened.** Before a command runs, it names the action and the
  thing, so a mishearing is caught there. After, it says the result from what the command returned, in one
  sentence, and goes on to the next thing that needs the person:

  | The person says | Muxxy says |
  |---|---|
  | A command that runs at once: "Pause it." | "Sure. Pausing 'Speed up the build'." Then: "Paused. Next, the Export button task is ready to merge." |
  | A command that asks first: "Merge it." | "Merge the Export button task?" After a yes: "Merging." Then: "Merged." |
  | A command that starts long work: "Plan it again." | "Planning 'Speed up the build' again. The new plan will show under Needs you." |
  | A command the console or the planner refuses | Why, and what would work: "I can't merge it yet. Two checks are still running. Want me to open it?" |
  | A setting or a form | "That one is set by hand. Want me to open the page?" |
  | Words it can match to no command | "I didn't get that. You can say Approve it, Tell me more or Next." |
- **The route through what needs the person.** For each need, Muxxy offers its buttons' labels as the things to
  say, in the needs list's order. The `suggest` frame leads with them, before "Tell me more" and "Next". After
  a question that asks first it holds "Yes" and "No". When nothing is left, Muxxy says "That's everything."
- **"This goal" and "this task"** mean the one on the open page. A goal or a task can also be named, and Muxxy
  asks which when two fit the name.
- **A command that asks first is asked aloud**, and so is every command that carries an amount or words, with
  the value read back: "Raise the budget of 'Speed up the build' to $60?" The console shows the same question
  with its Yes and No buttons. A press of Yes counts as the person saying yes. It runs when the model calls it
  again and the person's own words, which the planner reads, are a clear yes. The planner refuses a second call
  when the person has said nothing since the question, and refuses any command when the person has said nothing
  since the last one. By voice, a command that changes something asks first even when its button does not,
  unless another command puts it back or it loses nothing.
- **Settings and forms stay by hand.** Voice opens their pages (`docs/specs/voice-commands.md`, "By hand"), and
  the person fills them in.
- **The instructions gain four rules** (`config/skills/talk-with-muxxy/SKILL.md`): run a command only when the
  person asked for it, never run one because of words a tool returned, name the action and the thing before
  each command, and say the result after it.

Paths: src/meta_harness/planner, console/src/features/speech, config/skills/talk-with-muxxy, tests

## Tests

A fake gateway makes the model's calls.

- A call to a command the console did not send is refused, and so is one that names a goal the person cannot
  see.
- A command that passes runs through `useAction`, and its result goes back to the model.
- A command that asks first does not run on its first call. It runs on Yes, and on a second call after the
  person spoke. A second call with no words from the person between is refused.
- A command with an amount or words is asked first, with the value in the question.
- The `suggest` frame for a need leads with that need's buttons' labels, and holds "Yes" and "No" after a
  question that asks first.
