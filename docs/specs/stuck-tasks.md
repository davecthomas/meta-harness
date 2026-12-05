# Stuck tasks: a task that stops converging changes course by itself

Status: the owner asked for this on 2026-12-05. Not built. The order of work is at the end.

## Why

On 2026-12-05 one medium task ran 13 times, used 282 turns and spent $11.76 against an $8.00 limit. It then
waited 6.5 hours for a budget raise that Muxxy tried 12 times and never made. Its first run had done the whole
change in 54 turns for $1.44.

The task's issue asked to lift a limit in product code. The security review refused that change twice, under a
rule that takes no account of what the task asks. Each step Muxxy took stayed inside its own limit, and none of
them could change the outcome:

| Step | What it did | Why it could not help |
|---|---|---|
| Fix run | Put the limit back | The task's own test then failed |
| Next fix run | Removed the limit again | It had no record of why the run before put it back |
| Start over | Rebuilt the change on a stronger model for $7.12 | The new run knew nothing of the refusal |
| Raise the limit | Failed with a 404, 12 times | Muxxy never counts a failed try, so it repeated each hour |

A person then merged the pull request on GitHub. The task stayed "running", held for a budget it no longer
needed.

Muxxy's first principle is that a stopped task is a defect of the system. With this spec, each new try uses
what the earlier tries found, a failed step leads to a different step, and Muxxy's own failures reach System
health. A person hears of a task only when the decision is theirs.

## Today

- **A fix run sees one round.** Its prompt holds the current findings or failed checks
  (`activities._requested`). It holds nothing about earlier rounds or what earlier fix runs changed.
- **Start over begins from nothing.** The new run gets the task alone, without what stopped the last try. The
  task's spend count returns to zero (`remedies/start_over.py`).
- **The security review judges the whole pull request by one rule.** A pull request that touches a held path,
  such as any file under `config/`, goes to the review in full, at Assertive and YOLO. Its prompt fails a change
  that weakens a guard "whether or not the task asks for it" (`prompts/security-v1.txt`). The reviewing model
  read a limit in product code as a guard.
- **The first verdict stands.** Muxxy keeps one verdict for each task and change (`security_review.keep`), so a
  new prompt never reads a change the old one refused.
- **A security refusal goes to fix runs.** With the fix rounds used up, the task is `review_unresolved`. The
  Task Manager then gives it more fix rounds and starts it over (`rules.py`).
- **Muxxy never counts a failed remedy.** `ledger.tries` leaves out a try whose outcome is `failed`. The Task
  Manager applies the same remedy again, with waits that grow to one hour, without end.
- **The task service refuses the Task Manager's calls.** Raising a limit, ending a hold and canceling a
  canceled goal's task send the name `supervisor` as the actor. The task service reads any actor as a console
  user, finds that this user owns no goal, and answers 404 (`owners.ask_for`).
- **System health files that failure as ordinary work.** The warning names one task, and the rules class a
  problem that names one task as `work` (`health/rules.py`). Muxxy files no issue for it.
- **A turn limit covers one run.** Each profile in `config/harness_profiles.json` has `max_turns`. The task's
  spend page adds a task's turns together, and nothing acts on the total.
- **Failed checks run again on every commit.** Each new head gets one re-run of its failed jobs
  (`activities._rerun_flaky`). In the case above five re-runs failed again, at about 12 minutes each.
- **"Fix again" keeps the first model.** The remedy says its fix runs use the complex tier. The review loop
  resumes with the pair that wrote the pull request (`workflows._resume`).
- **A held task reads as working.** Its card shows the label Working above "Waiting for more budget". Its page
  says the hold "is yours" while the rules still give it to the Task Manager, so Needs attention shows nothing.
- **A held task misses a merge made elsewhere.** The rule that ends a task at a merged or closed pull request
  covers a task whose workflow ended (`rules._parked`). A task that is running or held keeps its status.

## What changes

### The planner sets a task up to finish

- **Every planned task names its paths.** The planning run reads the repo, so it writes each issue's `Paths:`
  line. The five tasks split from the issue above had none.
- **The planner knows the held paths.** It reads `HELD_PATHS`. When a task's paths include a held one, the
  planner puts that change in its own small task. The rest of the work then merges without the security review.
- **The plan asks about a task that removes a check, a limit or a guard.** The ask quotes the line of the issue
  that wants it, and comes before any run starts, at every level. Its actions, most likely first: do it as
  asked, do the task without that change, drop the task. The control plane records the answer with the task.
- **Other tasks wait on such a task only for its code.** The planner makes a task depend on one only when it
  builds on that task's change. A task that only comes later in the list starts without it.

### Each try knows what the earlier tries found

- **Fix runs.** A new template, `fix-v3`, lists the task's earlier rounds since its last start over: what each
  round asked for, and what its fix run said it changed. The rules say to keep those changes.
- **Start over.** The new first run's prompt holds what ended the last try: the last review's blocking
  findings or the failed checks. After a security refusal it names the files the review refused, with the
  rule to leave them unchanged unless the task needs them.
- **Earlier text is data.** Both lists pass through `task_text` and sit between markers made at random for
  each prompt, with a size limit.

### The security review

- **A new prompt, `security-v2`.** Its list of controls comes from `HELD_PATHS` and each entry's description.
  For those controls, and for any change to a spend ceiling, the reviewers, an autonomy level or an approval,
  it fails a weakening "whether or not the task asks for it", as today. Any other limit or default in product
  code that the task asks to change is ordinary work.
- **A person's yes at plan time counts.** The control plane gives the review the answer recorded for the
  plan's ask, as a person's decision on that one change. Text in a task or a pull request still counts for
  nothing.
- **The held list grows.** `HELD_PATHS` gains the code that decides merging, approval, autonomy and spend:
  `run_service/workflows.py`, `tasks/service.py`, `owners.py`, `auth.py`, `supervisor/rules.py`,
  `supervisor/remedies/raise_limit.py` and `planner/store.py`.
- **A verdict belongs to its prompt.** `tasks.security_review` gets a nullable `template` column, unique with
  the task and the change. The `security_reviewed` event gets version 2 with the template, and its id
  includes the template. A change `security-v1` refused gets one reading under `security-v2`: the Task Manager
  sends each open task whose last stop was a `security-v1` refusal back once, uncounted.
- **One fix run for a refusal.** A refused change gets one fix run, told to take the refused part out when the
  task can do without it. The task service keeps the count, so a resumed workflow reads it. A second refusal
  under `security-v2` since a person last acted is the safety case below, on the push of a workflow change
  and on the merge. Its three stop kinds join `failures.py` as known and lasting, so no rule sends the task
  back, fixes it again, starts it over or sets it aside.

### The Task Manager's calls and limits

- **Its calls reach the task.** A request with a role comes from the edge, and the task service holds it to
  its actor's own goals. The service holds a request with no role and an `X-MH-For` user to that user. A request with no
  role and no such user reads every task only when its actor is on a fixed list of service names. The task
  service refuses any other. The event service follows the same rule.
- **Only a person's request counts as a person's.** `/merge`, `/retry` and `/restart` refuse a request with
  no role and no `X-MH-For` user.
- **The Task Manager counts each raise, at every level.** The Task Manager raises a task's limit to at most twice its size's
  limit, within the goal's budget and under `max_task_usd`. It makes no raise for a task past its turn limit.
- **Spend counts across a start over.** What the task spent before counts against its limit after. The Task
  Manager starts a task over only while the spend left covers what the task's last run cost. Otherwise it
  takes the next step.
- **A person's own Retry, Merge and Start over begin a new count,** as they do today. A person's request is
  one that came with a role.
- **Turns have a limit by size.** The Task Manager adds up the turns of every run since a person last acted.
  A run that ended without a count adds its profile's `max_turns`. The size comes from the task's issue, and
  a task with no issue has no turn limit. Past the limit the Task Manager takes no further "fix again",
  stronger retry, start over, raise or counted review. A merge, a check restart, a retry after an outage and
  the one fix after a passed review still happen. The task is then stuck, as below.
- **A failed check gets one re-run for a task.** The ledger keeps the check's name and how its re-run ended.
  A check that failed again after its re-run goes straight to a fix run on later commits. A re-run skipped
  during a GitHub Actions outage leaves the re-run available. A person's request begins a new count.
- **"Fix again" uses the stronger model.** When the Task Manager sends a review back with complexity high, the
  fix runs use the complex tier's first candidate that can run. The task keeps every model that committed to
  its branch, and neither the review nor the security review uses one of them. When that would leave no
  reviewer, the fix runs stay with the first model.

### A remedy that keeps failing

A remedy counts as failing when one of Muxxy's own services refuses it three times in a row in one situation.
A failure of GitHub or another outside system stays uncounted. The Task Manager then takes the remedy's next
step:

| Remedy | Next step |
|---|---|
| Raise the limit | End the hold |
| End the hold, cancel for a canceled goal, end at a pull request, recover | The stuck case |
| Re-run checks | A fix run |
| Fix again, stronger retry | Start over |
| Start over, merge, review | The stuck case |

On the third refusal the Task Manager logs an error marked `defect`, naming the remedy and the answer's
status. System health files it and can start its fix.

### A pull request merged or closed elsewhere

A person, or another tool, may merge or close a task's pull request on the code host. The Task Manager ends
the task to match, in any goal, a paused one included.

- **Merged elsewhere** means the pull request is merged and the task has no `pull_request_merged` event of its
  own for it. Muxxy's own merge keeps its checks and fixes after the merge.
- **Closed elsewhere** means two reads ten minutes apart both say closed, on a pull request someone other
  than Muxxy closed. A pull request closed and opened again within that time changes nothing.
- **How the task ends.** The Task Manager asks the task's workflow to cancel, whatever it is running or
  waiting for. Once the workflow is gone, it closes the task as merged or cancels it, with the record a
  goal's sweep writes. The issue's link shows the same.
- **What waits on it.** Tasks that waited on a merged task start, or start when a paused goal resumes. Tasks
  that waited on a task canceled this way are stuck, as below.

This check comes before any other step for the task, a raise included.

### Muxxy keeps a catalogue of stuck tasks

- **Muxxy records each stop.** When a task ends stuck, set aside or refused, Muxxy saves the step that failed,
  the cause, the tries and the cost.
- **System health groups them.** Records with the same step and cause are one problem on the Health page, with
  how many tasks it stopped and what they cost.
- **System health says whose problem it is.** The `health_issue` job reads the group and classes it as Muxxy's
  defect or the task's own. A defect gets a summary, File issue and Fix it, as a logged defect does.
- **The planner reads the rest.** The next planning run for a repo gets that repo's recent causes, as data
  between random markers.

### When a person hears of a task

Muxxy takes the most likely action itself, and at Assertive and YOLO it shows no button for a step it takes.
A person hears of a task in these cases:

| Case | When | Chill and Standard | Assertive and YOLO | Actions, most likely first |
|---|---|---|---|---|
| Plan | A planned task removes a check, a limit or a guard | An ask on the plan | An ask on the plan | Do it as asked. Do the task without that change. Drop the task. |
| Stuck | The task passed its turn limit, or the Task Manager tried every step | An ask on Needs attention | Set aside, as today: the goal finishes the rest and its report lists the task | Retry it, which starts a new count. Merge it as it is. Cancel it. |
| Safety | The security review refused the task twice | A person already merges a held change | An ask on Needs attention | Read the refused change and merge it, or approve the workflow change. Retry it. Cancel it. |
| Budget | The goal reached its budget | An ask on Needs attention | An ask on Needs attention | Raise the budget. End the goal's waiting tasks. |

Each ask says what happened in two lines, cause first. For the safety case that is the security review's own
summary. Its merge names the change the person read, as approving a workflow change does, and the goal's
Unstick button leaves it for the person. A pull request whose last review passed still merges without a
person. A task at the most one task may spend still has its hold ended by the Task Manager, as today.

### What the card says

- A task waiting on a budget or a person has the label Waiting.
- A budget hold names what the next run is for, such as "a fix for what the security review found".
- The page and the rules read one decision. While the Task Manager can still raise the limit, the hold is its
  own. Once it cannot, the hold is the person's, on Needs attention.

## Settings

Both are in the task policy. `check_task_policy` refuses a bad value on save. At startup a stored policy with
a bad or missing `max_turns_by_size` reads the defaults through `fallback.py`, which logs it and lists it
for the sysadmin.

| Setting | Default | What it does |
|---|---|---|
| `max_usd_by_size` | small $10, medium $25, large $50 (was $3, $8, $20) | A task's spend limit, by its issue's size |
| `max_turns_by_size` | small 100, medium 200, large 400 (new) | The turns a task may use across its runs before it is stuck |

A migration raises a stored size limit that still equals the old shipped value, in the deployment's policy and
in each user's own. A limit someone chose stays. Tasks made earlier keep their limit.

## Tests

- A plan whose task changes a file under `config/` has that change as its own task, and each planned issue has
  a `Paths:` line. A task whose issue asks to remove a limit has the ask, at YOLO too, and no run starts
  before its answer.
- A fix prompt for round 3 lists rounds 1 and 2 with what each changed, and leaves out rounds before a start
  over. Text that holds a marker cannot close the block.
- A start-over prompt holds the last try's blocking findings.
- `security-v2` holds every control on `HELD_PATHS`. A verdict kept under `security-v1` does not answer for
  `security-v2`, Muxxy keeps the new verdict beside it, and the merge gate reads the new one.
- A task refused twice under `security-v2` has the safety decision at YOLO, on the push path and the merge
  path, after a resume too. No rule sends it back. Unstick leaves it. Its merge refuses a change other than
  the one shown. A recorded history of the old path still replays.
- Every remedy in `registry.REMEDIES` reaches the real task service app with the actor `supervisor` and no
  role. A request with no role and an `X-MH-For` user answers 404 for another user's task. A request with no
  role, no such user and an unlisted actor gets a refusal. So does a `/merge` with no role and no user.
- At YOLO the Task Manager raises a task to twice its size's limit and no further, and makes no raise past its turn limit.
- A remedy one of Muxxy's services refused three times in a row takes its next step from the table, and the
  log record has `problem: defect`. Three failures of the code host leave the remedy as it was.
- A check that failed after its re-run goes to a fix run on the next commit of the same task, with no re-run.
- A review loop resumed with complexity high runs its fix on the complex tier, and that model reviews neither
  the fix nor its security. With one other model keyed, the fix stays with the first model. A recorded history
  of the old path still replays.
- A task the Task Manager started over keeps its spend. One a person started over starts from zero. A task
  with too little spend left for its last run's cost is not started over.
- A held task whose pull request merged elsewhere closes as merged once its workflow is gone, in an active
  goal and in a paused one, and the workflow's last status write harms nothing. The Task Manager makes no raise for it.
- A task Muxxy merged itself keeps running its checks after the merge. A task in a start over keeps
  running past its old closed pull request. A pull request closed and opened again leaves its task alone.
- A task past its size's turn limit gets no further "fix again" or start over, and still merges when its
  review passed. A run that died adds its profile's turns. `tests/test_principles.py` covers each new kind of
  decision.
- `check_task_policy` refuses a policy with a bad `max_turns_by_size` on save. A stored one reads the defaults,
  and the sysadmin's list names it.
- Two tasks refused for the same cause are one problem on the Health page, with both costs. A group classed as
  a defect offers File issue. A planning prompt for that repo holds the cause.

## Order of work

Each item is one pull request, and each updates `docs/technical-design.md`: the first principles on repeated
steps and spend limits, "What is tried, in order", "What a goal goes on without" and the Friction rules. A
change to which steps a workflow runs goes behind `workflow.patched`, with a recorded history. Items 3, 4, 5
and 8 touch held paths, so a person merges them.

1. **Calls and spend.** The actor rule, the counted raise, spend across a start over, and the new spend
   defaults with their migration.
2. **A merge made elsewhere.** The rule, the cancel of the workflow, and what waits on the task.
3. **The security review's prompt.** `security-v2`, the longer held list, and the verdict's template.
4. **A refusal.** One fix run, the kept count, the safety ask and its merge.
5. **Tries that know the earlier ones.** `fix-v3`, the start-over prompt, and one check re-run for a task.
6. **A remedy that keeps failing.** The count, the next steps and the defect record.
7. **The turn limit.** The setting, the stuck case, and the card's label and hold line.
8. **The stronger fix model.** "Fix again" on the complex tier, with its reviewers.
9. **Plans that avoid the stop.** Paths on every planned task, held changes as their own task, the ask and its
   answer to the security review, and dependencies only for code.
10. **The catalogue.** The record of each stop, and the planning prompt that reads a repo's causes.
11. **Stuck tasks on the Health page.** The grouping, whose problem it is, and the fix buttons.
