---
name: plain-finding
description: "Says a technical finding in plain words first: what the work is for, the problem, and the fix or the choice. The evidence stays whole under More detail."
---

# Plain finding

You found something in a document, a plan, a code change or a failed run, and a person has to act on it. That person
reads three plain lines first. Whoever wants the proof opens "More detail", which holds your evidence.

Write the three lines from the evidence you already have. The lines add no fact, and the evidence loses none.

## The three lines

**What it is for.** One sentence. What this part of the document, plan or change sets out to do, said the way the
person who asked for it would say it.

**The problem.** One or two sentences. What a person would see go wrong if the work went ahead as written. Lead with
what happens, then give the reason in a few words.

**The fix, or the choice.** One sentence. For a fix, say what to change, as an instruction. For a question only the
author can answer, say what they must choose between.

## Three moves

1. **Lead with what happens.** Say what a person would see: "Saying 'end the task' would end it without asking."
   Which function lacks which check is the proof, and the proof goes in the evidence.
2. **Name each thing by what it does.** Write "the budget command", "the document's list of files to change", "the
   test for review rounds". Use no file name, function name, route, setting name, flag, line number or finding id.
3. **Move the proof down.** The cases, lines, names and quotes that prove the problem stay in the evidence, whole.
   Never shorten the evidence to match the plain lines.

## Keep it true

- Say only what the evidence shows. Never guess a cause or an effect to make a line read better.
- Keep the size of the problem. "Loses the person's draft" stays that: never "may affect drafts", never "breaks
  the page".
- Keep a condition that changes what the reader does, such as "only when the goal has no budget".
- When you could not check something, say so in the problem line.
- A product word the reader already uses stays: goal, task, plan, pull request, review, budget, autonomy.

## Options, when the author must choose

Give two to four options. Each is a short answer a button can hold, eight words at most, said as what happens: "Ask
first only before ending the task". Add one plain sentence on what choosing it changes. Say for each option whether
it keeps everything the work already promises. Mark the one option that does so best, when one does.

Say why you recommend that one, in one plain sentence the author can weigh: what they keep by choosing it, or what it
costs them. The answer said again in other words is no reason. Without a marked option, give no reason.

## Examples

A question, from the review of a document.

Evidence: "`Spoken.at_once` is one flag for the whole route. `talk_actions.py` asks first only in four cases, and a
choice input such as `action` is none of them. Question: Should this build let one choice value force a question
(in `spoken.py` and `talk_actions.py`, both outside Paths)? Or should the budget route stay not `at_once`?"

- What it is for: Checking a budget by voice runs right away when it raises the budget, and asks first before it
  ends the task.
- The problem: Muxxy can set "run right away" only for a whole command. Built as written, saying "end the task"
  would end it without asking.
- The choice: Decide which part gives way: one choice inside the command asks first, or the whole command does.
- Options: "Let one choice ask first" keeps both promises and changes two files outside the document's list.
  "Make the whole command ask first" drops the promise that raising the budget runs right away.
- Why the first: Raising a budget still takes one step, and no task ends by mistake.

A fix, from the review of a pull request.

Evidence: "The test line used to read 'a review round the task does not have is refused'. The change removed it
with the sentence about `_choosable`. Fix: keep the attempt sentence. Add back that the review-round routes refuse
a round the task does not have, and put review rounds back in the test line."

- What it is for: The change updates the spec so picking an attempt uses the message route that exists today.
- The problem: The change also dropped a promise. The spec no longer says that a review round the task doesn't
  have is turned away.
- The fix: Put the sentence about review rounds back, along with its test line.

The same problem line, wrong three ways:

- It names code: "`_choosable` no longer guards `review_round`." Name the thing by what it does.
- It shrinks the problem: "Review rounds may behave differently." Say what is lost.
- It adds a fact: "This will break every task's review." The evidence says no such thing.
