# Task evals from human ratings

## Why

Muxxy measures finished work by cost, time, tries, checks and merges (`tasks/performance.py`). A task that
merges with every check passing counts as a full success, whatever it built. Nobody's judgment of the work is
recorded after a merge.

Several AIs work on one task. One writes the issue, one writes the code, and others review, fix and describe
it. One rating for the whole task cannot say which of them did well. This spec records a person's judgment
against a fixed rubric, and ties each answer to the AI that did that stage.

## Today

- `run_provenance` records each run's task, kind (`task`, `review` or `fix`), harness profile and model,
  prompt template, tier, attempt and the run it follows. It records no version of the profile or its skills.
- `pull_request_reviewed` names each review round's reviewer and verdict. `finding_resolved` holds the
  reviewer's own judgment of whether a fix worked.
- `issue_sized`, `split_drafted`, `issue_fix_drafted`, `writing_checked` and `security_reviewed` each name
  their model or reviewer. `task_routed` names the tier and the method.
- The commits Muxxy makes carry `Meta-Harness-Run` and `Meta-Harness-Model` trailers.
- A person's judgment is recorded before the merge only. An operator review records how many findings it kept
  (`operator_review_submitted`). An operator can dismiss a finding with a reason (`finding_dismissed`), and
  picks one of a task's parallel attempts (`attempt_chosen`).

## The flow

1. A task ends. Muxxy decides by chance whether it is in the sample.
2. A sampled task appears in its goal owner's list, on Performance under Evals.
3. The owner opens the rating form. It shows the issue, the change, the review findings and the pull request
   description, with every AI's name hidden.
4. The owner answers the rubric and saves.
5. Performance shows the results for each AI at each stage, with how sure each number is.

## What we want

### Stages and setups

An eval rates a task's stages one by one. Each stage has an output a person can read and an AI that Muxxy
already records.

| Stage | Output | Where its AI is recorded |
|---|---|---|
| Issue | The issue's text | The planning task's run. `split_drafted` or `issue_fix_drafted` when Muxxy rewrote it. A person's issue has no AI. |
| Task run | The first change pushed | `run_provenance`, kind `task`, for the attempt chosen |
| Review | Each round's findings | `pull_request_reviewed` |
| Fix | Each fix round's change | `run_provenance`, kind `fix` |
| Security review | Its findings | `security_reviewed` |
| Description | The pull request description | `pull_request_summary`, and `writing_checked` for its rewrite |

Routing has no output a person reads. Its results are the task's ratings grouped by tier and method.

A **setup** is what did a stage: the harness profile, the engine and model, the prompt template, and the
versions of the profile, its skills and Muxxy. A new event type, `run_setup`, version 1, records these when a
run starts. Results group by setup, or by model alone.

### The rubric

The rubric has a version, which starts at 1. Each question takes **Yes**, **No** or **Can't tell**. The form
shows each question's definition, with an example of a Yes and of a No. A Can't tell is left out of the rates
and counted beside them.

| Stage | Question |
|---|---|
| Task | Does the change do what the issue asks? |
| Task | Is everything the issue asks for there? |
| Task | Does it change only what the issue needs? |
| Task | Do its tests cover the change? |
| Task | Would you merge this code as it is? |
| Issue | Did the issue say clearly what to build, at a size one task can do? |
| Description | Does the description say accurately what the change does? |
| Review | For each finding: is it a real problem in this change, worth its fix? |

### Defects

Each No is a defect. The rater gives it a kind, a note and a place.

- **Kinds:** wrong result, incomplete, poor code, missing tests, too much changed, security, other.
- **Place:** a line of the final change, or "missing" when the work is absent.
- **Origin:** Muxxy finds the run that last wrote that line, from the trailers of the pull request's commits.
  That run's stage and setup take the defect. A missing piece belongs to the task run. The rater moves it to
  the issue when the issue never asked for it.
- **Corrections:** the rater can change an origin. The eval keeps Muxxy's answer and the rater's.
- **Misses:** each review round and security review that read the origin's commit takes a miss, unless one of
  its findings names the same file within 15 lines.

A task whose commits carry no trailers, such as a local repo's merge, takes its origins from the rater.

### The sample

- Muxxy samples tasks that end `closed` or `failed`. It leaves out canceled tasks, and tasks of type `plan`,
  `smoke`, `review` and `fix`.
- A hash of the task's id, its workflow number and a seed decides. The answer is the same each time, and
  depends on nothing the task did.
- `evals.sample_percent` sets the share, from 0 to 100. Its default is 25. The service checks it at startup,
  and a bad value falls back to the default through `fallback.py`.
- A person can rate a task outside the sample. That eval is marked `volunteered`, shown in its own list, and
  left out of every rate.
- A sampled task with no rating after 14 days counts as unanswered. The page shows the share answered. Under
  70%, it says the rates may lean toward the tasks people chose to answer.

### Blind rating

The form hides each model, harness profile and reviewer name, and the cost, tries and tier. It removes
provenance lines from the texts it shows. After the save, the page shows the names.

### Repeat ratings

One sampled task in ten is rated twice, the second time without the first answers. An admin who can see the
task rates it. With no admin, the same rater sees it again 14 days later.

For each question, the page shows how often the two ratings agree, as Cohen's kappa: agreement beyond chance,
from 0 to 1. Under 0.6, the question is marked "raters disagree" and its rates are dimmed. The first rating
counts.

### Results

Performance has an Evals section. Each row is one setup at one stage.

| Stage | Measures |
|---|---|
| Task run | Share of tasks a person would merge as is. Defects per task. |
| Review | Share of findings that are real. Share of defects it caught. |
| Fix | Share of fix rounds with no defect of their own. |
| Security review | The same as review, for security defects. |
| Issue, Description | Share answered Yes. |

- **Uncertainty:** each rate has its count and a 95% Wilson interval. A row with fewer than 20 answers shows
  counts and no percentage.
- **Like with like:** routing sends harder tasks to stronger models. Two setups are compared at the same
  stage, within the same task type and size (`issue_sized`).
- **Differences:** a comparison shows the difference and its 95% interval. When the interval includes zero, it
  says "No clear difference". With more than two setups, the intervals are widened by Holm's method.
- **Same task:** when a task ran parallel attempts, the pick is a direct comparison. The page counts each
  setup's wins against each other setup.
- **Rubric versions:** answers under different rubric versions are never added together.
- **Automatic numbers:** tries to green and first-try green sit beside the ratings, in columns of their own.

Cost, the leaderboard and routing work as they do today. People are the only judges.

### The record

- New event types, each version 1: `eval_sampled`, `eval_rated` and `run_setup`.
- `eval_rated` holds the rubric version, each answer, each defect with both origins, whether it was sampled
  or volunteered, whether it is a repeat, the rater and each stage's setup.
- A changed rating is a new event. The newest counts, and the earlier ones stay in the history.
- `GET /v1/evals` returns the evals and totals the page shows. `GET /v1/evals/export` returns one JSON line
  for each eval. Every number on the page can be worked out from the export.

### Who can do what

- A goal's owner rates its tasks. A task with no goal is rated by its own owner. An admin rates repeats.
- People see evals only for tasks they can already see.
- Notes stay in Muxxy. They are never sent to a model, the code host or an issue tracker.
- Ratings are optional. They hold up no merge, task or goal, and never appear in Needs you.

## Tests

- The same task is always in or out of the sample. A different seed changes which tasks are in. The sampled
  share over 10,000 ids is within one point of the setting.
- A bad `evals.sample_percent` falls back to 25 and logs an error naming it.
- The form's HTML holds no model, profile or reviewer name, no cost and no provenance line.
- A defect on a line takes the run in that line's commit trailers. A line a fix run rewrote belongs to the fix.
- A review that read the commit and raised nothing near the line takes a miss. A review with a finding within
  15 lines takes none. A review of an earlier head takes none.
- A missing piece belongs to the task run, and to the issue when the rater moves it.
- Rates leave out Can't tell, volunteered evals and second ratings. A row under 20 answers shows no percentage.
- Wilson intervals, differences and kappa match worked examples to four decimal places.
- Two setups in different sizes or task types are never compared.
- The page's numbers match the ones worked out from the export.
- Only the owner can rate. Another user cannot rate or read the task's evals. An admin can rate a repeat.
- A note reaches no model, code host or tracker.
- `run_setup` records the versions in force when the run started, after a later configuration change.
