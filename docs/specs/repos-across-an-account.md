# Muxxy picks a goal's repos

A console user can leave a planned goal's repos empty. Before Muxxy plans it, Muxxy picks the repos, saves them on
the goal with a reason for each, and plans over them as it plans any goal. The planning run reads every one of a
goal's repos, where today it reads only the first. This goal is the three tasks below. What Muxxy does today is in
`docs/technical-design.md`.

This goal loosens one check on purpose: a goal a console user plans from text may be saved with no repos. That is
the change asked for. The planner answers its guard question about it with "Do it as asked".

## Problem

- New goal requires repos: `GoalIn.repos` has `min_length=1` (`planner/service.py`), and New goal will not save
  without one (`console/src/features/goals/NewGoal.tsx`). The operator picks them before anyone has looked at the
  problem.
- The planning run clones only the goal's first repo. The planning prompt names the other repos, and the planner
  plans changes to them without reading them. Plan review does the same.

## What exists

The tasks build on these and do not rebuild them:

- Each draft names its repo (`create_issue`'s `repo`), and `plans.validate` checks it is one of the goal's repos.
  Approval creates each issue in its draft's repo.
- `change_with` in `planner/service.py` changes a goal's fields through `store.update` and records `goal_changed`.
  `PATCH /v1/goals/{goal_id}` uses it to change a goal's repos.
- `reach.offered(identity)` lists the repos a user can reach, most recently pushed first, each with its `name`,
  `description`, `language`, `pushed_at` and `access` (`write` or `read`). `pushable` in `planner/service.py` keeps
  the ones with `access` `write`.
- `own_access` in `planner/service.py` (`owners.asking() is not None and github_user.settings() is not None`) is
  true for a console user on a deployment with GitHub sign-in.
- A single-call model job has a section in `config/planner.json`, reads its model through
  `ai_models.with_model(job, section)`, and checks its section at startup (`enrich.py` is an example).

## Built before this goal

Built by hand, outside this goal. The goal starts once all three are on main.

- **Prompts in one folder, parts 2 and 3.** The planning prompt is in `config/prompts/plan-goal.txt`, whose line
  "The goal's repositories: $repos. /workspace holds $first_repo." names the repos. The plan review prompt is in
  `config/prompts/review-plan.txt`. `ai.ask` takes a `prompts.Prompt` from `prompts.render`.
- **`src/meta_harness/goal_repos.py`**, the one place that decides a repo from a goal's repos:
  - `run_repos(repos) -> (repo, reads)`: the repo a planning or plan review run works in, and the repos it reads.
    It returns the first repo and no reads, as today.
  - `item_repo(repos, named) -> str`: the repo an issue or a draft uses. It returns `named` when set, else the
    first repo, else `""`, as today.
  - Every former first-repo fallback calls one of them, and `tests/test_goal_repos.py` fails code elsewhere that
    indexes a goal's repos.
- **A task's `reads`.** The Task API takes `reads`, a list of repos, on create and returns it, under the rules it
  applies to the task's repo. A run clones each one read-only at `/repos/<owner>/<name>`, beside its own repo at
  `/workspace`, with the goal's access, so a repo the goal's user cannot read fails the clone. Muxxy publishes
  nothing from a read repo, and the run's prompt says nothing about them: the task's description does.

## Task 1: planning and plan review read every repo of the goal

Paths: `src/meta_harness/goal_repos.py`, `src/meta_harness/planner/planning.py`,
`src/meta_harness/planner/plan_review.py`, `config/prompts/plan-goal.txt`, `config/prompts/review-plan.txt`,
`tests/planner`, `tests/test_goal_repos.py`, `docs/technical-design.md`

- `run_repos` returns the first repo and the rest as reads.
- The planning task and the plan review task pass those reads to the Task API.
- `plan-goal.txt` and `review-plan.txt` say where each repo is: the first at `/workspace`, each other at
  `/repos/<owner>/<name>`. Their saved copies of the old text change with them: `tests/planner/planning_prompt` and
  `tests/planner/prompts_before/review-plan.txt`.
- The design doc says a planning run reads every repo of its goal.

Checks:

- A planning task for a goal of three repos has the other two in `reads`, and its description names each path.
- A plan review task does the same.
- A goal of one repo gets no reads, and its prompt is as before.

## Task 2: Muxxy picks the repos of a goal that has none

Paths: `src/meta_harness/planner/repo_pick.py` (new), `src/meta_harness/planner/service.py`,
`src/meta_harness/planner/store.py`, `src/meta_harness/planner/actions.py`, `src/meta_harness/planner/migrations`,
`config/planner.json`, `config/prompts/pick-repos.txt` (new), `config/prompts/pick-repos-input.txt` (new),
`tests/planner`, `docs/technical-design.md`

- When `plan_one` plans a goal with no repos, it first calls `repo_pick.pick(goal)`. It saves the answer on the goal
  through `change_with`, as the goal's repos and their reasons, and then plans as today. From then on the goal has
  repos: every reader of a goal's repos, every replan and the tracker's issue writer work unchanged.
- The reasons go in a new nullable column, `planner.goal.repo_reasons`: an object from each repo's name to its
  reason. The goal's API returns it. An operator's change to the goal's repos clears it.
- `pick` is one `ai.ask` for the goal's `Work`, under the job `write`. Its settings are a new `repo_pick` section
  of `config/planner.json` (`engine`, `model`, `max_response_tokens`, `max_repos` of 200), read through
  `ai_models.with_model("write", ...)`. `repo_pick.check_settings()` joins the planner's startup checks.
- Its system prompt is `writing_rules.after(prompts.render("pick-repos"))`. Its input is
  `prompts.render("pick-repos-input", ...)`: the goal's title, its statement, its specification's text if it has
  one, and the repos. Each repo comes with its name, description, language and last push. The repos are those
  `reach.offered(owners.owner_of(goal))` lists with `access` `write`, most recently pushed first, at most
  `max_repos`. The prompt treats all of it as data.
- The answer is a list of repos, each with a one-line reason. `pick` drops a name not in the list. The reasons go
  through `outbound.plain`, as the plan's summary does.
- Every failure raises `planning.PlanError`, which `plan_one` already logs once and retries at its next pass. A
  GitHub connection that cannot be read says to connect GitHub.
- An answer with no listed repo saves `repo_reasons` as `{}` and leaves the repos empty. `pick` is not called again
  while both stay so. A new need, an action in `planner/actions.py` with its `said` and its `ASKS` label, tells the
  goal's owner that Muxxy found no repo for the goal. Its button opens the goal page's repos field.

Checks:

- With a fake model, `pick` keeps only listed repos. `plan_one` saves the goal's repos and reasons before it creates the
  planning task, and the planning task works in them.
- An answer with no listed repo raises the need, and a second pass does not call the model.
- A model failure starts no planning task, and the next pass tries again.
- `goal_changed` records the picked repos.

## Task 3: a goal saved with no repos

Depends on task 2. Paths: `src/meta_harness/planner/service.py`, `console/src/features/goals`, `tests/planner`,
`docs/technical-design.md`

- `GoalIn.repos` may be empty when `own_access` is true and the goal plans from its text: its description, or a
  specification given as text (`spec.text`). The API refuses any other goal with no repos, with "Pick its repos: a goal
  that takes issues by label or by key, or plans from a specification issue, needs them."
- New goal: Repositories is optional for a goal planned from its description or from a specification file. Left
  empty, the field says "Muxxy picks the repos when it plans." It stays required for a goal over issues and for a
  specification picked as an issue. An empty choice leaves the user's saved default repos as they were.
- Goal page: each picked repo shows its reason from `repo_reasons`.

Checks:

- The API saves a console user's goal planned from text with no repos. It refuses one over issues, one from a
  specification issue, and one made with an operator key.
- Console tests: New goal saves a planned goal with no repos, keeps the saved default, and still requires repos for
  issues. The goal page shows each picked repo's reason.

## Order

Task 1, then task 2, then task 3. Tasks 1 and 2 share `tests/planner` and the design doc, and task 3's goals
need task 2's pick.

## Rules

- The sandbox never holds a GitHub credential. The control plane makes every clone.
- No test calls GitHub or a model.
- Migrations only add.
