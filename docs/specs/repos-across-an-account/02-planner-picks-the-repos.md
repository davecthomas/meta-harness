# 2. The planner picks the repos

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs part 1.

## Problem

An operator picks a goal's repos one at a time on New goal, before anyone has looked at the problem.

## What we want

### Where a goal looks

- New goal asks where to look, in place of today's Repositories control. The operator picks one:
  - **All my repos**, the default: every repo the operator can push to.
  - **Named repos**, picked from the reachable list. With one named repo, the planner has nothing to find.
- New goal starts with the scope the operator used last. This replaces the default repos in Settings.
- The operator can save a goal with no repos. The goal gets them at plan approval.
- A control that needs one repo, such as a spec file or an issue browser, has its own picker over the reachable
  repos.
- Whatever the operator picks brings its repo into the scope: a spec file's repo, or an issue's repo.
- A goal with no operator, made with a service key, keeps naming its repos as today.

### The stored scope

The goal stores its scope in one new field, `scope`:

| Scope | `scope` |
|---|---|
| All my repos | `{"kind": "all"}` |
| Named repos | `{"kind": "named", "repos": ["acme/api", "acme/web"]}` |

- Either shape may carry `added`: the repos an operator added to the scope with a button, and the previous goal's
  repos on a follow-on goal. Muxxy works out the other starting points from the goal (part 1) and does not store them.
- A goal saved before this, or made with a service key, has no `scope`. Its scope is its named repos.
- An event, `goal_scope_changed`, records each change to the scope and who made it.
- The remembered scope is the same value, kept in the operator's own settings as `planner.scope`. Creating a goal
  saves it. It replaces `planner.repos`, which reads as a named scope until a later pull request removes it.

### How the planner finds the repos

- The planning run gets a catalog of the scope's repos: each one's name, description, main language, topics and last
  push.
- When the scope holds more repos than the catalog's limit, the catalog holds the most recently pushed. The planner
  searches the rest of the scope by name, description and topic.
- The planner names the repos it needs to read, and part 1's clones read them.
- The planner reads and plans only inside the scope. When it needs a repo outside it, the plan says so as a gap, with
  a button that adds the repo to the scope and plans again. The button says the most the new planning run may spend.

### Approving the plan sets the repos

- Approving the plan sets the goal's repos to its drafts' repos. An operator adding or removing a repo, and a late
  issue joining with its repo, update the same record. An event, `goal_repos_changed`, records each change, with the
  repos and what set them: a plan approval, an issue or an operator.
- At YOLO the planner approves its own plan inside named repos. Under All my repos, a plan that adds a repo waits for
  its owner's approval, as it would at Chill. A replan that keeps the same repos goes ahead. The budget bounds what
  the work spends, and the operator can pause the goal at any time.
- After approval, the operator can add a repo from the scope, or remove one that has no open task.

### What needs the operator

| Need | Button | When |
|---|---|---|
| The plan needs a repo outside the scope | Add the repo and plan again, with the most it may spend | With the plan's decision. At YOLO, the plan goes ahead without that part, set aside with the button |

### Screens

| Screen | After |
|---|---|
| New goal | The scope field replaces Repositories. A spec file or issue control has its own repo picker |
| Plan page | The repos the plan sets on approval |
| Goal page | The scope. "Chosen by the plan" until approval, then the repos, each linking to GitHub |
| Goals list | "Chosen by the plan" for a goal with no repos yet |
| Follow-on goal | Takes this goal's scope, with this goal's repos in `added`, so the planner reads them first |
| Settings | The default repos field goes |
| Help, Getting started | The planner chooses the repos, and the operator approves them with the plan |

### Settings

| Setting | Default | A bad value |
|---|---|---|
| How many repos the catalog holds | 200 | Falls back to the default, and Muxxy reports it |

It is planning configuration. The default is safe, since it changes only how much the planner sees first.

## Pull requests

1. **The stored scope.** The service takes a goal with a scope and no repos, with `goal_scope_changed` and
   `planner.scope`.
2. **The catalog and the planner's search,** with the gap for a repo outside the scope and its button.
3. **Approval sets the repos,** with `goal_repos_changed`, the YOLO wait under All my repos, and an operator adding
   or removing a repo after approval.
4. **New goal.** The scope field, the per-control repo pickers and the last scope remembered.
5. **The goal's other screens.** Goal page, Goals list, Plan page, Follow-on goal, Settings and Help.

## Checks

- The zero-cost end-to-end check saves a goal with no repos over fake local repos. Its plan picks two, and approval
  sets them.
- The principles tests cover the new need as its When column says.
- Console tests cover the scope field's pickers, including when a list cannot be read, and the count above five.
