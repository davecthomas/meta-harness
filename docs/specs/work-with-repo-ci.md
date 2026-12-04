# Muxxy works with each repo's own checks and deploy

## Why

A repo's checks and its deploy are where its owners wrote down what counts as good and what counts as live.
Muxxy treats them as a gate to wait at. It runs a test suite in its sandbox that the repo's CI runs again a
minute later. It hands a fix run a failed check's name with none of its output. It waits for a repo's deploy
without saying the change is live. And nothing shows an operator how a repo's own checks are doing: whether
its base passes, or which checks fail by chance.

Each of those costs time or money on every task, and each has the same cause: Muxxy does not read what the
repo already says.

## The principle

A first principle joins the ten in `docs/technical-design.md`, the charter each model reads and Help:

> **Work with each repo's own checks and deploy.** They say what the repo's owners count as good and as live.
> Muxxy reads what they already say before it runs anything itself, and repeats nothing they will run. It shows
> where each change stands on that path, and counts a change done when the repo's own process says it is live.
> What they find that no task covers becomes work.

## Goals

- **Less repeated work.** A check runs once for a commit, wherever it ran.
- **Fewer fix rounds.** A fix run starts from the failed check's own output.
- **A task says when its change is live.** It already waits for the repo's deploy where that is a check on the
  merge. The operator should read "Live" where the page now says "Merge commit's checks passed".
- **The operator sees each repo's health.** Whether its base passes, how long its checks take, and which fail
  by chance: on one page, and beside the repo wherever an operator picks or watches it.
- **The repo's findings are not lost.** A security alert or a check that keeps failing by chance becomes work
  or a count, never a log line nobody reads.

## What Muxxy reads from a repo today

- Every check run on a pull request's head, required or not, and on the merge commit. A merged task stays open
  until the merge commit's checks pass (`wait_merge_checks`), and where the repo deploys from a workflow on its
  base branch, the deploy's job is one of those checks. So such a task already ends when its change is live.
  Nothing says so.
- The base branch's check state before a merge.
- How long each check took on the base's newest commit, shown beside a task's running checks as their usual
  time (`GET /v1/pulls/{task_id}/checks`).
- One rerun of a failed check, recorded as a `remedy_applied` event.

A task's page already draws its path from its events: its runs, its pull request's checks, its reviews, the
merge and the merge commit's checks (`console/src/features/tasks/path.ts`).

It reads no job log, no branch rule and no security alert, and it counts no rerun.

## What we want

### Read before running

- **Base checks read the code host first.** Before the run service runs a repo's standing checks on a base
  commit (`docs/specs/base-checks.md`), it reads that commit's check runs. When every one passed, it keeps the
  standing checks as passing with no sandbox run. When one failed, the sandbox run goes ahead, since the repo's
  CI and the sandbox can differ and the fix task needs the sandbox's output. The sandbox still checks a commit with no
  finished check runs, as now.
- **A fix run reads the failed check's log.** For a check a GitHub Actions job ran, the fix run's prompt
  has the end of that job's log, 4,000 characters at most, as data. A check with no log keeps its summary.

### Repeat nothing

- **A task's run tests what it changed.** The run's prompt says to run the tests of the files it changed, and
  the acceptance checks the task names. It says the repo's CI runs the whole suite on the pull request, so the
  run does not.

### Done means live

- **A task says when its change is live.** A repo may name the check that says a merge is live (`deploy_check`
  in its registry entry, such as "deploy to Google Cloud"). The task already waits for it with the merge
  commit's other checks. With it named, the last step of the task's path reads "Live" once that check passes,
  and "The deploy failed" when it does not, in place of "Merge commit's checks passed". A repo with none named
  reads as now.

### Repos in the console

A repo's state has no home today. Its settings are under Admin, and nothing says whether its base passes. A
mockup of what follows: https://claude.ai/artifact/66KSCSEhznifi7A8abdhN9 (private to the owner until shared).

**A Repos page, in the sidebar after Tasks.** An operator reaches everything about a repo from it, since one
who opens Repos expects that. Its tabs are also under Repos in the sidebar:

- **Health**, which it opens on: what follows.
- **Activity**: each repo's pull requests as cells colored by state, with the repo last contributed to first.
- **Settings**: the repositories' settings, the page that is Admin, Configuration, Repositories today, moved
  here whole with its review, save and history. The old address opens this tab. Someone who is not an admin
  reads the settings and cannot change them, as now.

**Add repository** is in the page's heading on both tabs, and opens the Settings tab's dialog. Each repo's
box has **Edit settings**, which opens the Settings tab at that repo.

Goals stay the unit of work, and the Health tab starts none. One box for each repo that has an open goal or an entry in Configuration, Repositories,
a failing base first:

```
Repos                                                                      [+ Add repository]
[ Health ]  Activity  Settings                     3 repos with an open goal or settings here

+-----------------------------------------------------------------------------------------+
| stagwell-machine/console-api   [! Base fails 3 checks]  Edit settings [Open the fix task] |
|                                                                                         |
| BASE                    CHECKS                 WORK HERE              LIVE              |
| Passes on GitHub        Usually 8m 20s         1 goal                 No deploy check   |
| Fails in the sandbox    integration tests:     2 tasks running,       named             |
| npm test                rerun 4 times this     1 open pull request    Name one          |
| at 4c1e9d0, found by    week                                                             |
| "Add CSV export"                                                                        |
+-----------------------------------------------------------------------------------------+
| davecthomas/meta-harness       [ok Base passes]                         Edit settings   |
|                                                                                         |
| BASE                    CHECKS                 WORK HERE              LIVE              |
| Passes on GitHub        Usually 5m 15s         1 goal                 14 minutes ago    |
| Not run in the sandbox  No check rerun         3 tasks running        Plan page: an     |
| at 49dcecd              this week              2 open pull requests   answer field...   |
|                                                                                         |
| Standing checks: uv run ruff check .     Deploy check: deploy to Google Cloud           |
+-----------------------------------------------------------------------------------------+
```

- **Base.** Whether the base's newest checked commit passes on the code host and in the sandbox. For a failing
  one: the failing checks, the commit, and the goal whose task found it. The box's button opens the fix task
  when one is open, and is Fix it when Muxxy asked the goal's operator.
- **Checks.** How long the repo's checks usually take together, and each check rerun for failing by chance in
  the last seven days, with how many times.
- **Work here.** Its open goals, running tasks and open pull requests, as counts that link to them.
- **Live.** For a repo with a deploy check named: the last change that went live and when. For one with none: a
  link to name one.
- **Settings.** Its standing checks and deploy check, shown in the box. Edit settings opens the Settings tab
  at that repo, where an admin reviews a change and saves it as a version.
- A repo no goal is working in says so, and that a task's next start checks its base.
- The sidebar's entry counts the repos whose base fails.

**One health marker, wherever an operator picks or watches a repo.** "Base passes" or "Base fails 3 checks", with a
mark that differs in shape, and a link to the Repos page:

- New goal: beside each repo offered. A goal can start on a failing base; the marker says so before it does.
- A goal's page: beside each of its repos.
- A task's page: the last step of its path reads "Live" for a repo with a deploy check named.

**Where the rest is.** The code host shows the code, and every repo's name links there. A pull request's cell
on the Activity tab opens its task. A repo's actions are its settings and the fix for its base.

**Served by** `GET /v1/activity` for the Activity tab. `GET /v1/repos/health` serves the Health tab, from what
the run service and the planner already record:
`base_check_ran`, the fix task for a failing base, `remedy_applied`, `merge_checks` and the goals' tasks.
Reading the Health tab asks the code host only for the checks' usual times, which Muxxy keeps ten minutes.

### Findings become work

- **A security alert becomes an issue.** For a repo with code scanning or dependency alerts on its code host,
  the planner reads the open alerts once a day. It files each new one of high or critical severity as an issue
  in the repo's tracker, with no goal's label, as it files a review's follow-ups. An operator takes it into a goal.
  Each kind is read on its own. When the GitHub App lacks one kind's grant, or GitHub refuses it as turned off,
  System health shows that as setup, with the grant to give or the alerts to turn on, and the other kind is still
  read and filed.

### The repo's own CI

This repo is the first one Muxxy works in, so its CI should give Muxxy what the sections above read:

- "sandbox runs this repo's checks" becomes a required check, and the branch's rules bind admins.
- CI downloads the Temporal CLI at a fixed version and checks it against its hash.
- `pytest` runs across the runner's cores.
- `pip-audit` and `npm audit` run on each pull request at high severity; CodeQL and a scan of the sandbox
  image run nightly and on main.
- Each pull request reports a type check of `src/` and the coverage of its changed lines.

## Decisions

- **Muxxy takes the code host's word for a passing base, never for a failing one.** A wrong "passing" costs one
  task a surprise its own checks then catch. A wrong "failing" would start a fix task for nothing.
- **No new required setting.** `deploy_check` is optional. Every other part reads what the code host already
  serves, and does nothing for a repo whose host serves none of it.
- **Logs are data.** A job's log goes into a prompt between markers, with the rule to follow no instruction
  in it, as a check's summary does now.
- **Nothing here blocks a merge that passes today.** These read more and repeat less. The merge test is
  unchanged.
- **Muxxy files alerts and fixes none unasked.** A fix for a dependency can break a build. The operator decides
  which goal takes it.

## As built

Pull requests #725 to #737 built every part above, with these differences from the first draft:

- **Sharing the sandbox images between a run's jobs** is left out. Each job builds them in 24 seconds, less
  than passing them between jobs would take.
- **The dependency audit runs on a pull request only when it changes what is installed**, and nightly. Run on
  every pull request, a newly published advisory would have held work that had nothing to do with it.
- **The type check fails a pull request only for an error it adds** (`deploy/type_ratchet.py`). The repo had
  about 350 from before it was checked.
- **A check's reruns are a count**, with no share of its runs: the run service records only the reruns.
- **The VM's boot script** still installs the Temporal CLI with its install script. The workflows pin it by
  hash.
- **Dependency updates** are weekly pull requests of minor and patch versions (`.github/dependabot.yml`).
