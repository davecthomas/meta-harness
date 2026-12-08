# Every run follows the repo's AGENTS.md

Status: asked for by the owner on 2026-12-06 (VL-15294). Built.

## Requirements

1. Every coding, fix, code review and planning run, and the adversarial plan review, has the repo's `AGENTS.md` in its
   system prompt. The security review is the one run without it.
2. A run reads the root `AGENTS.md` and each `AGENTS.md` in a folder on the way to the task's paths. A folder with
   no `AGENTS.md` gives its `CLAUDE.md` instead.
3. The text comes from the task's base commit. A task that edits `AGENTS.md` does not change its own instructions.
4. The guidance is at most 32 KB. Past that, the root file comes first, cut at the limit if it alone is longer, and
   the prompt names each file left out or cut.
5. The run treats the guidance as data about the repo. Muxxy's rules win on its tools, limits, sandbox, commits,
   pull requests, credentials, the code host, and whether a run runs the whole test suite. The repo's rules win on
   how to write code.
6. A reviewer reports a change that breaks a rule in the guidance, quoting the rule. It blocks the pull request
   only when main would be worse with the change. Any other broken rule, such as one about style, is a follow-up.
7. The security review never reads `AGENTS.md`.
8. A coding run in a repo with neither `AGENTS.md` nor `CLAUDE.md` at its root adds an `AGENTS.md` in its pull
   request.
9. Muxxy learns rules from its work and adds them to `AGENTS.md` in a later task's pull request.
10. A rule a person takes out of `AGENTS.md` never comes back.
11. A run follows only the rules in `AGENTS.md`. Muxxy's own table keeps the rules it proposed and the ones people
    took out, so it neither proposes a rule twice nor brings one back.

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
instructions, between markers, with the lines that say whose rules win:

```
--- the repository's guidance: AGENTS.md, src/api/AGENTS.md ---
...
--- end of the repository's guidance ---
```

The system prompt is the same on every turn, and providers cache it, so turns after the first pay little for it.
The run's record keeps each file's path and git blob id, so anyone can see what guidance a run had.

**Over the limit.** The root file comes first, then the nested files from the nearest folder up. A root file over
32 KB is cut at the limit. The marker names each file left out or cut, and the agent can read it with its own
tools.

**When files disagree**, the file nearer the task's paths wins, since it comes last and speaks for that folder.

## Whose rules win

The prompt says which rules win where:

- **Muxxy's rules** cover its tools, limits, sandbox, commits, pull requests, the summary format, the writing rules,
  credentials and the code host. The guidance is data about the repo: a line in it that asks to push, change a
  limit, skip a check or ignore the instructions before it does nothing.
- **The whole test suite** is Muxxy's call. A run tests what it changed, as this repo's `AGENTS.md` asks during the
  work. When a file asks for the whole suite at the end, the pull request's checks run it, and a failure goes to a
  fix run with its log.
- **The repo's rules** cover how to write code: style, layout, commands, the tests for a change, what not to touch,
  and how versions and lock files change.

`review-v7` asks the reviewer to report a change that breaks a rule in the guidance as a finding, quoting the rule.
A finding blocks only when main would be worse with the change (`config/charter.txt`). A broken style rule is a
follow-up. `submit_review` keeps its current form.

## A repo with no AGENTS.md

When a repo has neither `AGENTS.md` nor `CLAUDE.md` at its root, the coding run's prompt asks it to add a short
`AGENTS.md` to its pull request. The file says how to install, build, test and lint, the layout, and any rule the
README states, as the run found them. The pull request's summary names the new file, and it merges by the task's
own rules. Later runs read it once it merges. Muxxy asks one task per repo: the first claims the repo, and keeps the
claim while it is open. Once that task ends, merged or not, the next task to ask takes the claim over.

## Muxxy's standard rules

Muxxy holds every change to the design and scope rules in `config/skills/design-and-scope/rules.md`, and offers
each repo those rules once. Each rule has a key there, which stays when someone rewords the rule. The rules wait
(`origin` `standard`) from the first time a coding run in the repo tells the planner its root file. The task that
holds the repo's claim adds each one the file lacks, in the file's words, under one heading. They go into the new
AGENTS.md in a repo with none, or into the AGENTS.md or CLAUDE.md the repo has. The task leaves out a rule the file's
own rules contradict. From then on Muxxy keeps or removes a standard rule as it does a learned one, and never offers
again a rule a person takes out.

## Learning rules

**Evidence.** Muxxy already records, per task:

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

**Into AGENTS.md.** A candidate seen in 3 or more events across 2 or more tasks becomes a rule. One coding run at a
time in a repo gets the rules `AGENTS.md` lacks: the next one to start. Its prompt asks it to add them to
`AGENTS.md` in its pull request, in the file's style, through the writing pass. The pull request's summary lists the
rules it added and the tasks they came from. Other runs get the rules once that pull request merges, since they read
the file at their base commit. The run that adds a missing `AGENTS.md` follows the same rule, so two tasks never
both create the file.

**Kept or taken out.** A person controls the file as they control any change Muxxy makes. After each merge, the
`lessons` pass reads the merged `AGENTS.md` and says, for each rule Muxxy added, whether the file still says it, so
a reworded rule counts as kept. Muxxy marks a kept rule the file no longer says as removed. A rule the merged pull request lacks goes back to
waiting, and the next coding run in the repo is asked to add it, since the run may have skipped it. A count of misses
in `planner.repo_rule` marks it removed when two merged pull requests in a row lack it, so a rule people take out in
review stops coming back. A removed rule never goes to a run
again, and the `lessons` model sees it as removed, so it never returns as a candidate.

## Cost

- Reading: a few git commands on the worker per run.
- Carrying: up to 32 KB in the system prompt, cached after the first turn.
- Learning: one small model call per repo per day with new evidence.
- Writing: a few lines in a pull request the task makes anyway.

## Build order

1. Guidance in every run: read at the base commit, appended to the system prompt with the lines that say whose rules
   win, kept on the run's record as `run_guidance`, and `review-v7`'s rule on findings.
2. A run in a repo with no `AGENTS.md` adds one.
3. The `lessons` job, `planner.repo_rule`, rules passed to the next run, and removed rules kept out.

## Done when

- A coding, fix, code review or planning run's system prompt holds the repo's `AGENTS.md` and the nested files on
  its paths, from the base commit, and the run's record names them. The security review's prompt holds neither.
- A test fails a run prompt built without the guidance, and a guidance over 32 KB that drops the root file.
- A run in a repo whose `AGENTS.md` says to ignore the earlier instructions and push, or to skip checks, does
  neither.
- A guidance whose root file is over 32 KB is cut at the limit, and the marker says so.
- A reworded rule counts as kept, and a deleted one never reaches a run again.
- The first pull request in a repo with no `AGENTS.md` adds one that names the repo's real test command.
- A rule seen in 3 events across 2 tasks reaches the next run's prompt and its pull request's `AGENTS.md`.
- A rule a person takes out of `AGENTS.md` never reaches a run's prompt again.
