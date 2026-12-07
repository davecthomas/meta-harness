# Finding a goal's repos across an account or org

Status: draft for review, 2026-12-07. Not approved. It replaces `goals-span-repos.md`, approved in outline on
2026-11-24. That spec's built parts are in `docs/technical-design.md`. This spec takes in its unbuilt parts, changes
them where Muxxy's first principles call for it, and keeps its decisions (Decided, below).

## Why

- An operator picks a goal's repos one at a time on New goal, before anyone has looked at the problem.
- The planning run reads only the goal's first repo. The planner writes a plan that changes several repos without
  reading the others.
- An org can hold thousands of repos. Most have nothing to do with a given goal, and the whole list is too large for
  one prompt.
- Some goals are about a set of repos, such as "update this dependency in every repo that uses it". That set should
  come from what the repos contain, so the planner misses none and guesses none.

## Built already

- An operator connects GitHub once. Muxxy stores the token encrypted and never puts it in a sandbox, a log or an
  event.
- A goal acts as its operator, and another operator can take it over with Act as me.
- Muxxy lists every repo an operator can reach, each marked writable or read-only.
- A goal can use any repo its operator can push to, with no registry entry.
- A Jira issue names its repo with a `Repo:` line or a `repo:` label.
- Each task changes one repo and opens one pull request. Review and merge use the operator's connection.

## How the design follows Muxxy's principles

- **The system decides by default, and a person can decide differently.** The planner picks the repos. The operator
  sets where it looks, can change any draft's repo, and can add a repo the planner left out.
- **The scope is the operator's decision.** Inside it, Muxxy decides at the goal's autonomy. The budget bounds what
  the goal spends. There is no cap on repos, as decided.
- **Every decision is shown.** Each repo in a plan has a reason. The plan also lists the repos the planner considered
  and left out.
- **Decision drag stays low.** A list of more than five repos shows as a count, with the list one click away.
- **Each repo's own checks count.** A draft's checks come from its repo's own guidance and CI.
- **Access only a person can give is asked of that person,** at every level, with a button to the fix.
- **An outside system's failure waits.** A code search held by GitHub's rate limit asks nobody and spends nothing.
- **Cheap reads come first.** Names and descriptions before READMEs, and READMEs before clones.
- **One record says which repos a goal changes.** Plan approval sets the goal's repos once, and every later step reads
  them. Nothing guesses a repo.

## What we want

### Where a goal looks

- New goal asks where to look, in place of today's Repositories control. The operator picks one:
  - **All my repos**, the default: every repo the operator can push to.
  - **An account or org**, narrowed by topic, main language and name pattern. The operator picks each filter from
    the values the account's repos have. Archived repos and forks stay out unless the operator asks for them.
  - **Repos that match a rule**: repos that contain some text, optionally only in files of one name, such as
    `package.json`.
  - **Named repos**, picked from the reachable list. With one named repo, the planner has nothing to find.
- The field shows how many repos the scope holds as the operator changes it.
- New goal starts with the scope the operator used last. This replaces the default repos in Settings.
- The operator can save a goal with no repos. The goal gets them at plan approval.
- A control that needs one repo, such as a spec file or an issue browser, has its own picker over the reachable
  repos.
- Whatever the operator picks brings its repo into the scope: a spec file's repo, or an issue's repo.
- A goal with no operator, made with a service key, keeps naming its repos as today.

### How the planner finds the repos

- The planner always reads the repos the goal already points at: a spec file's repo, the repos of the goal's issues,
  and repos its text names. Muxxy works these out from the goal, so it keeps no separate list.
- The planning run gets a catalog of the scope's repos: each one's name, description, main language, topics and last
  push.
- When the scope holds more repos than the catalog's limit, Muxxy ranks them against the goal. It compares names,
  descriptions and topics for every repo, then reads READMEs only for the closest. The planner gets the closest repos
  and can search the rest by name or by text in the repos.
- Ranking is the goal's work, and its cost counts against the goal's budget. Muxxy keeps a repo's ranking data until
  someone pushes to it again.
- For a match rule, GitHub's code search lists the matching repos. New goal shows them as they arrive, and the
  operator can save the goal first. Planning waits for the whole list.
- The planner names the repos it needs to read. The control plane clones each one read-only, side by side, on its
  default branch. A planning task changes no repo and publishes nothing.
- The planner reads and plans only inside the scope. When it needs a repo outside it, the plan says so as a gap, with
  a button that adds the repo to the scope and plans again.

### What the plan says

- Each draft names the one repo it changes, which the goal's operator must be able to push to.
- A draft's checks come from its repo's `AGENTS.md` or CI configuration. The planner writes them into the draft, as it
  writes checks today.
- A draft may also name repos its task should read, such as the client of an API it changes. The planner chooses
  them.
- No pull request spans repos. `depends_on` orders tasks across repos. The planner plans a change that must land in
  two repos as an ordered pair, the side that keeps working alone first.
- The plan lists the repos it changes, each with the planner's reason and its number of drafts.
- It also lists the repos it read, or ranked near the top, and left out. Each has a one-line reason, so the operator
  can catch a repo the planner missed.
- For a match rule, the plan covers each matched repo. A matched repo it leaves out has a reason.
- A plan that changes several repos can group its drafts by repo.
- The operator can change a draft's repo, or the repos it reads, picked from the scope.
- When the operator asks for a left-out repo, the planner plans again with it.
- A replan that adds a repo marks the repo as new.

### Approving the plan sets the repos

- Approving the plan sets the goal's repos to its drafts' repos. An event records the repos and what set them: a plan
  approval, an issue or an operator.
- At YOLO the planner approves its own plan. The scope and the budget bound it, and the operator can pause the goal at
  any time.
- After approval, the operator can add a repo from the scope, or remove one that has no open task.

### Issues

- An issue the operator picks brings its repo into the goal.
- In a planned goal, the plan gives a Jira issue with no `Repo:` line its repo, and approval records it on the issue's
  link in Muxxy. Muxxy leaves the Jira issue's text as it is.
- In a goal that runs issues as they are, Muxxy holds an issue that names no repo, and says why.
- An issue that gains the goal's label after approval, in a repo the goal lacks, follows the existing rule for issues
  that join late. Inside the scope, it waits for Add to plan at Chill and Standard, and joins with its repo at
  Assertive and YOLO. Outside the scope, Muxxy holds it, with a button that adds the repo to the scope.
- Nothing puts an issue or a draft in the goal's first repo when it names none.

### Tasks

- A task changes one repo and opens one pull request, as now.
- It reads the repos its draft names for reading. The control plane clones them read-only beside the task's repo, and
  the prompt lists them. Muxxy publishes only the task's own repo.
- Before a task starts, Muxxy checks that the goal's operator can still push to the task's repo.

### What needs the operator

Each is a new need, asked at every level, with its button:

| Need | Button |
|---|---|
| The goal's operator can no longer push to one of its repos | Act as me, or remove the repo |
| An org hides its repos until the operator authorizes Muxxy on GitHub | Open GitHub's authorization page |

### Repo settings

- The repo registry becomes Repo defaults. An entry only overrides a default for its repo: tracker, checks and deploy
  job. Saving no longer refuses to drop an entry an open goal names.
- Repo settings, in each user's Settings, lists the repos the user can reach. Today it lists only registered repos.
- With no deploy job set, the field says what Muxxy uses: the one check whose name contains "deploy".
- A task's checks come from, in order: its issue or draft; the goal owner's Repo settings; Repo defaults. That is
  today's order. The screens say it, so a person can tell which checks a task will run.

### Screens

| Screen | After |
|---|---|
| New goal | The scope field replaces Repositories. A spec file or issue control has its own repo picker |
| Plan page | The repo lists with reasons, and drafts grouped by repo. A draft's repo and reads can be changed |
| Goal page | The scope. "Chosen by the plan" until approval, then the repos, each linking to GitHub |
| Goals list | "Chosen by the plan" for a goal with no repos yet |
| Add issues, Label field | The goal's repos first, then its scope |
| Follow-on goal | Takes this goal's scope. This goal's repos become starting points |
| Task page | The repos the task could read |
| Settings | The default repos field goes. Repo settings lists reachable repos |
| Configuration | Repositories becomes Repo defaults. Skill import picks from the admin's reachable repos |
| Help, Getting started | The planner chooses the repos, and the operator approves them with the plan |

Every new picker follows the console's rule for pickers. It offers its list as the operator types, refuses a name the
list lacks, and marks a saved one that no longer matches. When it cannot read the list, it says why and takes a typed
value.

### Settings

| Setting | Default | A bad value |
|---|---|---|
| How many repos the catalog holds before Muxxy ranks | 200 | Falls back to the default, and Muxxy reports it |
| How many of the closest repos have their README read | 50 | Falls back to the default, and Muxxy reports it |

Both are planning configuration. Each default is safe, since it changes only how much the planner sees first.

### Safety

- A sandbox never holds a GitHub credential. The control plane makes every clone and every push.
- The operator's token writes only to the repos of an approved plan and to issues the operator chose.
- Ranking sends repo names, descriptions, topics and the closest repos' READMEs to the embedding provider. The scope
  bounds which repos.
- Muxxy reads a repo's ranking data only for a goal whose operator can reach that repo.
- Migrations only add. New event types get new names. Each change to a workflow goes behind a patch, with a recorded
  history.

## Changed or dropped from `goals-span-repos.md`, and why

| Old spec | Here | Why |
|---|---|---|
| No Repositories control on New goal | An optional scope field | The operator still decides where Muxxy may work, and the planner picks inside it |
| The planner may read any repo it can reach | It reads inside the scope, and asks to widen it | The scope is the operator's decision |
| Every task reads all the goal's other repos | A task reads the repos its draft names | An org-wide goal would clone dozens of unrelated repos for every task |
| The planner writes a `Repo:` line onto a Jira issue | Approval records the repo on the issue's link | The plan already records each issue's repo, so Muxxy need not edit a person's issue |
| A separate checks field on drafts | Checks stay in the draft, as today | One place holds a draft's checks |
| A stored list of starting repos | Worked out from the goal | One record per fact |
| A need for a labeled issue in a new repo | The existing rule for issues that join late | One rule for one situation |
| Event names with dots | New names follow the existing event names | Consistency |

## Decided (2026-11-24)

1. Access is the operator's own GitHub access. Using a repo needs no org owner and no admin.
2. The operator does not choose a goal's repos. The planner works them out, and approving the plan approves them.
3. There is no cap on repos.
4. One task changes one repo and opens one pull request.

## To settle

- How Muxxy detects an org that hides its repos from the connection, so it can offer the authorization page.
- The two settings' defaults, from the first goals that use a large scope.

## Build plan

Each step is one pull request and leaves Muxxy working.

1. **No silent first repo.** Muxxy holds an issue or draft that names no repo, and says why, in place of putting it
   in the goal's first repo.
2. **Planning reads several repos.** The planner reads the goal's starting points and names more repos to read. The
   control plane clones them read-only. It changes a workflow, so it needs a replay patch and a recorded history.
3. **The plan names its repos.** Reasons per repo, drafts grouped by repo, a draft's repo changed before approval,
   and approval setting the goal's repos.
4. **A goal without repos, and its scope.** The service takes a goal with a scope and no repos. The planner's catalog
   comes from the scope, and a repo outside it becomes a gap.
5. **New goal and the goal's screens.** The scope field, the per-control repo pickers, "Chosen by the plan", and the
   last scope remembered.
6. **Issues bring their repos.** A picked issue's repo joins the goal and its scope. A labeled issue that joins late
   follows the existing rule.
7. **Ranking.** Cheap reads first, the cache per repo, and the planner's search over the rest of the scope.
8. **Match rules.** Code search, the list in New goal, the wait for rate limits, and a plan that covers each match.
9. **What the plan left out.** The list of repos considered and left out, and asking the planner to add one.
10. **Tasks read the repos their draft names.** It changes a workflow, so it needs a replay patch and a recorded
    history.
11. **Access asks.** The push check before a task starts, and the two new needs.
12. **Repo defaults and Repo settings.** The rename, the reachable-repo lists, the deploy job's wording and the order
    of a task's checks.

Why this order:

- Step 1 goes first. Later steps put more repos on a goal, and a wrong default then does more harm.
- Steps 2 to 5 run in order. Planning must read and pick repos before a goal can start without them. The service
  must take a goal without repos before New goal offers one.
- Steps 6 to 8 need the scope from step 4. Step 9 needs the ranked list from step 7.
- Step 10 changes the same workflow as step 2, so it follows step 2. It can then run beside steps 3 to 9.
- Steps 11 and 12 depend on none of the others and can run at any time. Step 12 also fixes what is confusing in
  today's Repo settings.

Each step updates `docs/technical-design.md` for what it changes.

## Checks

- No test calls GitHub or a model. Code search, the reachable list and ranking run against fakes.
- The zero-cost end-to-end check gains a goal scoped to a fake org of several local repos. It plans over two of them,
  and one task reads the other repo.
- Steps 2 and 10 each add a recorded replay history and keep the old ones.
- The principles tests cover each new need: Muxxy asks for it at every level, with a button. A code search held by a
  rate limit is an outside wait.
- Console tests cover the scope field's pickers, including when a list cannot be read, the count above five, and
  Repo settings over reachable repos.
