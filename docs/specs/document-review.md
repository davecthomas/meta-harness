# Document Review: a goal that reviews a spec and builds nothing

## Why

People write a technical design, spec or PRD before work starts. A goal from a spec reads one and plans from it,
and the plan can get an adversarial review, but nothing checks the document itself. A gap in the spec becomes a
gap in every task planned from it.

## The flow

1. New goal, step 1, has a new card, "Review a document": "Muxxy reads a technical design, spec or PRD and the code
   it is about. It reports what is unclear, inconsistent, missing or risky, and builds nothing."
2. Steps 2 and 3 are a spec goal's: the repos, then Which spec? (a file in the repo, an epic or issue, or an
   upload).
3. Start runs one review, and the goal page shows its findings.
4. Muxxy gives the feedback where the document lives (below). The goal is met once it has.
5. On a met goal, Review again reviews the document as it is now, and marks each earlier finding fixed or open.

## What it looks for

A new locked skill, `document-review` (`config/skills/`, listed in `locked.json`), holds the instructions:

- **Quality:** each requirement is clear enough to test, each term means one thing, and no vague word stands in
  for a behavior.
- **Coherence:** no part contradicts another part, the code, or the repo's rules (its AGENTS.md and design doc).
- **Completeness:** the user's flow end to end, errors and empty states, who may do what, migration and rollout,
  and how the team will check the result.
- **Risk:** security and privacy, data loss, cost, steps that cannot be undone, deploys and old clients, and work
  too large to ship in parts.

It checks each claim about the code against the code. Each finding has a severity (blocks, should fix, consider),
its place (a section or a line), the problem, and either a fix or a question for the author.

## Feedback

The findings are always on the goal page. Where the document lives decides the rest:

- **A file in a repo:** a pull request that edits the file. It applies each finding that has a fix. A question for
  the author goes on the pull request as a comment at its line (`CodeHost.comment_on_lines`): it is a decision, and
  the author makes it. At Assertive and YOLO the pull request opens at once. At Chill and Standard the goal asks
  first, with one button: Fix the document. It then merges as the goal's autonomy says, like any pull request.
- **An epic or issue:** one comment on it with the findings, through `outbound.prepare`.
- **An upload:** the goal page only.

## Reuse

- A Document Review goal is a spec goal that stops after its review, as `plan_only` stops after the plan. It keeps
  the spec step, `specs.py` and the goal page.
- The review run is the kind the adversarial plan review uses (`plan_review.py`): read-only, with a read-only
  clone, the locked skill in its prompt, and findings recorded with `submit_review`. The goal page shows them
  with the plan review's view of findings.
- The fix is one `docs` task kept in Muxxy, through the usual task, review and pull request path.
- A goal from a spec runs the same review before it plans, with "Review the spec first" on by default. A finding
  that blocks waits for the person, with two buttons: Fix the document, or Plan anyway.

## Checks

- `locked.json` lists the skill, and the review run's prompt holds it.
- A goal on a repo file: one review run, its findings recorded, a pull request that changes only that file, each
  question as a comment at its line, and the goal met. On an epic: one comment, and no edit. On an upload: the
  findings only.
- Chill and Standard ask before the pull request. Assertive and YOLO do not.
- Review again marks each earlier finding fixed or open.
- A goal from a spec with the switch on reviews before planning, and a finding that blocks waits for the person.
- The console: the card in step 1, the findings on the goal page, and the need's buttons.
- `docs/technical-design.md` says what changed.

Paths: config/skills, src/meta_harness/planner, src/meta_harness/run_service, tests, console/src/features/goals,
console/src/features/help, docs/technical-design.md
