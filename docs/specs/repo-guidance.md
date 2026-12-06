# Every run follows the repo's AGENTS.md, and Muxxy writes the rules it learns into it

Status: asked for by the owner on 2026-12-06 (VL-15294). Not built.

## Why

Developers write `AGENTS.md` to tell AI agents how their repo works: which commands build and test it, what the
layout is, what a change must never touch. A pull request from Muxxy that ignores it breaks the repo's rules and
costs a reviewer's time, or a fix run, to put right. Muxxy should follow the file as closely as a developer's own
agent does, and keep its runs lean while doing it.

Muxxy also learns things about a repo the hard way: a lint rule its runs keep breaking, a test command that fails
in a particular way, a reviewer who keeps asking for the same change. Today each lesson is lost when its task
ends. The repo's `AGENTS.md` is the right place for those lessons, where every agent and developer sees them.

## Where Muxxy stands today

- **Coding, fix and review runs never see `AGENTS.md`.** The harness turns off pi's context files
  (`noContextFiles: true` in `images/harness-pi/server/harness.ts`), which is right, since pi would also load files
  from outside the repo. The prompts (`repo-task-v4`, `fix-v3`, `review-v6`) do not mention the file. An agent
  reads it only if it happens to look.
- **Planning reads it.** `plan-v1` tells the planning run to read the repo's `AGENTS.md`, and the adversarial plan
  review's skill does too.
- **The security review ignores it**, on purpose: the author of a change controls the file, so it must never
  instruct the review (`run_service/security_review.py`).
- **Muxxy keeps nothing per repo.** It records review findings, failed checks and a person's steering per task,
  and nothing gathers them per repo.

For scale, this repo's `AGENTS.md` is 13 KB, about 3,300 tokens.

## Reading the guidance

**What counts.** A run's guidance is the repo's `AGENTS.md` at its root, and each `AGENTS.md` in a directory on the
way to the task's paths (`Paths:`), nearest last, so a nested file refines the root one. A repo with no
`AGENTS.md` at a level uses `CLAUDE.md` at that level, since many repos have only that.

**Where it comes from.** The run activity already clones the repo into the worker before the sandbox starts
(`code_host.clone`). It reads the files from the clone's git directory at the base commit the task started from:
one `git ls-tree` and a `git show` per file, on the worker, with no call to the code host. Reading from the base
commit means a task that edits `AGENTS.md` never changes its own instructions; its edit takes effect once merged.

**How the run gets it.** The worker sends the text to the harness with the run, and the harness appends it to the
agent's system prompt, after Muxxy's own instructions, between markers that say whose it is:

```
--- the repository's guidance: AGENTS.md, src/api/AGENTS.md ---
...
--- end of the repository's guidance ---
```

The system prompt stays the same on every turn of a run, which is the part a provider caches, so each turn after
the first pays little for it. The run's record keeps the files' paths and git blob ids, so anyone can see exactly
what guidance a run had.

**How much.** At most 32 KB in all, about 8,000 tokens. Past that, the root file comes first, then the nearest
nested files, and the marker names any file left out, so the agent can read it with its own tools if it needs it.

**Which runs.** Coding, fix, review and planning runs, and the adversarial plan review. The security review keeps
ignoring it.

## Whose rules win

Muxxy's rules and the repo's cover different things, and the prompt says which wins where:

- **Muxxy's rules win** on its tools, limits, sandbox, commits and pull requests, the summary format, the writing
  rules, and anything about credentials or the code host. A line in `AGENTS.md` that asks to push, change the
  limits or skip a check has no effect.
- **The repo's rules win** on how to write code: style, layout, commands, which tests to run for a change, what
  not to touch, and how versions and lock files change.
- **Where they meet**, the prompt names the case. When `AGENTS.md` asks for the whole test suite before finishing,
  the run tests what it changed, since the pull request's checks run the whole suite and a failure comes back to
  a fix run with its log.

Reviews follow the guidance too: `review-v7` asks the reviewer to report a change that breaks a rule in the
guidance as a finding, quoting the rule.

## A repo with no AGENTS.md

When a coding run starts in a repo with neither `AGENTS.md` nor `CLAUDE.md` at its root, its prompt asks it to add a
short `AGENTS.md` to the same pull request: how to install, build, test and lint, the layout, and any rule the README
states, as the run found them while doing its task. The pull request's summary names the new file, and the pull
request merges by the task's own rules. The next run in that repo reads the file once it merges.

## Learning rules from the work

### What Muxxy notices

Muxxy already records three kinds of evidence per task:

- **Review findings** that the next round judged fixed, from `pull_request_reviewed` events
  (`tasks/reviews.py`): a reviewer asked for a change, and the change was right.
- **Failed checks** that a fix run repaired, with the failed job's log (`code_host.failed_job_log`).
- **A person's steering** of a running task (the steer box), and the findings they dismissed.

### How it becomes a rule

A planner pass, once a day per repo with new evidence, sends that evidence and the repo's current guidance to a
model through the `lessons` job in `config/planner.json`, a small model, as `write` uses. The model returns at
most three candidate rules, each one sentence in the imperative ("Run `ruff format` before finishing"), with the
evidence it rests on. It returns none when the guidance already says it, or when the evidence is one task's
quirk. The goal whose tasks gave the evidence pays for the call (`Work.for_goal`).

Muxxy keeps each candidate in `planner.repo_rule`, with its repo, text, evidence and how many tasks it came up in.
The model matches a new candidate to a kept one: each pass sends the kept candidates, and the model says which one
a new piece of evidence supports.

### How a rule reaches AGENTS.md

A candidate that came up in 3 or more events across 2 or more tasks is a rule. The next coding run in that repo gets
its rules that `AGENTS.md` lacks, after the guidance, and its prompt asks it to add them to `AGENTS.md` in the same
pull request, in the file's own style and section, through the writing pass. The pull request's summary lists the
rules it added, with the tasks they came from. Muxxy records the rule as written, with the pull request.

A person controls the file the way they control any change Muxxy makes. A rule a person takes out stays out: when
the pull request merges without the rule's line, or a later run's base commit lacks a line Muxxy added, Muxxy marks
the rule removed. A removed rule is never passed to a run again, and the `lessons` model sees it as removed in later
passes, so it never comes back as a new candidate.

Muxxy follows a rule only once it is in `AGENTS.md`. It keeps no rules of its own on the side, so the repo's file
stays the one record that people and every agent read.

## Cost

- Reading the guidance: a few git commands on the worker per run, and no code host call.
- Carrying it: up to 32 KB in the system prompt, which providers cache after the first turn.
- Learning: one small model call per repo per day with new evidence, and none on a quiet day.
- Writing the file: a few lines in a pull request the task makes anyway, with no task of its own.

## Build order

1. Guidance in every run: read at the base commit, sent to the harness, appended to the system prompt, kept on
   the run's record, with the precedence lines in `repo-task-v5`, `fix-v4` and `review-v7`.
2. The first run in a repo with no `AGENTS.md` adds one to its pull request.
3. The `lessons` job, `planner.repo_rule`, rules passed to the next run, and removed rules kept out.

## Done when

- A coding, fix, review or planning run's system prompt holds the repo's `AGENTS.md` and the nested files on its
  paths, from the base commit, and the run's record names them.
- A test fails a run prompt built without the guidance, and a guidance over 32 KB that drops the root file.
- A run in a repo whose `AGENTS.md` asks to push or skip checks does neither.
- The first pull request in a repo with no `AGENTS.md` adds one that names the repo's real test command.
- A rule seen in 3 events across 2 tasks reaches the next run's prompt and its pull request's `AGENTS.md`.
- A rule a person takes out of `AGENTS.md` never reaches a run's prompt again.
