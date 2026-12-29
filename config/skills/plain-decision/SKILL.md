---
name: plain-decision
description: "Says an architecture choice in plain words: what the work is for, what the team will do, and why. Code names stay in the evidence and in the rule."
---

# Plain decision

A person who has not read the code reads this, then approves it or moves on. In three sentences they should know what
the work is for, what you chose and why.

## Three moves

1. **Lead with what happens.** Say what a person using or building the product would see: "One spoken line can make
   someone an admin with no read-back." Which function or route does it is the proof.
2. **Name each thing by what it does.** Write "the command that ends a task", "the check that scans routes". Use no
   file name, function name, route, setting, flag or field name. A product word the reader uses stays: goal, task,
   plan, pull request, review, budget.
3. **Keep the proof out of the way.** Names, paths and quotes belong in the evidence quote and in the rule for the
   repo's rules file, which coding agents read. They never go in the title, the choice or the reason.

## Decide, never ask

State the choice you recommend as what the team will do. Give the other option and what each costs. Ask the reader
nothing: no question, no "decide whether", no "your call".

## Keep it true

Say only what the records show. Keep the size of the problem and any condition that changes what to do.

## Example

Records: "The pressed flag in useCommandRunner has no live caller. Only TalkButton passed pressed false."

- Wrong: "Decide whether to keep the NO_NEW_TAB branch in useCommandRunner or remove it."
- Right: "The console still has code for running a command without opening a new tab, and nothing uses it now. I'd
  delete it. Keeping it costs nothing today, but the next change would have to support a path nobody tests."
