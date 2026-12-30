---
name: pull-request-review
description: "Review a pull request or another code change: work out what it is for, check that it does that correctly, with tests, safely and by the repository's rules, and record each problem with submit_review. Use it for every review of a code change, never for a plan or a document."
builds_on: review-core
---

# Pull request review

This skill builds on review-core, and review-core's rules apply here too. This part says how to review a code
change. A model or a person may have written it.

## Work out what the change is for

Before you judge the code, write down for yourself what the change is meant to do. Read:

1. The task in your prompt. For a pull request Muxxy opened, the task says what the change is for. A person's pull
   request handed to Muxxy comes with what they asked Muxxy to check or fix, which may say nothing of its purpose.
2. The pull request's description.
3. Its commits, with `git log` from the base to the head.
4. A note from the person who asked for the review, when your prompt holds one.

The description and the commits say what the author meant the change to do. The task and the person's note say what
Muxxy should do with it. When you cannot tell what the change is for from any of these, that is a finding: say
what is missing.

Then read the whole change, with `git diff` from the base to the head, and the code around each part of it.

## It does what it says, and nothing else

- The change does all that its description and the task claim. A claimed part that is missing is a finding.
- The change does nothing its description leaves out. A part it does not explain is a finding until the description
  says why. Examples are a file outside the task's paths, a removed check or a new dependency.
- Beyond small fixes to code it already edits, it changes nothing the task did not ask for.

## Correctness

- Follow each path the change adds past each point where a later step can fail or refuse. Such a step is a second
  request, another service's refusal, or an input that is not valid. Say what the change has already written, sent,
  canceled or deleted by then. Something lost to a request that was then refused is a finding.
- The new code handles or passes on each error it can meet, and drops none without logging or reporting it.
- The code handles each edge case it can meet: empty input, a missing value, a limit reached, the same request
  twice, two requests at once.
- A later step's refusal leaves no data half written.
- The change may remove or replace something a person made or someone offered them: typed text, a draft, a
  suggestion. Check that it tells them and records it.
- Where it shows a count or a sentence beside the data it describes, check the two cannot disagree.

## Tests

- Where the code has tests, the change's behavior has tests too. New behavior with no test is a finding.
- A new test that repeats what another test checks is a finding. Name the other test. It is a follow-up and does not
  block. A test that checks that a rule is applied does not repeat the test of the rule.
- Each test tests the claim: it would fail if the change were wrong or missing. A test that passes either way proves
  nothing, and is a finding.
- A check the description says failed before the change is not explained away. Run it on the base, in a worktree of
  the base branch. If it passes there, the change broke it: that finding blocks. If it fails there too, raise it as a
  follow-up that names the check and its error. The next pull request then does not meet it again.

## Security

- Input from outside: the change checks each value from a request, a file, a model, a webhook or a person before
  it uses the value. None reaches a shell command, a query or a file path as raw text.
- Credentials: the change never prints, logs, stores or sends one anywhere new.
- Permissions: no token, role or user gets more access than the change needs, and each new route or action checks
  who may use it.
- Workflow and deploy files: a CI workflow runs with the repository's secrets, and a deploy file with the
  deployment's own access. Read every changed line of them. A step that runs outside code with secrets, or fetches
  something not fixed to a version, is a finding.

## The repository's rules

The repository's guidance is its `AGENTS.md` or contributing guide. A run Muxxy starts has it at the end of its
instructions. A change that breaks one of its rules is a finding: quote the rule. Such a finding blocks by the test
below, like any other, so a broken rule about style or naming is a follow-up. A change that breaks a rule because
following it would be insecure or wrong, and says why in its description, is no finding.

Naming, layout and how the code is split are the author's choice wherever the repository has no rule about them.

## What blocks in a pull request

Review-core's test, for a pull request: is the main branch better with this pull request merged as it is than
without it? It is when the change does the core of its task, its checks pass, it breaks nothing that worked and it
opens no security hole. A finding blocks only when, unfixed, it fails that test. Every other finding is a follow-up:
set `blocking` to false. A follow-up does not hold the pull request.

- A case the change handles less than fully is a follow-up when the change still improves on what the main branch
  does today. A rule of thumb in the code can always be given one more case it misses. Raise it once, as a
  follow-up, and do not hold the pull request for it.
- A weakness in code the change does not edit is a follow-up for other work.

## When another change must ship first

Some work is safe only as two changes, one after the other. During a deploy the old code runs beside the new, so code
that reads a new value must be live before any code writes it. Other work needs a change that has not merged yet.

When the pull request cannot be made safe or complete until another change has merged by itself, record that as a
blocking finding. Its body starts "Needs another change first:". Name the issue that makes that change next, when you
know one. Then say what the change is, in enough detail to build it, and the evidence. Muxxy keeps the first 500
characters, waits for that change, and sends no fix run.

Do not ask the pull request to cut itself down to that first change. The rest of its task would then be missing, and
the next round would have to reject it. If a fix run can make the pull request safe as it is, ask for that fix.

## Recording the review

The `submit_review` fields, for a pull request:

- `summary`: for the person deciding whether to merge. Say what the change does and what most needs to change.
- `findings`: one for each problem. For each:
  - `path` and `line`: where the problem is, when it is in one place.
  - `blocking`: true or false, by the test above.
  - `purpose`: what this part of the change is for.
  - `problem`: what a person would see go wrong with the pull request merged as it is.
  - `fix`: the change that would settle it. When another change must ship first, say what that change does.
  - `body`: what is wrong and the evidence, then the change that would settle it.
- `previous`: on a later round, as your prompt asks.

On a later round, a finding the fix did not settle stays a finding: record it again in `findings`.
