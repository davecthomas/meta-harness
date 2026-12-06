# Every run follows the repo's AGENTS.md

Status: asked for by the owner on 2026-12-06 (VL-15294). Not built.

## Requirements

1. Every coding, fix, review and planning run, and the adversarial plan review, has the repo's `AGENTS.md` in its
   system prompt.
2. A run reads the root `AGENTS.md` and each `AGENTS.md` in a folder on the way to the task's paths. A folder with
   no `AGENTS.md` gives its `CLAUDE.md` instead.
3. The text comes from the task's base commit. A task that edits `AGENTS.md` does not change its own instructions.
4. The guidance is at most 32 KB. Past that, the root file comes first, and the prompt names each file left out.
5. Muxxy's rules win on its tools, limits, sandbox, commits, pull requests, credentials and the code host. The
   repo's rules win on how to write code.
6. A reviewer reports a change that breaks a rule in the guidance, quoting the rule.
7. The security review never reads `AGENTS.md`.
8. A coding run in a repo with no `AGENTS.md` adds one in its pull request.
9. Muxxy learns rules from its work and adds them to `AGENTS.md` in a later task's pull request.
10. A rule a person takes out of `AGENTS.md` never comes back.
11. Muxxy keeps no rules of its own outside `AGENTS.md`.

## Why

Developers write `AGENTS.md` to tell AI agents how their repo works: how to build and test it, its layout, and what
a change must never touch. A pull request that ignores it breaks the repo's rules, and a reviewer or a fix run has
to put it right.

Muxxy also learns things about a repo the hard way: a lint rule its runs keep breaking, or a change a reviewer keeps
asking for. Today each lesson is lost when its task ends. `AGENTS.md` is where every agent and developer will see
it.

## Today

- **Coding, fix and review runs never see `AGENTS.md`.** The harness turns off pi's context files
  (`noContextFiles: true` in `images/harness-pi/server/harness.ts`), since pi would also load files from outside
  the repo. The prompts (`repo-task-v4`, `fix-v3`, `review-v6`) don't mention the file.
- **Planning reads it.** `plan-v1` tells the planning run to read `AGENTS.md`, and so does the adversarial plan
  review's skill.
- **The security review ignores it** on purpose. The change's author controls the file, so it must never instruct
  the review (`run_service/security_review.py`).
- **Muxxy keeps nothing per repo.** It records review findings, failed checks and a person's steering per task.

This repo's `AGENTS.md` is 13 KB, about 3,300 tokens.

## Reading the guidance

The run activity already clones the repo into the worker (`code_host.clone`). It reads the files from the clone at
the base commit: one `git ls-tree` and one `git show` per file, with no call to the code host.

The worker sends the text with the run. The harness appends it to the system prompt, after Muxxy's own
instructions, between markers:

```
--- the repository's guidance: AGENTS.md, src/api/AGENTS.md ---
...
--- end of the repository's guidance ---
```

The system prompt is the same on every turn, and providers cache it, so turns after the first pay little for it.
The run's record keeps each file's path and git blob id, so anyone can see what guidance a run had.

The agent can read a file left out by the cap with its own tools.

## Whose rules win

The prompt says which rules win where:

- **Muxxy's rules** cover its tools, limits, sandbox, commits, pull requests, the summary format, the writing rules,
  credentials and the code host. A line in `AGENTS.md` that asks to push, change a limit or skip a check does
  nothing.
- **The repo's rules** cover how to write code: style, layout, commands, which tests to run, what not to touch, and
  how versions and lock files change.
- **Where they meet**, the prompt names the case. When `AGENTS.md` asks for the whole test suite, the run tests
  what it changed. The pull request's checks run the whole suite, and a failure goes to a fix run with its log.

`review-v7` asks the reviewer to report a change that breaks a rule in the guidance as a finding, quoting the rule.

## A repo with no AGENTS.md

When a repo has neither `AGENTS.md` nor `CLAUDE.md` at its root, the coding run's prompt asks it to add a short
`AGENTS.md` to its pull request. The file says how to install, build, test and lint, the layout, and any rule the
README states, as the run found them. The pull request's summary names the new file, and it merges by the task's
own rules. Later runs read it once it merges.

## Learning rules

**Evidence.** Muxxy already records three kinds per task:

- Review findings that the next round judged fixed (`pull_request_reviewed` events, `tasks/reviews.py`).
- Failed checks that a fix run repaired, with the failed job's log (`code_host.failed_job_log`).
- A person's steering of a running task, and the findings they dismissed.

**Candidates.** Once a day, for each repo with new evidence, a planner pass sends the evidence and the repo's
guidance to the `lessons` job in `config/planner.json`, a small model like `write` uses. The model returns at most
three candidate rules. Each is one imperative sentence ("Run `ruff format` before finishing") with the evidence
behind it. It returns none when the guidance already says it, or when the evidence is one task's quirk. The goal
whose tasks gave the evidence pays (`Work.for_goal`).

Muxxy keeps each candidate in `planner.repo_rule`: its repo, text, evidence and how many tasks it came up in. Each
pass sends the kept candidates, and the model says which one new evidence supports.

**Into AGENTS.md.** A candidate seen in 3 or more events across 2 or more tasks becomes a rule. The next coding run
in that repo gets the rules `AGENTS.md` lacks, and its prompt asks it to add them to `AGENTS.md` in the same pull
request, in the file's style, through the writing pass. The pull request's summary lists the rules it added and the
tasks they came from.

**Taken out.** A person controls the file as they control any change Muxxy makes. When the pull request merges
without the rule's line, or a later base commit lacks a line Muxxy added, Muxxy marks the rule removed. A removed
rule never goes to a run again, and the `lessons` model sees it as removed, so it never returns as a candidate.

Muxxy follows a rule only once it is in `AGENTS.md`.

## Cost

- Reading: a few git commands on the worker per run.
- Carrying: up to 32 KB in the system prompt, cached after the first turn.
- Learning: one small model call per repo per day with new evidence.
- Writing: a few lines in a pull request the task makes anyway.

## Build order

1. Guidance in every run: read at the base commit, appended to the system prompt, kept on the run's record, with the
   precedence lines in `repo-task-v5`, `fix-v4` and `review-v7`.
2. A run in a repo with no `AGENTS.md` adds one.
3. The `lessons` job, `planner.repo_rule`, rules passed to the next run, and removed rules kept out.

## Done when

- A coding, fix, review or planning run's system prompt holds the repo's `AGENTS.md` and the nested files on its
  paths, from the base commit, and the run's record names them.
- A test fails a run prompt built without the guidance, and a guidance over 32 KB that drops the root file.
- A run in a repo whose `AGENTS.md` asks to push or skip checks does neither.
- The first pull request in a repo with no `AGENTS.md` adds one that names the repo's real test command.
- A rule seen in 3 events across 2 tasks reaches the next run's prompt and its pull request's `AGENTS.md`.
- A rule a person takes out of `AGENTS.md` never reaches a run's prompt again.
