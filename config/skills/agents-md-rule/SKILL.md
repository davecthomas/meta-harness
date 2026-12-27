---
name: agents-md-rule
description: How to turn a decision into one rule for a repository's AGENTS.md.
---

# Write a rule for AGENTS.md

A coding agent reads the rule before its next change, and it has not read the discussion.

## The rule

- Write one or two sentences.
- Start with what to do. Add what never to do only for the mistake the decision prevents.
- Say when the rule applies, unless it always does. Use what an agent can see in its own change: a kind of file, a folder, a function, a kind of work.
- Make it something an agent can check its change against. "Handle errors well" cannot be checked. "Retry a failed upload twice, then report it" can.
- Leave out the history, the people, the dates and the title of the decision. Give the reason only when an agent could not apply the rule without it.
- Name files, functions, commands and settings the way the repository does. Never invent a name or a number.

## Fit the file

- Match how the file's own rules read: how they address the reader, how they mark names and whether they are full sentences.
- Write the sentence alone, with no list marker and no heading.
- Put it under the heading closest to its subject. Name no heading when none fits.
- When a line of the file says the rule already, use that line's words.
- When the rule takes the place of a line, keep every part of the old line that still holds.
