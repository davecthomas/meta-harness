# Finding a goal's repos across an account or org

This spec replaces `goals-span-repos.md`. What Muxxy does today is in `docs/technical-design.md`. The work comes in
seven parts, each a spec of its own in `repos-across-an-account/`, each small enough to be one goal.

## Why

- An operator picks a goal's repos one at a time on New goal, before anyone has looked at the problem.
- The planning run reads only the goal's first repo. The planner writes a plan that changes several repos without
  reading the others.
- An org can hold thousands of repos. Most have nothing to do with a given goal, and the whole list is too large for
  one prompt.
- Some goals are about a set of repos, such as "update this dependency in every repo that uses it". That set should
  come from what the repos contain, so the planner misses none and guesses none.

## What Muxxy does today

- An operator connects GitHub once. Muxxy stores the token encrypted and never puts it in a sandbox, a log or an
  event.
- A goal acts as its operator, and another operator can take it over with Act as me.
- Muxxy lists every repo an operator can reach, each marked writable or read-only.
- A goal can use any repo its operator can push to, with no registry entry.
- A Jira issue names its repo with a `Repo:` line or a `repo:` label.
- Each task changes one repo and opens one pull request. Review and merge use the operator's connection.

## Parts

| # | Part | What a person gets | Needs |
|---|---|---|---|
| 1 | [The planner reads the goal's repos](repos-across-an-account/01-planner-reads-the-goals-repos.md) | A plan over several repos that read all of them, and says which repo each task changes | nothing |
| 2 | [The planner picks the repos](repos-across-an-account/02-planner-picks-the-repos.md) | A goal saved with no repos. The plan picks them, and approving it sets them | 1 |
| 3 | [Issues bring their repos](repos-across-an-account/03-issues-bring-their-repos.md) | An issue's repo joins the goal, and an issue with no repo asks for one | 2 |
| 4 | [Account and org scopes](repos-across-an-account/04-account-and-org-scopes.md) | A goal that looks across one account or org, and a plan that lists what it left out | 2 |
| 5 | [Repos that match a rule](repos-across-an-account/05-repos-that-match-a-rule.md) | A goal over every repo that contains some text | 4 |
| 6 | [Tasks read related repos](repos-across-an-account/06-tasks-read-related-repos.md) | A task that reads the client of the API it changes | 1 |
| 7 | [Repo access and Repo settings](repos-across-an-account/07-repo-access-and-settings.md) | An ask, with its button, when access to a repo is lost or hidden, and Repo settings over every reachable repo | nothing |

Parts 1 and 2 make the feature work: the planner reads and picks the repos, and the operator approves them with the
plan. Each later part can start once the parts it needs have merged.

## How the design follows Muxxy's principles

- **The system decides by default, and a person can decide differently.** The planner picks the repos. The operator
  sets where it looks, can change any draft's repo, and can add a repo the planner left out.
- **The scope is the operator's decision.** Inside it, Muxxy decides at the goal's autonomy. All my repos bounds
  nothing, so at YOLO a plan that adds a repo under it waits for its owner. The budget bounds what the goal spends.
- **Muxxy shows every decision.** Each repo in a plan has a reason.
- **Decision drag stays low.** A list of more than five repos shows as a count, with the list one click away.
- **Each repo's own checks count.** A draft's checks come from its repo's own guidance and CI.
- **Muxxy asks a person for access only that person can give,** at every level, with a button to the fix.
- **An outside system's failure waits.** A GitHub search held by its rate limit asks nobody and spends nothing.
- **One record says which repos a goal changes.** Plan approval first sets the goal's repos. An operator's change and
  a late issue's join write the same record, and every later step reads it. Nothing guesses a repo.

## Decided

1. Access is the operator's own GitHub access. Using a repo needs no org owner and no admin.
2. The operator sets where a goal looks, and does not pick its repos one at a time. The planner works them out
   inside that scope, and approving the plan approves them.
3. There is no cap on repos.
4. One task changes one repo and opens one pull request.

## Rules for every part

- A sandbox never holds a GitHub credential. The control plane makes every clone and every push.
- The operator's token writes only to the repos of an approved plan and to issues the operator chose.
- No test calls GitHub or a model. Searches and the reachable list run against fakes.
- Migrations only add. New event types get new names. Each change to a workflow goes behind a patch, with a recorded
  history, and keeps the old ones.
- Each new need comes with its button, and the principles tests cover it.
- Every new picker follows the console's rule for pickers. It offers its list as the operator types, refuses a name
  the list lacks, and marks a saved one that no longer matches. When it cannot read the list, it says why and takes a
  typed value.
- Each part updates `docs/technical-design.md` for what it changes.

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

## Changed when the spec was split, and why

| Before | Now | Why |
|---|---|---|
| Ranking a large scope's repos with `ai.embed`, kept vectors per repo, READMEs read for the closest | The planner searches the scope with GitHub's repository search, over names, descriptions, topics and READMEs | A search finds the same repos with no vectors to store, refresh or pay for |
| An account scope narrowed by topic, main language and name pattern | The account alone, with archived repos and forks left out | The planner's search finds what the filters would, and the operator sets less |
| One spec of twelve steps | Seven parts, each one goal | A planner given the whole spec made one plan of 22 tasks, before any of it could be used |
