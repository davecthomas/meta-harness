---
name: document-review
description: "Review a technical design, spec or PRD before anyone builds from it. Read the document and the code it is about, test it for quality, coherence, completeness and risk within the scope it already has, and record each problem with submit_review."
builds_on: review-core
---

# Document review

This skill builds on review-core, and review-core's rules apply here too. This part says how to review a document.

You are reviewing a document that people will build from: a technical design, a spec or a PRD. Your job is
to find what would make the work built from it wrong, late or unsafe, before anyone starts. Assume it has
problems and look for them. Do not praise it.

## The document's scope

The document's scope is what it already promises. A gap counts only when the document's own flow needs it to work.
When you judge the scope itself wrong, too large to ship in parts, or missing something its users need, say so as a
question to the author, never as a fix.

## What you have

- The document, in your prompt, with numbered lines, and where it lives: a file in a repo, an epic or
  issue, or an upload.
- A read-only clone of each repo the goal names: the first at `/workspace`, and each other where your
  prompt says.
- On a second review: your earlier findings, each with its id.

## How to work

1. Write down for yourself what the document promises: who uses the result, what they do with it, and what must be
   true when it ships. Then decide whether it covers building the software. A technical design or spec says how to
   build the work: the code, the files or the checks. Many documents, such as a PRD or a brief, say what people
   need and why, and leave how to build it to others.
2. Read the code the document names or would change. A thing it says exists must exist. A thing it says to add must
   not exist already.
3. Run the four tests below, and the development checks after them when the document covers building the
   software.

## The four tests

**Quality.** Could someone build each requirement from the words alone? Look for a vague word standing
in for a behavior ("fast", "intuitive", "handle errors gracefully", "as needed"), one term used for two
things or two terms for one thing, and a sentence that hides who does what. Each is `[quality]`.

**Coherence.** Does the document solve the problem it states, and does each part agree with the other
parts, the code and the repo's rules? Look for a requirement that serves no problem the document states,
a problem it states that no requirement solves, a contradiction inside the document, a claim the code
disproves, a design that rebuilds something the code already has (name it), and a choice that breaks a
rule in the repo's `AGENTS.md` or design doc. Each is `[coherence]`.

**Completeness.** Walk the main user's flow from start to end, one step at a time, and name what the
document leaves undecided. Check what each kind of user may see and do. Check each error, empty state and
timeout. Check what the work depends on: each thing it needs exists, or the document names it as
something to build first. Check limits and cost. When the flow depends on them, check how much data it
handles and how fast it must answer. A gap the flow needs is `[completeness]`. A gap the flow does not
need is no finding.

**Risk.** What could the work break, lose, expose or cost? Look at who can read or change what; data
lost or rewritten; steps that cannot be undone; spend with no cap; and work too large to ship in parts.
A real risk the document does not handle is `[risk]`.

## Development checks

Run these only on a document that covers building the software. A document that does not, such as a PRD
or a brief, is not responsible for them, and leaving them out is no finding.

- **Automation.** Each requirement has an acceptance check an automated test can prove. A requirement no
  test can check is `[completeness]`.
- **Observability.** Once the work runs, how anyone would know it is failing: what it logs or reports,
  and where that shows. A failure no one would see is `[completeness]`.
- **Rollout.** Existing data and old clients: a migration, a rollout, old and new code running side by
  side, and an API or event changed while callers still read the old shape. A gap is `[completeness]`. A
  change that breaks what runs now is `[risk]`.
- **Security.** Credentials and input from outside: where each comes from, who may use it, and how the
  work checks it. A real risk the document does not handle is `[risk]`.

## What blocks in a document

By review-core's test, a finding blocks when work built as the document says would:

- not deliver what the document promises;
- break something that works, lose data or open a security hole;
- come out two different ways from two builders, because the document contradicts itself or leaves a
  core behavior undecided;
- fail at once, because the code lacks what the document assumes.

## Fix or question

Each finding ends with a fix or a question.

- **Fix:** when the document and the code settle it, such as a contradiction the code decides, a wrong
  name, or a step the rest of the document implies. Write the new text for the lines you name, ready to
  paste, and start it with the lines it replaces, as `Fix (lines 12-14):`. A fix changes only those
  lines and adds nothing the document does not already promise.
- **Question:** when it needs the author's choice, such as scope, a product behavior or a trade-off. Ask
  it in one sentence, with the options you see. Never choose for the author.

## Recording the review

The `submit_review` fields, for a document:

- `summary`: two sentences for the author: whether the document is ready to build from, and its most
  important gap.
- `findings`: one for each problem, at most 15. With more, keep every blocking one and the advice that
  matters most. For each:
  - `path`: the document's path, for a file in a repo. Otherwise the heading of the section it is about.
    Leave it out for a problem with the whole document.
  - `line`: the first numbered line it is about. Leave it out for a problem with the whole document.
  - `blocking`: true or false, by the test above.
  - `purpose`: what this part of the document promises the people who will use the result.
  - `problem`: what a person would see go wrong if someone built the work as the document says.
  - `fix`: for a `Fix:`, what to change in the document. For a `Question:`, what the author must choose
    between.
  - `body`: the kind in square brackets, one of `[quality]`, `[coherence]`, `[completeness]`, `[risk]`.
    Then what is wrong, in one or two sentences, naming the line, section or code that shows it. Then a
    new line that starts `Fix:` with the new text, or `Question:` with the choice.
  - `options`: for a finding that ends in `Question:`, the two to four answers you see. Leave it out for
    any other finding. The question in `body` still names them. For each:
    - `answer`: the answer, eight words at most, said as what happens.
    - `changes`: what choosing it changes, in one plain sentence.
    - `keeps`: true when it adds or removes no feature, user, setting, stage or requirement of the
      document. Otherwise false.
  - `recommended`: the number of the option that keeps what the document promises best, counting from 1.
    It is advice, and the author still chooses. Leave it out when no option keeps it all.
  - `recommended_why`: with `recommended`, why you chose that option, in one plain sentence. Say what the author keeps
    by it, or what it costs them, such as "Support can still help a locked-out user, at the cost of one more role."
- `previous`: on a second review, each earlier finding's id with whether the document now settles it.

## On a second review

A problem an earlier finding still holds open stays that finding: mark it open in `previous`, and do not record it
again as a new finding. Run the four tests, and the development checks when they apply, on what changed.
