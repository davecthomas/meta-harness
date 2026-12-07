# Finding a goal's repos across an account or org

Status: draft for review, 2026-12-07. Not approved. It builds on `goals-span-repos.md`, which the owner approved in
outline on 2026-11-24.

## Why

An operator who wants work done across many repos picks them one at a time on New goal. `goals-span-repos.md`
decided the operator should not choose a goal's repos: the planner works them out from the repos the operator can
reach, and approving the plan approves them. Still missing:

- That spec gives the planner every repo the operator can reach. An org with thousands of repos is too large for
  one prompt, and most of the list has nothing to do with the goal.
- Some goals are about a set of repos, such as "update this dependency in every repo that uses it". That set should
  come from what the repos contain, so the planner misses none and guesses none.

## What exists

Built:

- An operator connects GitHub once, and a goal acts as that operator.
- Muxxy lists every repo an operator can reach, each marked writable or read-only, and holds the list for a short
  time.
- After approval, a goal with several repos works: each draft names its repo, and each task changes one repo.

Not built yet, from `goals-span-repos.md`:

- New goal still asks for the goal's repos, and a goal needs at least one.
- The planning run reads only the goal's first repo.
- The plan gives no reason for each repo, and approving it does not set the goal's repos.
- A task cannot read the goal's other repos.
- When an issue or a draft names no repo, several places put it in the goal's first repo.

## What we want

### A goal may say where to look

- New goal offers an optional scope: one account or org, picked from the owners in the operator's reachable list.
- Topic, main language and name pattern narrow the scope. The operator picks each filter from the values the scope's
  repos have.
- Archived repos and forks stay out unless the operator asks for them.
- The field shows how many repos match as the operator changes it.
- With no scope, the planner looks across every repo the operator can push to, as `goals-span-repos.md` says.
- The scope only bounds where the planner looks. The plan still picks the repos, and approval sets them.

### The planner sees the repos most likely to matter

- When the scope holds more repos than one prompt should carry, Muxxy ranks them against the goal. It compares each
  repo's name, description, topics and README with the goal's text, and gives the planner the closest ones.
- The planner can search the rest of the scope by name or by text in the repos. It can ask to read any repo it finds.
- Ranking uses embeddings, which run on the deployment's keys, as finding similar goals does today.
- Muxxy keeps a repo's ranking data until someone pushes to it again, so a second goal over the same org reuses it.

### A goal can cover every repo that matches

- New goal offers a second kind of scope, a match rule: repos that contain some text, optionally only in files of
  one name, such as `package.json`.
- Muxxy finds the matching repos with GitHub's code search and lists them in the field before the operator saves
  the goal.
- The planner plans work for each matched repo. A matched repo the plan leaves out needs a reason.

### The plan says what it considered

- The plan lists the repos it changes, each with the planner's reason, as `goals-span-repos.md` says.
- It also lists the repos it read, or ranked near the top, and left out. Each has a one-line reason, so the operator
  can catch a repo the planner missed.
- When the operator asks for a left-out repo, the planner plans again with it.

### What changes in `goals-span-repos.md`

- That spec removes the Repositories control from New goal. This one puts the optional scope field in its place. The
  field names no repos.
- No other decision changes. There is still no cap on how many repos a goal reads or changes, and the goal's budget
  still bounds the cost.

## To settle

- At YOLO the planner approves its own plan. An org-wide goal could then open pull requests in many repos before a
  person sees the list. Should a person approve the repo list above some number of repos, at every level?
- GitHub's code search has its own low rate limit, so a match rule over a large org may take minutes. Does New goal
  wait for the list, or does it fill in after saving?
- Ranking by README reads one file from every repo in scope. Should a large org be ranked on names and
  descriptions first?
- A goal with no operator uses the GitHub App. Does it get a scope over the App installation's repos, or keep naming
  its repos?

## Build plan

Each step is one pull request and leaves Muxxy working. Steps 1 to 5 finish `goals-span-repos.md`. Steps 6 to 9 add
this spec.

1. **No silent first repo.** Muxxy holds an issue or draft that names no repo, and says why, in place of putting it in
   the goal's first repo. Scope: the sweep, plan approval, draft sizing and the Jira tracker.
2. **Planning reads several repos.** The control plane clones each repo the planner asks for, read-only, side by
   side. Scope: the planning run, its workspace and its prompt. It changes a workflow, so it needs a replay patch and
   a new recorded history.
3. **The plan names its repos.** Each repo the plan changes has a reason, and approval sets the goal's repos from
   the drafts. Scope: plans, plan approval and the Plan page.
4. **New goal without repos.** A goal can be saved with no repos and gets them at approval. Scope: New goal, the
   goal's fields, and goal create and edit.
5. **Tasks read the goal's other repos.** Scope: the run's input, the run workflow and the sandbox image. It needs a
   replay patch and a new recorded history.
6. **Scope on a goal.** The optional account or org, its filters and live count, and the planner's catalog limited
   to it. Scope: New goal, goal create and the planning prompt.
7. **Ranking.** Muxxy ranks a large scope against the goal and caches the result per repo. The planner can search the
   rest. Scope: a new planner part and the planning prompt.
8. **Match rules.** Code search finds every repo that contains the text, New goal lists them, and the plan covers
   each one. Scope: New goal, a new planner part and plans.
9. **What the plan left out.** The plan's list of repos considered and left out, and asking the planner to add one.
   Scope: plans and the Plan page.

Why this order:

- Step 1 goes first. Later steps put more repos on a goal, and a wrong default then does more harm.
- Steps 2 and 3 come before step 4. New goal can drop its repo field only once planning can pick the repos.
- Step 5 changes the run workflow, as step 2 does, so it follows step 2. It can then run beside steps 3 to 9.
- Step 6 comes before steps 7 and 8, which both work inside a scope.
- Step 9 goes last. It needs the ranked list from step 7.

Each step updates `docs/technical-design.md` for what it changes.

## Checks

- No test calls GitHub or a model. Code search, the reachable list and ranking run against fakes.
- The zero-cost end-to-end check gains a goal scoped to a fake org of several local repos, planned over two of them.
- Steps 2 and 5 each add a recorded replay history and keep the old ones.
- A console test covers the scope field: owners and filters picked from lists, the live count, and what it says when
  the list cannot be read.
