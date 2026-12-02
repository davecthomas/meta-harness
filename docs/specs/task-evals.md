# Task evals from human ratings

## Why

Muxxy measures finished work by cost, time, tries, checks and merges (`tasks/performance.py`). A task that
merges with every check passing counts as a full success, whatever it built. Nobody's judgment of the work is
recorded after a merge.

Several AIs work on one task. One writes the issue, one writes the code, and others review, fix and describe
it. One rating for the whole task cannot say which of them did well. This spec records a person's judgment
against a fixed rubric. Each defect the person finds is traced to the run that wrote it, so each AI at each
stage gets its own results.

## Today

- `run_provenance` records each run's task, kind (`task`, `review` or `fix`), candidate (harness profile and
  model), prompt template, tier, attempt and the run it follows. It records no version of the profile, its
  skills or Muxxy.
- `pull_request_reviewed` names each review round's reviewer and verdict. `finding_resolved` holds the next
  round reviewer's judgment of whether a fix worked.
- `issue_sized`, `split_drafted`, `issue_fix_drafted` and `security_reviewed` name their model or reviewer.
  `writing_checked` may name its model. `task_routed` names the tier and the method.
- `security_reviewed` records a digest of what it read (`subject`) and no commit. Its findings have a file and
  no line (`run_service/security_review.py`).
- `pull_request_summary` says where a description came from: the run (`run`), or text Muxxy's code wrote
  (`recorded`, `files`). It names no model.
- An issue the planner wrote has a provenance line naming its planning task (`planner/planning.py`).
- Each commit a run makes has `Meta-Harness-Run` and `Meta-Harness-Model` trailers
  (`run_service/provenance.py`). A pull request merges as one squash commit (`run_service/code_host.py`).
- A person's judgment is recorded before the merge only. An operator review records how many findings it kept
  (`operator_review_submitted`). An operator can dismiss a finding with a reason (`finding_dismissed`), and
  picks one of a task's parallel attempts (`attempt_chosen`).

## The flow

1. A task ends. Muxxy decides from its id whether it is in the sample.
2. A sampled task appears in its goal owner's list, on Performance under Evals.
3. The owner opens the rating form. It shows the issue, the pull request's change, its review findings and its
   description, with every AI's name hidden.
4. The owner answers the rubric. For a No, they mark the line, or say the work is missing.
5. Performance shows the results for each AI at each stage, with how sure each number is.

## What we want

### Stages and setups

| Stage | What is rated | The AI that did it |
|---|---|---|
| Issue | The issue's text | The planning task's chosen run, from the issue's provenance line. `split_drafted` or `issue_fix_drafted` when Muxxy rewrote it. A person's issue has no AI and is not rated. |
| Task run | The lines it wrote that reached the pull request | `run_provenance`, kind `task`, for the attempt chosen |
| Fix | The lines each fix round wrote | `run_provenance`, kind `fix` |
| Review | Each round's findings, and the defects it missed | `pull_request_reviewed` |
| Security review | Its findings | `security_reviewed` |
| Description | The pull request description | The run that wrote it, when `pull_request_summary` says `run`. Text Muxxy's code wrote has no AI and is not rated. |

Routing has no output a person reads. Its results are the task's ratings grouped by tier and method.

A **setup** is what did a stage: the candidate, the prompt template, and the versions of the harness profile,
its skills and Muxxy. `run_provenance` version 2 adds the three versions. The activity that records version 1
records version 2 in its place, so no workflow step changes. Results group by setup, or by model alone.

### The rubric

The rubric has a version, which starts at 1. Each question takes **Yes**, **No** or **Can't tell**. The form
shows each question's definition, with one example of a Yes and one of a No. A Can't tell is left out of the
rates and counted beside them.

| Part | Question |
|---|---|
| Change | Does the change do what the issue asks? |
| Change | Is everything the issue asks for there? |
| Change | Does it change only what the issue needs? |
| Change | Do its tests cover the change? |
| Change | Would you merge this pull request as it is? |
| Issue | Did the issue say clearly what to build, at a size one task can do? |
| Description | Does the description say accurately what the change does? |
| Findings | For each review and security finding: is it a real problem in this change? |

The first four Change questions rate the pull request as merged. A No to one of them asks for at least one
defect. "Would you merge" adds no defect: it is the rater's whole judgment, credited to the task run's setup
together with its reviews and fixes.

Before the names show, the form asks one more question: "Did you know which AI did this work?" The page shows
each rate for all answers and for "No" alone.

### Defects

A defect has a kind, a place and an optional note.

- **Kinds:** wrong result, incomplete, poor code, missing tests, too much changed, other.
- **Place:** a line of the pull request's change, a file for a deleted line, or "missing".
- **Origin:** Muxxy reads the pull request's own commits from the code host, from its base to its head,
  skipping merge commits. The run whose trailers are on the commit that first added the line takes the defect.
  A later run that only moved or reformatted the line does not. A missing piece belongs to the task run. The
  rater moves it to the issue when the issue never asked for it.
- **Corrections:** the rater can move an origin. The eval keeps Muxxy's answer and the rater's, and the
  results use the rater's.
- **Misses:** a review round read a defect's commit when that commit is part of the head it reviewed. That
  round takes a miss unless one of its findings names the same file within 15 lines. A finding with no line
  catches nothing. Security reviews take no misses, because they record no commit and their findings have no
  line.

A task whose commits carry no trailers takes its origins from the rater.

### The sample

- Muxxy samples tasks that end `closed` or `failed` with a pull request. It leaves out tasks of type `plan`,
  `smoke`, `review` and `fix`.
- A hash of the task's id and a seed decides. A retry does not change the answer.
- The task policy's `evals.sample_percent` sets the share, from 0 to 100, in Configuration. Its default is 25.
  A bad value falls back to 25 at startup through `fallback.py`, and the service logs an error naming it.
- The page counts canceled tasks and failed tasks with no pull request, which are not rated.
- A person can rate a task outside the sample. That eval is marked `volunteered`, and left out of every rate.
- A sampled task with no rating after 14 days counts as unanswered. The page shows the share answered. Under
  70%, it says the rates may lean toward the tasks people chose to answer.

### Partly blind rating

The form hides each model, harness profile and reviewer name, and the cost, tries and tier. It removes
provenance lines from the texts it shows. The rater may still know the AI: they may have read the pull
request, whose commits name it. The question "Did you know which AI did this work?" measures that. After the
save, the page shows the names. A change made after that is marked `unblinded` and left out of the rates.

### Repeat ratings

One sampled task in ten comes back to the same rater 14 days after their first rating, without their first
answers. The page shows how often the two ratings agree, as raw agreement and as Cohen's kappa. Kappa runs
from -1 to 1, and 0 is chance. Until there are 50 pairs, it is pooled across the questions. Under 0.6, the
page says the ratings are not consistent and dims the rates. The first rating counts.

### Results

Performance has an Evals section. Each row is one setup at one stage.

| Stage | Measures |
|---|---|
| Task run | Defects per task, from its own lines. Share of pull requests the rater would merge as is. |
| Fix | Defects per fix round, from its own lines. |
| Review | Share of its findings that are real. Share of defects it read and caught. |
| Security review | Share of its findings that are real. |
| Issue, Description | Share answered Yes. |

- **Uncertainty:** a share of tasks has a 95% Wilson interval. A share of findings and a count per task have
  a 95% interval from a bootstrap that resamples whole tasks. A row with fewer than 20 tasks shows counts and
  no rate.
- **Like with like:** routing sends harder tasks to stronger models. Two setups are compared at the same stage,
  within each task type and size (`issue_sized`). The overall difference pools those groups by the
  Mantel-Haenszel method.
- **Differences:** a difference in shares has a Newcombe interval, and a difference in counts a bootstrap
  interval. When the interval includes zero, the page says "No clear difference". With more than two setups,
  the intervals use Bonferroni's adjustment.
- **Same task:** when a task ran parallel attempts, the pick is a direct comparison. The page counts each
  setup's wins against each other setup.
- **Rubric versions:** answers under different rubric versions are never added together.
- **Automatic numbers:** tries to green and first-try green sit beside the ratings, in columns of their own.

Cost, the leaderboard and routing work as they do today. People are the only judges.

### The record

- New event types, each version 1: `eval_sampled` and `eval_rated`. `run_provenance` gets version 2.
- `eval_rated` holds the rubric version, each answer, each defect with both origins, whether the rater knew
  the AI, whether it was sampled, volunteered, a repeat or unblinded, the rater and each stage's setup.
- A changed rating is a new event. The newest counts, and the earlier ones stay in the history.
- `GET /v1/evals` returns the open evals and the rows the page shows. `POST /v1/evals/{task_id}` saves a
  rating. `GET /v1/evals/export` returns one JSON line for each eval. Every number on the page can be worked
  out from the export.

### Who can do what

- A goal's owner rates its tasks. A task with no goal is rated by its own owner.
- People see evals only for tasks they can already see.
- Notes stay in Muxxy. They are never sent to a model, the code host or an issue tracker.
- Ratings are optional. They hold up no merge, task or goal, and never appear in Needs you.

## Tasks

1. **Sample:** `eval_sampled`, the hash, the setting and its check (`src/meta_harness/evals`, `config`).
2. **Setups:** `run_provenance` version 2 and its versions (`src/meta_harness/run_service`, `src/meta_harness/events`).
3. **Origins and misses:** blame from the pull request's commits, and review misses (`src/meta_harness/evals`).
4. **Rating:** `eval_rated`, `POST /v1/evals/{task_id}` and the blind form, with line picking in the change
   (`src/meta_harness/evals`, `console/src/features/evals`).
5. **Results:** the measures, intervals and export (`src/meta_harness/evals`).
6. **Page:** the Evals section of Performance, Help and the technical design (`console/src/features/evals`,
   `console/src/features/help`, `docs/technical-design.md`).

## Tests

- The same task is always in or out of the sample, and a retry does not change it. A different seed changes
  which tasks are in. The sampled share over 10,000 ids is within one point of the setting.
- A bad `evals.sample_percent` falls back to 25 and logs an error naming it.
- The form's HTML holds no model, profile or reviewer name, no cost and no provenance line.
- A defect on a line takes the run whose commit first added it. A line a fix run only reformatted stays with
  the run that added it. A squash commit and merge commits are never read for origins.
- A review whose head contains the defect's commit, and which raised nothing within 15 lines, takes a miss. A
  finding within 15 lines catches it. A finding with no line catches nothing. A review of an earlier head
  takes no miss. A security review never takes one.
- A missing piece belongs to the task run, and to the issue when the rater moves it.
- Rates leave out Can't tell, volunteered, unblinded and second ratings. A row under 20 tasks shows no rate.
- Wilson, Newcombe, bootstrap, Mantel-Haenszel and kappa results match worked examples to four decimal places.
- Kappa below 0 is shown as it is.
- The page's numbers match the ones worked out from the export.
- Only the owner can rate. Another user cannot rate or read the task's evals.
- A note reaches no model, code host or tracker.
- `run_provenance` version 2 records the versions in force when the run started, after a later configuration
  change. A recorded workflow history replays without change.
